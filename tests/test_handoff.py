"""Gotowe prompty z Codexa: rozpoznawanie bloków, załączniki zadania, wersje, wysyłka do wskazanego czatu i błędy."""
from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QImage
from test_codex import codex, until  # noqa: F401  (fixtura)
from test_core import env, xdg  # noqa: F401  (fixtury)

from claude_overlay.codex import prompts
from claude_overlay.services import api, handoff

PROMPT = "```prompt\nZbuduj moduł X.\n```"


def texts(source):
    return [b["text"] for b in prompts.blocks(source)]


# ---- rozpoznawanie ---------------------------------------------------------------
def test_only_the_content_of_prompt_blocks_is_taken():
    assert texts(f"Komentarz.\n\n{PROMPT}\n\nPytanie?") == ["Zbuduj moduł X."]
    assert texts("```\nzwykły\n```\n```python\nx = 1\n```") == []
    assert texts("```PROMPT\na\n```\n\ntekst\n\n~~~prompt\nb\n~~~") == ["a", "b"]


def test_nested_code_blocks_stay_inside_the_prompt():
    inner = "Uruchom:\n\n```bash\nmake test\n```\n\nPopraw."
    assert texts(f"```prompt\n{inner}\n```\nKoniec.\n\n```bash\nls\n```") == [inner]
    assert texts(f"````prompt\n{inner}\n````") == [inner]
    bare = "Przykład:\n\n```\nabc\n```\n\nDalej."
    assert texts(f"```prompt\n{bare}\n```\n\nPo bloku.") == [bare]
    assert texts("````prompt\n```\nx\n```\n````") == ["```\nx\n```"]


def test_closing_fence_followed_by_prose_code_closes_the_prompt():
    assert texts("```prompt\nZrób to.\n```\n\nTak to uruchomisz:\n\n```\nmake\n```") == ["Zrób to."]


def test_formatting_indent_and_line_numbers_are_kept():
    found = prompts.blocks("1. Krok:\n\n   ```prompt\n   a\n     b\n\n   c\n   ```")
    assert found == [{"from": 2, "to": 7, "text": "a\n  b\n\nc"}]


def test_unfinished_and_quoted_blocks_are_not_prompts():
    assert texts("```prompt\nurwany") == []
    assert texts("````markdown\n```prompt\nprzykład\n```\n````") == []
    assert prompts.last(f"{PROMPT}\n\n```prompt\ndrugi\n```") == "drugi" and prompts.last("nic") == ""


# ---- przekazywanie ---------------------------------------------------------------
@pytest.fixture
def hand(codex):  # noqa: F811
    service = codex.start()
    app = service.app
    app.codex, app.current, app.unread = service, None, set()
    sent = []
    app.send_to_claude = sent.append

    def picture(color, name="screenshot"):
        image = QImage(40, 30, QImage.Format.Format_RGB32)
        image.fill(QColor(color))
        return codex.media.add_image(image, name)

    def say(text, files=(), cid=None):
        cid, reply = codex.reply(text, cid, [f["id"] for f in files])
        return cid, reply

    def chat(title="czat Claude", **options):
        cid = codex.store.create_conversation(**options)["id"]
        codex.store.add_message(cid, "user", title, None)
        return cid

    def settled(cid):
        until(lambda: cid not in codex.engine.active(), "odpowiedź Claude", 20)
        return codex.store.thread(cid)

    codex.app, codex.sent, codex.picture, codex.say, codex.claude, codex.settled = app, sent, picture, say, chat, settled
    yield codex
    if not codex.engine.closing:
        codex.engine.stop_all()


def card(hand, cid, reply, block=0):
    return handoff.cards(hand.app, cid, reply["id"])[block]


def names(items, **match):
    return [i["id"] for i in items if all(i[k] == v for k, v in match.items())]


def test_screenshots_from_earlier_iterations_in_order_without_duplicates(hand):
    a, b = hand.picture("red"), hand.picture("green")
    cid, _ = hand.say("PROMPT problem", [a])
    _, _ = hand.say("jeszcze to", [b, hand.picture("red")], cid)  # ten sam obraz drugi raz
    _, reply = hand.say("PROMPT popraw", [], cid)
    version = card(hand, cid, reply)
    assert version["version"] == 2 and version["text"] == "Zbuduj moduł X."
    assert names(version["items"]) == [a["id"], b["id"]] and all(i["checked"] and i["available"] for i in version["items"])


