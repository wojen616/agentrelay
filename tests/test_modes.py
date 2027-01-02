"""Przełączanie Chat ↔ Worker w jednej rozmowie: karty zadań, kontekst w obie strony, ciągłość plików, anulowanie i błędy."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_codex import codex, repo, until  # noqa: F401  (fixtury)
from test_core import env, xdg  # noqa: F401

from agentrelay.codex import api, memory


@pytest.fixture
def talk(codex, tmp_path):  # noqa: F811
    codex.start()
    app = codex.service.app
    app.codex = codex.service
    (codex.bin / "tylko_zlecenie").write_text("")  # zapis rozmowy w zapytaniu nie może ponownie sterować atrapą
    codex.cfg.set("tasks.workers", 2)  # kolejność w rozmowie ma wynikać z niej, nie z braku wolnego Workera
    folder = Path(repo(tmp_path, "gra"))
    cid = codex.chats().create_conversation()["id"]
    codex.chats().set_fields(cid, cwd=str(folder))

    def chat(text):
        return codex.reply(text, cid)[1]

    def work(goal, operation="write", wait=True, **options):
        spec = {"goal": goal, "operation": operation, "context": api.handover_context(app, cid)}
        task = api.task_create(app, spec, source_chat=cid, **options)
        if wait:
            codex.finished(task["id"])
        return codex.service.db.task(task["id"])

    def thread():
        return codex.chats().thread(cid)

    def row(task):
        return codex.service.db.task(task["id"])

    def card(task):
        return next(m for m in thread() if m["kind"] == "task" and m["ref"] == task["id"])

    def last_turn():
        return "\n".join(i.get("text", "") for i in codex.calls("turn/start")[-1]["params"]["input"])

    def trees():
        root = codex.service.worktrees_dir()
        return sorted(p.name for p in root.iterdir()) if root.exists() else []

    def held(task):  # przejęte drzewo zachowuje nazwę zadania, które je założyło
        return [Path(row(task)["worktree"]).name]

    codex.__dict__.update(held=held, app=app, folder=folder, cid=cid, chat=chat, work=work, thread=thread, row=row, card=card, last_turn=last_turn, trees=trees)
    return codex


def roles(messages):
    return [(m["role"], m["kind"]) for m in messages]


def test_chat_and_worker_alternate_in_one_conversation(talk):
    talk.chat("Analiza: dodajmy USTALENIE-ALFA")
    first = talk.work("ZAPISZ:jeden.txt")
    assert first["status"] == "completed" and "USTALENIE-ALFA" in first["sent"], first
    assert first["integration"] == "pending"

    talk.chat("Omówmy rezultat")
    seen = talk.last_turn()  # Chat dostaje raport i stan zadania bez przeklejania
    assert "**Worker:" in seen and "jeden.txt" in seen and "pamiec_watku" in seen

    second = talk.work("popraw ZAPISZ:dwa.txt")
    assert "jeden.txt" in second["sent"] and "Omówmy rezultat" in second["sent"]
    assert "Drzewo robocze zawiera już zmiany" in second["sent"]
    assert talk.row(first)["integration"] == "continued" and not talk.row(first)["worktree"]
    third = talk.work("jeszcze popraw ZAPISZ:trzy.txt")
    # Poprawki narastają w jednym drzewie: do przejrzenia jest całość.
    assert {f["path"] for f in talk.service.tasks.review(third["id"])["files"]} == {"jeden.txt", "dwa.txt", "trzy.txt"}
    assert talk.trees() == talk.held(third) == [first["id"]]

    talk.chat("Konsultacja")
    test = talk.work("uruchom testy", operation="test")
    assert test["status"] == "completed" and not test["worktree"] and talk.trees() == talk.held(third)
    assert talk.row(third)["integration"] == "pending"  # testy biegły na kopii
    talk.chat("Dalsza rozmowa")

    messages = talk.thread()
    chat_pair, work_pair = [("user", "normal"), ("assistant", "normal")], [("user", "work"), ("assistant", "task")]
    assert roles(messages) == chat_pair + work_pair + chat_pair + work_pair * 2 + chat_pair + work_pair + chat_pair
    assert len({m["id"] for m in messages}) == len(messages)
    assert len(talk.chats().conversations()) == 1 and talk.store.conversations() == []
    assert all(m["status"] == "done" and len(m["variants"]) == 1 for m in messages)
    assert not talk.service.tasks.running and not talk.service.tasks.asks and not talk.service.tasks.wakes

    assert set(talk.service.tasks.apply(third["id"])) == {"jeden.txt", "dwa.txt", "trzy.txt"}
    assert talk.trees() == [] and "scalone" not in talk.card(third)["text"]
    assert all((talk.folder / n).exists() for n in ("jeden.txt", "dwa.txt", "trzy.txt"))


def test_follow_up_after_applying_starts_from_the_applied_files(talk):
    first = talk.work("ZAPISZ:a.txt")  # plik śledzony
    talk.service.tasks.apply(first["id"])
    (talk.folder / "cudzy.txt").write_text("moje\n")  # własne pliki użytkownika nie trafiają do drzewa
    second = talk.work("popraw ZAPISZ:b.txt")
    assert second["status"] == "completed", second["error"]
    assert "cudzy.txt" in second["result"]["not_visible_to_codex"] and "a.txt" not in second["result"]["not_visible_to_codex"]
    review = talk.service.tasks.review(second["id"])
    assert [f["path"] for f in review["files"]] == ["b.txt"] and not review["conflicts"] and review["applies"]
    assert talk.service.tasks.apply(second["id"]) == ["b.txt"]
    assert (talk.folder / "a.txt").read_text() == "zmiana Codexa\n" and (talk.folder / "b.txt").exists()


def test_users_own_edit_still_blocks_applying(talk):
    first = talk.work("ZAPISZ:a.txt")
    (talk.folder / "a.txt").write_text("moja zmiana\n")
    assert talk.service.tasks.review(first["id"])["conflicts"] == ["a.txt"]


def test_accepted_offer_does_not_repeat_the_message(talk):
    talk.chat("pokomituj wszystko")
    asked = talk.thread()[0]
    api.task_create(talk.app, {"goal": "pokomituj wszystko", "operation": "write"}, source_chat=talk.cid, answer_to=asked["id"])
    assert roles(talk.thread()) == [("user", "normal"), ("assistant", "normal"), ("assistant", "task")]
    talk.chat("i co?")
    assert roles(talk.thread())[-2:] == [("user", "normal"), ("assistant", "normal")]


def test_identical_request_while_running_adds_nothing(talk):
    first = talk.work("CZEKAJ:puszcz", "read", wait=False)
    again = talk.work("CZEKAJ:puszcz", "read", wait=False)
    assert first["id"] == again["id"] and len(talk.thread()) == 2
    (talk.bin / "puszcz").write_text("")
    talk.finished(first["id"])


def test_next_step_waits_for_the_running_one_and_chat_stays_free(talk):
    first = talk.work("ZAPISZ:jeden.txt CZEKAJ:puszcz", wait=False)
    until(lambda: talk.row(first)["status"] == "running", "nie ruszyło")
    second = talk.work("ZAPISZ:dwa.txt", wait=False)
    assert talk.chat("co słychać?")["status"] == "done"  # Chat działa w trakcie zadania
    asked = [c["params"]["input"][0]["text"] for c in talk.calls("turn/start") if c["params"]["input"][0]["text"].endswith("co słychać?")]
    assert "w realizacji" in asked[0]
    until(lambda: talk.row(second)["stage"] == "previous", "czeka na poprzednie")
    assert talk.row(second)["status"] == "queued"
    assert talk.card(first)["text"] == ""
    (talk.bin / "puszcz").write_text("")
    talk.finished(second["id"])
    assert talk.row(first)["integration"] == "continued"
    assert {f["path"] for f in talk.service.tasks.review(second["id"])["files"]} == {"jeden.txt", "dwa.txt"}


def test_task_sent_during_a_reply_is_added_after_it(talk):
    engine = talk.service.engine
    engine.send(talk.cid, "WOLNO", [])
    task = talk.work("policz", "read", wait=False)
    assert talk.thread()[-1]["kind"] == "normal"
    until(lambda: talk.cid in engine.active(), "brak odpowiedzi")
    engine.stop(talk.cid)
    until(lambda: any(m["kind"] == "task" for m in talk.thread()), "karta po odpowiedzi")
    talk.finished(task["id"])
    assert roles(talk.thread()) == [("user", "normal"), ("assistant", "normal"), ("user", "work"), ("assistant", "task")]


def test_cancel_and_retry_keep_inherited_changes_and_the_chat(talk):
    first = talk.work("ZAPISZ:jeden.txt")
    second = talk.work("CZEKAJ:puszcz", wait=False)
    until(lambda: talk.row(second)["status"] == "running" and talk.row(second)["worktree"], "nie ruszyło")
    with pytest.raises(ValueError, match="Brak zmian"):
        talk.service.tasks.apply(second["id"])
    talk.service.tasks.cancel(second["id"])
    talk.finished(second["id"])
    assert talk.row(second)["status"] == "cancelled" and "anulowane" in talk.card(second)["text"]
    assert talk.row(second)["integration"] == "pending" and talk.trees() == talk.held(second)
    assert talk.chat("co poszło nie tak?")["status"] == "done"
    (talk.bin / "puszcz").write_text("")
    talk.service.tasks.retry(second["id"])
    talk.finished(second["id"])
    assert talk.row(second)["status"] == "completed" and "— anulowane" not in talk.card(second)["text"].split("\n")[0] and "Próba 1: anulowane" in talk.card(second)["text"]
    assert [f["path"] for f in talk.service.tasks.review(second["id"])["files"]] == ["jeden.txt"]
    assert talk.row(first)["integration"] == "continued" and len([m for m in talk.thread() if m["ref"] == second["id"]]) == 1
    until(lambda: not talk.service.tasks.running, "zadanie zostało")


def test_changes_in_use_by_the_next_step_cannot_be_applied(talk):
    first = talk.work("ZAPISZ:jeden.txt")
    reading = talk.work("przeczytaj CZEKAJ:puszcz", "read", wait=False)
    until(lambda: talk.row(reading)["status"] == "running", "nie ruszyło")
    with pytest.raises(ValueError, match="Worker pracuje"):
        talk.service.tasks.apply(first["id"])
    (talk.bin / "puszcz").write_text("")
    talk.finished(reading["id"])
    assert talk.service.tasks.apply(first["id"]) == ["jeden.txt"]


def test_retrying_an_older_step_keeps_the_later_work(talk):
    first = talk.work("ZAPISZ:jeden.txt CZEKAJ:puszcz", wait=False)
    until(lambda: talk.row(first)["status"] == "running" and talk.row(first)["worktree"], "nie ruszyło")
    talk.service.tasks.cancel(first["id"])
    talk.finished(first["id"])
    (talk.bin / "puszcz").write_text("")
    second = talk.work("ZAPISZ:dwa.txt")  # anulowany krok nic nie zapisał
    third = talk.work("ZAPISZ:trzy.txt")
    talk.service.tasks.retry(first["id"])
    talk.finished(first["id"])
    assert "dwa.txt" in {f["path"] for f in talk.service.tasks.review(first["id"])["files"]}  # przejęło całość
    assert talk.row(third)["integration"] == "continued" and len(talk.trees()) == 1 and second["id"]


@pytest.mark.parametrize("word,status", [("PADNIJ", "disconnected"), ("LIMIT", "rate_limited")])
def test_errors_do_not_block_the_conversation(talk, word, status):
    first = talk.work("ZAPISZ:jeden.txt")
    broken = talk.work(word, wait=False)
    until(lambda: talk.row(broken)["status"] == status, f"zadanie: {talk.row(broken)}")
    until(lambda: not talk.service.tasks.running, "zadanie zostało")
    assert talk.row(broken)["integration"] == "pending" and talk.trees() == talk.held(broken)  # praca poprzednika ocalała
    assert talk.row(first)["integration"] == "continued"
    talk.service.client  # Chat po błędzie działa dalej (po PADNIJ serwer wstaje od nowa)
    cid = talk.chats().create_conversation()["id"]
    assert talk.reply("cześć", cid)[1]["status"] == "done"


def test_restart_marks_the_card(talk):
    task = talk.work("CZEKAJ:puszcz", "read", wait=False)
    talk.service.db.update_task(talk.work("drugie", "read", wait=False)["id"], status="cancelled")
    until(lambda: talk.row(task)["status"] == "running", "nie ruszyło")
    assert talk.card(task)["text"] == ""
    talk.service.db.recover()
    talk.service.work.recover()
    assert "Przerwane" in talk.card(task)["text"]
    (talk.bin / "puszcz").write_text("")


def test_task_from_outside_gets_a_conversation_to_continue_in(talk):
    task = api.task_create(talk.app, {"goal": "sprawdź", "operation": "read"})
    talk.finished(task["id"])
    cid = api.task_adopt(talk.app, task["id"])
    assert cid != talk.cid and api.task_adopt(talk.app, task["id"]) == cid
    assert roles(talk.chats().thread(cid)) == [("user", "work"), ("assistant", "task")]
    assert "Gotowe: atrapa." in talk.chats().thread(cid)[-1]["text"]
    assert talk.reply("omów", cid)[1]["status"] == "done"


def test_card_cannot_be_regenerated_as_a_reply(talk):
    task = talk.work("a", "read")
    with pytest.raises(ValueError):
        talk.service.engine.retry(talk.cid, talk.card(task)["id"])


def test_long_conversation_keeps_the_gist(talk):
    store = talk.chats()
    leaf = None
    for i in range(120):
        role = "user" if i % 2 == 0 else "assistant"
        leaf = store.add_message(talk.cid, role, f"PUNKT-{i:03} " + "x " * 400, leaf)["id"]
    brief = talk.service.work.brief(talk.cid)
    assert len(brief) <= 12_100
    assert "PUNKT-119" in brief and "Wcześniej w rozmowie (w skrócie)" in brief and "PUNKT-110 " in brief
