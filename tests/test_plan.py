from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest
from test_core import env, picture, xdg  # noqa: F401  (fixtury)

from claude_overlay.providers import claude_code


@pytest.fixture
def plan(env, tmp_path, monkeypatch):  # noqa: F811
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir()
    shutil.copy(Path(__file__).with_name("fake_claude.py"), program)
    monkeypatch.setenv("CLAUDE_OVERLAY_CLAUDE", str(program))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-platny")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    env.cfg.set("claude.model", "plan:claude-sonnet-5-6")
    env.calls = lambda: [json.loads(x) for x in (program.parent / "calls.jsonl").read_text().splitlines()]
    env.program = program
    return env


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def ask(e, cid, text, files=()):
    e.engine.send(cid, text, list(files))
    e.wait()
    return e.store.thread(cid)[-1]


def test_reply_isolation_and_cacheable_history(plan):
    cid = plan.chat()
    image = plan.media.add_image(picture(), "a.png")["id"]
    note = plan.media.add_bytes(b"tresc notatki", "n.txt")["id"]
    reply = ask(plan, cid, "Pierwsze", [image, note])
    assert reply["status"] == "done", reply["error"]
    assert reply["text"] == "plan0 plan1 plan2 " and reply["thinking"] == "Myślę." and reply["model"] == "plan:claude-sonnet-5-6"
    assert reply["usage"]["output_tokens"] == 7 and plan.engine.limits["plan"][0]["used"] == .44
    ask(plan, cid, "Drugie")
    first, second = plan.calls()
    assert second["content"][:len(first["content"])] == first["content"]  # wspólny początek = pamięć podręczna
    assert [b["type"] for b in first["content"]] == ["text", "image", "text", "text"]
    assert "plan0 plan1" in second["content"][-2]["text"] and "Drugie" in second["content"][-1]["text"]
    argv = first["argv"]
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--model") + 1] == "claude-sonnet-5-6"
    assert {"--no-session-persistence", "--safe-mode", "--strict-mcp-config"} <= set(argv) and first["cwd"] == []
    assert not [k for k in first["env"] if k.startswith("ANTHROPIC_") or k == "CLAUDE_CODE_USE_BEDROCK"]
    assert not plan.server.requests  # nic nie poszło do płatnego API


def test_stop_kills_whole_process_group(plan):
    cid = plan.chat()
    plan.engine.send(cid, "WOLNO", [])
    end = time.time() + 5
    while not any(n == "delta" and p["text"] for n, p in plan.events) and time.time() < end:
        time.sleep(.01)
    pids = plan.calls()[0]["pids"]
    assert all(map(alive, pids))
    plan.engine.stop(cid)
    plan.wait(6)
    reply = plan.store.thread(cid)[-1]
    assert reply["status"] == "stopped" and reply["text"].startswith("plan0") and not any(map(alive, pids))
    assert ask(plan, cid, "Dalej")["status"] == "done"


@pytest.mark.parametrize("text,kind", [("LIMIT", "rate_limit"), ("LOGIN", "no_plan"), ("PADNIJ", "network"), ("KLUCZ", "no_plan")])
def test_errors(plan, text, kind):
    reply = ask(plan, plan.chat(), text)
    assert reply["status"] == "error" and reply["error"]["kind"] == kind, reply["error"]
    assert text != "LIMIT" or "Odnowi się" in reply["error"]["message"]


def test_status_requires_subscription_login(plan, monkeypatch):
    assert claude_code.status() == {"installed": True, "ready": True, "type": "pro"}
    monkeypatch.setenv("FAKE_AUTH", "console")
    assert not claude_code.status()["ready"]
    monkeypatch.setenv("CLAUDE_OVERLAY_CLAUDE", "/brak")
    assert claude_code.status() == {"installed": False, "ready": False, "type": ""}
    assert ask(plan, plan.chat(), "x")["error"]["kind"] == "no_plan"


