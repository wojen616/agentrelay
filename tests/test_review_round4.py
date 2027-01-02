"""Testy do czwartego code review: numer w nazwie to numer uwagi. Bez płatnych modeli: testowi dostawcy i atrapy programów."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agentrelay.codex import api as codex_api
from agentrelay.codex import isolation
from agentrelay.core import transfer
from agentrelay.providers.base import Request
from agentrelay.services import api as services_api
from fakes import FakeAdapter
from test_codex import codex, env, repo, until  # noqa: F401
from test_review_fixes import app, chat, delivering, messages, reports, third  # noqa: F401
from test_review_round2 import bridge_of, delegating, making, say, threads  # noqa: F401
from test_tasks import outcome, work  # noqa: F401


def rpc(name, app, **args):
    return services_api.METHODS[name][0](app.service.app, **args)


def window(app):
    """Metody interfejsu bez prawdziwego okna."""
    found = app.service.app
    found.desktop = None
    found.emit = lambda *a, **k: None
    return found


def project_of(app, folder, **values):
    return app.store.save_project({"name": folder.name, "folder": str(folder), **values})["id"]


# ---- 1. nieudane pierwsze zlecenie nie zabiera szkicu panelu ----------------------------
def test_01_a_refused_first_task_keeps_the_panel_draft_and_consultation(app):
    window(app)
    panel = app.store.view("codex").create_conversation(None)["id"]
    app.store.bind_consultation("new", panel)
    app.store.save_draft("panel:new", "NIEWYSŁANE", [])
    with pytest.raises(ValueError):
        codex_api.task_create(app.service.app, {"goal": "x", "operation": "read"}, from_chat=True, context_seen="nieaktualne")
    assert app.store.draft("panel:new")["text"] == "NIEWYSŁANE" and app.store.consultation("new") == panel
    row = codex_api.task_create(app.service.app, {"goal": "x", "operation": "read"}, from_chat=True)
    assert app.store.consultation(row["conversation_id"]) == panel  # po sukcesie przechodzą do rozmowy
    assert app.store.draft(f"panel:{row['conversation_id']}")["text"] == "NIEWYSŁANE"


# ---- 2. rozmowy nie da się przenieść w trakcie pracy ------------------------------------
def test_02_a_chat_with_a_running_reply_stays_in_its_project(app, tmp_path):
    window(app)
    one, two = (project_of(app, repo(tmp_path, n)) for n in ("x", "y"))
    cid = chat(app, project_id=one)
    app.engine._reserved.add(cid)
    app.engine.tasks[cid] = None  # tak silnik widzi trwającą odpowiedź
    try:
        assert cid in app.engine.active()
        with pytest.raises(ValueError, match="przenieść"):
            rpc("chat.update", app, id=cid, changes={"project_id": two})
        with pytest.raises(ValueError, match="przenieść"):
            rpc("project.delete", app, id=one)
    finally:
        app.engine.tasks.pop(cid)
        app.engine._reserved.discard(cid)
    rpc("chat.update", app, id=cid, changes={"project_id": two})


def test_02_the_project_of_the_turn_binds_tools_and_markers(app, tmp_path):
    app.cfg.set("tasks.autonomy", "autonomous")
    one, two = (project_of(app, repo(tmp_path, n)) for n in ("x", "y"))
    cid = chat(app, project_id=one)
    call, _ = bridge_of(app, cid)
    app.engine.places[cid] = app.engine.place(cid)
    app.store.update_conversation(cid, {"project_id": two})  # przeniesienie z pominięciem blokady
    failed, found = call("task_delegate", title="t", goal="g", kind="implement", operation="write")
    assert failed and "innego projektu" in found["error"] and call("task_list")[0]
    assert app.service.dispatch_delegated(cid, app.store.conversation(cid), "praca", "zrób", "write")
    assert not app.db.tasks() and "innego projektu" in messages(app, cid)[-1]["text"]


# ---- 3. odcisk obejmuje to, gdzie i jak zadanie ruszy ------------------------------------
@pytest.mark.parametrize("change", ["isolation", "folder", "model"])
def test_03_a_change_of_execution_needs_a_new_preview(app, tmp_path, change):
    window(app)
    project = project_of(app, repo(tmp_path, "proj"))
    spec = {"goal": "zapisz", "operation": "write", "kind": "implement"}
    draft = codex_api.task_preview(app.service.app, spec, project_id=project)
    assert "osobna kopia" in draft["text"] and "proj" in draft["text"] and "Wykonawca: Fake" in draft["text"]
    if change == "isolation":
        app.cfg.set("tasks.isolation", "shared")
    elif change == "folder":
        app.store.save_project({"folder": str(repo(tmp_path, "inny"))}, project)
    else:
        app.service.app.roles.set("worker", {"provider": "fake", "model": "fake:big"})
    with pytest.raises(ValueError, match="od czasu podglądu"):
        codex_api.task_create(app.service.app, spec, project_id=project, context_seen=draft["context_seen"])
    assert not app.db.tasks()


# ---- 4. zmiana modelu nie poszerza dostępu ----------------------------------------------
@pytest.mark.parametrize("mode", ["off", "ask", "full"])
def test_04_switching_the_model_keeps_the_access_level(app, mode):
    window(app)
    app.cfg.set("tools.mode", mode)
    for start, other in (("codex:gpt-fake", "plan:x"), ("plan:x", "codex:gpt-fake")):
        cid = chat(app, model=start)
        before = app.service.level(cid)
        conv = rpc("chat.update", app, id=cid, changes={"model": other})
        assert app.service.level(cid) == before if before == "chat" else app.service.level(cid) in ("chat", before), (start, mode)
        if start.startswith("codex") and mode != "off":
            assert conv["params"]["access"] == "chat"
            chosen = rpc("chat.update", app, id=cid, changes={"params": {**conv["params"], "access": ""}})
            assert chosen["params"]["access"] == "" and app.service.level(cid) == "write"  # własny wybór użytkownika


def test_04_a_new_default_model_does_not_widen_a_running_chat(app):
    window(app)
    app.cfg.set("tools.mode", "full")
    cid = chat(app)
    asked = app.store.add_message(cid, "user", "a")["id"]
    app.store.add_message(cid, "assistant", "b", asked, model="codex:gpt-fake")
    app.engine._hold_access(cid, "plan:x")
    assert app.store.conversation(cid)["params"]["access"] == "chat"
    assert services_api.chat_kept_access(app.service.app, "plan:x", "codex:gpt-fake", "") == "chat"


# ---- 5. przekazanie dziedziczy izolację --------------------------------------------------
def test_05_a_handoff_keeps_the_isolation_of_its_source(app, tmp_path):
    folder = repo(tmp_path, "proj")
    app.tasks.pause(True)
    source = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)})
    app.cfg.set("tasks.isolation", "shared")
    for follower in (app.service.collab.handoff(source["id"], "fake"), app.service.collab.fix(source["id"], "popraw")):
        assert follower["spec"]["isolation"] == "worktree" and follower["status"] == "queued"


# ---- 6. „tylko treść zadania” w oknie Codexa --------------------------------------------
def test_06_the_handover_brief_respects_the_context_policy(app):
    window(app)
    cid = app.store.view("codex").create_conversation(None)["id"]
    app.store.view("codex").add_message(cid, "user", "PRYWATNA-NOTATKA")
    app.cfg.set("tasks.context", "minimal")
    assert codex_api.handover_context(app.service.app, cid) == ""
    task = app.create("praca", conversation_id=None)
    sent = app.tasks.shown({**task, "spec": {**task["spec"], "brief": "PRYWATNA-NOTATKA"}})[0]
    assert "PRYWATNA-NOTATKA" not in sent
    app.cfg.set("tasks.context", "project")
    assert "PRYWATNA-NOTATKA" in codex_api.handover_context(app.service.app, cid)


# ---- 7. okno Codexa nie przejmuje rozmów głównego okna ----------------------------------
def test_07_adopting_a_task_never_opens_the_main_chat(app):
    window(app)
    main = chat(app)
    app.store.add_message(main, "user", "PRYWATNA-NOTATKA")
    task = app.create("praca", conversation_id=main, card=True)
    app.finished(task["id"])
    until(lambda: app.service.work.cards(task["id"]), "brak karty")
    adopted = codex_api.task_adopt(app.service.app, task["id"])
    assert adopted != main and app.store.conversation(adopted)["module"] == "codex"
    assert not any("PRYWATNA-NOTATKA" in m["text"] for m in app.store.view("codex").thread(adopted))
    assert codex_api.task_adopt(app.service.app, task["id"]) == adopted
    for name, args in (("codex.chat.open", {"id": main}), ("codex.chat.send", {"id": main, "text": "x", "attachments": []}),
                       ("chat.open", {"id": adopted})):
        with pytest.raises(ValueError, match="drugiego okna"):
            rpc(name, app, **args)


# ---- 8. cofnięta zgoda działa w trwającej sesji narzędzi ---------------------------------
def test_08_revoked_delegation_stops_a_live_bridge(app):
    call, _ = bridge_of(app, chat(app))
    assert not call("task_list")[0]
    app.cfg.set("codex.delegation", False)
    for name, args in (("task_list", {}), ("task_delegate", {"title": "t", "goal": "g", "kind": "analyze", "operation": "read"})):
        failed, found = call(name, **args)
        assert failed and "wyłączone" in found["error"]
    assert not app.db.tasks()


def test_08_consent_given_after_the_revocation_is_not_used(app):
    cid = chat(app)

    async def ask(tool, detail, always=None):
        app.cfg.set("codex.delegation", False)
        return True
    bridge = app.service.claude_tools(cid, ask)
    reply = app.engine.submit(bridge.call("task_list", {"scope": "all"})).result(15)
    assert reply["isError"]


# ---- 9. wykonawca dostaje to, co zatwierdzono ---------------------------------------------
def test_09_an_approved_task_runs_with_the_approved_text(app):
    window(app)
    project = app.store.save_project({"name": "p", "folder": str(app.folder), "instructions": "REGUŁY"})["id"]
    app.fake.script = outcome(summary="PÓŹNIEJSZY-RAPORT")
    app.tasks.pause(True)
    spec = {"goal": "drugie", "operation": "read", "kind": "analyze"}
    draft = codex_api.task_preview(app.service.app, spec, project_id=project)
    task = codex_api.task_create(app.service.app, spec, project_id=project, context_seen=draft["context_seen"])
    app.store.save_project({"instructions": "NOWE REGUŁY"}, project)
    app.db.create_task("obce", {"goal": "x", "operation": "read", "cwd": str(app.folder), "project": project}, "completed", "user")
    app.tasks.pause(False)
    done = app.finished(task["id"])
    sent = app.fake.jobs[-1].prompt
    assert "REGUŁY" in sent and "NOWE REGUŁY" not in sent and done["spec"]["context_changed"]


def test_09_dependency_results_still_arrive(app):
    app.fake.script = outcome(summary="WYNIK-ZALEŻNOŚCI")
    app.tasks.pause(True)
    first = app.create("pierwsze")
    second = app.tasks.create("drugie", {"goal": "drugie", "cwd": str(app.folder), "depends": [first["id"]]})
    app.tasks.pause(False)
    app.finished(second["id"])
    assert "WYNIK-ZALEŻNOŚCI" in app.fake.jobs[-1].prompt


# ---- 10. raport każdej próby ---------------------------------------------------------------
def test_10_reports_of_two_attempts_wait_and_survive_a_restart(app):
    delivering(app)
    source = chat(app)
    app.engine._reserved.add(source)
    app.fake.script = outcome(outcome="partial", summary="PIERWSZY")
    task = app.create("praca", conversation_id=source)
    app.finished(task["id"])
    until(lambda: app.engine.reports.get(source), "brak raportu")
    app.fake.script = outcome(summary="DRUGI")
    app.tasks.retry(task["id"])
    app.finished(task["id"])
    until(lambda: len(app.engine.reports.get(source, [])) == 2, "pierwszy raport przepadł")
    app.engine.reports.clear()  # restart: pamięć procesu znika
    app.engine._reserved.discard(source)
    app.service.deliver_missed()
    texts = [m["text"] for m in reports(app, source)]
    assert len(texts) == 2 and "PIERWSZY" in texts[0] and "DRUGI" in texts[1]
    assert not app.store._all("SELECT 1 FROM outbox") and app.db.task(task["id"])["delivered"]


# ---- 11. nowa próba nie pokazuje sesji poprzedniej -----------------------------------------
@pytest.mark.parametrize("how", ["cancel", "broken_folder"])
def test_11_a_rerun_shows_nothing_of_the_previous_session(app, how):
    window(app)
    app.fake.script = outcome(outcome="partial")
    task = app.create("praca")
    first = app.finished(task["id"])
    assert codex_api.task(app.service.app, task["id"])["output"]
    if how == "cancel":
        app.tasks.pause(True)
        app.tasks.retry(task["id"])
        app.tasks.cancel(task["id"])
    else:
        app.tasks._prepare = lambda tid: (_ for _ in ()).throw(OSError("brak miejsca"))
        app.tasks.retry(task["id"])
    app.finished(task["id"])
    shown = codex_api.task(app.service.app, task["id"])
    assert not shown["output"] and not shown["chat_id"] and not shown["can_open"] and not shown["tokens"]
    assert app.tasks.history(app.db.task(task["id"]))[-1]["chat_id"] == first["chat_id"]


# ---- 14. nakładające się katalogi ------------------------------------------------------------
def test_14_shared_writes_in_nested_folders_wait_for_each_other(app, tmp_path):
    folder = repo(tmp_path, "proj")
    (folder / "sub").mkdir()
    (folder / "obok").mkdir()
    spec = lambda where, files=(): {"operation": "write", "cwd": str(where), "files": list(files)}
    running = app.db.create_task("t", {**spec(folder), "goal": "g"}, "running", "user")["id"]
    app.tasks.running[running] = None
    try:
        assert app.tasks._reserved_by_other(spec(folder / "sub"))
        app.db.update_task(running, spec={**spec(folder / "sub"), "goal": "g"})
        assert app.tasks._reserved_by_other(spec(folder))
        assert not app.tasks._reserved_by_other(spec(folder / "obok"))
        assert app.tasks._reserved_by_other(spec(folder, ["sub/plik"]))
        assert not app.tasks._reserved_by_other(spec(folder, ["obok/"]))
    finally:
        app.tasks.running.pop(running)


# ---- 15. kopia do Testu nie zostawia obiektów w repozytorium -------------------------------
def objects(folder):
    found = subprocess.run(["git", "-C", folder, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)"],
                           capture_output=True, text=True, check=True).stdout
    return set(found.split())


def test_15_test_copies_never_write_into_the_users_object_store(app, tmp_path):
    folder = repo(tmp_path, "proj")
    (folder / "sekret.env").write_text("HASŁO-NIE-DO-GITA\n")
    (folder / "a.txt").write_text("niezatwierdzone\n")
    before = objects(folder)
    seen = []

    async def look(job):
        seen.append((Path(job.cwd) / "sekret.env").read_text())
        return await outcome()(job)
    app.cfg.set("tasks.isolation", "shared")
    app.fake.script = look
    task = app.tasks.create("testy", {"goal": "testy", "operation": "test", "cwd": str(folder)})
    assert app.finished(task["id"])["status"] == "completed" and seen == ["HASŁO-NIE-DO-GITA\n"]
    inside, original, copy = app.service.adapter.provider()._copy(str(folder))
    assert (Path(inside) / "sekret.env").exists()
    assert objects(folder) == before
    isolation.remove(*copy)
    assert not Path(copy[1]).exists()


# ---- 16. stary plik to nie rezultat ----------------------------------------------------------
def test_16_an_untouched_file_of_the_checkout_is_not_an_artifact(app, tmp_path):
    folder = repo(tmp_path, "proj")
    (folder / "logo.png").write_bytes(b"\x89PNG stary obraz")
    for command in (["add", "-A"], ["commit", "-qm", "logo"]):
        isolation.git(folder, "-c", "user.email=t@t", "-c", "user.name=t", *command)

    async def claim(job):
        (Path(job.cwd) / "nowy.md").write_text("raport")
        return await outcome(artifacts=["logo.png", "nowy.md"])(job)
    app.fake.script = claim
    task = app.tasks.create("obraz", {"goal": "obraz", "operation": "write", "cwd": str(folder)})
    app.finished(task["id"])
    assert sorted(a["name"] for a in app.tasks.artifacts.list(task["id"]) if a["kind"] != "diff") == ["nowy.md"]


# ---- 17. przywrócona kopia niczego sama nie uruchamia -----------------------------------------
def test_17_restored_queue_waits_for_the_user(app, tmp_path):
    app.tasks.paused = True
    ids = [app.db.create_task(name, {"goal": "g", "operation": "read", "cwd": ""}, status, "user")["id"]
           for name, status in (("w kolejce", "queued"), ("na limit", "rate_limited"))]
    target = tmp_path / "kopia.zip"
    transfer.backup(app.store, app.media, target)
    staged = tmp_path / "rozpakowane"
    staged.mkdir()
    transfer.unpack_backup(target, staged)
    import sqlite3
    rows = sqlite3.connect(staged / "history.sqlite3").execute("SELECT id,status,stage FROM tasks ORDER BY created_at").fetchall()
    assert rows == [(tid, "paused", "restored") for tid in ids]
    assert [app.db.task(t)["status"] for t in ids] == ["queued", "rate_limited"]  # bieżące dane bez zmian


# ---- 18. po błędzie ten sam wybór folderu działa dalej -----------------------------------------
def test_18_the_chosen_folder_survives_a_refused_task(app):
    from agentrelay.desktop.desktop import Desktop

    desktop = window(app)
    picker = Desktop.__new__(Desktop)
    picker._tokens = {}
    desktop.desktop = picker
    token = picker._token([str(app.folder)])
    spec = {"goal": "x", "operation": "read", "kind": "analyze"}
    with pytest.raises(ValueError, match="od czasu podglądu"):
        codex_api.task_create(desktop, spec, folder=token, context_seen="nieaktualne")
    seen = codex_api.task_preview(desktop, spec, folder=token)["context_seen"]
    codex_api.task_create(desktop, spec, folder=token, context_seen=seen)
    assert token not in picker._tokens


# ---- 13. recenzent nie ocenia samego siebie -----------------------------------------------------
def test_13_the_reviewer_differs_from_the_author(app):
    reviews = app.service.reviews
    app.service.app.adapters.register(FakeAdapter("claude"))
    app.cfg.set("codex.enabled", True)
    cid = chat(app)
    asked = app.store.add_message(cid, "user", "zmień")["id"]
    reply = app.store.add_message(cid, "assistant", "AUTOR-CODEX zrobił", asked, model="codex:gpt-fake",
                                  thinking="⚙ `Edit: /x/a.txt`")["id"]
    assert reviews.author_of(cid, reply) == "codex" and reviews.reviewer(None, "codex")[0].id != "codex"
    assert reviews.reviewer(None, "claude")[0].id == "codex"
    prompt = reviews.prompt(cid, {"id": "r", "message_id": reply, "conversation_id": cid}, reviews.changes(cid))
    assert "pracy asystenta Codex" in prompt and "pracy od Codex" in prompt and "Claude" not in prompt


def test_13_claude_reviews_what_codex_wrote(app):
    app.service.app.adapters.register(claude := FakeAdapter("claude"))
    app.fake.ready = False
    app.cfg.set("tools.folder", str(app.folder))
    cid = chat(app)
    asked = app.store.add_message(cid, "user", "zmień")["id"]
    reply = app.store.add_message(cid, "assistant", "zrobione", asked, model="codex:gpt-fake", thinking="⚙ `Edit: /x/a.txt`")["id"]
    app.service.reviews.start(cid, reply)
    job = until(lambda: claude.jobs and claude.jobs[-1], "review nie ruszył u Claude")
    assert "pracy asystenta Codex" in job.prompt and job.mode == "read"
