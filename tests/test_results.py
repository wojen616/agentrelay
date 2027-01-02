"""Zdarzenia, artefakty, dostarczanie wyników i stan dla konsultanta — na testowym dostawcy."""
import json
import os
import shutil
import subprocess
from pathlib import Path

from types import SimpleNamespace

import pytest

from agentrelay.core.events import EventLog
from agentrelay.providers.adapter import Outcome
from agentrelay.providers.claude_adapter import ClaudeAdapter
from agentrelay.tasks import artifacts
from test_codex import codex, env, repo, until  # noqa: F401
from test_core import picture
from test_tasks import outcome, work  # noqa: F401


@pytest.fixture
def results(work):  # noqa: F811
    app = work.service.app
    app.events = EventLog(lambda: app.store)
    seen = []
    app.events.listeners.append(seen.append)
    work.seen = seen
    app.engine.on_report = lambda ref, kind: work.service.report_posted(ref)
    yield work


def kinds(work, tid):
    return [e["kind"] for e in work.service.app.events.list(tid)]


def test_events_are_ordered_and_a_repeat_is_dropped(results):
    task = results.create()
    results.finished(task["id"])
    until(lambda: "task.completed" in kinds(results, task["id"]), "brak zdarzenia")
    assert kinds(results, task["id"])[:2] == ["task.created", "task.started"]
    events = results.service.app.events
    assert events.publish("task.completed", task["id"], key="raz") and not events.publish("task.completed", task["id"], key="raz")
    seqs = [e["seq"] for e in events.list(task["id"])]
    assert seqs == sorted(seqs)
    assert [e["seq"] for e in events.list(task["id"], after=seqs[-2])] == seqs[-1:]


def test_only_files_that_exist_and_were_made_now_become_artifacts(results, tmp_path):
    old = results.folder / "stary.png"
    picture().save(str(old))
    os.utime(old, (1, 1))
    secret = tmp_path / "sekret.txt"
    secret.write_text("klucz")
    (results.folder / "link.txt").symlink_to(secret)

    async def make(job):
        picture(900, 600).save(str(Path(job.cwd) / "wykres.png"))
        (Path(job.cwd) / "raport.md").write_text("# Raport")
        return await outcome(artifacts=["wykres.png", "raport.md", "stary.png", "nie-ma.pdf", "link.txt", "../sekret.txt"])(job)
    results.fake.script = make
    results.cfg.set("tasks.isolation", "shared")  # pliki powstają tylko przy zapisie; odczyt niczego nie tworzy
    task = results.create(operation="write")
    results.finished(task["id"])
    rows = results.tasks.artifacts.list(task["id"])
    assert sorted((r["name"], r["kind"]) for r in rows) == [("raport.md", "document"), ("wykres.png", "image")]
    image = next(r for r in rows if r["kind"] == "image")
    assert artifacts.preview(Path(image["file"]), "image")["image"].startswith("data:image/png;base64,")
    assert artifacts.preview(Path(rows[0]["file"]), "document") or artifacts.preview(Path(rows[1]["file"]), "document")
    (results.folder / "wykres.png").unlink()  # kopia w danych aplikacji zostaje
    assert Path(results.tasks.artifacts.get(image["id"])["file"]).is_file()
    assert "task.artifact_created" in kinds(results, task["id"])


def test_write_task_keeps_files_and_diff_after_its_tree_is_gone(results, tmp_path):
    folder = repo(tmp_path, "proj")

    async def change(job):
        (Path(job.cwd) / "a.txt").write_text("nowe\n")
        (Path(job.cwd) / "strona.html").write_text("<h1>ok</h1>")
        return await outcome()(job)
    results.fake.script = change
    task = results.tasks.create("zmień", {"goal": "zmień", "operation": "write", "cwd": str(folder)}, "user")
    done = results.finished(task["id"])
    assert done["integration"] == "pending", done["error"]
    results.tasks.apply(task["id"])
    assert not results.db.task(task["id"])["worktree"]
    rows = {r["name"]: r for r in results.tasks.artifacts.list(task["id"])}
    assert {"strona.html", "zmiany.patch"} <= set(rows) and "a.txt" in rows
    assert "+nowe" in Path(rows["zmiany.patch"]["file"]).read_text()


def test_result_reaches_the_conversation_once_and_survives_a_restart(results):
    app = results.service.app
    cid = app.store.create_conversation()["id"]
    reports = lambda: [m for m in app.store.thread(cid) if m["kind"] == "codex"]
    task = results.create("pierwsze", conversation_id=cid)
    results.finished(task["id"])
    until(lambda: results.db.task(task["id"])["delivered"], "nie dostarczono")
    assert len(reports()) == 1 and "Zrobione" in reports()[0]["text"] and "pierwsze" in reports()[0]["text"]
    results.service.deliver_missed()
    assert len(reports()) == 1
    # Wynik, który nie zdążył trafić do rozmowy (zamknięcie aplikacji), dochodzi po uruchomieniu.
    results.tasks.pause(True)
    lost = results.create("drugie", conversation_id=cid)["id"]
    results.db.update_task(lost, status="interrupted", error={"kind": "restart", "message": "przerwane"})
    results.service.deliver_missed()
    assert len(reports()) == 2 and "przerwane" in reports()[-1]["text"]


