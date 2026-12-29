from __future__ import annotations

import json
import sqlite3
import time
import zipfile

import pytest
from PySide6.QtGui import QColor, QImage

from claude_overlay import config as config_module
from claude_overlay.config import Config
from claude_overlay.core import db, transfer
from claude_overlay.core.media import BadFile, Media, encode
from claude_overlay.core.store import Store
from claude_overlay.desktop.gamepad import EVENT, Pad
from claude_overlay.logs import redact
from claude_overlay.services.engine import Busy, Engine
from mock_api import serve


@pytest.fixture(autouse=True)
def xdg(tmp_path, monkeypatch):
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))


class FakeVault:
    key = "sk-ant-good-key-000000000000"

    def get(self, _):
        return self.key


@pytest.fixture
def env(tmp_path):
    server = serve()
    cfg = Config()
    cfg.update({"claude.base_url": f"http://127.0.0.1:{server.server_port}", "claude.retries": 0, "claude.timeout": 15})
    store = Store(cfg.data_dir())
    media = Media(store, cfg.__getitem__)
    events = []
    engine = Engine(cfg, FakeVault(), lambda n, p: events.append((n, p)))
    engine.bind(store, media)

    class Env:
        pass
    e = Env()
    e.__dict__.update(cfg=cfg, store=store, media=media, engine=engine, server=server, events=events)

    def wait(timeout=15):
        end = time.time() + timeout
        while engine.active():
            assert time.time() < end, "generowanie nie skończyło się na czas"
            time.sleep(.01)
    e.wait = wait
    e.chat = lambda **k: store.create_conversation(**k)["id"]
    yield e
    engine.shutdown()
    store.close()
    server.shutdown()


def picture(w=40, h=30, color="#336699"):
    image = QImage(w, h, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    return image


# ---- API -----------------------------------------------------------------------
def test_stream_history_and_thinking_replay(env):
    cid = env.chat()
    env.engine.send(cid, "Cześć", [])
    env.wait()
    env.engine.send(cid, "Drugie", [])
    env.wait()
    thread = env.store.thread(cid)
    assert [m["role"] for m in thread] == ["user", "assistant"] * 2
    assert all(m["status"] == "done" for m in thread), [m["error"] for m in thread]
    assert "wiadomości=3" in thread[-1]["text"]
    replayed = env.server.requests[-1]["messages"][1]["content"]
    assert [b["type"] for b in replayed] == ["thinking", "text"]  # nienaruszona rozmowa odsyła tok myślenia
    first = env.server.requests[0]
    assert first["thinking"] == {"type": "adaptive", "display": "summarized"} and first["output_config"] == {"effort": "medium"}
    assert first["fallbacks"] == "default" and env.store.conversation(cid)["title"] == "Cześć"
    assert any(n == "delta" for n, _ in env.events)


def test_changed_instructions_drop_thinking_without_error(env):
    cid = env.chat()
    env.engine.send(cid, "Raz", [])
    env.wait()
    env.store.update_conversation(cid, {"params": {"system": "Mów krótko."}})
    env.engine.send(cid, "Dwa", [])
    env.wait()
    assert env.store.thread(cid)[-1]["status"] == "done"
    assert len(env.server.requests) == 2  # bez próby zakończonej błędem 400
    assert [b["type"] for b in env.server.requests[-1]["messages"][1]["content"]] == ["text"]
    assert env.server.requests[-1]["system"] == "Mów krótko."


def test_foreign_signature_is_retried_without_thinking(env):
    cid = env.chat()
    env.engine.send(cid, "Raz", [])
    env.wait()
    reply = env.store.thread(cid)[-1]
    reply["blocks"][0]["signature"] = "sig:obca-organizacja"
    env.store.update_message(reply["id"], blocks=reply["blocks"])
    env.engine.send(cid, "Dwa", [])
    env.wait()
    assert env.store.thread(cid)[-1]["status"] == "done" and len(env.server.requests) == 3


def test_stop_keeps_partial_text_and_closes_connection(env):
    cid = env.chat()
    env.engine.send(cid, "SLOW", [])
    end = time.time() + 5
    while not any(n == "delta" and p["text"] for n, p in env.events) and time.time() < end:
        time.sleep(.01)
    with pytest.raises(Busy):
        env.engine.send(cid, "w trakcie", [])
    env.engine.stop(cid)
    env.wait(3)
    reply = env.store.thread(cid)[-1]
    assert reply["status"] == "stopped" and reply["text"].startswith("słowo")
    time.sleep(.3)
    assert env.server.disconnects == 1
    env.engine.resume(cid)
    env.wait()
    assert env.store.thread(cid)[-1]["text"] == " połowie."


def test_stop_immediately_releases_conversation(env):
    cid = env.chat()
    env.engine.send(cid, "SLOW", [])
    env.engine.stop(cid)
    env.wait(3)
    assert env.store.thread(cid)[-1]["status"] == "stopped"


@pytest.mark.parametrize("text,kind,retryable", [("ERR429", "rate_limit", True), ("ERR529", "overloaded", True), ("ERRCTX", "request", False), ("DROP " + "SLOW", "network", True)])
def test_errors(env, text, kind, retryable):
    cid = env.chat()
    env.engine.send(cid, text, [])
    env.wait()
    reply = env.store.thread(cid)[-1]
    assert reply["status"] == "error" and reply["error"]["kind"] == kind and reply["error"]["retryable"] is retryable
    env.engine.send(cid, "Dalej", [])  # błąd nie psuje dalszej rozmowy
    env.wait()
    assert env.store.thread(cid)[-1]["status"] == "done"


def test_bad_and_missing_key(env, monkeypatch, tmp_path):
    cid = env.chat()
    FakeVault.key = "sk-ant-wrong"
    try:
        env.engine.send(cid, "x", [])
        env.wait()
        assert env.store.thread(cid)[-1]["error"]["kind"] == "auth"
        FakeVault.key = None
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setenv("HOME", str(tmp_path))
        for broken_profile in (False, True):
            if broken_profile:
                monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "none"))
            env.engine.send(cid, "y", [])
            env.wait()
            assert env.store.thread(cid)[-1]["error"]["kind"] == "no_key", (broken_profile, env.store.thread(cid)[-1]["error"])
            env.engine.providers.clear()
    finally:
        FakeVault.key = "sk-ant-good-key-000000000000"