def test_each_version_has_its_own_attachments(hand):
    a, b = hand.picture("red"), hand.picture("green")
    cid, first = hand.say("PROMPT", [a])
    _, second = hand.say("PROMPT", [b], cid)
    assert names(card(hand, cid, first)["items"]) == [a["id"]]
    assert names(card(hand, cid, second)["items"]) == [a["id"], b["id"]]


def test_unrelated_conversations_do_not_mix(hand):
    hand.say("PROMPT", [hand.picture("red")])
    b = hand.picture("green")
    cid, reply = hand.say("PROMPT", [b])
    assert names(card(hand, cid, reply)["items"]) == [b["id"]]


def test_choice_is_remembered_per_version_and_keeps_the_history(hand):
    a, b = hand.picture("red"), hand.picture("green")
    note = hand.media.add_bytes(b"print(1)\n", "kod.py")
    cid, first = hand.say("PROMPT", [a, b, note])
    handoff.select(hand.app, cid, first["id"], 0, {"check": {a["id"]: False}})
    handoff.select(hand.app, cid, first["id"], 0, {"remove": b["id"]})
    version = card(hand, cid, first)
    assert names(version["items"]) == [a["id"], note["id"]] and names(version["items"], checked=True) == [note["id"]] and version["removed"] == 1
    assert [x["id"] for x in hand.chats().thread(cid)[0]["attachments"]] == [a["id"], b["id"], note["id"]]  # historia nietknięta
    _, second = hand.say("PROMPT", [], cid)
    assert names(card(hand, cid, second)["items"], checked=True) == [note["id"]]  # odznaczenia przechodzą dalej
    handoff.select(hand.app, cid, second["id"], 0, {"restore": True, "check": {a["id"]: True}, "enabled": False})
    latest = card(hand, cid, second)
    assert latest["removed"] == 0 and names(latest["items"], checked=True) == [note["id"]]  # bez obrazów, plik zostaje
    assert names(card(hand, cid, first)["items"]) == [a["id"], note["id"]]  # starsza wersja ma swój wybór


def test_send_goes_to_the_chosen_chat_with_real_files_and_its_settings(hand):
    other = hand.claude("inny", model="claude-opus-4-8", params={"system": "krótko", "max_tokens": 1234})
    current = hand.claude("aktywny")
    hand.app.current = current
    a, b = hand.picture("red"), hand.picture("green")
    cid, reply = hand.say("PROMPT", [a, b])
    before = hand.store.conversation(other)
    result = handoff.deliver(hand.app, cid, other, True, reply["id"], 0)
    assert result["chat"] == other and result["title"] == "inny" and not result["queued"]
    thread = hand.settled(other)
    mine = thread[-2]
    assert mine["role"] == "user" and mine["text"] == "Zbuduj moduł X." and [x["id"] for x in mine["attachments"]] == [a["id"], b["id"]]
    assert thread[-1]["status"] == "done" and thread[-1]["model"] == "claude-opus-4-8"
    after = hand.store.conversation(other)
    assert (after["model"], after["params"]) == (before["model"], before["params"])
    request = hand.server.requests[-1]
    blocks = request["messages"][-1]["content"]
    assert [x["type"] for x in blocks].count("image") == 2
    assert len(hand.store.thread(current)) == 1  # aktywny czat nietknięty
    assert card(hand, cid, reply)["sent"]["title"] == "inny"


def test_new_chat_target_takes_the_consultation_over(hand):
    cid, reply = hand.say("PROMPT", [hand.picture("red")])
    handoff.bind(hand.app, "new", cid)
    result = handoff.deliver(hand.app, cid, "new", True, reply["id"], 0, adopt=True)
    hand.settled(result["chat"])
    assert hand.store.consultation(result["chat"]) == cid and hand.store.consultation("new") is None


def test_after_sending_the_old_screenshots_are_not_attached_to_the_next_task(hand):
    target = hand.claude()
    a, b = hand.picture("red"), hand.picture("green")
    cid, first = hand.say("PROMPT", [a])
    handoff.deliver(hand.app, cid, target, True, first["id"], 0)
    hand.settled(target)
    _, second = hand.say("PROMPT inny temat", [b], cid)
    version = card(hand, cid, second)
    assert names(version["items"], checked=True) == [b["id"]] and names(version["items"], old=True) == [a["id"]]
    assert names(card(hand, cid, first)["items"], checked=True) == [a["id"]]
    _, third = hand.say("PROMPT", [a], cid)  # dodany ponownie należy do bieżącego zadania
    assert set(names(card(hand, cid, third)["items"], checked=True)) == {a["id"], b["id"]}