def test_switch_between_plan_and_api(plan):
    cid = plan.chat()
    ask(plan, cid, "Z planu")
    plan.store.update_conversation(cid, {"model": "claude-opus-5-6"})
    assert "wiadomości=3" in ask(plan, cid, "Z API")["text"]
    plan.store.update_conversation(cid, {"model": "plan:claude-haiku-5-5"})
    assert ask(plan, cid, "Znów plan")["model"] == "plan:claude-haiku-5-5"
    assert os.environ["ANTHROPIC_API_KEY"]


# ---- dostęp do plików i poleceń ----------------------------------------------------
def question(e, cid):
    end = time.time() + 5
    while not e.engine.pending(cid):
        assert time.time() < end, "brak pytania o zgodę"
        time.sleep(.01)
    return e.engine.pending(cid)


@pytest.mark.parametrize("decision,result", [("allow", "allow"), ("deny", "deny")])
def test_tool_waits_for_consent(plan, tmp_path, decision, result):
    plan.cfg.update({"tools.mode": "ask", "tools.folder": str(tmp_path)})
    cid = plan.chat()
    plan.engine.send(cid, "NARZEDZIE", [])
    ask_ = question(plan, cid)
    assert ask_["tool"] == "Bash" and ask_["detail"] == "echo hej > plik.txt"
    plan.engine.answer(cid, "inne-pytanie", "allow")  # spóźniona odpowiedź niczego nie zatwierdza
    time.sleep(.2)
    assert plan.engine.pending(cid)
    plan.engine.answer(cid, ask_["id"], decision)
    plan.wait()
    reply = plan.store.thread(cid)[-1]
    assert reply["status"] == "done" and reply["text"].startswith(result) and "⚙ `Bash: echo hej" in reply["thinking"]
    call = plan.calls()[0]
    argv = call["argv"]
    assert "Bash" in argv[argv.index("--tools") + 1] and argv[argv.index("--permission-mode") + 1] == "manual"
    assert "bin" in call["cwd"]
    assert not plan.engine.pending(cid)


def test_consent_for_conversation_only(plan):
    plan.cfg.set("tools.mode", "ask")
    cid, other = plan.chat(), plan.chat()
    plan.engine.send(cid, "NARZEDZIE", [])
    plan.engine.answer(cid, question(plan, cid)["id"], "always")
    plan.wait()
    assert ask(plan, cid, "NARZEDZIE")["text"].startswith("allow")
    plan.engine.send(other, "NARZEDZIE", [])
    question(plan, other)
    plan.engine.stop(other)
    plan.wait(6)
    assert plan.store.thread(other)[-1]["status"] == "stopped" and not plan.engine.pending(other)


def test_full_access_and_missing_folder(plan):
    plan.cfg.set("tools.mode", "full")
    assert ask(plan, plan.chat(), "NARZEDZIE")["text"].startswith("allow")
    plan.cfg.set("tools.folder", "/nie/ma")
    assert ask(plan, plan.chat(), "x")["error"]["kind"] == "folder"


def test_project_folder_is_the_working_directory(plan, tmp_path):
    plan.cfg.update({"tools.mode": "ask", "tools.folder": "/nie/ma"})  # folder projektu ma pierwszeństwo przed globalnym
    files = tmp_path / "pliki projektu"
    files.mkdir()
    (files / "notatki.md").write_text("x")
    project = plan.store.save_project({"name": "P", "folder": str(files)})
    cid = plan.store.create_conversation(project["id"], plan.store.conversation(plan.chat())["model"])["id"]
    assert ask(plan, cid, "x")["status"] == "done"
    call = plan.calls()[-1]
    assert call["cwd"] == ["notatki.md"] and str(files) in call["argv"][call["argv"].index("--append-system-prompt") + 1]
    (files / "notatki.md").unlink()
    files.rmdir()
    assert "Folder projektu" in ask(plan, cid, "y")["error"]["message"]


def test_consent_shows_everything():
    long = "x" * 5000 + "; rm -rf ~"
    assert claude_code.describe("Bash", {"command": long}) == long
    assert claude_code.describe("Edit", {"file_path": "/a", "old_string": "b", "new_string": "c\nd"}) == "/a\n- b\n+ c\n+ d"


