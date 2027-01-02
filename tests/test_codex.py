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

from agentrelay.codex import detect, isolation, permissions, usage
from agentrelay.codex.engine import extract_prompt
from agentrelay.codex.service import CodexService
from agentrelay.services.engine import Busy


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
    monkeypatch.setenv("AGENTRELAY_CODEX", str(program))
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
        rows = [json.loads(x) for x in path.read_text().split("\n")[:-1]] if path.exists() else []  # ostatnia linia bywa w połowie zapisu
        return [r for r in rows if method is None or r.get("method") == method]

    def limits(primary, secondary=3):
        (bin_dir / "limits.json").write_text(json.dumps({"primary": primary, "secondary": secondary}))
        env.engine.submit(service.refresh_usage()).result(10)

    def chats():
        return env.store.view("codex")

    def idle(cid):
        until(lambda: cid not in service.engine.active() and not service.engine.queued(cid), "odpowiedź Codexa nie skończyła się")
        return chats().thread(cid)

    def chat_reply(text, cid=None, files=(), mode="chat", **options):
        cid = cid or chats().create_conversation(mode=mode, **options)["id"]
        service.engine.send(cid, text, list(files))
        return cid, idle(cid)[-1]

    def finished(tid, statuses=("completed", "failed", "cancelled", "blocked", "disconnected", "interrupted")):
        return until(lambda: (t := service.db.task(tid))["status"] in statuses and t, f"zadanie: {service.db.task(tid)}")

    env.__dict__.update(service=service, start=start, calls=calls, limits=limits, reply=chat_reply, finished=finished, chats=chats, idle=idle,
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
    monkeypatch.setenv("AGENTRELAY_CODEX", "/brak")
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
        service.engine.send(codex.chats().create_conversation()["id"], "cześć", [])
    assert not codex.calls()  # niezalogowany: nie ma nawet procesu App Server


def test_finds_user_space_installs(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTRELAY_CODEX")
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
    assert reply["text"] == "codex0 codex1 codex2 " and reply["thinking"] == "Myślę." and reply["model"] is None
    assert reply["usage"] == {"input_tokens": 100, "cache_read_input_tokens": 0, "output_tokens": 20}
    chat = codex.chats().conversation(cid)
    assert chat["title"] == "Pierwsze" and chat["module"] == "codex" and chat["tokens"]["context_window"] == 1000
    assert any(n == "delta" and p["text"] for n, p in codex.events)
    codex.reply("Drugie", cid)
    assert len(codex.calls("thread/start")) == 1 and len(codex.calls("turn/start")) == 2
    assert codex.calls("thread/resume") == []  # sesja jest wciąż załadowana w tym procesie
    assert codex.calls("turn/start")[1]["params"]["input"][0]["text"] == "Drugie"  # historię zna sesja
    started = codex.calls("thread/start")[0]["params"]
    assert started["sandbox"] == "read-only" and started["approvalPolicy"] == "never"
    assert started["config"]["features.shell_tool"] is False and started["config"]["features.multi_agent"] is False
    assert codex.calls("turn/start")[0]["params"]["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
    # historie nie mieszają się
    assert [c["id"] for c in codex.chats().conversations()] == [cid] and codex.store.conversations() == []
    assert codex.chats().search("codex1") and not codex.store.search("codex1")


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
        codex.service.engine.send(codex.chats().create_conversation()["id"], "x", [pdf])


def test_stop_interrupts_the_turn_and_interjections_steer_it(codex):
    codex.start()
    engine = codex.service.engine
    cid = codex.chats().create_conversation()["id"]
    engine.send(cid, "WOLNO", [])
    until(lambda: any(n == "delta" and p["text"] for n, p in codex.events), "brak strumienia")
    with pytest.raises(Busy):
        engine.send(cid, "jeszcze", [])
    assert engine.interject(cid, "dopisek")
    until(lambda: codex.calls("turn/steer"), "brak turn/steer")
    assert codex.calls("turn/steer")[0]["params"]["input"][0]["text"] == "dopisek"
    engine.stop(cid)
    until(lambda: cid not in engine.active(), "nie zatrzymano")
    reply = next(m for m in codex.chats().thread(cid) if m["role"] == "assistant")
    assert reply["status"] == "stopped" and reply["text"].startswith("codex0") and codex.calls("turn/interrupt")


def test_edit_retry_and_duplicate_fork_the_session(codex):
    codex.start()
    engine, store = codex.service.engine, codex.chats()
    cid, first = codex.reply("Pierwsze")
    codex.reply("Drugie", cid)
    second = store.thread(cid)[2]
    engine.edit(cid, second["id"], "Poprawione", [])
    edited = codex.idle(cid)[-1]
    fork = codex.calls("thread/fork")[-1]["params"]
    assert fork["threadId"] == first["session"] and fork["lastTurnId"] == first["turn_id"] and fork["sandbox"] == "read-only"
    assert edited["session"] != first["session"] and len(store.thread(cid)[2]["variants"]) == 2
    assert [m["text"] for m in store.thread(cid) if m["role"] == "user"] == ["Pierwsze", "Poprawione"]
    engine.retry(cid, edited["id"])
    again = codex.idle(cid)[-1]
    assert len(again["variants"]) == 2 and again["session"] != edited["session"]
    copy = store.duplicate_conversation(cid)["id"]
    codex.reply("Dalej w kopii", copy)
    assert codex.calls("thread/fork")[-1]["params"]["lastTurnId"] == again["turn_id"]
    assert not codex.calls("thread/revert")  # nic nie nadpisujemy
    codex.reply("Dalej w oryginale", cid)
    assert store.thread(cid)[-1]["session"] == again["session"]


def test_side_thread_forks_from_its_anchor(codex):
    codex.start()
    store = codex.chats()
    cid, first = codex.reply("Główny")
    codex.reply("Drugie", cid)
    thread, _ = codex.reply("W wątku", thread_of=cid, anchor_id=first["id"])
    fork = codex.calls("thread/fork")[-1]["params"]
    assert fork["threadId"] == first["session"] and fork["lastTurnId"] == first["turn_id"]
    assert store.conversation(thread)["module"] == "codex" and [t["id"] for t in store.threads(cid)] == [thread]
    with pytest.raises(ValueError):
        codex.store.create_conversation(thread_of=cid, anchor_id=first["id"])  # wątek Claude pod czatem Codexa


def test_project_folder_instructions_and_delegation(codex, tmp_path):
    codex.start()
    work = tmp_path / "praca"
    work.mkdir()
    project = codex.store.save_project({"name": "P", "instructions": "Zawsze po polsku", "context": "fakt", "folder": str(work)})
    cid, reply = codex.reply('Plan <watek tytul="Analiza">zbadaj</watek>', project_id=project["id"])
    assert reply["status"] == "done"
    started = codex.calls("thread/start")[0]["params"]
    assert started["cwd"] == str(work) and "Zawsze po polsku" in started["developerInstructions"] and "<watek" in started["developerInstructions"]
    assert codex.chats().projects()[0]["chats"] == 1 and codex.store.projects()[0]["chats"] == 0
    codex.store.delete_project(project["id"])
    assert codex.chats().conversation(cid)["project_id"] is None


def test_process_crash_and_recovery(codex):
    codex.start()
    cid, reply = codex.reply("PADNIJ")
    assert reply["status"] == "error" and reply["error"]["kind"] == "closed", reply["error"]
    _, again = codex.reply("Dalej", cid)
    assert again["status"] == "done", again["error"]
    assert len(codex.calls("initialize")) == 2 and codex.calls("thread/fork") + codex.calls("thread/resume") + codex.calls("thread/start")[1:]


def test_workshop_extracts_prompt_and_keeps_versions(codex):
    codex.start()
    cid, _ = codex.reply("PROMPT", mode="workshop")
    until(lambda: codex.chats().conversation(cid)["prompt"], "brak promptu")
    assert codex.chats().conversation(cid)["prompt"] == "Zbuduj moduł X." and codex.service.db.prompts(cid)
    assert "Prompt Workshop" in codex.calls("thread/start")[0]["params"]["developerInstructions"]
    assert extract_prompt("````prompt\n```py\nx\n```\n````") == "```py\nx\n```" and extract_prompt("bez bloku") == ""


def test_import_cli_session_and_continue_it(codex):
    codex.start()
    from agentrelay.codex import api
    app = SimpleNamespace(codex=codex.service, engine=codex.engine, store=codex.store, emit=lambda *a: None)
    assert api.sessions(app)[0]["id"] == "cli-1"
    chat = api.import_session(app, "cli-1")
    assert [m["text"] for m in codex.chats().thread(chat["id"])] == ["Pytanie z CLI", "Odpowiedź z CLI"]
    assert api.import_session(app, "cli-1")["id"] == chat["id"]
    codex.reply("Ciąg dalszy", chat["id"])
    assert codex.calls("thread/resume")[0]["params"]["threadId"] == "cli-1"


def test_shared_methods_exist_for_both_modules():
    from agentrelay.codex import api as _  # noqa: F401
    from agentrelay.services.api import METHODS
    for name in ("chat.open", "chat.send", "chat.search", "folder.save", "draft.save", "app.lists", "data.export", "shot.take", "screen.eye"):
        assert name in METHODS and f"codex.{name}" in METHODS


def test_old_codex_chats_move_into_shared_history(tmp_path, monkeypatch):
    from agentrelay.core import db
    from agentrelay.core.store import Store
    every = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", every[:-14])  # bez przenosin do wspólnej historii i nowszych
    old = Store(tmp_path)
    with old.tx() as con:
        con.execute("""INSERT INTO codex_chats(id,kind,title,thread_id,created_at,updated_at,prompt,draft,tokens)
                       VALUES('c1','workshop','Stara','th-1',1,2,'gotowy','{}','{}')""")
        con.execute("INSERT INTO codex_chats(id,kind,title,created_at,updated_at,draft) VALUES('t1','task','Zadanie',1,2,'{}')")
        for i, (chat, role, text) in enumerate((("c1", "user", "pytanie"), ("c1", "assistant", "odpowiedź"), ("t1", "user", "cel"))):
            con.execute("""INSERT INTO codex_messages(id,chat_id,role,text,thinking,status,turn_id,created_at,attachments,ops)
                           VALUES(?,?,?,?,'','done',?,?,'[]','[]')""", (f"m{i}", chat, role, text, "turn-1", i))
    old.close()
    monkeypatch.setattr(db, "MIGRATIONS", every)
    new = Store(tmp_path)
    chats = new.view("codex")
    assert [c["id"] for c in chats.conversations()] == ["c1"] and new.conversations() == []
    thread = chats.thread("c1")
    assert [m["text"] for m in thread] == ["pytanie", "odpowiedź"] and thread[1]["session"] == "th-1" and thread[1]["turn_id"] == "turn-1"
    assert chats.conversation("c1")["prompt"] == "gotowy" and chats.conversation("c1")["mode"] == "workshop"
    assert [r["id"] for r in new._all("SELECT id FROM codex_chats")] == ["t1"]
    assert list((tmp_path / "backups").glob("before-update-v*.zip"))
    new.close()


def test_interface_state_is_persisted_and_validated(env):
    state = {"filter": "favorite", "project": "abc", "closed": ["f1"]}
    env.cfg.set("appearance.history", state)
    env.cfg.set("codex.history", {**state, "collapsed": True})
    assert env.cfg["codex.history"]["collapsed"] and env.cfg["appearance.history"]["project"] == "abc"
    with pytest.raises(ValueError):
        env.cfg.set("codex.history", {"filter": "inne"})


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
    assert "Przejrzyj" in done["sent"] and "brak błędów" in done["sent"] and done["model"]
    assert service.db.chat(done["chat_id"])["kind"] == "task" and not codex.chats().conversations()  # sesje robocze osobno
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
    codex.cfg.set("tasks.autonomy", "manual")
    service = codex.start()
    first = service.tasks.create("a", {"goal": "a"}, "claude")
    second = service.tasks.create("b", {"goal": "b"}, "claude")
    assert first["status"] == second["status"] == "approval" and not codex.calls("turn/start")
    service.tasks.reject(second["id"])
    service.tasks.approve(first["id"])
    assert codex.finished(first["id"])["status"] == "completed" and codex.finished(second["id"])["status"] == "cancelled"


def test_runtime_approval_needs_the_user(codex, tmp_path):
    service = codex.start()
    codex.cfg.set("tasks.isolation", "shared")
    task = service.tasks.create("a", {"goal": "ZGODA", "cwd": str(tmp_path), "operation": "write"})
    codex.finished(task["id"], ("approval",))
    assert service.tasks.asks[task["id"]][0]["detail"].endswith("make deploy")
    service.tasks.reject(task["id"], ask=service.tasks.asks[task["id"]][0]["id"])
    assert "decyzja=decline" in codex.finished(task["id"])["result"]["report"]


def test_workers_priority_cancel_dependencies_and_chat(codex):
    service = codex.start()
    codex.cfg.set("tasks.workers", 1)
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
    codex.cfg.set("tasks.workers", 2)
    service.tasks.kick()
    until(lambda: service.db.task(second["id"])["stage"] == "files", "drugie zadanie nie czeka na pliki")
    service.tasks.cancel(task["id"])
    assert codex.finished(second["id"])["status"] == "completed"


# ---- mostek Claude ↔ Codex -------------------------------------------------------
def test_claude_delegates_through_mcp(codex, tmp_path, monkeypatch):
    claude = tmp_path / "claudebin" / "claude"
    claude.parent.mkdir()
    shutil.copy(Path(__file__).with_name("fake_claude.py"), claude)
    monkeypatch.setenv("AGENTRELAY_CLAUDE", str(claude))
    codex.cfg.set("claude.model", "plan:claude-sonnet-5-6")
    codex.cfg.set("tools.mode", "ask")  # rozmowa z plikami: odczyt można zlecić bez osobnej zgody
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
    codex.cfg.set("tools.mode", "ask")
    service = codex.start()
    cid = codex.chat()
    asked = []

    async def ask(tool, detail, always=None):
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
