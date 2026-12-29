"""Moduł Codex na atrapie CLI (tests/fake_codex.py): wykrywanie, rozmowy, limity, zadania, izolacja i mostek Claude."""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_core import env, picture, xdg  # noqa: F401  (fixtury)

from claude_overlay.codex import detect, isolation, permissions, usage
from claude_overlay.codex.chats import extract_prompt
from claude_overlay.codex.service import CodexService


def until(check, what, timeout=10):
    end = time.time() + timeout
    while not (result := check()):
        assert time.time() < end, what
        time.sleep(.02)
    return result


@pytest.fixture
def codex(env, tmp_path, monkeypatch):  # noqa: F811
    bin_dir = tmp_path / "codexbin"
    bin_dir.mkdir()
    program = bin_dir / "codex"
    shutil.copy(Path(__file__).with_name("fake_codex.py"), program)
    monkeypatch.setenv("CLAUDE_OVERLAY_CODEX", str(program))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-platny")
    notes = []
    app = SimpleNamespace(config=env.cfg, store=env.store, media=env.media, engine=env.engine,
                          emit=lambda n, p, role="": env.events.append((n, p)), codex_changed=lambda: None,
                          codex_note=lambda text, task: notes.append(text), windows=SimpleNamespace(any_visible=lambda: False))
    service = CodexService(app)
    env.engine.app_tools, env.engine.reserved_by = service.claude_tools, service.tasks.reserved

    def start():
        env.engine.submit(service.redetect()).result(20)
        env.engine.loop.call_soon_threadsafe(service.tasks.start)
        return service

    def calls(method=None):
        path = bin_dir / "codex_calls.jsonl"
        rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if method is None or r.get("method") == method]

    def limits(primary, secondary=3):
        (bin_dir / "limits.json").write_text(json.dumps({"primary": primary, "secondary": secondary}))
        env.engine.submit(service.refresh_usage()).result(10)

    def chat_reply(text, cid=None, files=(), kind="chat"):
        cid = cid or service.db.create_chat(kind)["id"]
        service.chats.send(cid, text, list(files))
        until(lambda: cid not in service.chats.active(), "odpowiedź Codexa nie skończyła się")
        return cid, service.db.messages(cid)[-1]

    def finished(tid, statuses=("completed", "failed", "cancelled", "blocked")):
        return until(lambda: (t := service.db.task(tid))["status"] in statuses and t, f"zadanie: {service.db.task(tid)}")

    env.__dict__.update(service=service, start=start, calls=calls, limits=limits, reply=chat_reply, finished=finished,
                        bin=bin_dir, notes=notes)
    yield env
    service.shutdown()


def repo(tmp_path, name="projekt"):
    folder = tmp_path / name
    folder.mkdir()
    for command in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", folder, *command], check=True)
    (folder / "a.txt").write_text("stare\n")
    subprocess.run(["git", "-C", folder, "add", "."], check=True)
    subprocess.run(["git", "-C", folder, "commit", "-qm", "start"], check=True)
    return folder


# ---- wykrywanie ----------------------------------------------------------------
def test_detects_installation_and_hides_keys(codex):
    info = codex.start().info
    assert info["installed"] and info["version"] == "0.180.0" and info["auth"] == "ready" and info["method"] == "chatgpt"
    assert info["app_server"] and info["resume"] and codex.service.active_module
    env = codex.calls("initialize")[0]["env"]
    assert "OPENAI_API_KEY" not in env and not [k for k in env if k.startswith(("ANTHROPIC_", "CLAUDE"))]
    assert codex.service.account == {"type": "chatgpt", "plan": "plus"}  # bez adresu e-mail
    assert [m["id"] for m in codex.service.models] == ["gpt-fake", "gpt-fake-mini"]


def test_missing_codex_leaves_the_app_alone(codex, monkeypatch):
    monkeypatch.setenv("CLAUDE_OVERLAY_CODEX", "/brak")
    service = codex.start()
    assert not service.info["installed"] and not service.active_module and service.claude_tools("x", None) is None
    with pytest.raises(ValueError, match="Nie znaleziono"):
        service.require_active()
    assert service.usage_data["level"] == "gray" and not codex.calls()


def test_logged_out(codex):
    (codex.bin / "logged_out").write_text("")
    service = codex.start()
    assert service.info["installed"] and service.info["auth"] == "logged_out" and not service.active_module
    with pytest.raises(ValueError, match="codex login"):
        service.chats.send(service.db.create_chat()["id"], "cześć", [])
    assert not codex.calls()  # niezalogowany: nie ma nawet procesu App Server