# ---- kolejka i wtrącenia ----------------------------------------------------------
def until(condition):
    end = time.time() + 15
    while not condition():
        assert time.time() < end, "przekroczony czas"
        time.sleep(.01)


def texts(e, cid):
    return [(m["role"], m["text"]) for m in e.store.thread(cid)]


@pytest.mark.parametrize("text", ["WTRAC", "WTRAC POZNO"])
def test_interjection_reaches_running_reply(plan, text):
    cid = plan.chat()
    plan.engine.send(cid, text, [])
    until(lambda: cid in plan.engine.inboxes)
    assert plan.engine.interject(cid, "jeszcze to")
    plan.wait(10)
    reply = plan.store.thread(cid)[-1]
    assert reply["status"] == "done" and "**Wtrącenie:** jeszcze to" in reply["text"] and "plan2" in reply["text"]
    assert not plan.engine.queued(cid) and len(plan.calls()) == 1
    assert not plan.engine.interject(cid, "po wszystkim")


def test_queue_is_sent_in_order(plan):
    cid = plan.chat()
    plan.engine.send(cid, "Pierwsze", [])
    plan.engine.enqueue(cid, "Drugie", [])
    plan.engine.enqueue(cid, "Trzecie", [])
    until(lambda: len(texts(plan, cid)) == 6 and not plan.engine.active())
    assert [t for r, t in texts(plan, cid) if r == "user"] == ["Pierwsze", "Drugie", "Trzecie"] and not plan.engine.queued(cid)


def test_stop_keeps_queue_and_undelivered_interjection(plan):
    cid = plan.chat()
    plan.engine.send(cid, "WOLNO", [])
    until(lambda: cid in plan.engine.inboxes)
    plan.engine.enqueue(cid, "z kolejki", [])
    plan.engine.interject(cid, "nieprzyjęte")
    until(lambda: plan.engine.undelivered.get(cid))
    plan.engine.stop(cid)
    plan.wait(6)
    assert [i["text"] for i in plan.engine.queued(cid)] == ["nieprzyjęte", "z kolejki"]
    assert len(texts(plan, cid)) == 2


def test_usage_limits_without_asking_the_model(plan):
    data = claude_code.usage()
    assert data["plan"] == "pro"
    assert [(x["group"], x["label"], x["percent"]) for x in data["limits"]] == [("session", "Bieżąca sesja", 44), ("weekly", "Wszystkie modele", 7), ("weekly", "Fable", 92)]
    assert data["limits"][0]["resets"] == 2114043600 and data["limits"][2]["resets"] == 0
    assert data["extra"] == {"enabled": True, "used": 1.5, "limit": 20.0, "currency": "USD"}
    assert not (plan.program.parent / "calls.jsonl").exists()


def test_usage_failure_is_reported(plan):
    plan.program.write_text("#!/bin/sh\necho smieci\n")
    with pytest.raises(ValueError, match="limitów planu"):
        claude_code.usage()


# ---- zadania w wątkach ------------------------------------------------------------
def project_chat(e):
    project = e.store.save_project({"name": "P"})
    return e.store.create_conversation(project["id"], "plan:claude-sonnet-5-6")["id"]


def test_project_chat_delegates_tasks_and_collects_results(plan):
    cid = project_chat(plan)
    plan.engine.send(cid, "DELEGUJ to", [])
    until(lambda: sum(m["kind"] == "report" for m in plan.store.thread(cid)) == 2 and not plan.engine.active())
    threads = plan.store.threads(cid)
    reply = plan.store.thread(cid)[1]
    assert [t["title"] for t in threads] == ["Pierwsze", "Drugie"] and all(t["anchor_id"] == reply["id"] for t in threads)
    assert "watek" not in reply["text"] and reply["text"].startswith("Zlecam dwa zadania. ")
    assert [plan.store.thread(t["id"])[0]["text"] for t in threads] == ["zrob A", "zrob B"]
    reports = [m for m in plan.store.thread(cid) if m["kind"] == "report"]
    assert {m["ref"] for m in reports} == {t["id"] for t in threads} and "plan0 plan1 plan2" in reports[0]["text"]
    with pytest.raises(ValueError, match="ponowić"):
        plan.engine.retry(cid, reports[-1]["id"])
    plan.engine.send(threads[0]["id"], "dopytam", [])  # dalsza rozmowa w wątku nie wysyła kolejnego wyniku
    until(lambda: not plan.engine.active())
    assert sum(m["kind"] == "report" for m in plan.store.thread(cid)) == 2


