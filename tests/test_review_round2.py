"""Testy do drugiego code review: numer w nazwie to numer uwagi. Bez płatnych modeli: testowi dostawcy i atrapy programów."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentrelay import migration, paths
from agentrelay.app import App
from agentrelay.codex import api as codex_api
from agentrelay.codex import isolation
from agentrelay.codex.runner import Policy, Runner, State
from agentrelay.providers.claude_adapter import ClaudeAdapter
from fakes import FakeAdapter
from test_codex import codex, env, repo, until  # noqa: F401
from test_migration import old  # noqa: F401
from test_results import results  # noqa: F401
from test_review_fixes import app, chat, delivering, messages, report_text, reports, third  # noqa: F401
from test_tasks import outcome, work  # noqa: F401


def run(app, coroutine):
    return app.engine.submit(coroutine).result(15)


def bridge_of(app, cid, allow=False):
    asked = []

    async def ask(tool, detail, always=None):
        asked.append(tool)
        return allow
    bridge = app.service.claude_tools(cid, ask)

    def call(name, **args):
        reply = run(app, bridge.call(name, args))
        return reply["isError"], json.loads(reply["content"][0]["text"])
    return call, asked


def making(name: str, text: str, **result):
    """Wykonawca, który zostawia plik w katalogu zadania i zgłasza go jako rezultat."""
    async def work(job):
        (Path(job.cwd) / name).write_text(text)
        return await outcome(artifacts=[name], **result)(job)
    return work


# ---- 1. ponowienie bez zgody niczego nie rusza -------------------------------------
def test_01_refused_rerun_keeps_the_result_and_its_files(app):
    app.cfg.set("codex.workdir", str(app.folder))
    app.cfg.set("tasks.autonomy", "manual")
    app.fake.script = making("raport.txt", "pierwsza próba", outcome="partial", summary="Połowa.")
    app.cfg.set("tasks.isolation", "shared")
    task = app.create("raport", "write")
    first = app.finished(task["id"])
    kept = app.tasks.artifacts.list(task["id"])
    assert first["outcome"] == "partial" and [a["name"] for a in kept] == ["raport.txt"]

    for answer in (app.tasks.reject, lambda t: app.tasks.cancel(t)):
        app.tasks.retry(task["id"], "claude")
        waiting = app.db.task(task["id"])
        assert (waiting["status"], waiting["result"], waiting["outcome"]) == ("approval", first["result"], "partial")
        app.db.recover()  # restart w czasie czekania na zgodę niczego nie przerywa
        assert app.db.task(task["id"])["status"] == "approval"
        answer(task["id"])
        after = app.db.task(task["id"])
        assert (after["status"], after["result"], after["finished_at"]) == ("completed", first["result"], first["finished_at"])
        assert [a["file"] for a in app.tasks.artifacts.list(task["id"])] == [kept[0]["file"]] and len(app.fake.jobs) == 1

    app.fake.script = making("raport.txt", "druga próba")
    app.tasks.retry(task["id"], "claude")
    app.tasks.approve(task["id"])
    app.finished(task["id"])
    files = app.tasks.artifacts.list(task["id"])
    assert [(a["attempt"], Path(a["file"]).read_text()) for a in files] == [(2, "druga próba"), (1, "pierwsza próba")]


# ---- 2. cudzego drzewa nie rusza żadne ponowienie -----------------------------------
def test_02_retry_after_a_thousand_tasks_leaves_the_taken_tree_alone(app, tmp_path):
    folder = repo(tmp_path, "proj")

    async def half(job):
        (Path(job.cwd) / "nowy.txt").write_text("praca następcy")
        return await outcome(outcome="partial")(job)
    app.fake.script = half
    spec = {"goal": "zapisz", "operation": "write", "cwd": str(folder)}
    first = app.tasks.create("pierwsze", spec)
    app.finished(first["id"])
    successor = app.service.collab.handoff(first["id"], "fake")
    app.finished(successor["id"])
    tree = Path(app.db.task(successor["id"])["worktree"])
    assert tree.name == first["id"] and (tree / "nowy.txt").read_text() == "praca następcy"

    for n in range(1001):
        app.db.create_task(f"inne {n}", {"goal": "x", "operation": "read", "cwd": ""}, "completed", "user")
    with pytest.raises(isolation.GitError):
        isolation.create(str(folder), first["id"], app.service.worktrees_dir())
    app.fake.script = None
    app.db.update_task(first["id"], status="failed")
    app.tasks.retry(first["id"])
    app.finished(first["id"])
    assert (tree / "nowy.txt").read_text() == "praca następcy" and app.db.task(successor["id"])["integration"] == "pending"


# ---- 3. Read i Test nie rozszerzają uprawnień ----------------------------------------
METHODS = ("item/commandExecution/requestApproval", "item/fileChange/requestApproval", "item/permissions/requestApproval",
           "mcpServer/elicitation/request", "item/tool/requestUserInput", "execCommandApproval", "applyPatchApproval")


@pytest.mark.parametrize("operation", ["read", "test"])
def test_03_no_request_widens_read_or_test(env, operation):  # noqa: F811
    asked = []

    async def full(kind, detail):  # tak odpowiada zadanie z pełną zgodą
        asked.append(kind)
        return True
    policy = Policy(operation, "/x", approve=full)
    assert policy.approval() == "never"
    for method in METHODS:
        answer = json.dumps(env.engine.submit(Runner(None)._ask(State(), policy, lambda s: None, method, {})).result(5))
        assert '"accept"' not in answer and '"approved"' not in answer and "network" not in answer, method
    assert not asked
    assert Policy("write", "/x", approve=full).approval() == "on-request"
    assert env.engine.submit(Runner(None)._ask(State(), Policy("write", "/x", approve=full), lambda s: None, METHODS[0], {})).result(5) \
        == {"decision": "accept"}


# ---- 4. zgoda konsultanta należy do dostawcy i trybu --------------------------------
def test_04_conversation_trust_ends_with_provider_or_mode(env):  # noqa: F811
    asked = []

    async def refuse(cid, mid, tool, detail, always=None):
        asked.append(tool)
        return False
    engine = env.engine
    engine._ask = refuse
    approve = lambda tool="codex_files", access="": engine.submit(engine._approve("c", "m", tool, {"detail": "x"}, access)).result(5)
    env.cfg.set("tools.mode", "full")
    engine.scopes["c"] = ("codex", "read")
    assert approve(access="read") is False and asked == ["codex_files"]  # ustawienie Claude nie obejmuje Codexa
    env.cfg.set("tools.mode", "ask")
    engine.trusted["c"] = ("plan", "write")
    for scope in (("codex", "write"), ("plan", "read")):
        engine.scopes["c"] = scope
        assert approve("Bash", scope[1]) is False
    engine.scopes["c"] = ("plan", "write")
    assert approve("Bash", "write") is True


def test_04_a_new_generation_drops_the_old_consent(app):
    talker = third(app)
    app.service.app.roles.set("consultant", {"provider": "trzeci"})
    cid = chat(app)
    app.engine.trusted[cid] = ("plan", "auto:off")
    app.engine.send(cid, "cześć", [])
    app.wait()
    assert talker.requests and cid not in app.engine.trusted


# ---- 5 i 11. delegowanie: wyłącznik, tryb rozmowy, domyślny Worker ----------------------
def delegating(app, **conversation):
    talker = third(app)
    app.service.app.roles.set("consultant", {"provider": "trzeci"})
    project = app.store.save_project({"name": "p", "folder": str(app.folder)})["id"]
    talker.answer = '<watek tytul="Praca">zrób to</watek>'
    return chat(app, project_id=project, **conversation)


def say(app, cid):
    app.engine.send(cid, "zrób", [])
    app.wait()


def threads(app, cid):
    return app.store._all("SELECT id FROM conversations WHERE thread_of=?", cid)


def test_05_delegation_switched_off_starts_no_executor(app):
    app.cfg.set("codex.delegation", False)
    cid = delegating(app)
    say(app, cid)
    until(lambda: threads(app, cid), "brak wątku")
    assert not app.db.tasks()


def test_05_chat_mode_never_widens_without_consent(app):
    app.cfg.set("tasks.autonomy", "autonomous")
    app.cfg.set("tools.mode", "full")
    cid = delegating(app, params={"access": "chat"})
    say(app, cid)
    task = until(lambda: (found := app.db.tasks()) and found[0], "brak zadania")
    assert (task["status"], task["spec"]["operation"]) == ("approval", "read")
    failed, made = bridge_of(app, cid)[0]("task_delegate", title="t", goal="g", kind="analyze", operation="read")
    assert not failed and made["status"] == "approval" and not app.fake.jobs


def test_05_read_conversation_cannot_start_writes_by_itself(app):
    app.cfg.set("tasks.autonomy", "autonomous")
    cid = delegating(app, params={"access": "read"})
    call, _ = bridge_of(app, cid)
    folder = str(app.folder)
    assert call("task_delegate", title="a", goal="czytaj", kind="analyze", operation="read", working_directory=folder)[1]["status"] == "queued"
    assert call("task_delegate", title="b", goal="pisz", kind="implement", operation="write", working_directory=folder)[1]["status"] == "approval"


def test_11_automatic_worker_takes_the_delegation(app):
    app.service.app.roles.set("worker", {"provider": "", "instructions": "KRÓTKO"})
    app.cfg.set("tools.mode", "ask")
    cid = delegating(app, params={"access": "read"})
    say(app, cid)
    task = until(lambda: (found := app.db.tasks()) and found[0], "brak zadania")
    assert task["role"] == "worker" and task["spec"]["instructions_text"] == "KRÓTKO" and not threads(app, cid)


# ---- 6. zakres zadań ----------------------------------------------------------------
def test_06_chats_without_a_project_are_separate(app):
    app.cfg.set("tasks.context", "minimal")
    mine, other = chat(app), chat(app)
    secret = app.create("PRYWATNE", conversation_id=mine)
    app.finished(secret["id"])
    with pytest.raises(ValueError):
        app.tasks.create("z", {"goal": "z", "operation": "read", "depends": [secret["id"]]}, conversation_id=other)
    with pytest.raises(ValueError):
        app.tasks.create("z", {"goal": "z", "operation": "read", "depends": [secret["id"]]}, "claude", conversation_id=None)

    call, asked = bridge_of(app, other)
    for name, args in (("task_status", {}), ("task_result", {}), ("task_cancel", {}), ("task_retry", {}), ("task_handoff", {}),
                       ("task_review", {}), ("task_fix", {"note": "x"}), ("task_instruct", {"text": "x"}), ("task_changes", {}),
                       ("task_integrate", {})):
        failed, answer = call(name, task_id=secret["id"], **args)
        assert failed and "innego projektu lub rozmowy" in answer["error"], name
    assert call("task_list")[1]["tasks"] == [] and call("provider_status")[1]["unfinished"] == []
    assert secret["id"] not in json.dumps(call("project_summary")[1])
    assert call("task_list", scope="all")[0] and asked == ["tasks_all_projects"]  # bez zgody nic
    allowed = bridge_of(app, other, allow=True)[0]("task_list", scope="all")[1]["tasks"]
    assert allowed == [{"id": secret["id"], "title": "PRYWATNE", "status": "completed", "provider": "fake", "other_scope": True}]
    assert bridge_of(app, mine)[0]("task_status", task_id=secret["id"])[0] is False


def test_06_mcp_cannot_cancel_a_task_of_another_project(app):
    one = app.store.save_project({"name": "jeden"})["id"]
    two = app.store.save_project({"name": "dwa"})["id"]
    app.tasks.pause(True)
    theirs = app.create("cudze", project_id=two)
    call, _ = bridge_of(app, chat(app, project_id=one))
    assert call("task_cancel", task_id=theirs["id"])[0] and app.db.task(theirs["id"])["status"] == "queued"


# ---- 7 i 8. migracja ------------------------------------------------------------------
def test_07_existing_folder_with_a_predictable_name_survives(old):  # noqa: F811
    for target in (paths.default_data_dir(), paths.state_dir() / "review"):
        mine = target.with_name(f"{target.name}.migrating")
        mine.mkdir(parents=True)
        (mine / "moje.txt").write_text("nie ruszać")
    assert migration.run()["state"] == "done"
    for target in (paths.default_data_dir(), paths.state_dir() / "review"):
        assert (target.with_name(f"{target.name}.migrating") / "moje.txt").read_text() == "nie ruszać"
        assert not list(target.parent.glob(f".*{migration.STAGING}*"))


def test_07_resuming_removes_only_its_own_leftovers(old, monkeypatch):  # noqa: F811
    stranger = paths.default_data_dir().with_name(f".obcy{migration.STAGING}x")
    stranger.mkdir(parents=True)
    real = migration._snapshot
    monkeypatch.setattr(migration, "_snapshot", lambda a, b: (_ for _ in ()).throw(KeyboardInterrupt) if "data" in str(b.parent.parent) else real(a, b))
    with pytest.raises(KeyboardInterrupt):
        migration.run()
    leftovers = [Path(p) for p in migration.status()["staging"]]
    assert leftovers and all(p.is_dir() for p in leftovers)
    monkeypatch.setattr(migration, "_snapshot", real)
    assert migration.run()["state"] == "done"
    assert stranger.is_dir() and not any(p.exists() for p in leftovers)


@pytest.mark.parametrize("change", ["none", "source", "target"])
def test_08_existing_database_counts_only_when_proven_identical(old, monkeypatch, change):  # noqa: F811
    real = migration._settings
    monkeypatch.setattr(migration, "_settings", lambda *a: (_ for _ in ()).throw(OSError("przerwane po przeniesieniu bazy")))
    with pytest.raises(OSError):
        migration.run()
    monkeypatch.setattr(migration, "_settings", real)
    if change == "source":
        old["store"].save_draft("new", "dopisane w starej aplikacji", [])  # te same liczby wierszy, inna treść
    elif change == "target":
        from agentrelay.core.store import Store
        store = Store(paths.default_data_dir())
        store.save_draft("new", "inna baza", [])
        store.close()
    if change == "none":
        assert migration.run()["data"] == "copied"
        return
    with pytest.raises(migration.MigrationError):
        migration.run()
    assert migration.status()["state"] != "done" and not (paths.config_dir() / "settings.json").exists()
    assert (paths.default_data_dir() / "history.sqlite3").is_file() and (old["data"] / "history.sqlite3").is_file()


# ---- 9. zatrzymanej pracy agent nie wznawia inną drogą --------------------------------
def test_09_handoff_and_recreation_of_cancelled_work_need_consent(app):
    app.cfg.set("codex.workdir", str(app.folder))
    app.cfg.set("tasks.autonomy", "autonomous")
    app.tasks.pause(True)
    mine = app.create("zatrzymane", source="agent")
    assert mine["status"] == "queued"
    app.tasks.cancel(mine["id"])
    assert app.service.collab.handoff(mine["id"], "fake", source="claude")["status"] == "approval"
    assert app.create("zatrzymane", source="agent")["status"] == "approval"
    assert app.create("co innego", source="agent")["status"] == "queued"
    assert app.create("zatrzymane")["status"] == "queued"  # sam użytkownik


# ---- 10. model Claude należy do Claude -------------------------------------------------
def test_10_claude_consultant_ignores_a_foreign_default_model(app):
    service = app.service.app
    plan = {"installed": True, "ready": True, "type": "max", "version": "test"}
    service.adapters.register(ClaudeAdapter(app.cfg.__getitem__, app.engine, lambda: plan, lambda: False, lambda: []))
    app.cfg.set("claude.model", "codex:big")
    for entry in ({"provider": "claude"}, {"provider": ""}):
        service.roles.set("consultant", entry)
        assert service.adapters["claude"].owns(app.engine.default_model()), entry
    assert service.adapters["claude"]._task_model("") != "big"


# ---- 12. błąd dostarczenia nie zmienia wyniku -------------------------------------------
def test_12_delivery_failure_keeps_the_finished_status(results):  # noqa: F811
    delivering(results)
    cid = results.store.create_conversation()["id"]
    real, broken = results.service.deliver, [True]

    def deliver(task):
        if broken.pop() if broken else False:
            raise OSError("brak miejsca")
        return real(task)
    results.service.deliver = deliver
    task = results.create("praca", conversation_id=cid)
    done = results.finished(task["id"])
    until(lambda: results.service.db.task(task["id"])["delivered"], "nie dostarczono ponownie", timeout=15)
    after = results.service.db.task(task["id"])
    assert (done["status"], after["status"], after["outcome"], after["error"]) == ("completed", "completed", "success", None)
    ended = [e for e in results.service.app.events.list(task["id"]) if e["kind"] in ("task.completed", "task.blocked", "task.failed")]
    assert [e["kind"] for e in ended] == ["task.completed"] and len(reports(results, cid)) == 1


# ---- 13. karta przeżywa restart w trakcie odpowiedzi ------------------------------------
def test_13_card_waiting_for_the_answer_survives_a_restart(app):
    cid = chat(app)
    app.tasks.pause(True)
    app.engine._reserved.add(cid)
    app.engine.tasks[cid] = None  # rozmowa właśnie odpowiada
    shot = app.media.add_text("treść załącznika", "notatka.txt") if hasattr(app.media, "add_text") else None
    task = app.tasks.create("praca", {"goal": "ZLECENIE", "operation": "read", "attachments": [shot["id"]] if shot else []},
                            conversation_id=cid, card=True)
    assert not messages(app, cid)
    app.engine.tasks.pop(cid)
    app.engine._reserved.discard(cid)
    app.service.work._waiting.clear()  # zamknięcie aplikacji: pamięć znika
    app.service.work.recover()
    app.service.work.recover()
    user, card = messages(app, cid)
    assert user["text"] == "ZLECENIE" and (card["kind"], card["ref"]) == ("task", task["id"])
    assert "pending_card" not in app.db.task(task["id"])["spec"]


# ---- 14. sukces tylko przy pełnym raporcie ----------------------------------------------
@pytest.mark.parametrize("text", [
    '{"summary": "", "outcome": "success"}',
    report_text(summary="   "),
    json.dumps({"summary": "s", "outcome": "success"}),
    report_text(findings=[1, 2]),
    report_text(tests="wszystko"),
    report_text(question=None),
])
def test_14_incomplete_report_is_not_a_success(app, text):
    assert app.tasks.outcome(app.tasks._parse(text)) == "unknown", text


def test_14_full_report_is_a_success(app):
    assert app.tasks.outcome(app.tasks._parse(report_text())) == "success"


# ---- 15. podgląd to to samo, co dostaje wykonawca ---------------------------------------
def test_15_preview_includes_earlier_results_and_role_instructions(app):
    project = app.store.save_project({"name": "p", "folder": str(app.folder), "instructions": "REGUŁY"})["id"]
    app.service.app.roles.set("worker", {"instructions": "INSTRUKCJA-ROLI"})
    app.fake.script = outcome(summary="WCZEŚNIEJSZE-USTALENIE")
    app.finished(app.create("pierwsze", project_id=project)["id"])
    api_app = app.service.app
    api_app.desktop = None
    spec = {"goal": "drugie", "operation": "read", "kind": "analyze"}
    draft = codex_api.task_preview(api_app, spec, project_id=project)["text"]
    for expected in ("WCZEŚNIEJSZE-USTALENIE", "REGUŁY", "INSTRUKCJA-ROLI", "## Cel\ndrugie"):
        assert expected in draft, expected
    app.tasks.pause(True)
    task = app.create("drugie", project_id=project)
    assert "WCZEŚNIEJSZE-USTALENIE" in task["sent"]
    app.store.save_project({"instructions": "NOWE REGUŁY"}, project)
    assert "NOWE REGUŁY" not in app.tasks.preview(task["id"])  # w kolejce stoi to, co zatwierdzono
    app.tasks.pause(False)
    done = app.finished(task["id"])
    assert done["spec"]["context_changed"] and "NOWE REGUŁY" not in app.fake.jobs[-1].prompt
    assert "WCZEŚNIEJSZE-USTALENIE" in app.fake.jobs[-1].prompt


# ---- 16. pierwsze zadanie zachowuje ustawienia czatu -------------------------------------
def test_16_first_task_keeps_the_prepared_conversation_settings(app):
    api_app = app.service.app
    api_app.desktop = None
    options = {"model": "fake:big", "params": {"access": "chat", "effort": "low"}, "mode": "chat", "project_id": None}
    row = codex_api.task_create(api_app, {"goal": "zadanie"}, from_chat=True, options=options)
    conv = app.store.conversation(row["conversation_id"])
    assert (conv["model"], conv["params"]["access"], conv["params"]["effort"], conv["mode"]) == ("fake:big", "chat", "low", "chat")


# ---- 17. recenzent projektu ---------------------------------------------------------------
def test_17_each_project_learns_its_own_reviewer(app):
    service = app.service.app
    app.cfg.set("codex.enabled", False)
    project = app.store.save_project({"name": "p"})["id"]
    service.roles.project_roles = lambda pid: {"reviewer": {"provider": "fake"}} if pid == project else {}
    service.roles.set("reviewer", {"provider": "codex"})
    window = SimpleNamespace(store=SimpleNamespace(projects=app.store.projects, project_roles=service.roles.project_roles),
                             roles=service.roles, engine=app.engine, adapters=service.adapters, codex=app.service)
    found = App.consultants(window)
    assert not found["@reviewer"]["ready"] and found[f"@reviewer:{project}"] == {"ready": True, "name": "Fake", "problem": ""}


# ---- 18. konsultant bez narzędzi widzi zadania swojego projektu ----------------------------
def test_18_old_tasks_of_the_project_stay_visible(app):
    one = app.store.save_project({"name": "jeden"})["id"]
    two = app.store.save_project({"name": "dwa"})["id"]
    spec = lambda project: {"goal": "x", "operation": "read", "cwd": "", "project": project}
    waiting = app.db.create_task("CZEKA NA DECYZJĘ", spec(one), "approval", "claude")
    for n in range(20):
        app.db.create_task(f"skończone {n}", spec(one), "completed", "user")
    for n in range(1000):
        app.db.create_task(f"cudze {n}", spec(two), "completed", "user")
    cid = chat(app, project_id=one)
    started = time.perf_counter()
    state = app.service.task_state(cid)
    assert time.perf_counter() - started < 1
    assert state.index(waiting["id"]) < state.index("skończone") and "cudze" not in state and "i 9 kolejnych" in state


# ---- 19. od słów użytkownika do wyniku wykonawcy -------------------------------------------
def test_19_codex_consultant_delegates_to_claude_worker(results, tmp_path, monkeypatch):  # noqa: F811
    """Bez tworzenia zadania w teście: wiadomość → odpowiedź atrapy Codexa ze znacznikiem → rola Worker → wynik w rozmowie."""
    program = tmp_path / "claude"
    shutil.copy(Path(__file__).with_name("fake_claude.py"), program)
    program.chmod(0o755)
    monkeypatch.setenv("AGENTRELAY_CLAUDE", str(program))
    service = results.service.app
    plan = {"installed": True, "ready": True, "type": "max", "version": "test"}
    service.adapters.register(ClaudeAdapter(results.cfg.__getitem__, results.engine, lambda: plan, lambda: False, lambda: []))
    service.roles.set("consultant", {"provider": "codex"})
    service.roles.set("worker", {"provider": "claude"})
    results.engine.roles = service.roles
    results.engine.external = lambda pid: results.service.adapter.provider()
    folder = repo(tmp_path, "proj")
    project = results.store.save_project({"name": "p", "folder": str(folder)})["id"]
    cid = results.store.create_conversation(project, model="codex:gpt-fake", params={"access": "read"})["id"]
    results.engine.send(cid, "ZLEC: policz pliki w projekcie", [])
    task = until(lambda: (found := results.service.db.tasks()) and found[0], "konsultant nic nie zlecił")
    done = results.finished(task["id"])
    assert (done["provider"], done["role"], done["status"], done["conversation_id"]) == ("claude", "worker", "completed", cid), done["error"]
    card = until(lambda: next((m for m in results.store.thread(cid) if m["kind"] == "task" and m["text"]), None), "brak wyniku w rozmowie")
    assert done["spec"]["goal"] == "policz pliki w projekcie" and card["ref"] == done["id"] and not results.store._all("SELECT id FROM conversations WHERE thread_of=?", cid)