def test_unreachable_api(env):
    env.cfg.set("claude.base_url", "http://127.0.0.1:9")
    cid = env.chat()
    env.engine.send(cid, "x", [])
    env.wait()
    assert env.store.thread(cid)[-1]["error"]["kind"] == "network"


def test_attachments_and_project_context(env):
    images = [env.media.add_image(picture(color=c), f"obraz{i}")["id"] for i, c in enumerate(("red", "green", "blue"))]
    doc = env.media.add_bytes("Zażółć gęślą jaźń".encode("cp1250"), "notatka.txt")
    code = env.media.add_bytes(b"print(1)", "main.py")
    p = env.store.save_project({"name": "P", "instructions": "Instrukcja P", "context": "Fakt"})
    env.store.set_project_files(p["id"], [code["id"]])
    cid = env.chat(project_id=p["id"])
    env.engine.send(cid, "Porównaj", [*images, doc["id"]])
    env.wait()
    reply = env.store.thread(cid)[-1]
    assert "obrazy=3 dokumenty=2" in reply["text"], reply
    body = env.server.requests[-1]
    assert "Instrukcja P" in body["system"] and "Fakt" in body["system"]
    content = body["messages"][0]["content"]
    assert content[0]["title"] == "main.py" and content[0]["cache_control"]
    assert any(b.get("source", {}).get("data") == "Zażółć gęślą jaźń" for b in content)
    assert content[-1]["text"] == "Porównaj"
    env.engine.send(cid, "Jeszcze", [])
    env.wait()
    assert [b["type"] for b in env.server.requests[-1]["messages"][1]["content"]] == ["thinking", "text"]


def test_edit_retry_and_variants_preserve_history(env):
    cid = env.chat()
    env.engine.send(cid, "Wersja 1", [])
    env.wait()
    first, reply = env.store.thread(cid)
    env.engine.retry(cid, reply["id"])
    env.wait()
    assert len(env.store.thread(cid)[-1]["variants"]) == 2
    env.engine.edit(cid, first["id"], "Wersja 2", [])
    env.wait()
    thread = env.store.thread(cid)
    assert thread[0]["text"] == "Wersja 2" and len(thread[0]["variants"]) == 2
    env.store.select_variant(cid, first["id"])
    assert env.store.thread(cid)[0]["text"] == "Wersja 1"


def test_max_tokens_continue(env):
    cid = env.chat()
    env.engine.send(cid, "CUT", [])
    env.wait()
    assert env.store.thread(cid)[-1]["stop_reason"] == "max_tokens"
    env.engine.resume(cid)
    env.wait()
    thread = env.store.thread(cid)
    assert [m["kind"] for m in thread] == ["normal", "normal", "continue", "normal"]


