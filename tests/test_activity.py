"""Wskaźniki pracy (activity.get): wiele czatów i wątków, zgoda, błąd, limit, anulowanie, Worker i ponowne uruchomienie."""
from __future__ import annotations

import json
import time

import pytest
from test_codex import codex, until  # noqa: F401  (fixtura)
from test_core import FakeVault, env, xdg  # noqa: F401  (fixtury)
from test_plan import plan  # noqa: F401

from agentrelay.core.store import Store
from agentrelay.services import api
from agentrelay.services.engine import Engine


def counts(working=0, asking=0, error=0, paused=0, unread=0):
    return {"working": working, "asking": asking, "error": error, "paused": paused, "unread": unread}


def marks(scope):
    """activity.get bez czasów ostatniej aktywności."""
    state = api.activity(scope)
    return {"chats": state["chats"], "threads": state["threads"]}


@pytest.fixture
def work(plan, codex):  # noqa: F811
    service = codex.start()
    app = service.app
    app.codex, app.unread = service, set()
    codex.scope = api.Scope(app)
    codex.get = lambda: marks(codex.scope)

    def chat(text="start", thread_of=None):
        options = {}
        if thread_of:
            options = {"thread_of": thread_of, "anchor_id": codex.store.thread(thread_of)[0]["id"]}
        cid = codex.store.create_conversation(**options)["id"]
        codex.store.add_message(cid, "user", text, None)
        return cid

    def run(cid, text):
        codex.engine.send(cid, text, [])
        return cid

    def settled(cid):
        until(lambda: cid not in codex.engine.active(), "koniec odpowiedzi", 20)

    codex.chat, codex.run, codex.settled = chat, run, settled
    yield codex
    if not codex.engine.closing:
        codex.engine.stop_all()


def test_counts_many_chats_and_threads_until_the_last_one_ends(work):
    first, second, idle = work.chat(), work.chat(), work.chat()
    a, b = work.chat(thread_of=first), work.chat(thread_of=first)
    for cid in (first, a, b, second):
        work.run(cid, "WOLNO")
    state = work.get()
    assert state["chats"] == {first: counts(working=3), second: counts(working=1)} and idle not in state["chats"]
    assert state["threads"][a] == state["threads"][first] == counts(working=1)

    for cid, left in ((first, 2), (a, 1)):  # anulowanie po kolei: znak zostaje do ostatniego
        work.engine.stop(cid)
        work.settled(cid)
        assert work.get()["chats"][first] == counts(working=left)
    work.engine.stop(b)
    work.settled(b)
    assert first not in work.get()["chats"] and work.get()["chats"][second] == counts(working=1)
    work.engine.stop(second)
    work.settled(second)
    assert work.get() == {"chats": {}, "threads": {}}


def test_waiting_for_the_user_and_errors(work):
    work.cfg.set("tools.mode", "ask")
    parent = work.chat()
    thread = work.run(work.chat(thread_of=parent), "NARZEDZIE")
    ask = until(lambda: work.engine.pending(thread), "pytanie o zgodę")
    assert work.get()["chats"][parent] == counts(asking=1)
    work.run(parent, "WOLNO")
    assert work.get()["chats"][parent] == counts(working=1, asking=1)
    work.engine.answer(thread, ask["id"], "allow")
    work.settled(thread)
    work.engine.stop(parent)
    work.settled(parent)
    assert work.get()["chats"] == {}

    work.run(thread, "ZAPYTAJ")
    work.settled(thread)
    assert work.get()["threads"][thread] == counts(asking=1)
    work.run(thread, "LOGIN")
    work.settled(thread)
    assert work.get()["chats"][parent] == counts(error=1)
    api.thread_done(work.scope, thread, True)
    assert work.get()["chats"] == {}


def test_main_chat_error_stays_until_opened(work):
    cid, other = work.chat(), work.chat()
    work.run(cid, "LOGIN")
    work.settled(cid)
    assert work.get()["chats"] == {cid: counts(error=1)}
    api.set_current(work.scope, other)
    assert work.get()["chats"]
    api.set_current(work.scope, cid)
    assert work.get()["chats"] == {} and ("activity_changed", {}) in work.events
    work.run(cid, "LOGIN")
    work.settled(cid)
    work.run(cid, "WOLNO")  # nowa praca zastępuje błąd
    assert work.get()["chats"] == {cid: counts(working=1)}


def test_limit_is_on_hold_not_working(work):
    block = work.program.parent / "limit.json"
    block.write_text(json.dumps({"resets": time.time() + 3600}))
    cid = work.run(work.chat(), "praca")
    work.settled(cid)
    assert work.get()["chats"] == {cid: counts(paused=1)}
    work.engine.cancel_wait(cid)
    assert work.get()["chats"] == {}


