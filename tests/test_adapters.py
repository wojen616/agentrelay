"""Adaptery dostawców: wykrywanie możliwości, tryby pracy egzekwowane przez CLI i rozmowa z Codexem w głównym silniku."""
from __future__ import annotations

import json

import pytest
from test_codex import codex, until  # noqa: F401  (fixtury)
from test_core import env, picture, xdg  # noqa: F401

from agentrelay.providers import claude_code
from agentrelay.providers.adapter import MODES, narrower
from agentrelay.providers.adapters import Adapters
from agentrelay.providers.base import Request, Turn
from agentrelay.providers.claude_adapter import ClaudeAdapter, decide
from agentrelay.providers.registry import provider_for


def claude(ready=True, key=False):
    state = {"installed": ready, "ready": ready, "type": "pro" if ready else ""}
    engine = type("E", (), {"limits": {}, "provider": lambda self, pid: claude_code.ClaudeCodeProvider(lambda k: "ask", None, None, None)})()
    return ClaudeAdapter(lambda k: "claude-opus-5-6", engine, lambda: state, lambda: key, lambda: [{"id": "claude-api"}])


def test_modes_never_widen():
    assert narrower("write", "read") == "read" and narrower("chat", "test") == "chat" and MODES == ("chat", "read", "test", "write")


def test_capabilities_follow_the_installation():
    full, api, none = claude(), claude(False, True), claude(False, False)
    assert full.capabilities().tasks and full.capabilities().modes == MODES and full.status().ready
    assert not api.capabilities().tasks and api.capabilities().modes == ("chat",) and api.status().ready
    assert not none.status().ready
    assert [m["id"] for m in api.models()] == ["claude-api"]


def test_model_ownership():
    adapters = Adapters()
    adapters.register(claude())
    assert adapters.for_model("claude-opus-5-6").id == "claude" and adapters.for_model("plan:claude-sonnet-5-6").id == "claude"
    assert adapters.for_model("codex:gpt") is None and provider_for("codex:gpt") == "codex"
    with pytest.raises(KeyError):
        adapters["missing"]


@pytest.mark.parametrize("access, tools", [("chat", ""), ("read", "Read,Glob,Grep"), ("test", "Bash,Read,Glob,Grep"),
                                           ("write", claude_code.TOOLS)])
def test_claude_gets_only_the_tools_of_the_mode(access, tools):
    provider = claude_code.ClaudeCodeProvider(lambda k: "full", None, None, None)
    async def approve(*_):
        return True
    command = provider.command("claude", Request("m", [Turn("user", "x")], access=access, approve=approve))
    assert command[command.index("--tools") + 1] == tools


@pytest.mark.parametrize("mode, tool, args, verdict", [
    ("read", "Read", {"file_path": "a.py"}, "allow"), ("read", "Read", {"file_path": "/etc/passwd"}, "ask"),
    ("read", "Bash", {"command": "ls"}, "deny"), ("read", "Write", {"file_path": "a.py"}, "deny"),
    ("test", "Bash", {"command": "pytest"}, "ask"), ("test", "Edit", {"file_path": "a.py"}, "deny"),
    ("write", "Edit", {"file_path": "a.py"}, "allow"), ("write", "Write", {"file_path": "../x"}, "ask"),
    ("write", "WebFetch", {"url": "http://x"}, "deny")])
def test_claude_task_permissions(tmp_path, mode, tool, args, verdict):
    assert decide(mode, str(tmp_path), tool, args) == verdict


def test_codex_chats_in_the_main_engine_and_keeps_history(codex):  # noqa: F811
    """Ta sama rozmowa przechodzi od Claude do Codexa i z powrotem; historia zostaje."""
    codex.start()
    codex.engine.external = lambda pid: codex.service.adapter.provider()
    conv = codex.store.create_conversation(model="codex:gpt-fake")["id"]
    codex.engine.send(conv, "pierwsze pytanie", [])
    until(lambda: conv not in codex.engine.active(), "odpowiedź")
    assert codex.store.thread(conv)[-1]["status"] == "done" and "codex0" in codex.store.thread(conv)[-1]["text"]
    codex.engine.send(conv, "drugie pytanie", [])
    until(lambda: conv not in codex.engine.active(), "odpowiedź")
    turn = codex.calls("turn/start")[-1]["params"]
    text = "\n".join(i.get("text", "") for i in turn["input"])
    assert "pierwsze pytanie" in text and "codex0" in text and text.rstrip().endswith("drugie pytanie")
    assert turn["sandboxPolicy"]["type"] == "readOnly" and codex.calls("thread/start")[-1]["params"]["approvalPolicy"] == "never"
    assert [m["text"] for m in codex.store.thread(conv) if m["role"] == "user"] == ["pierwsze pytanie", "drugie pytanie"]
    codex.store.update_conversation(conv, {"params": {"access": "write"}})
    codex.engine.send(conv, "trzecie", [])
    until(lambda: conv not in codex.engine.active(), "odpowiedź")
    assert codex.calls("turn/start")[-1]["params"]["sandboxPolicy"]["type"] == "workspaceWrite"


def test_changing_the_model_mid_conversation_keeps_history(codex):  # noqa: F811
    codex.start()
    codex.engine.external = lambda pid: codex.service.adapter.provider()
    conv = codex.store.create_conversation(model="claude-opus-5-6")["id"]
    first = codex.store.add_message(conv, "user", "ustalmy: format to JSON", None)
    codex.store.add_message(conv, "assistant", "Zgoda, JSON.", first["id"])
    codex.store.update_conversation(conv, {"model": "codex:gpt-fake"})
    codex.engine.send(conv, "jaki format?", [])
    until(lambda: conv not in codex.engine.active(), "odpowiedź")
    text = "\n".join(i.get("text", "") for i in codex.calls("turn/start")[-1]["params"]["input"])
    assert "ustalmy: format to JSON" in text and "Zgoda, JSON." in text
    assert [m["text"] for m in codex.store.thread(conv)][:3] == ["ustalmy: format to JSON", "Zgoda, JSON.", "jaki format?"]
