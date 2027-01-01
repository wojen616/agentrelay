"""Przekazanie, przegląd z poprawkami i weryfikacją, porównanie — na testowych dostawcach."""
import json
from pathlib import Path

import pytest

from agentrelay.providers.adapter import Outcome
from fakes import FakeAdapter
from test_codex import codex, env, repo, until  # noqa: F401
from test_tasks import outcome, work  # noqa: F401


@pytest.fixture
def two(work):  # noqa: F811
    other = FakeAdapter("drugi")
    work.service.app.adapters.register(other)
    work.other = other
    yield work


def test_review_goes_to_another_provider_and_fix_returns_to_the_author(two, tmp_path):
    folder = repo(tmp_path, "proj")

    async def write(job):
        path = Path(job.cwd) / "kod.py"
        path.write_text(path.read_text() + "poprawka\n" if path.exists() else "x = 1\n")
        return await outcome()(job)
    two.fake.script = write
    two.other.script = outcome(findings=["kod.py: brak testu"])
    two.service.app.roles.set("reviewer", {"provider": "drugi"})
    first = two.tasks.create("funkcja", {"goal": "dodaj funkcję", "operation": "write", "cwd": str(folder)}, "user")
    assert two.finished(first["id"])["integration"] == "pending"
    review = two.service.collab.review(first["id"])
    assert (review["provider"], review["spec"]["operation"], review["parent_id"]) == ("drugi", "read", first["id"])
    two.finished(review["id"])
    assert "+x = 1" in two.other.jobs[-1].prompt  # recenzent widzi diff, choć zmiany są tylko w drzewie autora
    fix = two.service.collab.fix(review["id"], verify=True)
    assert (fix["provider"], fix["spec"]["operation"]) == ("fake", "write")
    two.finished(fix["id"])
    verify = next(t for t in two.db.tasks() if t["spec"].get("diff_of") == fix["id"])
    two.finished(verify["id"])
    assert verify["provider"] == "drugi" and "+poprawka" in two.other.jobs[-1].prompt
    assert "kod.py: brak testu" in two.fake.jobs[-1].prompt
    assert two.db.task(first["id"])["integration"] == "continued"  # poprawki narastają w jednym drzewie
    with pytest.raises(ValueError):  # łańcuch jest ograniczony
        two.service.collab.fix(verify["id"], "jeszcze")


def test_handoff_stops_the_running_task_and_keeps_permissions(two):
    import asyncio

    async def forever(job):
        await asyncio.sleep(60)
        return Outcome()
    two.fake.script = forever
    task = two.create("długa analiza")
    until(lambda: two.fake.jobs, "nie ruszyło")
    taken = two.service.collab.handoff(task["id"], "drugi", "dokończ")
    assert two.db.task(task["id"])["status"] == "cancelled"
    assert (taken["provider"], taken["spec"]["operation"], taken["spec"]["takeover"]) == ("drugi", "read", task["id"])
    assert two.finished(taken["id"])["status"] == "completed"
    assert "długa analiza" in two.other.jobs[-1].prompt and "dokończ" in two.other.jobs[-1].prompt


def test_compare_runs_each_provider_and_then_summarizes(two):
    two.fake.script = outcome(summary="odpowiedź A")
    two.other.script = outcome(summary="odpowiedź B")
    made = two.service.collab.compare("co wybrać?", ["fake", "drugi"])
    assert len(made) == 3 and len({t["group_id"] for t in made}) == 1
    last = two.finished(made[-1]["id"])
    assert last["role"] == "summarizer"
    assert "odpowiedź A" in last["sent"] or "odpowiedź A" in two.fake.jobs[-1].prompt
    with pytest.raises(ValueError):
        two.service.collab.compare("sam", ["fake"])


def test_project_summary_lists_what_is_open(two):
    done = two.create("skończone")
    two.finished(done["id"])
    two.tasks.pause(True)
    two.create("czeka")
    summary = two.service.project_summary(None)
    assert [t["title"] for t in summary["completed"]] == ["skończone"] == [t["title"] for t in summary["unseen"]]
    assert [t["title"] for t in summary["running"]] == ["czeka"] and not summary["errors"]