def test_models(env):
    found = env.engine.fetch_models()
    assert [m["id"] for m in found] == ["claude-opus-5-6", "claude-test-9"] and found[0]["efforts"] == ["low", "medium", "high", "xhigh", "max"]


# ---- dane ----------------------------------------------------------------------
def test_crash_recovery(env):
    cid = env.chat()
    user = env.store.add_message(cid, "user", "Pytanie")
    env.store.add_message(cid, "assistant", "Połowa odpow", user["id"], status="streaming")
    env.store.save_draft(cid, "niewysłane", [])
    again = Store(env.store.directory)  # bez zamykania poprzedniego, jak po zabiciu procesu
    assert again.thread(cid)[-1]["status"] == "interrupted" and again.thread(cid)[-1]["text"] == "Połowa odpow"
    assert again.draft(cid)["text"] == "niewysłane"
    again.close()


def test_search(env):
    cid = env.chat()
    env.store.add_message(cid, "user", "Jak zbudować nakładkę w Wayland?")
    other = env.chat()
    env.store.add_message(other, "user", "Przepis na żurek")
    assert [h["id"] for h in env.store.search("nakladk wayl")] == [cid]
    assert [h["id"] for h in env.store.search("ŻUREK")] == [other]
    assert "\x02nakładkę\x03" in env.store.search("nakładkę")[0]["snippet"]
    assert env.store.search('"; DROP TABLE') == [] and env.store.search("***") == []


def test_duplicate_folders_archive(env):
    cid = env.chat()
    env.engine.send(cid, "Oryginał", [env.media.add_bytes(b"abc", "a.txt")["id"]])
    env.wait()
    copy = env.store.duplicate_conversation(cid)
    assert copy["id"] != cid and env.store.thread(copy["id"])[0]["attachments"][0]["name"] == "a.txt"
    env.engine.send(copy["id"], "Dalej", [])
    env.wait()
    assert env.store.thread(copy["id"])[-1]["status"] == "done" and len(env.store.thread(cid)) == 2
    f = env.store.save_folder("F")
    env.store.update_conversation(cid, {"folder_id": f["id"], "archived": True, "favorite": True})
    assert cid not in [c["id"] for c in env.store.conversations()]
    env.store.delete_folder(f["id"])
    assert env.store.conversation(cid)["folder_id"] is None
    with pytest.raises(ValueError):
        env.store.update_conversation(cid, {"leaf_id": "x"})


def test_export_import_roundtrip(env, tmp_path):
    cid = env.chat()
    env.engine.send(cid, "Pytanie ąę", [env.media.add_image(picture(), "z")["id"]])
    env.wait()
    f = tmp_path / "e.json"
    f.write_text(transfer.export_json(env.store, env.media, [cid]), "utf-8")
    new, = transfer.import_file(env.store, env.media, f)
    a, b = env.store.thread(cid), env.store.thread(new)
    assert [m["text"] for m in a] == [m["text"] for m in b] and b[0]["attachments"][0]["sha"] == a[0]["attachments"][0]["sha"]
    md = tmp_path / "e.md"
    md.write_text(transfer.export_text(env.store, cid, True), "utf-8")
    assert "Pytanie ąę" in md.read_text("utf-8")
    third, = transfer.import_file(env.store, env.media, md)
    assert [m["role"] for m in env.store.thread(third)] == ["user", "assistant"]
    claude_ai = tmp_path / "c.zip"
    with zipfile.ZipFile(claude_ai, "w") as z:
        z.writestr("conversations.json", json.dumps([{"name": "Z claude.ai", "created_at": "2026-01-02T03:04:05Z", "updated_at": "2026-01-02T03:04:05Z", "chat_messages": [
            {"sender": "human", "text": "hej", "created_at": "2026-01-02T03:04:05Z", "attachments": [{"file_name": "x.txt", "extracted_content": "treść"}]},
            {"sender": "assistant", "text": "", "content": [{"type": "text", "text": "cześć"}]}]}]))
    fourth, = transfer.import_file(env.store, env.media, claude_ai)
    assert env.store.conversation(fourth)["title"] == "Z claude.ai" and env.store.thread(fourth)[1]["text"] == "cześć"
    env.engine.send(fourth, "dalej", [])
    env.wait()
    assert env.store.thread(fourth)[-1]["status"] == "done"
    before = len(env.store.conversations())
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": transfer.FORMAT, "conversations": [{"title": "ok", "messages": [{"role": "user", "text": "x"}]}, {"title": "zły", "messages": [{"role": "system", "text": "x"}]}]}))
    with pytest.raises(ValueError):
        transfer.import_file(env.store, env.media, bad)
    assert len(env.store.conversations()) == before