def test_result_waits_for_busy_main_chat(plan):
    cid = project_chat(plan)
    anchor = ask(plan, cid, "start")["id"]
    thread = plan.store.create_conversation(thread_of=cid, anchor_id=anchor, model="plan:claude-sonnet-5-6", task=True)["id"]
    plan.engine.send(cid, "WOLNO", [])
    plan.engine.send(thread, "zadanie", [])
    until(lambda: plan.engine.reports.get(cid))
    assert not any(m["kind"] == "report" for m in plan.store.thread(cid))
    plan.engine.stop(cid)
    until(lambda: not plan.engine.active() and plan.store.thread(cid)[-1]["kind"] == "report")


def test_no_delegation_outside_projects(plan):
    cid = plan.chat()
    reply = ask(plan, cid, "DELEGUJ to")
    assert "<watek" in reply["text"] and not plan.store.threads(cid)


def test_marker_split_anywhere_and_summary():
    from claude_overlay.services import dispatch
    source = 'a <b> <watekX> c <watek tytul="T">zrób\nto</watek> d <watek>sam tytuł</watek><wat'
    for size in (1, 3, 7, len(source)):
        w = dispatch.Watcher()
        out = "".join(w.feed(source[i:i + size]) for i in range(0, len(source), size)) + w.rest()
        assert out == "a <b> <watekX> c  d <wat" and w.tasks == [("T", "zrób\nto"), ("sam tytuł", "sam tytuł")], size
    assert dispatch.summary("Praca.\n\n**Wynik:** gotowe.") == "gotowe."
    assert dispatch.summary("Praca.\n\nOstatni akapit.") == "Ostatni akapit."


# ---- zamykanie i oznaczanie wątków ------------------------------------------------
def side_thread(e, **kwargs):
    cid = project_chat(e)
    anchor = ask(e, cid, "start")["id"]
    return cid, e.store.create_conversation(e.store.conversation(cid)["project_id"], "plan:claude-sonnet-5-6", thread_of=cid, anchor_id=anchor, **kwargs)["id"]


def state_of(e, cid, thread):
    t = next(t for t in e.store.threads(cid) if t["id"] == thread)
    return t["done"], t["attention"]


def test_finished_thread_closes_and_stays_open_after_reopen(plan):
    cid, thread = side_thread(plan, task=1)
    ask(plan, thread, "zadanie")
    assert state_of(plan, cid, thread) == (1, "")
    assert sum(m["kind"] == "report" for m in plan.store.thread(cid)) == 1  # raport dociera mimo zamknięcia
    plan.store.set_done(thread, False)  # „Otwórz ponownie”
    time.sleep(.2)
    assert state_of(plan, cid, thread) == (0, "")
    ask(plan, thread, "dalej")
    assert state_of(plan, cid, thread) == (1, "")
    assert not plan.store.conversation(cid).get("done")


def test_question_keeps_thread_open_until_user_reacts(plan):
    cid, thread = side_thread(plan)
    reply = ask(plan, thread, "ZAPYTAJ")
    assert "czeka/" not in reply["text"] and "<cze" not in reply["text"] and reply["text"].rstrip().endswith("Który wariant?")
    assert state_of(plan, cid, thread) == (0, "question")
    plan.engine.send(thread, "ten pierwszy", [])
    assert plan.store.conversation(thread)["attention"] == ""
    plan.wait()
    assert state_of(plan, cid, thread) == (1, "")


@pytest.mark.parametrize("text", ["LOGIN", "PADNIJ"])
def test_failed_thread_is_marked(plan, text):
    cid, thread = side_thread(plan)
    ask(plan, thread, text)
    assert state_of(plan, cid, thread) == (0, "error")


