"""Testy do piątego code review: numer w nazwie to numer uwagi. Bez płatnych modeli: testowi dostawcy i atrapy programów."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentrelay.codex import api as codex_api
from agentrelay.app import App
from agentrelay.codex import isolation
from agentrelay.codex.bridge import Bridge
from agentrelay.core import db, transfer
from agentrelay.providers.adapter import Status
from agentrelay.tasks import api as tasks_api
from agentrelay.tasks.artifacts import COPY_LIMIT  # noqa: F401
from fakes import FakeAdapter
from test_codex import codex, env, repo, until  # noqa: F401
from test_review_fixes import app, chat, delivering, messages, reports  # noqa: F401
from test_review_round2 import delegating, making, say, threads  # noqa: F401
from test_review_round4 import project_of, rpc, window
from test_tasks import outcome, work  # noqa: F401


# ---- 1. zmiana roli nie poszerza dostępu, także przed pierwszą odpowiedzią ---------------------
@pytest.mark.parametrize("project", [False, True])
def test_01_a_role_change_keeps_the_access_of_an_empty_chat(app, tmp_path, project):
    window(app)
    found = app.service.app
    found.adapters.register(FakeAdapter("claude"))
    app.cfg.set("tools.mode", "full")
    app.engine.provider_id = lambda model: "codex" if model.startswith("codex:") else "plan"
    pid = project_of(app, repo(tmp_path, "proj")) if project else None
    found.roles.project_roles = app.store.project_roles  # jak w aplikacji
    rpc("roles.set", app, role="consultant", values={"provider": "codex"}, project_id=pid)
    cid = chat(app, project_id=pid)
    assert app.service.level(cid) == "chat"
    done = rpc("roles.set", app, role="consultant", values={"provider": "claude"}, project_id=pid, chat=cid, follow=True)
    conv = app.store.conversation(cid)
    assert conv["model"] and not conv["model"].startswith("codex:") and conv["params"]["access"] == "chat"
    assert app.service.level(cid) == "chat" and done["held"][pid or ""] == "chat"


def test_01_a_swap_keeps_the_access_too(app):
    window(app)
    app.service.app.adapters.register(FakeAdapter("claude"))
    app.cfg.set("tools.mode", "ask")
    app.engine.provider_id = lambda model: "codex" if model.startswith("codex:") else "plan"
    rpc("roles.set", app, role="consultant", values={"provider": "codex"})
    rpc("roles.set", app, role="worker", values={"provider": "claude"})
    opened, other = chat(app), chat(app)
    rpc("roles.swap", app, chat=opened, follow=True)
    assert [app.store.conversation(c)["params"]["access"] for c in (opened, other)] == ["chat", "chat"]


# ---- 2. spóźnione kliknięcie niczego nie zatwierdza ----------------------------------------------
def test_02_a_repeated_start_approval_cannot_answer_the_next_question(app):
    app.cfg.set("tasks.autonomy", "manual")
    answers = []

    async def work(job):
        answers.append(await job.approve("codex_command", "rm -rf /"))
        return await outcome()(job)
    app.fake.script = work
    task = app.tasks.create("a", {"goal": "a", "cwd": str(app.folder)}, "agent")
    first = task["spec"]["ask_id"]
    app.tasks.approve(task["id"], ask=first)
    ask = until(lambda: app.tasks.asks.get(task["id"]), "brak pytania")[0]
    for stale in (first, ""):
        app.tasks.approve(task["id"], everything=True, ask=stale)
        app.tasks.reject(task["id"], ask=stale)
    assert not answers and app.tasks.asks[task["id"]][0]["id"] == ask["id"] and not app.tasks.has_full(task["id"])
    app.tasks.approve(task["id"], ask=ask["id"])
    assert app.finished(task["id"])["status"] == "completed" and answers == [True]


def test_02_every_request_gets_its_own_number(app):
    window(app)
    app.cfg.set("tasks.autonomy", "manual")
    app.fake.script = outcome(outcome="partial")
    task = app.tasks.create("a", {"goal": "a", "cwd": str(app.folder)}, "agent")
    first = codex_api.task(app.service.app, task["id"])["ask_id"]
    codex_api.task_approve(app.service.app, task["id"], ask=first)
    app.finished(task["id"])
    app.tasks.retry(task["id"], source="agent")
    second = app.db.task(task["id"])["spec"]["ask_id"]
    assert second != first
    codex_api.task_approve(app.service.app, task["id"], ask=first)
    assert app.db.task(task["id"])["status"] == "approval"


# ---- 3. rozmowa czeka z przeniesieniem na swoje zadania -----------------------------------------
def test_03_a_chat_with_a_background_task_stays_in_its_project(app, tmp_path):
    window(app)
    one, two = (project_of(app, repo(tmp_path, n)) for n in ("x", "y"))
    cid = chat(app, project_id=one)
    app.tasks.pause(True)
    task = app.tasks.create("praca", {"goal": "g", "operation": "read", "cwd": str(tmp_path / "x")}, conversation_id=cid, project_id=one)
    with pytest.raises(ValueError, match="zadanie w tle"):
        rpc("chat.update", app, id=cid, changes={"project_id": two})
    with pytest.raises(ValueError, match="zadanie w tle"):
        rpc("project.delete", app, id=one)
    app.tasks.cancel(task["id"])
    rpc("chat.update", app, id=cid, changes={"project_id": two})


def test_03_a_result_never_lands_in_a_chat_of_another_project(app, tmp_path):
    delivering(app)
    one, two = (project_of(app, repo(tmp_path, n)) for n in ("x", "y"))
    cid = chat(app, project_id=one)
    app.fake.script = outcome(summary="TAJNE-Z-X")
    app.tasks.pause(True)
    task = app.tasks.create("praca", {"goal": "g", "operation": "read", "cwd": str(tmp_path / "x")}, conversation_id=cid,
                            project_id=one, card=True)
    app.store.update_conversation(cid, {"project_id": two})  # przeniesienie z pominięciem blokady
    app.tasks.pause(False)
    app.finished(task["id"])
    until(lambda: any("innego projektu" in m["text"] for m in messages(app, cid)), "brak informacji w rozmowie")
    assert not any("TAJNE-Z-X" in m["text"] for m in messages(app, cid))


def test_03_earlier_trees_are_taken_only_within_the_project(app, tmp_path):
    folder = str(repo(tmp_path, "x"))
    old = app.db.create_task("stare", {"goal": "g", "operation": "write", "cwd": folder, "project": "A", "chat": "c"}, "completed", "user",
                             repo=folder)
    assert [t["id"] for t in app.db.related("nowe", folder, "c", None, "A")] == [old["id"]]
    assert not app.db.related("nowe", folder, "c", old["id"], "B")


# ---- 4. zwykły wątek też nie dostaje więcej niż tura ---------------------------------------------
def test_04_a_delegated_thread_keeps_the_limit_of_its_turn(app, tmp_path):
    window(app)
    app.cfg.set("tools.mode", "full")
    app.cfg.set("tasks.delegated", "threads")
    app.engine.provider_id = lambda model: "plan"
    cid = chat(app, params={"access": "write"})
    sent = []
    app.engine.send = lambda thread, body, attachments: sent.append(thread)
    app.engine._delegate(cid, app.store.add_message(cid, "user", "a")["id"], [("t", "zrób", "chat")])
    assert app.store.conversation(sent[0])["params"]["access"] == "chat"


def test_04_a_changed_folder_stops_the_thread_too(app, tmp_path):
    window(app)
    app.cfg.set("tasks.delegated", "threads")
    project = project_of(app, repo(tmp_path, "x"))
    cid = chat(app, project_id=project)
    app.engine.places[cid] = app.engine.place(cid)
    app.store.save_project({"folder": str(repo(tmp_path, "inny"))}, project)
    mid = app.store.add_message(cid, "user", "a")["id"]
    app.engine._delegate(cid, mid, [("t", "zrób", "chat")])
    assert not app.store.threads(cid) and "innego projektu" in messages(app, cid)[-1]["text"]


# ---- 5. starsze zadanie nie traci izolacji przy przekazaniu ---------------------------------------
@pytest.mark.parametrize("stored", [None, "shared"])
def test_05_a_handoff_of_an_old_task_keeps_the_copy(app, tmp_path, stored):
    folder = repo(tmp_path, "proj")
    app.fake.script = making("nowy.txt", "zmiana", outcome="partial")
    source = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)})
    done = app.finished(source["id"])
    assert done["integration"] == "pending" and done["worktree"]
    spec = {k: v for k, v in done["spec"].items() if k != "isolation"}
    app.db.update_task(source["id"], spec={**spec, **({"isolation": stored} if stored else {})})
    app.cfg.set("tasks.isolation", "shared")
    app.tasks.pause(True)
    follower = app.service.collab.handoff(source["id"], "fake")
    assert follower["spec"]["isolation"] == "worktree"


def test_05_the_migration_marks_old_tasks_as_isolated(tmp_path, monkeypatch):
    from agentrelay.core.store import Store
    every = db.MIGRATIONS
    monkeypatch.setattr(db, "MIGRATIONS", every[:21])  # schemat sprzed dodania spec.isolation
    old = Store(tmp_path)
    with old.tx() as con:
        con.execute("INSERT INTO tasks(id,title,spec,status,source,priority,created_at) VALUES('t','t',?,'completed','user',0,1)",
                    (json.dumps({"goal": "g", "operation": "write"}),))
    old.close()
    monkeypatch.setattr(db, "MIGRATIONS", every)
    new = Store(tmp_path)
    assert json.loads(new._one("SELECT spec FROM tasks")["spec"])["isolation"] == "worktree"


# ---- 6. podgląd, odcisk i zamrożona treść z jednego odczytu ----------------------------------------
@pytest.mark.parametrize("stage", ["create", "approve"])
def test_06_a_change_between_the_check_and_the_save_cannot_slip_in(app, stage):
    window(app)
    project = app.store.save_project({"name": "p", "folder": str(app.folder), "instructions": "REGUŁY"})["id"]
    if stage == "approve":
        app.cfg.set("tasks.autonomy", "manual")
    spec = {"goal": "g", "operation": "read", "kind": "analyze", "cwd": str(app.folder)}
    draft = app.tasks.draft("t", spec, project, None, "worker", "", "")
    app.tasks.pause(True)
    real = app.tasks.snapshot

    def racing(task, frozen=None):
        found = real(task, frozen)
        app.store.save_project({"instructions": "PODMIENIONE"}, project)  # tuż po odczycie
        return found
    if stage == "create":
        app.tasks.snapshot = racing
        task = app.tasks.create("t", spec, project_id=project, context_seen=draft["context_seen"])
    else:
        task = app.tasks.create("t", spec, "agent", project_id=project)
        app.tasks.snapshot = racing
        app.tasks.approve(task["id"], ask=task["spec"]["ask_id"], context_seen=draft["context_seen"])
    app.tasks.snapshot = real
    app.tasks.pause(False)
    app.finished(task["id"])
    sent = app.fake.jobs[-1].prompt
    assert "REGUŁY" in sent and "PODMIENIONE" not in sent


# ---- 7. przywrócona baza nie kasuje nowszych plików -------------------------------------------------
def test_07_a_rerun_after_a_restore_keeps_newer_artifacts(app, tmp_path):
    app.cfg.set("tasks.isolation", "shared")
    app.fake.script = making("raport.txt", "pierwsza", outcome="partial")
    task = app.create("raport", "write")
    app.finished(task["id"])
    kept = [Path(a["file"]) for a in app.tasks.artifacts.list(task["id"])]
    backup = tmp_path / "kopia.zip"
    app.fake.script = making("raport.txt", "druga", outcome="partial")
    transfer.backup(app.store, app.media, backup)
    app.tasks.retry(task["id"])
    app.finished(task["id"])
    newer = [Path(a["file"]) for a in app.tasks.artifacts.list(task["id"], 2)]
    # Przywrócenie kopii: baza nie wie o drugiej próbie i jej numer wróci.
    with app.store.tx() as con:
        con.execute("DELETE FROM artifacts WHERE attempt=2")
        con.execute("DELETE FROM task_attempts WHERE attempt=2")
    app.db.update_task(task["id"], attempts=1)
    app.tasks.artifacts._made.clear()
    app.fake.script = outcome(outcome="partial")
    app.tasks.retry(task["id"])
    app.finished(task["id"])
    assert newer and all(p.is_file() for p in kept + newer) and newer[0].read_text() == "druga"


# ---- 8. skrót z formularza słucha polityki -----------------------------------------------------------
def test_08_a_brief_from_the_details_form_is_dropped_under_the_minimal_policy(app):
    window(app)
    app.tasks.pause(True)
    spec = {"goal": "g", "operation": "read", "kind": "analyze", "context": "WPISANE", "brief": "PRYWATNA-HISTORIA"}
    task = codex_api.task_create(app.service.app, spec)
    app.cfg.set("tasks.context", "minimal")
    app.tasks.pause(False)
    app.finished(task["id"])
    sent = app.fake.jobs[-1].prompt
    assert "WPISANE" in sent and "PRYWATNA-HISTORIA" not in sent


# ---- 9. skrót tylko rozmów okna Codexa ----------------------------------------------------------------
def test_09_the_handover_rpc_never_reads_the_main_chat(app):
    window(app)
    main = chat(app)
    app.store.add_message(main, "user", "PRYWATNA-NOTATKA")
    with pytest.raises(ValueError, match="drugiego okna"):
        codex_api.handover_context(app.service.app, main)


# ---- 10. zmiana wykonawcy nie podmienia instrukcji ------------------------------------------------------
@pytest.mark.parametrize("how", ["reassign", "fallback"])
def test_10_a_new_executor_gets_the_approved_instructions(app, how):
    other = FakeAdapter("drugi")
    app.service.app.adapters.register(other)
    app.service.app.roles.set("worker", {"provider": "fake", "instructions": "ZATWIERDZONE"})
    app.tasks.pause(True)
    task = app.create("praca")
    app.service.app.roles.set("worker", {"provider": "fake", "instructions": "PÓŹNIEJSZE"})
    if how == "reassign":
        app.tasks.reassign(task["id"], "drugi")
    else:
        app.cfg.set("tasks.fallback", "drugi")
        assert app.tasks._fallback(app.db.task(task["id"]))
    app.tasks.pause(False)
    app.finished(task["id"])
    job = other.jobs[-1]
    assert job.instructions_text == "ZATWIERDZONE" and "PÓŹNIEJSZE" not in job.prompt


# ---- 11. model i wysiłek znane już w podglądzie -------------------------------------------------------
def test_11_the_default_model_is_part_of_the_approved_order(app):
    window(app)
    app.service.app.roles.set("worker", {"provider": "codex"})
    app.cfg.set("codex.model", "gpt-pierwszy")
    app.cfg.set("codex.effort", "low")
    spec = {"goal": "g", "operation": "read", "kind": "analyze"}
    draft = app.tasks.draft("t", spec, None, None, "worker", "", "")
    assert "gpt-pierwszy · low" in draft["text"]
    app.cfg.set("codex.model", "gpt-drugi")
    with pytest.raises(ValueError, match="od czasu podglądu"):
        app.tasks.create("t", spec, context_seen=draft["context_seen"])
    app.cfg.set("codex.model", "gpt-pierwszy")
    with pytest.raises(ValueError, match="od czasu podglądu"):
        app.tasks.create("inny tytuł", spec, context_seen=draft["context_seen"])
    app.tasks.pause(True)
    task = app.tasks.create("t", spec, context_seen=draft["context_seen"])
    assert (task["model"], task["effort"]) == ("gpt-pierwszy", "low") and task["spec"]["model"] == "gpt-pierwszy"


# ---- 12. karta w drugim oknie nie zamyka dostarczenia ---------------------------------------------------
def test_12_a_card_elsewhere_does_not_count_as_delivered(app):
    delivering(app)
    window_chat = chat(app)
    app.engine._reserved.add(window_chat)
    app.fake.script = outcome(summary="WYNIK")
    task = app.create("praca", conversation_id=window_chat)
    app.finished(task["id"])
    until(lambda: app.engine.reports.get(window_chat), "brak raportu")
    other = app.service.work.adopt(task["id"])
    assert app.service.work.has_card(other, task["id"]) and not app.db.task(task["id"])["delivered"]
    app.engine.reports.clear()  # restart
    with app.store.tx() as con:
        con.execute("DELETE FROM outbox")
    app.engine._reserved.discard(window_chat)
    app.service.work.recover()
    assert not app.db.task(task["id"])["delivered"]
    app.service.deliver_missed()
    assert any("WYNIK" in m["text"] for m in reports(app, window_chat)) and app.db.task(task["id"])["delivered"]


# ---- 13. pierwsze zadanie ze „Szczegółów” należy do rozmowy ------------------------------------------------
def test_13_the_first_task_of_a_codex_chat_is_found_by_the_next_one(app, tmp_path):
    window(app)
    folder = repo(tmp_path, "proj")
    app.cfg.set("codex.workdir", str(folder))
    app.fake.script = making("pierwszy.txt", "x", outcome="partial")
    spec = {"goal": "pierwsze", "operation": "write", "kind": "implement"}
    first = codex_api.task_create(app.service.app, spec, from_chat=True, module="codex")
    app.finished(first["id"])
    assert app.db.task(first["id"])["spec"]["chat"] == first["conversation_id"]
    second = codex_api.task_create(app.service.app, {**spec, "goal": "drugie"}, from_chat=True, source_chat=first["conversation_id"],
                                   module="codex")
    app.finished(second["id"])
    assert app.db.task(first["id"])["integration"] == "continued"
    assert (Path(app.db.task(second["id"])["worktree"]) / "pierwszy.txt").is_file()


# ---- 14. przecinające się wzorce --------------------------------------------------------------------------------
@pytest.mark.parametrize("a,b,expected", [
    ("src/*.py", "src/main.*", True), ("src/*.py", "src/main.py", True), ("src/*.py", "src", True), ("src/*", "src/sub/x", True),
    ("*.py", "docs/a.py", True), ("src/te?t.py", "src/test.py", True), ("src/*.py", "docs/*.py", False), ("src/*.py", "src/*.md", False),
    ("src/*.py", "docs", False), ("src/a.py", "src/b.py", False),
])
def test_14_overlapping_patterns(a, b, expected):
    assert isolation.overlaps([a], [b]) is expected and isolation.overlaps([b], [a]) is expected


# ---- 15. nieudane przekazanie niczego nie zatrzymuje --------------------------------------------------------------
def test_15_a_failed_handoff_leaves_the_source_running(app):
    app.service.app.adapters.register(FakeAdapter("zepsuty", ready=False))
    app.tasks.pause(True)
    task = app.create("praca")
    with pytest.raises(ValueError):
        app.service.collab.handoff(task["id"], "zepsuty")
    assert app.db.task(task["id"])["status"] == "queued" and len(app.db.tasks()) == 1


# ---- 16. stary plik w folderze użytkownika to nie rezultat ------------------------------------------------------
@pytest.mark.parametrize("operation", ["read", "write"])
def test_16_an_untouched_file_of_the_folder_is_not_an_artifact(app, operation):
    app.cfg.set("tasks.isolation", "shared")
    (app.folder / "stary.png").write_bytes(b"\x89PNG od dawna")  # świeża data, ale sprzed próby

    async def claim(job):
        (Path(job.cwd) / "nowy.md").write_text("raport")  # przy odczycie to ślad cudzego procesu
        return await outcome(artifacts=["stary.png", "nowy.md"])(job)
    app.fake.script = claim
    task = app.create("obraz", operation)
    app.finished(task["id"])
    assert [a["name"] for a in app.tasks.artifacts.list(task["id"])] == (["nowy.md"] if operation == "write" else [])


# ---- 17. prawdziwi wykonawcy i zlecający ---------------------------------------------------------------------
def test_17_a_task_knows_who_delegated_it(app):
    window(app)
    app.tasks.pause(True)
    cid = chat(app)
    asked = app.store.add_message(cid, "user", "a")["id"]
    app.store.add_message(cid, "assistant", "b", asked, model="codex:gpt-fake")
    task = app.tasks.create("t", {"goal": "g", "operation": "read"}, "claude", conversation_id=cid, limit="chat")
    row = codex_api.task(app.service.app, task["id"])
    assert (row["initiator"], row["provider"]) == ("codex", "fake")
    assert tasks_api.listing(app.service.app, "all")["tasks"][0]["initiator"] == "codex"


# ---- 18. PDF dla wykonawcy, który go czyta ------------------------------------------------------------------
def test_18_a_pdf_goes_to_an_executor_that_reads_it(app, tmp_path):
    window(app)
    source = tmp_path / "a.pdf"
    source.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF")
    pdf = app.media.add_file(source)["id"]
    spec = {"goal": "g", "operation": "read", "kind": "analyze", "attachments": [pdf]}
    for call in (lambda: codex_api.task_preview(app.service.app, spec), lambda: codex_api.task_create(app.service.app, spec)):
        with pytest.raises(ValueError, match="PDF"):
            call()
    able = app.fake.capabilities()
    able.pdf = True
    app.fake.capabilities = lambda: able
    assert "a.pdf" in codex_api.task_preview(app.service.app, spec)["text"]
    app.tasks.pause(True)
    assert codex_api.task_create(app.service.app, spec)["status"] == "queued"


# ---- 19. autor każdej wiadomości ------------------------------------------------------------------------------
def test_19_the_review_names_the_author_of_every_message(app):
    reviews = app.service.reviews
    app.service.app.adapters.register(FakeAdapter("claude"))
    cid = chat(app)
    reply = None
    for number, model in enumerate(("claude-opus", "codex:gpt-fake", "claude-opus"), 1):
        asked = app.store.add_message(cid, "user", f"krok {number}", reply)["id"]
        reply = app.store.add_message(cid, "assistant", f"ODPOWIEDŹ-{number}", asked, model=model, thinking=f"⚙ `Edit: /x/{number}.txt`")["id"]
    card = app.store.add_message(cid, "assistant", "RAPORT-WORKERA", reply, kind="task", ref="x")["id"]
    asked = app.store.add_message(cid, "user", "sprawdź", card)["id"]
    last = app.store.add_message(cid, "assistant", "ODPOWIEDŹ-4", asked, model="claude-opus")["id"]
    prompt = reviews.prompt(cid, {"id": "r", "message_id": last, "conversation_id": cid}, reviews.changes(cid))
    assert "**Claude:** ODPOWIEDŹ-1" in prompt and "**Codex:** ODPOWIEDŹ-2" in prompt and "**Claude:** ODPOWIEDŹ-3" in prompt
    assert "**Wynik Workera:** RAPORT-WORKERA" in prompt
    assert "- [Claude] Edit: /x/1.txt" in prompt and "- [Codex] Edit: /x/2.txt" in prompt


# ---- 20. ten sam kontekst po przejściu przez bazę -----------------------------------------------------------------
def test_20_unchanged_earlier_results_are_not_reported_as_changed(app):
    window(app)
    project = app.store.save_project({"name": "p", "folder": str(app.folder)})["id"]
    app.db.create_task("wcześniejsze", {"goal": "x", "operation": "read", "cwd": str(app.folder), "project": project}, "completed",
                       "user", result={"summary": "WCZEŚNIEJ"})
    task = app.tasks.create("t", {"goal": "g", "operation": "read", "cwd": str(app.folder)}, project_id=project)
    done = app.finished(task["id"])
    assert "WCZEŚNIEJ" in app.fake.jobs[-1].prompt and not done["spec"].get("context_changed")


# ---- 21. przekazanie mówi, co przejmie --------------------------------------------------------------------------
def test_21_the_handoff_preview_names_what_is_taken_over(app, tmp_path):
    window(app)
    folder = repo(tmp_path, "proj")
    app.fake.script = making("nowy.txt", "zmiana", outcome="partial")
    source = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)})
    app.finished(source["id"])
    plan = tasks_api.tasks_handoff_preview(app.service.app, source["id"], "fake")
    assert (plan["provider"], plan["operation"], plan["isolation"], plan["files"], plan["count"]) == \
        ("Fake", "write", "worktree", ["nowy.txt"], 1)
    assert app.db.task(source["id"])["integration"] == "pending" and len(app.db.tasks()) == 1


# ---- szóste review: wykrycie dostawcy nie poszerza dostępu ------------------------------------------------------
def detected(app, **claude):
    """Konsultant na „Auto”: Claude jeszcze niezalogowany, więc rozmawia Codex. Zwraca (aplikacja, atrapa Claude)."""
    window(app)
    found = app.service.app
    found.current = None
    adapter = FakeAdapter("claude", ready=False)
    found.adapters.register(adapter)
    app.cfg.set("tools.mode", "full")
    app.engine.provider_id = lambda model: "codex" if model.startswith("codex:") else "plan"
    return found, adapter


def models_event(app, found):
    """Prawdziwy `App.emit`: tak aplikacja reaguje na wykrycie dostawców i odświeżenie planu."""
    sent = []
    stub = SimpleNamespace(_event=SimpleNamespace(emit=lambda name, payload, role: sent.append((name, payload))), engine=app.engine,
                           current=None, roles=found.roles, consultants=dict)
    App.emit(stub, "models", [])
    return sent


def test_22_detecting_claude_keeps_the_access_of_empty_and_unsaved_chats(app):
    found, claude = detected(app)
    models_event(app, found)
    assert app.cfg["session.defaults"][""].startswith("codex:") and not app.cfg["session.held"]
    cid = chat(app)
    assert app.service.level(cid) == "chat"
    claude.ready = True  # logowanie, odświeżony plan albo spóźnione wykrycie
    models_event(app, found)
    assert not app.engine.default_model(None).startswith("codex:")
    assert app.store.conversation(cid)["params"]["access"] == "chat" and app.service.level(cid) == "chat"
    assert app.cfg["session.held"] == {"": "chat"}  # niezapisana rozmowa: także po spóźnionym starcie okna
    rpc("app.set_current", app, id=None)
    assert app.cfg["session.held"] == {"": "chat"}, "ta sama niezapisana rozmowa zachowuje tryb"
    rpc("app.set_current", app, id=cid)
    assert not app.cfg["session.held"]


def test_22_sending_checks_the_default_even_without_an_event(app):
    found, claude = detected(app)
    models_event(app, found)
    cid = chat(app)
    claude.ready = True
    app.engine.sync_defaults(cid)
    assert app.store.conversation(cid)["params"]["access"] == "chat"


def test_22_nothing_is_recorded_before_detection_and_without_anyone_to_talk_to(app):
    found, claude = detected(app)
    claude.checked = lambda: False
    models_event(app, found)
    assert not app.cfg["session.defaults"]
    claude.checked = lambda: True
    for other in found.adapters:
        other.status = lambda: Status(True, False, "1.0", "wyłączony")
    models_event(app, found)
    assert not app.cfg["session.defaults"] and not app.cfg["session.held"]


# ---- szóste review: przejęcie zmian widać na każdej drodze przekazania -------------------------------------------
@pytest.mark.parametrize("tool", ["task_handoff", "task_fix", "fix_of_review"])
@pytest.mark.parametrize("agreed", [False, True])
def test_23_the_consultant_cannot_pass_on_unapplied_changes_unnoticed(app, tmp_path, tool, agreed):
    window(app)
    folder = repo(tmp_path, "proj")
    cid = chat(app)
    app.fake.script = making("nowy.txt", "zmiana", outcome="partial")
    source = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)}, conversation_id=cid)
    app.finished(source["id"])
    app.fake.script = outcome(outcome="success")
    target = source["id"]
    if tool == "fix_of_review":
        target = app.service.collab.review(source["id"], "fake")["id"]
        app.finished(target)
    asked = []

    async def ask(name, detail, always):
        asked.append((name, detail))
        return agreed
    args = {"task_id": target, "provider": "fake"} if tool == "task_handoff" else {"task_id": target, "note": "popraw"}
    before = len(app.db.tasks())
    result = app.engine.submit(Bridge(app.service, cid, ask).call("task_handoff" if tool == "task_handoff" else "task_fix", args)).result(20)
    assert [name for name, _ in asked] == ["task_takeover"] and "nowy.txt" in asked[0][1]
    assert result["isError"] is not agreed and len(app.db.tasks()) == before + agreed


def test_23_handoff_and_fix_preview_name_the_same_changes(app, tmp_path):
    window(app)
    folder = repo(tmp_path, "proj")
    app.fake.script = making("nowy.txt", "zmiana", outcome="partial")
    source = app.tasks.create("zapis", {"goal": "zapisz", "operation": "write", "cwd": str(folder)})
    app.finished(source["id"])
    app.fake.script = outcome(outcome="success")
    review = app.service.collab.review(source["id"], "fake")
    app.finished(review["id"])
    plans = [tasks_api.tasks_handoff_preview(app.service.app, source["id"], "fake"),
             tasks_api.tasks_fix_preview(app.service.app, source["id"]), tasks_api.tasks_fix_preview(app.service.app, review["id"])]
    assert all(p["files"] == ["nowy.txt"] and p["confirm"] and "nowy.txt" in p["text"] for p in plans)
    assert len(app.db.tasks()) == 2


def test_23_nothing_to_take_over_needs_no_question(app):
    window(app)
    source = app.tasks.create("czytaj", {"goal": "czytaj", "operation": "read", "cwd": str(app.folder)})
    app.finished(source["id"])
    assert not tasks_api.tasks_fix_preview(app.service.app, source["id"])["confirm"]