def test_backup_and_validation(env, tmp_path):
    cid = env.chat()
    env.engine.send(cid, "Ważne", [env.media.add_bytes(b"dane", "d.txt")["id"]])
    env.wait()
    z = transfer.backup(env.store, env.media, tmp_path / "b" / "k.zip")
    out = tmp_path / "out"
    out.mkdir()
    transfer.unpack_backup(z, out)
    con = sqlite3.connect(out / "history.sqlite3")
    assert con.execute("SELECT count(*) FROM messages").fetchone()[0] == 2 and list(out.glob("attachments/*/*.txt"))
    con.close()
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as f:
        f.writestr("history.sqlite3", "x")
        f.writestr("../../zlo", "x")
    with pytest.raises(ValueError):
        transfer.unpack_backup(evil, tmp_path / "out2")
    broken = tmp_path / "broken.zip"
    with zipfile.ZipFile(broken, "w") as f:
        f.writestr("history.sqlite3", "to nie baza" * 100)
    (tmp_path / "out3").mkdir()
    with pytest.raises(ValueError):
        transfer.unpack_backup(broken, tmp_path / "out3")


def test_media_validation(env, tmp_path):
    big = env.media.add_image(picture(5000, 1000), "duży")
    assert (big["width"], big["height"]) == (2576, 515)
    webp = encode(picture(), "WEBP")
    assert env.media.add_bytes(webp, "a.webp")["mime"] == "image/webp"
    assert env.media.add_bytes(encode(picture(), "BMP"), "a.bmp")["mime"] == "image/png"
    assert env.media.add_bytes(encode(picture(), "PNG"), "podszywa.txt")["kind"] == "image"
    assert env.media.add_bytes(b"%PDF-1.4\n...\n%%EOF\n", "a.pdf")["kind"] == "pdf"
    for data, name in ((b"", "pusty.txt"), (b"\x7fELF\0\0\0\1", "program"), (b"\x89PNG\r\n\x1a\nsmieci", "zly.png"), (b"%PDF-1.4 urwany", "u.pdf"), (b"x" * (3 << 20), "log.txt")):
        with pytest.raises(BadFile):
            env.media.add_bytes(data, name)
    with pytest.raises(BadFile):
        env.media.add_file(tmp_path)
    with pytest.raises(BadFile):
        env.media.add_file("/dev/zero")


def test_garbage_collection_keeps_referenced_files(env):
    used, draft, lost = (env.media.add_bytes(t, "x.txt") for t in (b"uzyty", b"szkic", b"porzucony"))
    cid = env.chat()
    env.store.add_message(cid, "user", "t", None, [used["id"]])
    env.store.save_draft("new", "", [draft["id"]])
    assert env.media.collect_garbage(age=-1) == 1
    assert env.media.path(used).exists() and env.media.path(draft).exists() and not env.media.path(lost).exists()


def test_config(tmp_path):
    c = Config(tmp_path / "s.json")
    c.set("overlay.opacity", 0.5)
    c.set("shortcuts.keys", {"toggle": "Meta+C"})
    again = Config(tmp_path / "s.json")
    assert again["overlay.opacity"] == 0.5 and again["shortcuts.keys"]["toggle"] == "Meta+C" and again["shortcuts.keys"]["send"] == "Ctrl+Return"
    for key, value in (("overlay.opacity", 9), ("claude.base_url", "http://evil.example"), ("claude.base_url", "file:///etc/passwd"), ("nie.ma", 1), ("gamepad.map", {"south": "rm"})):
        with pytest.raises(ValueError):
            c.set(key, value)
    (tmp_path / "s.json").write_text("{zepsute")
    assert Config(tmp_path / "s.json")["overlay.opacity"] == config_module.SPEC["overlay.opacity"][0] and (tmp_path / "s.bad").exists()


def test_logs_never_contain_keys():
    out = redact('x sk-ant-api03-SEKRETNYKLUCZ y {"x-api-key": "abc123def"} Authorization: Bearer tok.en-1')
    assert "SEKRETNY" not in out and "abc123def" not in out and "tok.en" not in out


