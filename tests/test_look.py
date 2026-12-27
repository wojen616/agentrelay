from __future__ import annotations

import pytest
from test_core import env, picture, xdg  # noqa: F401  (fixtury)

from claude_overlay.services.look import MARK, PROMPT, Watcher


@pytest.mark.parametrize("size", [1, 3, 7, 100])
def test_watcher_hides_mark_and_keeps_other_text(size):
    def run(text):
        w = Watcher()
        out = "".join(w.feed(text[i:i + size]) for i in range(0, len(text), size)) + w.rest()
        return out, w.found
    assert run(MARK) == ("", True)
    assert run("Już patrzę. " + MARK) == ("Już patrzę. ", True)
    for text in ("a < b <zobacz_ekran> <<zobacz", "<zobacz_ekran/", "zwykły <b>tekst</b> <"):
        assert run(text) == (text, False)


@pytest.fixture
def look(env):  # noqa: F811
    env.grabs = []

    def grab():
        env.grabs.append(1)
        return env.media.add_image(picture(), "screenshot")
    env.engine.grab = grab
    return env


def ask(e, text):
    cid = e.chat()
    e.engine.send(cid, text, [])
    e.wait()
    return e.store.thread(cid)


def test_shot_is_attached_and_question_repeated(look):
    user, reply = ask(look, "Zobacz NA EKRAN")
    assert reply["status"] == "done" and reply["text"] == "Widzę ekran." and len(look.grabs) == 1
    assert len(user["attachments"]) == 1 and len(look.server.requests) == 2
    look.engine.send(user["conversation_id"], "A teraz?", [])  # podpisy toku rozumowania muszą się dalej zgadzać
    look.wait()
    assert look.store.thread(user["conversation_id"])[-1]["status"] == "done"


def test_preamble_stays_and_mark_never_shows(look):
    reply = ask(look, "WSTEP NA EKRAN")[1]
    assert reply["text"] == "Już patrzę. \n\nWidzę ekran."


def test_only_one_shot_per_reply(look):
    reply = ask(look, "UPARTY NA EKRAN")[1]
    assert reply["status"] == "error" and MARK not in reply["text"] and len(look.grabs) == 1


def test_failure_switch_and_ordinary_question(look):
    ask(look, "Zwykłe pytanie")
    assert not look.grabs
    look.engine.grab = lambda: (_ for _ in ()).throw(RuntimeError("x"))
    user, reply = ask(look, "NA EKRAN")
    assert reply["error"]["kind"] == "screen" and not user["attachments"]
    look.cfg.set("claude.can_look", False)
    look.server.requests.clear()
    ask(look, "Zwykłe pytanie")
    assert PROMPT[:30] not in str(look.server.requests[0].get("system"))