def test_consultant_manages_tasks_through_the_real_state(results):
    app = results.service.app
    cid = app.store.create_conversation()["id"]
    results.tasks.pause(True)
    task = results.create("audyt wydajności", conversation_id=cid)
    bridge = results.service.claude_tools(cid, None)
    run = lambda name, **args: json.loads(results.engine.submit(bridge.call(name, args)).result(10)["content"][0]["text"])
    listed = run("task_list", status="unfinished", query="audyt")["tasks"]
    assert [(t["task_id"], t["provider"], t["status"]) for t in listed] == [(task["id"], "fake", "queued")]
    state = results.service.task_state(cid)
    assert task["id"] in state and "queued" in state and "<relay action=" in state
    assert run("task_cancel", task_id=task["id"])["status"] == "cancelled" and not results.fake.jobs
    # Agent ponawia pracę w katalogu, którego użytkownik mu nie wskazał: potrzebna jest zgoda.
    assert run("task_retry", task_id=task["id"])["status"] == "approval"
    assert run("task_list", status="zle")["error"]
    assert {p["id"] for p in run("provider_status")["providers"]} == {"codex", "fake"}


def test_task_center_counts_filters_and_marks_as_read(results):
    from agentrelay.tasks import api

    app = SimpleNamespace(codex=results.service)
    good = results.create("raport wydajności")
    results.finished(good["id"])

    async def gone(job):
        return Outcome("error", error={"kind": "closed", "message": "program zniknął", "retryable": True})
    results.fake.script = gone
    bad = results.create("zepsute")
    results.finished(bad["id"])
    counts = api.overview(app)
    assert (counts["unseen"], counts["attention"], counts["running"]) == (1, 1, 0)
    assert [t["id"] for t in api.listing(app, "attention")["tasks"]] == [bad["id"]]
    assert [t["id"] for t in api.listing(app, "all", query="WYDAJNOŚCI")["tasks"]] == [good["id"]]
    assert api.listing(app, "all", provider="codex")["total"] == 0 and api.listing(app, "completed")["total"] == 1
    api.seen(app)
    counts = api.overview(app)
    assert (counts["unseen"], counts["attention"]) == (0, 0)


def test_muted_notification_types_stay_silent(results):
    results.cfg.set("notify.muted", ["completed"])
    before = len(results.notes)
    results.finished(results.create("cisza")["id"])
    assert len(results.notes) == before

    async def make(job):
        (Path(job.cwd) / "plik.md").write_text("x")
        return await outcome(artifacts=["plik.md"])(job)
    results.fake.script = make
    results.cfg.set("tasks.isolation", "shared")
    results.finished(results.create("z plikiem", operation="write")["id"])
    until(lambda: len(results.notes) == before + 1, "nowy plik nie jest wyciszony")
    results.cfg.set("notify.muted", [])
    with pytest.raises(ValueError):
        results.cfg.set("notify.muted", ["wszystko"])


def test_switching_projects_keeps_context_apart_and_result_goes_to_its_conversation(results):
    app = results.service.app
    first, second = (app.store.save_project({"name": n})["id"] for n in ("Alfa", "Beta"))
    a, b = (app.store.create_conversation(project_id=p)["id"] for p in (first, second))
    results.tasks.pause(True)
    task = results.create("praca w Alfie", conversation_id=a, project_id=first)
    assert task["id"] in results.service.task_state(a) and task["id"] not in results.service.task_state(b)
    results.tasks.pause(False)  # użytkownik jest już w drugim projekcie
    results.finished(task["id"])
    until(lambda: any(m["ref"] == task["id"] for m in app.store.thread(a)), "brak raportu")
    assert not app.store.thread(b)


def test_watching_tasks_costs_no_model_calls(results):
    from agentrelay.tasks import api

    app = results.service.app
    app.codex = results.service
    cid = app.store.create_conversation()["id"]
    task = results.create("audyt", conversation_id=cid)
    results.finished(task["id"])
    calls = (len(results.fake.jobs), len(results.calls("turn/start")))
    bridge = results.service.claude_tools(cid, None)
    for _ in range(5):
        api.overview(app)
        api.listing(app)
        results.service.task_state(cid)
        for name, args in (("task_list", {}), ("task_status", {"task_id": task["id"]}), ("task_result", {"task_id": task["id"]}),
                           ("provider_status", {})):
            results.engine.submit(bridge.call(name, args)).result(10)
    assert (len(results.fake.jobs), len(results.calls("turn/start"))) == calls


def test_codex_consultant_with_claude_worker(results, tmp_path, monkeypatch):
    program = tmp_path / "claude"
    shutil.copy(Path(__file__).with_name("fake_claude.py"), program)
    program.chmod(0o755)
    monkeypatch.setenv("AGENTRELAY_CLAUDE", str(program))
    app = results.service.app
    plan = {"installed": True, "ready": True, "type": "max", "version": "test"}
    app.adapters.register(ClaudeAdapter(results.cfg.__getitem__, results.engine, lambda: plan, lambda: False, lambda: []))
    app.roles.set("consultant", {"provider": "codex"})
    app.roles.set("worker", {"provider": "claude"})
    results.engine.external = lambda pid: results.service.adapter.provider()
    cid = app.store.create_conversation(model="codex:gpt-fake")["id"]
    results.engine.send(cid, "co słychać", [])
    until(lambda: cid not in results.engine.active(), "odpowiedź konsultanta")
    done = results.finished(results.create("policz pliki", conversation_id=cid)["id"])
    assert (done["provider"], done["status"]) == ("claude", "completed"), done["error"]
    until(lambda: any(m["ref"] == done["id"] for m in app.store.thread(cid)), "brak raportu")
    results.engine.send(cid, "omów wynik", [])
    until(lambda: cid not in results.engine.active(), "odpowiedź konsultanta")
    turn = "\n".join(i.get("text", "") for i in results.calls("turn/start")[-1]["params"]["input"])
    assert done["id"] in turn  # konsultant dostał wynik i rzeczywisty stan