def test_worker_tasks_belong_to_the_chat_that_delegated_them(work):
    tasks = work.service.tasks
    work.cfg.set("tasks.workers", 1)
    parent = work.chat()
    thread = work.chat(thread_of=parent)
    slow = tasks.create("wolne", {"goal": "WOLNO"}, "user", conversation_id=thread)
    until(lambda: work.service.db.task(slow["id"])["status"] == "running", "zadanie rusza")
    queued = tasks.create("drugie", {"goal": "drugie"}, "user", conversation_id=parent)
    loose = tasks.create("bez czatu", {"goal": "luźne"}, "user")
    state = work.get()
    assert state["chats"] == {parent: counts(working=1, paused=1)} and state["threads"][thread] == counts(working=1)
    tasks.cancel(queued["id"])
    tasks.cancel(loose["id"])
    tasks.cancel(slow["id"])
    work.finished(slow["id"])
    assert work.get()["chats"] == {}


def test_worker_approval_and_failure(work):
    work.cfg.set("tasks.autonomy", "manual")
    tasks = work.service.tasks
    cid = work.chat()
    task = tasks.create("a", {"goal": "PADNIJ"}, "claude", conversation_id=cid)
    assert work.get()["chats"] == {cid: counts(asking=1)}
    tasks.approve(task["id"])
    assert work.finished(task["id"])["status"] == "disconnected"
    until(lambda: work.get()["chats"] == {cid: counts(error=1)}, "błąd zadania na czacie")
    tasks.retry(task["id"])
    assert work.finished(task["id"])["status"] == "disconnected"
    until(lambda: work.get()["chats"] == {cid: counts(error=1)}, "ponowny błąd")
    api.set_current(work.scope, cid)
    assert work.get()["chats"] == {}


def test_restart_leaves_nothing_working(work):
    parent = work.chat()
    thread = work.run(work.chat(thread_of=parent), "WOLNO")
    main = work.run(work.chat(), "WOLNO")
    until(lambda: any(n == "delta" for n, _ in work.events), "strumień")
    work.service.shutdown()  # przed silnikiem, jak przy zamykaniu aplikacji
    work.engine.shutdown()
    work.store.close()
    work.scope.app.store = Store(work.cfg.data_dir())
    work.media.store = work.scope.app.store
    work.scope.app.engine = Engine(work.cfg, FakeVault(), lambda n, p: None)
    work.scope.app.engine.bind(work.scope.app.store, work.media)
    try:
        state = marks(work.scope)
        assert state["chats"] == {parent: counts(asking=1)} and state["threads"] == {thread: counts(asking=1)}
        assert main not in state["chats"]
    finally:
        work.scope.app.engine.shutdown()
        work.scope.app.store.close()
        work.scope.app.engine = work.engine  # fixtury sprzątają po starym silniku
        work.scope.app.store = work.store


def test_codex_chats_have_their_own_indicators(work):
    cid = work.chats().create_conversation()["id"]
    work.service.engine.send(cid, "WOLNO", [])
    codex_scope = api.Scope(work.service.app, "codex")
    assert marks(codex_scope)["chats"] == {cid: counts(working=1)} and work.get()["chats"] == {}
    work.service.engine.stop(cid)
    work.idle(cid)
    assert api.activity(codex_scope)["chats"] == {}


def test_unread_reply_stays_until_the_chat_is_opened(work):
    cid = work.run(work.chat(), "praca")
    work.settled(cid)
    work.store.mark_unread(cid)  # w aplikacji robi to App, gdy nikt nie patrzy
    assert work.get()["chats"] == {cid: counts(unread=1)}
    work.store.mark_error(cid)
    work.store.mark_unread(cid)  # nowa odpowiedź nie przykrywa błędu
    assert work.get()["chats"] == {cid: counts(error=1)}
    api.set_current(work.scope, cid)
    assert work.get()["chats"] == {}
    work.store.mark_unread(cid)
    work.run(cid, "WOLNO")
    assert work.get()["chats"] == {cid: counts(working=1)}


def test_unread_thread_marks_its_chat(work):
    parent = work.chat()
    thread = work.chat(thread_of=parent)
    work.store.set_done(thread, True)
    work.scope.app.unread.add(thread)
    assert work.get() == {"chats": {parent: counts(unread=1)}, "threads": {thread: counts(unread=1)}}


def test_last_activity_ignores_age_and_streamed_fragments(work):
    old, new = work.chat(), work.chat()
    with work.store.tx() as con:
        con.execute("UPDATE conversations SET created_at=1, updated_at=1 WHERE id=?", (old,))
    work.run(new, "WOLNO DLUGO")
    work.run(old, "WOLNO DLUGO")
    first = api.activity(work.scope)["recent"]
    assert first[old] > first[new]  # rozpoczęty dawno, ale użyty przed chwilą
    until(lambda: any(n == "delta" for n, _ in work.events), "strumień")
    time.sleep(.3)
    assert api.activity(work.scope)["recent"] == first
