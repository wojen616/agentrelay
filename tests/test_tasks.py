"""Menedżer zadań niezależny od dostawcy: testowy adapter i symulowane programy `codex` oraz `claude`."""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from agentrelay.core.roles import Roles
from agentrelay.providers import claude_code
from agentrelay.providers.adapter import Outcome
from agentrelay.providers.adapters import Adapters
from agentrelay.providers.claude_adapter import ClaudeAdapter
from agentrelay.tasks.manager import process_identity
from fakes import FakeAdapter
from test_codex import codex, env, until  # noqa: F401


@pytest.fixture
def work(codex, tmp_path):  # noqa: F811
    app = codex.service.app
    fake = FakeAdapter()
    app.adapters, app.models = Adapters(), []
    app.adapters.register(codex.service.adapter)
    app.adapters.register(fake)
    app.roles = Roles(codex.cfg, app.adapters, lambda pid: {})
    app.roles.set("worker", {"provider": "fake"})
    codex.start()
    folder = tmp_path / "praca"
    folder.mkdir()

    def create(goal="zrób", operation="read", **extra):
        spec = {"goal": goal, "operation": operation, "cwd": str(folder)}
        return codex.service.tasks.create(goal, spec, **extra)

    codex.__dict__.update(fake=fake, create=create, folder=folder, tasks=codex.service.tasks, db=codex.service.db)
    yield codex


def outcome(**result):
    async def run(job):
        import json
        base = {"summary": "s", "report": "r", "findings": [], "tests": [], "errors": [], "next_steps": [], "outcome": "success", "question": ""}
        return Outcome(text=json.dumps({**base, **result}), finished_turns=1)
    return run


def test_worker_role_picks_the_provider(work):
    task = work.create()
    done = work.finished(task["id"])
    assert (done["provider"], done["role"], done["status"], done["outcome"]) == ("fake", "worker", "completed", "success")
    assert work.fake.jobs[0].mode == "read" and done["started_at"] and done["finished_at"]
    work.service.app.roles.set("worker", {"provider": "codex"})
    assert work.finished(work.create("drugie")["id"])["provider"] == "codex"
    assert len(work.fake.jobs) == 1


def test_technical_end_is_not_success(work):
    work.fake.script = outcome(outcome="partial", errors=["brak sieci"])
    assert work.finished(work.create()["id"])["outcome"] == "partial"

    async def plain(job):
        return Outcome(text="zwykły tekst bez struktury", finished_turns=1)
    work.fake.script = plain
    assert work.finished(work.create("inne")["id"])["outcome"] == "unknown"


def test_question_waits_for_an_answer_and_resumes(work):
    work.fake.script = outcome(question="Który plik?")
    task = work.create()
    asked = work.finished(task["id"], ("input",))
    assert asked["question"] == "Który plik?" and asked["finished_at"] is None
    work.fake.script = None
    work.tasks.answer(task["id"], "a.txt")
    done = work.finished(task["id"])
    assert done["status"] == "completed" and done["attempts"] == 2
    assert "Odpowiedź użytkownika: a.txt" in work.fake.jobs[-1].prompt
    with pytest.raises(ValueError):
        work.tasks.answer(task["id"], "jeszcze raz")


def test_lost_connection_is_not_reported_as_success(work):
    async def gone(job):
        return Outcome("error", error={"kind": "closed", "message": "program zniknął", "retryable": True})
    work.fake.script = gone
    task = work.create()
    assert work.finished(task["id"])["status"] == "disconnected"
    work.fake.script = None
    work.tasks.retry(task["id"])
    assert work.finished(task["id"])["status"] == "completed"


def test_unavailable_provider_keeps_the_queue_until_it_returns_or_is_reassigned(work):
    work.tasks.paused = True
    task = work.create()
    work.fake.ready = False
    work.tasks.pause(False)
    until(lambda: work.db.task(task["id"])["stage"] == "provider", "brak etapu")
    assert work.db.task(task["id"])["status"] == "queued" and not work.fake.jobs
    work.tasks.reassign(task["id"], "codex")
    done = work.finished(task["id"])
    assert done["provider"] == "codex" and done["spec"]["operation"] == "read"
    with pytest.raises(ValueError):  # niedostępny nie przyjmie nowego zlecenia
        work.create("nowe")