# ---- kontroler -------------------------------------------------------------------
def test_gamepad_decoding():
    ev = lambda kind, code, value: EVENT.pack(0, 0, kind, code, value)
    pad = Pad()
    assert pad.feed(ev(1, 0x130, 1) + ev(1, 0x130, 0)) == [("south", True), ("south", False)]
    assert pad.feed(ev(3, 17, 1)) == [("down", True)] and pad.feed(ev(3, 17, -1)) == [("up", True), ("down", False)]
    data = ev(3, 16, -1)
    assert pad.feed(data[:10]) == [] and pad.feed(data[10:]) == [("left", True)]  # zdarzenie rozcięte między odczytami
    pad.feed(ev(3, 1, 32767))
    assert pad.axes["ly"] == pytest.approx(1)
    assert pad.feed(ev(3, 5, 255)) == [("r2", True)] and pad.feed(ev(3, 5, 120)) == [] and pad.feed(ev(3, 5, 10)) == [("r2", False)]
    assert Pad(swap=True).feed(ev(1, 0x133, 1)) == [("north", True)] and Pad().feed(ev(1, 0x133, 1)) == [("west", True)]




def test_threads_share_context_but_stay_apart(env, tmp_path):
    cid = env.chat()
    env.engine.send(cid, "główny temat", [])
    env.wait()
    anchor = env.store.thread(cid)[-1]["id"]
    side = env.chat(thread_of=cid, anchor_id=anchor)
    env.engine.send(side, "poboczne", [])
    env.wait()
    assert env.store.thread(side)[-1]["status"] == "done"
    sent = [t.text for t in env.engine.build_request(side, env.store.conversation(side)["leaf_id"], "claude-sonnet-5-6").turns]
    assert sent[0] == "główny temat" and sent[2].startswith("[To wątek") and sent[2].endswith("poboczne")
    assert len(env.store.thread(cid)) == 2 and [c["id"] for c in env.store.conversations()] == [cid]
    assert env.store.threads(cid)[0]["count"] == 2
    with pytest.raises(ValueError):
        env.chat(thread_of=side, anchor_id=env.store.thread(side)[-1]["id"])
    f = tmp_path / "w.json"
    f.write_text(transfer.export_json(env.store, env.media, [cid]), "utf-8")
    new, = transfer.import_file(env.store, env.media, f)
    copy, = env.store.threads(new)
    assert copy["anchor_id"] == env.store.thread(new)[-1]["id"] and env.store.thread(copy["id"])[0]["text"] == "poboczne"
    env.store.delete_conversation(cid)
    with pytest.raises(KeyError):
        env.store.conversation(side)


def test_done_threads_persist_and_reopen_on_new_work(env, tmp_path):
    cid = env.chat()
    env.engine.send(cid, "główny temat", [])
    env.wait()
    anchor = env.store.thread(cid)[-1]["id"]
    side = env.chat(thread_of=cid, anchor_id=anchor)
    env.engine.send(side, "poboczne", [])
    env.wait()
    done = lambda: env.store.threads(cid)[0]["done"]
    assert done(), "skończona odpowiedź zamyka wątek"
    env.store.set_done(side, False)
    assert not done()
    with pytest.raises(ValueError):
        env.store.set_done(cid, True)  # główny czat to nie wątek
    env.store.set_done(side, True)
    again = Store(env.cfg.data_dir())  # jak po restarcie
    assert again.threads(cid)[0]["done"] == 1
    again.close()
    f = tmp_path / "d.json"
    f.write_text(transfer.export_json(env.store, env.media, [cid]), "utf-8")
    new, = transfer.import_file(env.store, env.media, f)
    assert env.store.threads(new)[0]["done"] == 1
    env.store.add_message(side, "user", "jeszcze jedno", env.store.conversation(side)["leaf_id"])
    assert not done(), "wiadomość przywraca wątek"
    env.store.set_done(side, True)
    env.store.update_message(env.store.thread(side)[1]["id"], status="streaming")
    assert not done(), "wznowiona praca przywraca wątek"
    env.store.set_done(side, True)
    env.store.set_done(side, False)
    assert not done()


def test_old_database_gets_done_column(tmp_path):
    con = sqlite3.connect(tmp_path / "history.sqlite3")
    old = db.MIGRATIONS[:4]
    con.executescript("".join(old) + f"PRAGMA user_version={len(old)};")
    con.execute("INSERT INTO conversations(id,created_at,updated_at,opened_at) VALUES('a',1,1,1)")
    con.commit()
    con.close()
    store = Store(tmp_path)
    assert store.conversation("a")["done"] == 0
    store.close()