def test_insert_does_not_send(hand):
    target = hand.claude()
    a = hand.picture("red")
    cid, reply = hand.say("PROMPT", [a])
    result = handoff.deliver(hand.app, cid, target, False, reply["id"], 0, window=True)
    assert [x["id"] for x in result["attachments"]] == [a["id"]] and not hand.engine.active() and len(hand.store.thread(target)) == 1
    assert hand.sent == [{"text": "Zbuduj moduł X.", "attachments": result["attachments"], "target": target}]
    assert card(hand, cid, reply)["sent"] is None


def test_missing_file_stops_everything_until_confirmed(hand):
    target = hand.claude()
    a, b = hand.picture("red"), hand.picture("green")
    cid, reply = hand.say("PROMPT", [a, b])
    hand.media.path(a).unlink()
    assert card(hand, cid, reply)["items"][0]["available"] is False
    for run in (True, False):
        assert handoff.deliver(hand.app, cid, target, run, reply["id"], 0) == {"missing": [a["name"]]}
    assert len(hand.store.thread(target)) == 1 and card(hand, cid, reply)["sent"] is None
    handoff.deliver(hand.app, cid, target, True, reply["id"], 0, allow_missing=True)
    assert [x["id"] for x in hand.settled(target)[-2]["attachments"]] == [b["id"]]


def test_errors_keep_everything_for_a_retry(hand):
    target = hand.claude()
    cid, reply = hand.say("PROMPT", [hand.picture("red")])
    handoff.select(hand.app, cid, reply["id"], 0, {"target": target})
    hand.store.update_conversation(target, {"archived": True})
    with pytest.raises(ValueError):
        handoff.deliver(hand.app, cid, target, True, reply["id"], 0)
    assert card(hand, cid, reply)["sent"] is None and card(hand, cid, reply)["target"] == target
    hand.store.update_conversation(target, {"archived": False})
    handoff.deliver(hand.app, cid, target, True, reply["id"], 0)
    assert hand.settled(target)[-2]["attachments"]
    for bad in ("nieznany", cid):  # nieistniejący i rozmowa Codexa
        with pytest.raises(ValueError):
            handoff.deliver(hand.app, cid, bad, True, reply["id"], 0)


def test_busy_target_queues_the_prompt(hand):
    target = hand.claude()
    hand.engine.send(target, "SLOW", [])
    cid, reply = hand.say("PROMPT")
    assert handoff.deliver(hand.app, cid, target, True, reply["id"], 0)["queued"]
    assert [q["text"] for q in hand.engine.queued(target)] == ["Zbuduj moduł X."]
    hand.engine.stop(target)


def test_editor_text_replaces_the_block_and_keeps_its_files(hand):
    target = hand.claude()
    a = hand.picture("red")
    cid, _ = hand.say("PROMPT", [a])
    result = handoff.deliver(hand.app, cid, target, False, text="Poprawione ręcznie.")
    assert result["text"] == "Poprawione ręcznie." and [x["id"] for x in result["attachments"]] == [a["id"]]


def test_attachments_of_consultations_survive_cleanup_and_deleted_chats(hand):
    a = hand.picture("red")
    target = hand.claude()
    cid, reply = hand.say("PROMPT", [a])
    handoff.bind(hand.app, target, cid)
    hand.media.collect_garbage(age=0)
    assert hand.media.path(a).is_file() and card(hand, cid, reply)["items"][0]["available"]
    api.chat_delete(api.Scope(hand.app), target)
    assert hand.store.consultation(target) is None and hand.chats().conversation(cid)


def test_new_chat_in_claude_adopts_the_consultation_and_its_draft(hand):
    cid, _ = hand.say("cześć")
    handoff.bind(hand.app, "new", cid)
    hand.store.save_draft("panel:new", "niewysłane", [])
    chat = api.chat_send(api.Scope(hand.app), None, "pierwsza", [])["conversation"]
    hand.settled(chat)
    assert hand.store.consultation(chat) == cid and hand.store.draft(f"panel:{chat}")["text"] == "niewysłane"


def test_panel_messages_leave_the_codex_window_alone(hand):
    hand.app.codex.current = "okno"
    hand.store.save_draft("codex:new", "szkic okna", [])
    scope = api.Scope(hand.app, "codex")
    result = api.chat_send(scope, None, "z panelu", [], {"panel": True, "mode": "chat"})
    hand.idle(result["conversation"])
    assert hand.app.codex.current == "okno" and hand.store.draft("codex:new")["text"] == "szkic okna"