def test_hold_release_and_cancel_without_running_anything(work):
    work.tasks.pause(True)
    task = work.create()
    work.tasks.hold(task["id"], True)
    work.tasks.pause(False)
    assert work.db.task(task["id"])["status"] == "paused" and not work.fake.jobs
    work.tasks.cancel(task["id"])
    assert work.db.task(task["id"])["status"] == "cancelled" and not work.fake.jobs
    with pytest.raises(ValueError):
        work.tasks.hold(task["id"], False)


def test_parallel_limit(work):
    gate = asyncio.Event()

    async def wait(job):
        await gate.wait()
        return await outcome()(job)
    work.fake.script = wait
    work.cfg.set("tasks.workers", 2)
    ids = [work.create(f"nr {i}")["id"] for i in range(3)]
    until(lambda: len(work.fake.jobs) == 2, "dwa naraz")
    assert sorted(work.db.task(i)["status"] for i in ids) == ["queued", "running", "running"]
    work.engine.loop.call_soon_threadsafe(gate.set)
    assert {work.finished(i)["status"] for i in ids} == {"completed"}


def test_fallback_is_off_until_configured(work):
    work.fake.exhausted = True
    first = work.create("pierwsze", source="user")
    assert work.finished(first["id"], ("rate_limited",)) and not work.fake.jobs
    work.tasks.cancel(first["id"])
    work.cfg.set("tasks.fallback", "codex")
    done = work.finished(work.create("drugie")["id"])
    assert done["provider"] == "codex" and done["spec"]["fell_back"] == "fake"


def test_handover_chain_is_bounded(work):
    parent = ""
    for i in range(4):
        parent = work.create(f"ogniwo {i}", parent_id=parent)["id"]
    with pytest.raises(ValueError, match="4"):
        work.create("piąte", parent_id=parent)


def test_restart_marks_running_as_interrupted_and_kills_only_the_orphan(work):
    work.tasks.pause(True)
    orphan, stranger = work.create("sierota")["id"], work.create("obcy")["id"]
    left = subprocess.Popen(["sleep", "30"], start_new_session=True)
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        work.db.update_task(orphan, status="running", started_at=1, pid=process_identity(left.pid))
        work.db.update_task(stranger, status="running", started_at=1, pid=f"{other.pid}:1")  # ten sam numer, inny program
        work.db.recover()
        work.tasks.recover()
        assert {work.db.task(t)["status"] for t in (orphan, stranger)} == {"interrupted"}
        assert left.wait(5) is not None and other.poll() is None
        assert not work.db.task(orphan)["pid"] and not work.db.task(stranger)["pid"]
    finally:
        left.kill()
        other.kill()


def test_claude_as_background_worker(work, tmp_path, monkeypatch):
    program = tmp_path / "claude"
    shutil.copy(Path(__file__).with_name("fake_claude.py"), program)
    program.chmod(0o755)
    monkeypatch.setenv("AGENTRELAY_CLAUDE", str(program))
    assert claude_code.executable() == str(program)
    app = work.service.app
    plan = {"installed": True, "ready": True, "type": "max", "version": "test"}
    app.adapters.register(ClaudeAdapter(work.cfg.__getitem__, work.engine, lambda: plan, lambda: False, lambda: []))
    app.roles.set("worker", {"provider": "claude"})
    done = work.finished(work.create("policz pliki")["id"])
    assert done["status"] == "completed", done["error"]
    assert done["provider"] == "claude" and done["result"]["summary"]
    assert not done["pid"]
    slow = work.create("WOLNO")
    until(lambda: work.db.task(slow["id"])["pid"], "brak procesu")
    pid = int(work.db.task(slow["id"])["pid"].split(":")[0])
    work.tasks.cancel(slow["id"])
    assert work.finished(slow["id"])["status"] == "cancelled"
    until(lambda: not Path(f"/proc/{pid}").exists() or ") Z " in Path(f"/proc/{pid}/stat").read_text(), "proces żyje po anulowaniu")
