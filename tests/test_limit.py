"""Wyczerpany limit: czekanie, trwały zapis, ponowne uruchomienie i wznowienie — z atrapą, bez prawdziwego limitu."""
from __future__ import annotations

import json
import time

import pytest
from test_core import FakeVault, env, xdg  # noqa: F401  (fixtury)
from test_plan import ask, plan  # noqa: F401

from claude_overlay.core import transfer
from claude_overlay.core.store import Store
from claude_overlay.providers import claude_code
from claude_overlay.providers.base import ProviderError
from claude_overlay.services import engine as engine_module
from claude_overlay.services.engine import Engine


def block(e, resets=None, **spec):
    path = e.program.parent / "limit.json"
    path.write_text(json.dumps({"resets": time.time() + 3600 if resets is None else resets, **spec}))
    return path.unlink


def reset_passes(e, cid):
    """Godzina odnowienia mija: przestawiamy zapisany czas zamiast czekać."""
    e.store.update_wait(cid, resume_at=time.time() - 1)


def until(check, what, timeout=10):
    end = time.time() + timeout
    while not check():
        assert time.time() < end, what
        time.sleep(.01)


def restart(e):
    """Zamyka silnik i bazę, potem stawia je od nowa na tych samych plikach, jak po włączeniu urządzenia."""
    e.engine.shutdown()
    e.store.close()
    e.store = Store(e.cfg.data_dir())
    e.media.store = e.store
    e.engine = Engine(e.cfg, FakeVault(), lambda n, p: e.events.append((n, p)))
    e.engine.bind(e.store, e.media)
    e.wait = lambda: until(lambda: not e.engine.active(), "generowanie nie skończyło się na czas")  # fixtura czeka na stary silnik


@pytest.fixture
def held(plan, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine_module, "WAIT_POLL", .05)
    yield plan
    plan.engine.shutdown()  # po restarcie to nowy silnik, którego fixtura `env` nie zna
    plan.store.close()


def last_text(e):
    return e.calls()[-1]["content"][-1]["text"]


def test_limit_is_stored_with_reset_time(held):
    resets = time.time() + 3600
    block(held, resets)
    cid = held.chat()
    reply = ask(held, cid, "Zrób coś")
    assert reply["status"] == "error" and reply["error"]["kind"] == "rate_limit" and reply["error"]["resets"] == resets
    wait = held.engine.waiting(cid)
    assert wait == {"message": reply["id"], "reason": "limit", "resume_at": resets + engine_module.RESET_MARGIN}
    held.engine.start_waiting()
    time.sleep(.3)
    assert len(held.calls()) == 1 and held.engine.waiting(cid)  # przed godziną odnowienia nic nie rusza


def test_other_errors_do_not_wait(held):
    cid = held.chat()
    assert ask(held, cid, "LOGIN")["error"]["kind"] == "no_plan"
    assert held.store.wait(cid) is None


def test_survives_restart_and_resumes_with_context(held):
    unblock = block(held, partial=True)
    cid = held.chat()
    first = ask(held, cid, "Popraw błąd i zrób commit")
    assert first["text"] == "Zaczynam. " and held.store.wait(cid)
    restart(held)
    assert held.engine.waiting(cid)["resume_at"] > time.time()  # limit się jeszcze nie odnowił: czekamy dalej
    held.engine.start_waiting()
    time.sleep(.3)
    assert len(held.calls()) == 1
    unblock()
    reset_passes(held, cid)
    restart(held)
    held.engine.start_waiting()
    until(lambda: held.store.wait(cid) is None and not held.engine.active(), "nie wznowiono")
    thread = held.store.thread(cid)
    assert [m["role"] for m in thread] == ["user", "assistant"]  # ta sama odpowiedź, bez dodatkowych wiadomości
    assert thread[-1]["id"] == first["id"] and thread[-1]["status"] == "done" and thread[-1]["error"] is None
    assert thread[-1]["text"] == "Zaczynam. \n\nplan0 plan1 plan2 " and "git commit" in thread[-1]["thinking"]
    sent = held.calls()[-1]["content"]
    assert "Popraw błąd" in sent[0]["text"] and "Zaczynam." in sent[1]["text"]
    assert "Bash: git commit" in last_text(held) and "sprawdź obecny stan" in last_text(held)


def test_nothing_done_yet_means_plain_retry(held):
    unblock = block(held)
    cid = held.chat()
    ask(held, cid, "Policz")
    unblock()
    held.engine.resume_now(cid)
    held.wait()
    assert held.calls()[-1]["content"] == held.calls()[0]["content"]
    assert held.store.thread(cid)[-1]["text"] == "plan0 plan1 plan2 "


def test_still_blocked_after_reset_waits_again(held):
    block(held, resets=time.time() - 5)  # przestarzała godzina nie może dać pętli prób
    cid = held.chat()
    ask(held, cid, "x")
    assert held.store.wait(cid)["resume_at"] >= time.time() - 5
    reset_passes(held, cid)
    held.engine.start_waiting()
    until(lambda: held.store.wait(cid)["attempts"] == 1 and not held.engine.active(), "brak drugiej próby")
    time.sleep(.3)
    assert len(held.calls()) == 2 and held.engine.waiting(cid)["resume_at"] > time.time() + 30


