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
