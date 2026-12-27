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
