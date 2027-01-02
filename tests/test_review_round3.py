"""Testy do trzeciego code review: numer w nazwie to numer uwagi. Bez płatnych modeli: testowi dostawcy i atrapy programów."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from agentrelay import migration, paths
from agentrelay.codex import api as codex_api
from agentrelay.codex import isolation
from agentrelay.providers.adapter import Outcome
from agentrelay.services import api as services_api
from fakes import FakeAdapter
from test_codex import codex, env, repo, until  # noqa: F401
from test_migration import old  # noqa: F401
from test_review_fixes import app, chat, delivering, messages, report_text, reports, third  # noqa: F401
from test_review_round2 import bridge_of, delegating, making, say, threads  # noqa: F401
from test_tasks import outcome, work  # noqa: F401


def project_of(app, folder, **values):
    return app.store.save_project({"name": folder.name, "folder": str(folder), **values})["id"]


def only_task(app):
    return until(lambda: (found := app.db.tasks()) and found[0], "brak zadania")


# ---- 1. konsultant Codex bez trybu nie ma narzędzi, więc niczego nie poszerzy ----------
def test_01_codex_without_a_mode_cannot_start_writes(app, tmp_path):
    app.cfg.update({"tools.mode": "ask", "tasks.autonomy": "autonomous"})
    project = project_of(app, repo(tmp_path, "proj"))
    cid = chat(app, project_id=project, model="codex:gpt-fake")
    assert app.service.level(cid) == "chat"
    conv = app.store.conversation(cid)
    assert app.service.dispatch_delegated(cid, conv, "praca", "zmień plik", None)
    task = only_task(app)
    assert (task["status"], task["spec"]["operation"]) == ("approval", "write") and not app.fake.jobs


def test_01_the_limit_of_a_turn_holds_until_it_ends(app):
    cid = chat(app, model="plan:x", params={"access": "write"})
    assert app.service.level(cid) == "write"
    app.engine.levels[cid] = "read"  # tyle rozmowa miała, gdy odpowiedź ruszała
    assert app.service.level(cid) == "read" and app.service.level(cid, "plan") == "read"


def test_01_delegation_of_a_reply_keeps_its_starting_limit(app):
    app.cfg.set("tasks.autonomy", "autonomous")
    cid = delegating(app, params={"access": "write"})
    talker = app.service.app.adapters["trzeci"].provider()
    talker.answer = '<watek tytul="Praca">przeczytaj</watek>'
    say(app, cid)  # dostawca bez narzędzi: tryb zapisany w rozmowie niczego mu nie daje
    assert only_task(app)["status"] == "approval"


# ---- 2. „tylko treść zadania” ---------------------------------------------------------
@pytest.mark.parametrize("policy,sent", [("minimal", False), ("project", True)])
def test_02_history_leaves_the_chat_only_with_the_project_policy(app, policy, sent):
    app.cfg.update({"tasks.context": policy, "tasks.autonomy": "autonomous"})
    cid = delegating(app)
    first = app.store.add_message(cid, "user", "PRYWATNA-NOTATKA")
    app.store.add_message(cid, "assistant", "dobrze", first["id"])
    say(app, cid)
    task = only_task(app)
    if task["status"] == "approval":
        app.tasks.approve(task["id"])
    app.finished(task["id"])
    assert ("PRYWATNA-NOTATKA" in app.fake.jobs[-1].prompt) is sent


# ---- 3. rozmowa przenosi się razem z wątkami -------------------------------------------
def test_03_moving_a_chat_moves_its_threads(app, tmp_path):
    one, two = (project_of(app, repo(tmp_path, n)) for n in ("x", "y"))
    cid = chat(app, project_id=one)
    anchor = app.store.add_message(cid, "user", "pytanie")["id"]
    thread = chat(app, project_id=two, thread_of=cid, anchor_id=anchor)
    assert app.store.conversation(thread)["project_id"] == one  # wątek nie ma własnego projektu
    app.store.update_conversation(cid, {"project_id": two})
    assert app.store.conversation(thread)["project_id"] == two
    app.store.update_conversation(thread, {"project_id": None})
    assert app.store.conversation(cid)["project_id"] is None


def test_03_mismatched_projects_are_not_delegated(app, tmp_path):
    one, two = (project_of(app, repo(tmp_path, n)) for n in ("x", "y"))
    cid = chat(app, project_id=two)
    anchor = app.store.add_message(cid, "user", "WIADOMOŚĆ-Y")["id"]
    thread = chat(app, thread_of=cid, anchor_id=anchor)
    stale = {**app.store.conversation(thread), "project_id": one}  # rozjazd ze starych danych
    assert app.service.dispatch_delegated(cid, stale, "praca", "zrób", "write")
    assert not app.db.tasks() and "innego projektu" in messages(app, cid)[-1]["text"]


# ---- 4. izolacja należy do zlecenia ----------------------------------------------------
def test_04_a_queued_task_keeps_its_isolation(app, tmp_path):
    folder = repo(tmp_path, "proj")
    app.tasks.pause(True)
    task = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)}, "claude",
                            roots=[str(folder)])
    if task["status"] == "approval":
        app.tasks.approve(task["id"])
    app.cfg.set("tasks.isolation", "shared")
    app.tasks.pause(False)
    app.finished(task["id"])
    assert app.db.task(task["id"])["spec"]["isolation"] == "worktree"
    assert Path(app.fake.jobs[-1].cwd).resolve() != folder.resolve()


# ---- 5. Test bez piaskownicy pyta o każde polecenie -----------------------------------
def test_05_full_consent_does_not_cover_commands_in_test_mode(app, tmp_path):
    folder = repo(tmp_path, "proj")
    answers = []

    async def commands(job):
        for name in ("claude_Bash", "claude_Read", "claude_Bash"):
            answers.append(await job.approve(name, "x"))
        return await outcome()(job)
    app.fake.script = commands
    app.tasks.pause(True)
    task = app.tasks.create("testy", {"goal": "testy", "operation": "test", "cwd": str(folder)})
    assert app.tasks.asks_each_command(task)
    app.tasks.allow_all(task["id"])
    app.tasks.pause(False)
    for expected, decide in ((1, app.tasks.approve), (3, app.tasks.reject)):
        ask = until(lambda: (e := app.tasks.asks.get(task["id"])) and len(answers) == expected - 1 and e[0], "brak pytania")
        assert ask["tool"] == "claude_Bash"
        decide(task["id"], ask=ask["id"])
        until(lambda: len(answers) >= expected, "brak odpowiedzi")
    app.finished(task["id"])
    assert answers == [True, True, False]


# ---- 6. kopia nie pisze przez dowiązania ------------------------------------------------
def git(folder, *args):
    isolation.git(folder, "-c", "user.email=t@t", "-c", "user.name=t", *args)


def test_06_seeding_never_writes_outside_the_tree(tmp_path):
    folder = repo(tmp_path, "proj")
    victim = tmp_path / "ofiara.txt"
    victim.write_text("nienaruszone")
    outside = tmp_path / "obcy"
    outside.mkdir()
    (outside / "plik").write_text("obcy plik")
    (folder / "link").symlink_to(victim)
    (folder / "katalog").symlink_to(outside)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "dowiązania")
    (folder / "link").unlink()
    (folder / "link").write_text("lokalna treść")
    (folder / "katalog").unlink()
    (folder / "katalog").mkdir()
    (folder / "katalog" / "plik").write_text("lokalny plik")
    tree, _, _ = isolation.create(str(folder), "kopia", tmp_path / "drzewa")
    isolation.seed(str(folder), tree, isolation.dirty(str(folder)))
    assert victim.read_text() == "nienaruszone" and (outside / "plik").read_text() == "obcy plik"
    assert (Path(tree) / "link").read_text() == "lokalna treść" and not (Path(tree) / "link").is_symlink()
    assert (Path(tree) / "katalog" / "plik").read_text() == "lokalny plik" and not (Path(tree) / "katalog").is_symlink()


def test_06_a_folder_leading_out_of_the_tree_is_refused(tmp_path):
    folder = repo(tmp_path, "proj")
    (folder / "d").mkdir()
    (folder / "d" / "f").write_text("x")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "d")
    tree, _, _ = isolation.create(str(folder), "kopia", tmp_path / "drzewa")
    (Path(tree) / "d" / "f").unlink()
    (Path(tree) / "d").rmdir()
    (Path(tree) / "d").symlink_to(tmp_path)
    with pytest.raises(isolation.GitError):
        isolation.folder_in(tree, str(folder), str(folder / "d"))


# ---- 7. pierwsze zlecenie trafia do historii właściwego okna ---------------------------
@pytest.mark.parametrize("module", ["claude", "codex"])
def test_07_first_task_chat_belongs_to_the_window_it_came_from(app, module):
    api_app = app.service.app
    api_app.desktop = None
    row = codex_api.task_create(api_app, {"goal": "zadanie"}, from_chat=True, module=module)
    cid = row["conversation_id"]
    app.finished(row["id"])
    assert app.store.conversation(cid)["module"] == module
    view = app.store.view(module)
    until(lambda: cid in [c["id"] for c in view.conversations()], "rozmowy nie ma na liście")
    assert cid not in [c["id"] for c in app.store.view("codex" if module == "claude" else "claude").conversations()]


# ---- 8. poprzednie próby zostają --------------------------------------------------------
def test_08_a_cancelled_rerun_keeps_the_earlier_report(app):
    cid = app.chats().create_conversation()["id"]
    app.fake.script = outcome(outcome="partial", summary="PIERWSZY-RAPORT")
    task = app.create("praca", conversation_id=cid)
    first = app.finished(task["id"])
    app.tasks.pause(True)
    app.tasks.retry(task["id"])
    app.tasks.cancel(task["id"])
    after = app.finished(task["id"])
    assert after["status"] == "cancelled" and not after["result"]
    past = app.tasks.history(after)
    assert [(p["attempt"], p["status"], p["result"]["summary"]) for p in past] == [(1, "completed", "PIERWSZY-RAPORT")]
    assert past[0]["chat_id"] == first["chat_id"]
    card = next(m for m in app.chats().thread(cid) if m["kind"] == "task")
    assert "PIERWSZY-RAPORT" in card["text"] and "Próba 1" in card["text"]


# ---- 9. pliki i diff tylko z aktualnej próby --------------------------------------------
def test_09_review_and_report_ignore_files_of_a_discarded_attempt(app, tmp_path):
    folder = repo(tmp_path, "proj")
    app.fake.script = making("stary.md", "z pierwszej próby", outcome="partial")
    task = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)})
    app.finished(task["id"])
    assert "stary.md" in app.service.collab.diff_text(task["id"])
    app.fake.script = None
    app.tasks.retry(task["id"], fresh=True)
    done = app.finished(task["id"])
    assert done["attempts"] == 2 and app.service.collab.diff_text(task["id"]) == ""
    assert app.tasks.current_artifacts(done) == [] and app.tasks.artifacts.list(task["id"])  # historia zostaje
    failed, found = bridge_of(app, chat(app))[0]("task_result", task_id=task["id"])
    assert failed or "artifacts" not in found


# ---- 10. odroczony raport nie ginie po błędzie zapisu -----------------------------------
def test_10_deferred_reports_survive_a_failed_write(app):
    delivering(app)
    failing = []
    app.engine.on_report_failed = lambda: setattr(app.tasks, "undelivered", True)
    source = chat(app)
    app.engine._reserved.add(source)
    ids = [app.create(f"praca {n}", conversation_id=source)["id"] for n in range(2)]
    for tid in ids:
        app.finished(tid)
    until(lambda: len(app.engine.reports.get(source, [])) == 2, "raporty nie czekają")

    def crash(ref, kind):
        failing.append(ref)
        raise OSError("dysk")
    app.engine.on_report = crash
    app.engine._reserved.discard(source)
    app.engine._post_reports(source)
    assert len(failing) == 2 and len(app.engine.reports[source]) == 2 and not reports(app, source)
    delivering(app)
    app.engine.loop.call_soon_threadsafe(app.tasks.pump)
    until(lambda: len(reports(app, source)) == 2, "brak ponownej wysyłki")
    assert all(app.db.task(t)["delivered"] for t in ids) and source not in app.engine.reports


# ---- 11. przekazane przez użytkownika nie wraca samo ------------------------------------
def test_11_agent_cannot_restart_work_the_user_moved(app):
    app.cfg.set("codex.workdir", str(app.folder))
    app.cfg.set("tasks.autonomy", "autonomous")
    app.tasks.pause(True)
    source = app.create("praca")
    moved = app.service.collab.handoff(source["id"], "fake")
    assert app.service.collab.handoff(source["id"], "fake", source="claude")["id"] == moved["id"]  # to samo to nie nowa praca
    assert app.db.task(source["id"])["spec"]["cancelled_by"] == "moved"
    again = app.service.collab.handoff(source["id"], "codex", note="jeszcze raz", source="claude")
    same = app.create("praca", source="claude")
    assert (again["status"], same["status"]) == ("approval", "approval")
    app.tasks.retry(source["id"], "claude")
    assert app.db.task(source["id"])["status"] == "approval"


# ---- 12. migracja nie uznaje sukcesu przy innej bazie -----------------------------------
def test_12_settings_pointing_elsewhere_stop_the_migration(old, tmp_path):  # noqa: F811
    paths.private_dir(paths.config_dir())
    settings = paths.config_dir() / "settings.json"
    settings.write_text(json.dumps({"data.dir": str(tmp_path / "inne")}))
    with pytest.raises(migration.MigrationError, match="inny katalog"):
        migration.run()
    assert migration.status().get("state") != "done" and not (paths.default_data_dir() / "history.sqlite3").exists()
    assert json.loads(settings.read_text())["data.dir"] == str(tmp_path / "inne")
    settings.write_text(json.dumps({"appearance.theme": "dark"}))
    assert migration.run()["state"] == "done"


# ---- 13. liczy się raport z końca ostatniej odpowiedzi -----------------------------------
def test_13_the_last_report_wins_whatever_its_shape(app):
    good, bad = report_text(summary="sukces"), report_text(summary="porażka", outcome="failed")
    data = json.loads(bad)
    pretty = json.dumps({k: data[k] for k in reversed(list(data))}, ensure_ascii=False, indent=2)
    for text in (f"{good}\n\n{pretty}", f"{good}\n\n```json\n{pretty}\n```"):
        found = app.tasks._parse(text)
        assert (found["summary"], app.tasks.outcome(found)) == ("porażka", "failed")
    assert app.tasks.outcome(app.tasks._parse(f"{good}\n\nJednak nie udało się tego sprawdzić.")) == "unknown"
    assert app.tasks.outcome(app.tasks._parse(f"{bad}\n\nTeraz:\n{pretty.replace('porażka', 'sukces').replace('failed', 'success')}")) == "success"


def test_13_an_earlier_turn_cannot_answer_for_the_last_one(app):
    async def silent_second_turn(job):
        return Outcome(text=report_text(), final="", finished_turns=2)
    app.fake.script = silent_second_turn
    assert app.finished(app.create("praca")["id"])["outcome"] == "unknown"


# ---- 14. zgoda dotyczy tego, co pokazano --------------------------------------------------
def test_14_changes_after_the_preview_are_shown_again(app):
    project = app.store.save_project({"name": "p", "folder": str(app.folder), "instructions": "REGUŁY"})["id"]
    api_app = app.service.app
    api_app.desktop = None
    spec = {"goal": "drugie", "operation": "read", "kind": "analyze"}
    draft = codex_api.task_preview(api_app, spec, project_id=project)
    app.fake.script = outcome(summary="NOWY-RAPORT")
    app.finished(app.create("pierwsze", project_id=project)["id"])
    with pytest.raises(ValueError, match="od czasu podglądu"):
        codex_api.task_create(api_app, spec, project_id=project, context_seen=draft["context_seen"])
    assert len(app.db.tasks()) == 1
    again = codex_api.task_preview(api_app, spec, project_id=project)
    assert "NOWY-RAPORT" in again["text"]
    codex_api.task_create(api_app, spec, project_id=project, context_seen=again["context_seen"])


def test_14_approval_after_a_change_needs_a_second_look(app):
    app.cfg.set("tasks.autonomy", "manual")
    project = app.store.save_project({"name": "p", "folder": str(app.folder), "instructions": "REGUŁY"})["id"]
    task = app.create("praca", project_id=project, source="claude")
    assert task["status"] == "approval"
    app.store.save_project({"instructions": "NOWE REGUŁY"}, project)
    with pytest.raises(ValueError):
        app.tasks.approve(task["id"])
    waiting = app.db.task(task["id"])
    assert waiting["status"] == "approval" and "NOWE REGUŁY" in waiting["sent"]
    app.tasks.approve(task["id"])
    app.finished(task["id"])


# ---- 15. wyłączone delegowanie to także brak stanu zadań ---------------------------------
def test_15_no_task_status_reaches_the_consultant_when_switched_off(app):
    talker = third(app)
    app.service.app.roles.set("consultant", {"provider": "trzeci"})
    app.engine.app_state = app.service.task_state
    project = app.store.save_project({"name": "p"})["id"]
    app.db.create_task("TAJNE-ZADANIE", {"goal": "x", "operation": "read", "cwd": "", "project": project}, "completed", "user")
    cid = chat(app, project_id=project)
    say(app, cid)
    assert "TAJNE-ZADANIE" in talker.requests[-1].turns[-1].text
    app.cfg.set("codex.delegation", False)
    say(app, cid)
    assert not any("TAJNE-ZADANIE" in turn.text for turn in talker.requests[-1].turns) and app.service.task_state(cid) == ""


# ---- 16. role w zakresie projektu -----------------------------------------------------------
def test_16_swapping_in_a_project_leaves_the_others_alone(app):
    service = app.service.app
    service.adapters.register(FakeAdapter("drugi"))
    service.roles.project_roles = app.store.project_roles
    service.engine.roles = service.roles
    service.emit = lambda *a, **k: None
    one, two = (app.store.save_project({"name": n})["id"] for n in ("jeden", "dwa"))
    service.roles.set("consultant", {"provider": "fake"})
    service.roles.set("worker", {"provider": "codex"})
    services_api.roles_set(service, "consultant", {"provider": "drugi", "effort": "high"}, one)
    services_api.roles_set(service, "worker", {"provider": "fake"}, one)
    before = dict(app.cfg["roles"])
    services_api.roles_swap(service, project_id=one)
    of = lambda project, role: service.roles.entry(role, project)["provider"]
    assert (of(one, "consultant"), of(one, "worker")) == ("fake", "drugi")
    assert dict(app.cfg["roles"]) == before and (of(two, "consultant"), of(two, "worker")) == ("fake", "codex")
    services_api.roles_set(service, "consultant", {"provider": "drugi", "model": "drugi:big", "effort": "high"}, two)
    assert services_api.roles_consultant(service, two) == {"model": "drugi:big", "effort": "high"}
    assert services_api.roles_consultant(service, one)["model"] == "fake:big"


# ---- 17. migawki bez Codexa ---------------------------------------------------------------
def test_17_without_codex_only_the_agents_changes_are_reviewed(app, tmp_path):
    folder = repo(tmp_path, "proj")
    (folder / "moje.txt").write_text("praca użytkownika sprzed odpowiedzi")
    app.cfg.set("codex.enabled", False)
    app.service.app.roles.set("reviewer", {"provider": "fake"})
    project = project_of(app, folder)
    cid = chat(app, project_id=project)
    asked = app.store.add_message(cid, "user", "zmień a.txt")["id"]
    reply = app.store.add_message(cid, "assistant", "gotowe", asked)["id"]
    reviews = app.service.reviews
    reviews.before(cid, reply, str(folder))
    (folder / "a.txt").write_text("zmiana agenta\n")
    reviews.after(reply)
    found = reviews.changes(cid)
    assert [f["path"] for f in found["files"]] == ["a.txt"] and found["separable"] == "full" and "moje.txt" not in found["diff"]


def test_17_codex_with_write_access_is_snapshotted_too(app):
    from agentrelay.providers.base import Request

    chatting = app.service.adapter.provider()
    request = lambda access: Request(model="m", turns=[], system="", access=access)
    assert chatting.tools(request("write")) and not chatting.tools(request("read")) and not chatting.tools(request(""))


# ---- 18. wcześniejsze wyniki projektu nie giną wśród cudzych -------------------------------
def test_18_results_of_a_quiet_project_are_still_found(app, tmp_path):
    one, two = (app.store.save_project({"name": n, "folder": str(app.folder)})["id"] for n in ("jeden", "dwa"))
    app.fake.script = outcome(summary="STARE-USTALENIE")
    app.finished(app.create("dawne", project_id=one)["id"])
    for n in range(80):
        app.db.create_task(f"cudze {n}", {"goal": "x", "operation": "read", "cwd": str(app.folder), "project": two}, "completed", "user")
    app.fake.script = None
    app.finished(app.create("nowe", project_id=one)["id"])
    assert "STARE-USTALENIE" in app.fake.jobs[-1].prompt
