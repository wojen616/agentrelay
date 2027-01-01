"""Pamięć wątku dla Codexa i stany review na liście (atrapy obu programów)."""
from __future__ import annotations

from test_codex import codex, until  # noqa: F401  (fixtura)
from test_core import env, xdg  # noqa: F401  (fixtury)
from test_plan import plan  # noqa: F401  (fixtura)
from test_review import work  # noqa: F401  (fixtura)

from claude_overlay.codex import memory
from claude_overlay.core.store import Store
from claude_overlay.services import handoff


def setup(work):  # noqa: F811
    app = work.service.app
    app.codex, app.current, app.unread, app.send_to_claude = work.service, None, set(), lambda *_: None
    chat = work.store.create_conversation(work.project["id"])["id"]
    return app, chat


def ask(work, text, cid=None, chat=None):  # noqa: F811
    """Tura w Prompt Workshop; zwraca (rozmowa, odpowiedź, to, co dostał Codex)."""
    if cid is None:
        cid = work.chats().create_conversation(mode="workshop")["id"]
        if chat:
            handoff.bind(work.service.app, chat, cid)
    _, reply = work.reply(text, cid)
    assert reply["status"] == "done", reply["error"]
    return cid, reply, work.calls("turn/start")[-1]["params"]["input"][0]["text"]


def block(sent):
    return sent.split("</pamiec_watku>")[0] if "<pamiec_watku" in sent else ""


def states(work, cid):  # noqa: F811
    return {e["id"][0]: e["state"] for e in memory.entries(work.store, memory.scope_of(work.store, cid))}


def test_codex_learns_what_claude_did_and_keeps_it(work):  # noqa: F811
    app, chat = setup(work)
    cid, reply, sent = ask(work, "PROMPT wdroż code review", chat=chat)
    assert states(work, cid) == {"P": "przygotowano prompt"} and not block(sent)

    note = {"id": "review", "kind": "funkcja", "state": "przygotowano prompt", "text": "Code review na żądanie"}
    work.chats().update_message(reply["id"], memory={"ops": [note]})
    handoff.deliver(app, cid, chat, True, reply["id"], 0, text="Dodaj review. ZMIEN:review.py=gotowe")
    until(lambda: chat not in work.engine.active(), "Claude nie skończył", 20)
    assert states(work, cid) == {"P": "wdrożono", "r": "wdrożono"}

    _, _, sent = ask(work, "Brakuje mi informacji na głównej liście, co się dzieje ze zleconym review", cid)
    assert "Dodaj review." in block(sent) or "Zbuduj moduł X." in block(sent)
    assert "wdrożono" in block(sent) and "Wynik:" in block(sent)
    assert "Nie zlecaj ponownie" in work.calls("thread/start")[-1]["params"]["developerInstructions"]

    _, _, sent = ask(work, "i co dalej?", cid)
    assert not block(sent), "bez zmian nie wysyłamy pamięci drugi raz"

    # po restarcie: ta sama baza, ta sama wiedza
    again = Store(work.cfg.data_dir())
    try:
        found = memory.entries(again, memory.scope_of(again, cid))
        assert [e["state"] for e in found] == ["wdrożono", "wdrożono"] and memory.scope_of(again, cid) == chat
    finally:
        again.close()


def test_notes_are_hidden_kept_and_cleared(work):  # noqa: F811
    app, chat = setup(work)
    cid, reply, _ = ask(work, "cześć", chat=chat)
    _, reply, _ = ask(work, "NOTATKA zapamiętaj decyzję", cid)
    assert "pamiec" not in reply["text"] and reply["memory"]["ops"][0]["id"] == "bez-ikon"
    assert [(e["group"], e["state"]) for e in memory.entries(work.store, chat)] == [("decyzja", "odrzucono")]
    other, _, sent = ask(work, "niezależny temat")
    assert "Bez ikon" not in sent and memory.entries(work.store, other) == []
    _, _, sent = ask(work, "dalej", cid)
    assert "Bez ikon" in block(sent)

    memory.clear(work.store, chat)
    assert memory.entries(work.store, chat) == []


def test_watcher_takes_the_marker_out_of_split_text():
    text = 'Odpowiedź.\n<pamiec>[{"id":"a","typ":"funkcja","stan":"wdrożono","opis":"Działa"}]</pamiec>'
    for size in (1, 3, 7, 1000):
        watcher = memory.Watcher()
        shown = "".join(watcher.feed(text[i:i + size]) for i in range(0, len(text), size)) + watcher.rest()
        assert shown.strip() == "Odpowiedź." and [o["id"] for o in watcher.ops] == ["a"]
    quoted = memory.Watcher()
    assert "`<pamiec>`" in quoted.feed("Znacznik `<pamiec>` to cytat.") + quoted.rest()
    cut = memory.Watcher()
    assert cut.feed("tekst <pamiec>[{") + cut.rest() == "tekst "


def test_review_states_on_the_chat_list(work):  # noqa: F811
    work.service.app.codex = work.service
    cid, reply = work.claude("ZMIEN:a.txt=zepsute")
    other, second = work.claude("ZMIEN:b.txt=nowe")
    state = lambda c=cid: work.reviews.states()[c]["items"][0]
    assert work.reviews.states() == {}
    (work.bin / "review_hold").touch()
    rid = work.reviews.start(cid, reply)
    work.reviews.start(other, second)
    until(lambda: state()["state"] == "running" and state(other)["state"] == "running", "nie ruszyły oba")
    (work.bin / "review_hold").unlink()
    work.finished(cid), work.finished(other)
    assert (state()["state"], state()["count"], state()["unread"]) == ("findings", 3, True)
    work.reviews.seen(rid)
    assert (state()["state"], state()["unread"]) == ("findings", False) and state(other)["unread"]

    (work.folder / "next").touch()
    work.reviews.fix(rid, [0])
    work.wait()
    assert state()["state"] == "reverify"
    work.run(cid)
    assert (state()["state"], state()["count"]) == ("ok", 0)

    (work.bin / "review_die").touch()
    work.run(other)
    assert state(other)["state"] == "failed" and state(other)["error"]
    (work.bin / "review_die").unlink()
    (work.bin / "review_hold").touch()
    rid = work.reviews.start(other, second)
    work.reviews.cancel(rid)
    work.finished(other)
    assert state(other)["state"] == "cancelled"

    again = Store(work.cfg.data_dir())
    old, work.service.app.store = work.service.app.store, again
    try:
        assert state()["state"] == "ok" and state(other)["state"] == "cancelled"
    finally:
        work.service.app.store = old
        again.close()