def test_finds_user_space_installs(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_OVERLAY_CODEX")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    for version in ("v18.1.0", "v22.3.0"):
        path = tmp_path / ".nvm/versions/node" / version / "bin/codex"
        path.parent.mkdir(parents=True)
        path.write_text("#!/usr/bin/env node\n")
        path.chmod(0o755)
    assert "v22.3.0" in detect.executable()
    assert detect.executable(search=False) is None


def test_disabled_module_runs_nothing(codex):
    codex.cfg.set("codex.enabled", False)
    service = codex.start()
    assert not service.active_module and not codex.calls() and not service.info["installed"]


# ---- rozmowy -------------------------------------------------------------------
def test_chat_streams_resumes_and_is_read_only(codex):
    codex.start()
    cid, reply = codex.reply("Pierwsze")
    assert reply["status"] == "done", reply["error"]
    assert reply["text"] == "codex0 codex1 codex2 " and reply["thinking"] == "Myślę." and reply["usage"]["totalTokens"] == 120
    chat = codex.service.db.chat(cid)
    assert chat["title"] == "Pierwsze" and chat["tokens"]["context_window"] == 1000
    assert any(n == "codex_stream" and p["text"] for n, p in codex.events)
    codex.reply("Drugie", cid)
    assert len(codex.calls("thread/start")) == 1 and len(codex.calls("turn/start")) == 2
    started = codex.calls("thread/start")[0]["params"]
    assert started["sandbox"] == "read-only" and started["approvalPolicy"] == "never"
    assert started["config"]["features.shell_tool"] is False and started["config"]["features.multi_agent"] is False
    assert codex.calls("turn/start")[0]["params"]["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}


def test_attachments_and_pdf(codex):
    codex.start()
    image = codex.media.add_image(picture(), "a.png")["id"]
    note = codex.media.add_bytes(b"tresc notatki", "n.txt")["id"]
    _, reply = codex.reply("Zobacz", files=[image, note])
    assert reply["status"] == "done"
    items = codex.calls("turn/start")[0]["params"]["input"]
    assert items[0]["type"] == "localImage" and Path(items[0]["path"]).is_file() and "tresc notatki" in items[1]["text"]
    assert not [a for a in codex.store.orphan_attachments(time.time() + 1) if a["id"] in (image, note)]
    pdf = codex.media.add_bytes(b"%PDF-1.4\n%x\n%%EOF\n", "d.pdf")["id"]
    with pytest.raises(ValueError, match="PDF"):
        codex.service.chats.send(codex.service.db.create_chat()["id"], "x", [pdf])


def test_stop_interrupts_the_turn(codex):
    codex.start()
    cid = codex.service.db.create_chat()["id"]
    codex.service.chats.send(cid, "WOLNO", [])
    until(lambda: any(n == "codex_stream" and p["text"] for n, p in codex.events), "brak strumienia")
    with pytest.raises(ValueError):
        codex.service.chats.send(cid, "jeszcze", [])
    codex.service.chats.stop(cid)
    until(lambda: cid not in codex.service.chats.active(), "nie zatrzymano")
    reply = codex.service.db.messages(cid)[-1]
    assert reply["status"] == "stopped" and reply["text"].startswith("codex0") and codex.calls("turn/interrupt")


def test_edit_reverts_the_session(codex):
    codex.start()
    cid, _ = codex.reply("Pierwsze")
    first = codex.service.db.messages(cid)[0]
    codex.service.chats.edit(cid, first["id"], "Poprawione", [])
    until(lambda: cid not in codex.service.chats.active(), "brak odpowiedzi")
    assert [m["text"] for m in codex.service.db.messages(cid) if m["role"] == "user"] == ["Poprawione"]
    assert codex.calls("thread/revert")[0]["params"]["beforeTurnId"] == first["turn_id"]


def test_process_crash_and_recovery(codex):
    codex.start()
    cid, reply = codex.reply("PADNIJ")
    assert reply["status"] == "error" and reply["error"]["kind"] == "closed", reply["error"]
    _, again = codex.reply("Dalej", cid)
    assert again["status"] == "done", again["error"]
    assert len(codex.calls("initialize")) == 2 and codex.calls("thread/resume")


def test_workshop_extracts_prompt_and_keeps_versions(codex):
    codex.start()
    cid, _ = codex.reply("PROMPT", kind="workshop")
    assert codex.service.db.chat(cid)["prompt"] == "Zbuduj moduł X." and codex.service.db.prompts(cid)
    assert extract_prompt("````prompt\n```py\nx\n```\n````") == "```py\nx\n```" and extract_prompt("bez bloku") == ""


def test_import_cli_session(codex):
    codex.start()
    from claude_overlay.codex import api
    app = SimpleNamespace(codex=codex.service, engine=codex.engine, store=codex.store)
    assert api.sessions(app)[0]["id"] == "cli-1"
    data = api.import_session(app, "cli-1")
    assert [m["text"] for m in data["messages"]] == ["Pytanie z CLI", "Odpowiedź z CLI"]
    assert api.import_session(app, "cli-1")["chat"]["id"] == data["chat"]["id"]


# ---- limity ----------------------------------------------------------------------
def test_usage_parse_levels_and_missing_data():
    empty = usage.empty()
    assert usage.level(empty) == "gray" and usage.remaining(empty) is None and not usage.exhausted(empty)
    window = lambda used: {"usedPercent": used, "windowDurationMins": 300, "resetsAt": 2_000_000_000}
    for used, color in ((10, "green"), (60, "yellow"), (80, "orange"), (95, "red"), (100, "red")):
        data = usage.parse({"rateLimits": {"primary": window(used)}})
        assert data["level"] == color and usage.remaining(data) == 100 - used
    assert usage.exhausted(data) and usage.resets_at(data) == 2_000_000_000
    assert data["credits"] is None and data["allowed"] is None  # czego nie podano, tego nie ma
    merged = usage.merge(data, {"rateLimits": {"limitId": "codex", "secondary": window(5)}})
    assert [w["used"] for w in merged["windows"]] == [100, 5]
    warnings = usage.Warnings()
    assert len(warnings.check(data, 80)) == 1 and not warnings.check(data, 80)


def test_limit_notification_and_exhaustion_blocks_tasks(codex, tmp_path):
    service = codex.start()
    codex.limits(100)
    assert service.usage_data["level"] == "red" and any("100%" in n for n in codex.notes)
    task = service.tasks.create("a", {"goal": "analiza"})
    blocked = codex.finished(task["id"], ("rate_limited",))
    assert blocked["stage"] == "exhausted" and blocked["resume_at"] > time.time() and not codex.calls("turn/start")


def test_reserve_blocks_only_claude_tasks(codex):
    service = codex.start()
    codex.limits(90)
    mine = service.tasks.create("moje", {"goal": "a"})
    theirs = service.tasks.create("claude", {"goal": "b"}, "claude")
    assert codex.finished(mine["id"])["status"] == "completed"
    assert codex.finished(theirs["id"], ("rate_limited",))["stage"] == "reserve"
    codex.limits(10)
    assert codex.finished(theirs["id"])["status"] == "completed"


def test_limit_error_during_turn(codex):
    service = codex.start()
    task = service.tasks.create("a", {"goal": "LIMIT"})
    assert codex.finished(task["id"], ("rate_limited",))["error"]["kind"] == "rate_limit"
    _, reply = codex.reply("LIMIT")
    assert reply["error"]["kind"] == "rate_limit"


# ---- zadania --------------------------------------------------------------------
def test_task_runs_with_structured_result(codex, tmp_path):
    service = codex.start()
    task = service.tasks.create("Przegląd", {"goal": "Przejrzyj", "cwd": str(tmp_path), "criteria": "brak błędów"})
    done = codex.finished(task["id"])
    assert done["status"] == "completed", done["error"]
    assert done["result"]["summary"] == "Gotowe: atrapa." and done["result"]["findings"] == ["jedno"]
    assert "Przejrzyj" in done["sent"] and "brak błędów" in done["sent"] and done["model"] == ""
    assert service.db.chat(done["chat_id"])["kind"] == "task" and not service.db.chats()  # sesje robocze osobno
    assert codex.calls("turn/start")[0]["params"]["outputSchema"]


def test_permissions_by_autonomy(tmp_path):
    inside, outside = str(tmp_path), "/usr"
    decide = lambda op, folder, level, granted=(): permissions.decide(op, folder, level, [inside], set(granted))
    assert decide("read", inside, "manual") == "ask"
    assert decide("read", inside, "semi") == "auto" and decide("read", outside, "semi") == "ask"
    assert decide("write", inside, "semi") == "ask" and decide("test", inside, "semi") == "ask"
    assert decide("write", inside, "semi", [(str(tmp_path.resolve()), "write")]) == "auto"
    assert decide("write", inside, "autonomous") == "auto" and decide("write", outside, "autonomous") == "ask"
    assert decide("write", "", "autonomous") == "ask" and decide("read", "", "semi") == "auto"


def test_manual_approval_and_rejection(codex):
    codex.cfg.set("codex.autonomy", "manual")
    service = codex.start()
    first = service.tasks.create("a", {"goal": "a"}, "claude")
    second = service.tasks.create("b", {"goal": "b"}, "claude")
    assert first["status"] == second["status"] == "approval" and not codex.calls("turn/start")
    service.tasks.reject(second["id"])
    service.tasks.approve(first["id"])
    assert codex.finished(first["id"])["status"] == "completed" and codex.finished(second["id"])["status"] == "cancelled"


def test_runtime_approval_needs_the_user(codex, tmp_path):
    service = codex.start()
    task = service.tasks.create("a", {"goal": "ZGODA", "cwd": str(tmp_path), "operation": "read"})
    codex.finished(task["id"], ("approval",))
    assert service.tasks.asks[task["id"]][0]["detail"].endswith("make deploy")
    service.tasks.reject(task["id"])
    assert "decyzja=decline" in codex.finished(task["id"])["result"]["report"]


def test_workers_priority_cancel_dependencies_and_chat(codex):
    service = codex.start()
    slow = service.tasks.create("wolne", {"goal": "WOLNO"})
    codex.finished(slow["id"], ("running",))
    low = service.tasks.create("niskie", {"goal": "niskie"}, priority=-1)
    high = service.tasks.create("wysokie", {"goal": "wysokie"}, priority=2)
    after = service.tasks.create("po", {"goal": "po", "depends": [slow["id"]]})
    assert service.db.task(high["id"])["status"] == "queued"  # jeden worker
    _, reply = codex.reply("rozmowa w trakcie zadania")
    assert reply["status"] == "done" and service.db.task(slow["id"])["status"] == "running"
    service.tasks.cancel(slow["id"])
    assert codex.finished(slow["id"])["status"] == "cancelled"
    assert codex.finished(high["id"])["started_at"] < codex.finished(low["id"])["started_at"]
    assert codex.finished(after["id"])["status"] == "blocked"
    service.tasks.retry(slow["id"])
    codex.finished(slow["id"], ("running",))
    service.tasks.cancel(slow["id"])


def test_pause_timeout_crash_restart_and_dedupe(codex):
    service = codex.start()
    service.tasks.pause(True)
    task = service.tasks.create("a", {"goal": "PADNIJ"})
    assert service.tasks.create("inna nazwa", {"goal": "PADNIJ"})["id"] == task["id"]
    time.sleep(.3)
    assert service.db.task(task["id"])["status"] == "queued"
    service.tasks.pause(False)
    assert codex.finished(task["id"])["error"]["kind"] == "closed"
    spec = service.db.task(task["id"])["spec"]
    slow = service.db.create_task("wolne", {**spec, "goal": "WOLNO", "timeout": 1}, "queued", "user")
    service.tasks.kick()
    assert codex.finished(slow["id"])["error"]["kind"] == "timeout"
    service.db.update_task(slow["id"], status="running")
    service.db.recover()
    assert service.db.task(slow["id"])["error"]["kind"] == "restart"


# ---- izolacja --------------------------------------------------------------------
def test_write_task_stays_in_a_worktree_until_applied(codex, tmp_path):
    service = codex.start()
    folder = repo(tmp_path)
    task = service.tasks.create("zapis", {"goal": "ZAPISZ:a.txt ZAPISZ:nowy/b.txt", "cwd": str(folder), "operation": "write"})
    done = codex.finished(task["id"])
    assert done["integration"] == "pending", done
    assert (folder / "a.txt").read_text() == "stare\n" and not (folder / "nowy").exists()
    state = service.tasks.review(task["id"])
    assert state["applies"] and not state["conflicts"] and "zmiana Codexa" in state["diff"]
    (folder / "a.txt").write_text("moje niezapisane\n")
    assert service.tasks.review(task["id"])["conflicts"] == ["a.txt"]
    with pytest.raises(ValueError, match="niezapisane"):
        service.tasks.apply(task["id"])
    assert (folder / "a.txt").read_text() == "moje niezapisane\n"
    subprocess.run(["git", "-C", folder, "checkout", "-q", "a.txt"], check=True)
    assert sorted(service.tasks.apply(task["id"])) == ["a.txt", "nowy/b.txt"]
    assert (folder / "nowy/b.txt").read_text() == "zmiana Codexa\n" and not service.db.task(task["id"])["worktree"]


def test_scope_discard_and_no_git(codex, tmp_path):
    service = codex.start()
    folder = repo(tmp_path)
    task = service.tasks.create("zakres", {"goal": "ZAPISZ:a.txt ZAPISZ:c.txt", "cwd": str(folder), "operation": "write", "files": ["a.txt"]})
    codex.finished(task["id"])
    assert service.tasks.review(task["id"])["outside"] == ["c.txt"]
    with pytest.raises(isolation.GitError, match="c.txt"):
        service.tasks.apply(task["id"])
    service.tasks.discard(task["id"])
    assert not (folder / "c.txt").exists() and service.db.task(task["id"])["integration"] == "discarded"
    plain = tmp_path / "bez-git"
    plain.mkdir()
    blocked = service.tasks.create("g", {"goal": "ZAPISZ:x", "cwd": str(plain), "operation": "write"})
    assert codex.finished(blocked["id"])["status"] == "blocked" and not (plain / "x").exists()


def test_running_task_reserves_files_for_claude(codex, tmp_path):
    service = codex.start()
    folder = repo(tmp_path)
    task = service.tasks.create("Rezerwacja", {"goal": "WOLNO", "cwd": str(folder), "operation": "write", "files": ["a.txt"]})
    until(lambda: service.db.task(task["id"])["worktree"], "brak drzewa")
    assert service.tasks.reserved(str(folder / "a.txt")) == "Rezerwacja" and service.tasks.reserved(str(folder / "inny")) == ""
    second = service.tasks.create("drugie", {"goal": "x", "cwd": str(folder), "operation": "write", "files": ["a.txt"]})
    codex.cfg.set("codex.workers", 2)
    service.tasks.kick()
    until(lambda: service.db.task(second["id"])["stage"] == "files", "drugie zadanie nie czeka na pliki")
    service.tasks.cancel(task["id"])
    assert codex.finished(second["id"])["status"] == "completed"


# ---- mostek Claude ↔ Codex -------------------------------------------------------
def test_claude_delegates_through_mcp(codex, tmp_path, monkeypatch):
    claude = tmp_path / "claudebin" / "claude"
    claude.parent.mkdir()
    shutil.copy(Path(__file__).with_name("fake_claude.py"), claude)
    monkeypatch.setenv("CLAUDE_OVERLAY_CLAUDE", str(claude))
    codex.cfg.set("claude.model", "plan:claude-sonnet-5-6")
    service = codex.start()
    cid = codex.chat()
    spec = {"title": "Druga opinia", "goal": "oceń plan", "kind": "consult", "operation": "read"}
    codex.engine.send(cid, "NARZEDZIA:" + json.dumps([["codex_get_status", {}], ["codex_delegate_task", spec]]), [])
    codex.wait()
    answers = [json.loads(json.loads(x)["content"][0]["text"]) for x in (claude.parent / "tools.jsonl").read_text().splitlines()]
    assert answers[0]["available"] and answers[0]["windows"][0]["used_percent"] == 12
    tid = answers[1]["task_id"]
    assert answers[1]["status"] in ("queued", "running", "completed")
    assert codex.finished(tid)["conversation_id"] == cid
    report = until(lambda: next((m for m in codex.store.thread(cid) if m["kind"] == "codex"), None), "brak wyniku w rozmowie")
    assert "Gotowe: atrapa." in report["text"] and report["ref"] == tid
    before = len(codex.store.thread(cid))
    time.sleep(.3)
    assert len(codex.store.thread(cid)) == before and not codex.engine.active()  # wynik niczego sam nie uruchamia


def test_bridge_limits_and_errors(codex):
    service = codex.start()
    cid = codex.chat()
    asked = []

    async def ask(tool, detail):
        asked.append(tool)
        return False
    bridge = service.claude_tools(cid, ask)
    run = lambda name, **args: codex.engine.submit(bridge.call(name, args)).result(10)
    for i in range(5):
        assert not run("codex_delegate_task", title=str(i), goal=str(i), kind="consult", operation="read")["isError"]
    assert run("codex_delegate_task", title="6", goal="6", kind="consult", operation="read")["isError"]
    assert run("codex_get_task_status", task_id="nie-ma")["isError"] and run("rm_rf")["isError"]
    listed = json.loads(run("codex_list_tasks")["content"][0]["text"])["tasks"]
    assert len(listed) == 5
    result = json.loads(run("codex_get_task_result", task_id=listed[-1]["task_id"], wait_seconds=8)["content"][0]["text"])
    assert result["result"]["summary"] == "Gotowe: atrapa."
    codex.cfg.set("codex.delegation", False)
    assert service.claude_tools(cid, ask) is None