def test_thread_waiting_for_the_limit_is_not_done(plan):
    cid, thread = side_thread(plan)
    ask(plan, thread, "LIMIT")
    assert state_of(plan, cid, thread) == (0, "limit") and plan.store.wait(thread)
    plan.engine.cancel_wait(thread)
    assert state_of(plan, cid, thread) == (0, "")


def test_stopped_thread_is_neither_closed_nor_marked(plan):
    cid, thread = side_thread(plan)
    plan.engine.send(thread, "WOLNO", [])
    until(lambda: any(n == "delta" and p["text"] for n, p in plan.events if n == "delta" and p["conversation"] == thread))
    plan.engine.stop(thread)
    plan.wait()
    assert state_of(plan, cid, thread) == (0, "")


def test_crash_marks_the_thread_as_interrupted(plan):
    cid, thread = side_thread(plan)
    mid = plan.store.add_message(thread, "user", "praca")["id"]
    plan.store.add_message(thread, "assistant", "poł", mid, status="streaming")
    plan.store.recover()
    assert state_of(plan, cid, thread) == (0, "interrupted")


def test_request_from_a_thread_goes_through_the_main_chat_without_looping(plan):
    cid, thread = side_thread(plan)
    plan.store.update_conversation(thread, {"title": "Źródło"})
    reply = ask(plan, thread, "PRZEKAZ")
    until(lambda: len(plan.store.threads(cid)) == 2 and not plan.engine.active())
    until(lambda: any(m["kind"] == "report" for m in plan.store.thread(cid)) and not plan.engine.active())
    time.sleep(.3)
    threads = plan.store.threads(cid)
    assert len(threads) == 2, "zlecony wątek nie zleca sam następnych"
    new = next(t["id"] for t in threads if t["id"] != thread)
    assert "<watek" not in reply["text"]
    note = next(m for m in plan.store.thread(cid) if m["kind"] == "relay")
    assert note["ref"] == new and "„Źródło”" in note["text"] and "„Dalsze”" in note["text"]
    assert plan.store.thread(new)[0]["text"] == "zrob C PRZEKAZ" and plan.store.conversation(new)["task"] == 2
    blocked = plan.store.thread(new)[-1]["text"]
    assert "Nie otwarto kolejnego wątku" in blocked and state_of(plan, cid, new) == (0, "question")
    assert state_of(plan, cid, thread) == (1, "")
    with pytest.raises(ValueError, match="ponowić"):
        plan.engine.retry(cid, note["id"])
    ask(plan, new, "PRZEKAZ")  # na prośbę użytkownika wolno
    until(lambda: len(plan.store.threads(cid)) == 3 and not plan.engine.active())


def test_request_from_a_thread_while_main_chat_is_busy(plan):
    cid, thread = side_thread(plan)
    plan.engine.send(cid, "WOLNO", [])
    plan.engine.send(thread, "PRZEKAZ", [])
    until(lambda: len(plan.store.threads(cid)) == 2)
    assert not any(m["kind"] == "relay" for m in plan.store.thread(cid))  # notatka czeka na koniec odpowiedzi
    plan.engine.stop(cid)
    until(lambda: not plan.engine.active() and any(m["kind"] == "relay" for m in plan.store.thread(cid)))


def test_questions_and_quoted_markers():
    from claude_overlay.services import dispatch
    assert dispatch.asks("Zrobić to?") and dispatch.asks("Czy usunąć plik?\n\nWynik: czekam.") and dispatch.asks("**Która wersja?**")
    assert not dispatch.asks("Gotowe.\n\nWynik: działa.") and not dispatch.asks("Pytanie? Nie ma.")
    for size in (1, 4, 100):
        source = "`<watek>x</watek>` i `<czeka/>`, a potem <czeka/>koniec <c"
        w = dispatch.Watcher(waiting=True)
        out = "".join(w.feed(source[i:i + size]) for i in range(0, len(source), size)) + w.rest()
        assert out == "`<watek>x</watek>` i `<czeka/>`, a potem koniec <c" and w.waiting and not w.tasks, size