def test_shutdown_during_resumed_work_keeps_it(held):
    unblock = block(held)
    cid = held.chat()
    ask(held, cid, "x")
    unblock()
    block(held, partial=True, hang=True)  # wznowiona praca trwa w chwili wyłączenia
    held.engine.resume_now(cid)
    until(lambda: any(n == "phase" and p["text"].startswith("tool:") for n, p in held.events), "brak działania")
    assert held.engine.waiting(cid) is None
    restart(held)
    reply = held.store.thread(cid)[-1]
    assert reply["status"] == "interrupted" and "git commit" in reply["thinking"] and held.store.wait(cid)
    (held.program.parent / "limit.json").unlink()
    reset_passes(held, cid)
    held.engine.start_waiting()
    until(lambda: held.store.wait(cid) is None and not held.engine.active(), "nie wznowiono po wyłączeniu")
    assert held.store.thread(cid)[-1]["status"] == "done" and "git commit" in last_text(held)


def test_cancel_stop_and_new_message(held):
    unblock = block(held)
    cid = held.chat()
    ask(held, cid, "x")
    held.engine.cancel_wait(cid)
    held.engine.start_waiting()
    time.sleep(.3)
    assert len(held.calls()) == 1 and held.engine.waiting(cid)["resume_at"] is None
    restart(held)
    assert held.engine.waiting(cid)["resume_at"] is None
    unblock()
    held.engine.resume_now(cid)
    held.wait()
    assert held.store.thread(cid)[-1]["status"] == "done" and held.store.wait(cid) is None
    block(held)
    ask(held, cid, "y")
    (held.program.parent / "limit.json").unlink()
    ask(held, cid, "jednak co innego")  # nowe polecenie zastępuje czekające
    assert held.store.wait(cid) is None
    block(held)
    ask(held, cid, "z")
    (held.program.parent / "limit.json").unlink()
    held.engine.resume_now(cid)
    held.engine.stop(cid)
    held.wait()
    assert held.store.wait(cid) is None and held.store.thread(cid)[-1]["status"] == "stopped"
    with pytest.raises(ValueError):
        held.engine.resume_now(cid)


def test_thread_reports_after_resume(held):
    main = held.chat()
    anchor = ask(held, main, "start")["id"]
    unblock = block(held)
    thread = held.store.create_conversation(thread_of=main, anchor_id=anchor, task=True)["id"]
    ask(held, thread, "zadanie")
    assert held.store.threads(main)[0]["waiting"] and not held.store.reported(thread)
    unblock()
    reset_passes(held, thread)
    held.engine.start_waiting()
    until(lambda: held.store.reported(thread), "brak raportu")
    report = held.store.thread(main)[-1]
    assert report["kind"] == "report" and report["ref"] == thread and not held.store.threads(main)[0]["waiting"]


def test_resume_never_grants_permission(held):
    held.cfg.set("tools.mode", "ask")
    unblock = block(held)
    cid = held.chat()
    ask(held, cid, "NARZEDZIE")
    unblock()
    restart(held)
    reset_passes(held, cid)
    held.engine.start_waiting()
    until(lambda: held.engine.pending(cid), "brak pytania o zgodę")
    time.sleep(.3)
    assert held.engine.pending(cid) and held.engine.active() == [cid]  # czeka, aż ktoś odpowie
    held.engine.answer(cid, held.engine.pending(cid)["id"], "deny")
    held.wait()
    assert held.store.thread(cid)[-1]["text"].startswith("deny")


def test_queued_message_survives_restart(held):
    unblock = block(held)
    cid = held.chat()
    note = held.media.add_bytes(b"notatka", "n.txt")["id"]
    ask(held, cid, "x")
    with held.engine._lock:
        held.engine.queue[cid] = [{"id": "q1", "text": "potem to", "attachments": [note]}]
    held.engine._queue_changed(cid)
    restart(held)
    assert held.engine.queued(cid)[0]["text"] == "potem to"
    assert note not in [a["id"] for a in held.store.orphan_attachments(time.time() + 1)]
    unblock()
    reset_passes(held, cid)
    held.engine.start_waiting()
    until(lambda: len(held.calls()) == 3 and not held.engine.active(), "kolejka nie ruszyła")


def test_delete_and_backup_drop_waits(held, tmp_path):
    block(held)
    cid = held.chat()
    ask(held, cid, "x")
    target = transfer.backup(held.store, held.media, tmp_path / "kopia.zip")
    (tmp_path / "out").mkdir()
    transfer.unpack_backup(target, tmp_path / "out")
    restored = Store(tmp_path / "out")
    assert restored.waits() == [] and restored.thread(cid)
    restored.close()
    held.store.delete_conversation(cid)
    assert held.store.waits() == []


@pytest.mark.parametrize("data,limit,resets", [
    ({"api_error_status": 429}, {"status": "rejected", "resetsAt": 100}, 100),
    ({"api_error_status": 429}, {"status": "allowed", "resetsAt": 100}, None),  # to nie godzina końca blokady
    ({"result": "Claude AI usage limit reached|1798000000"}, None, 1798000000),
    ({"result": "You've hit your session limit · resets 3pm"}, None, None),
])
def test_recognising_the_limit(data, limit, resets):
    error = claude_code.ClaudeCodeProvider.failure({"is_error": True, **data}, limit)
    assert isinstance(error, ProviderError) and error.info["kind"] == "rate_limit" and error.info["resets"] == resets
