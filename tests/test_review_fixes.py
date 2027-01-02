"""Testy do uwag z code review: numer w nazwie to numer uwagi. Bez płatnych modeli: testowi dostawcy i atrapa Codexa."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentrelay.codex import api as codex_api
from agentrelay.codex.runner import Policy, Runner, State
from agentrelay.providers.adapter import Capabilities, Outcome
from agentrelay.providers.base import Event, Provider
from agentrelay.services import look
from agentrelay.tasks import artifacts
from fakes import FakeAdapter
from test_codex import codex, env, repo, until  # noqa: F401
from test_core import picture
from test_tasks import outcome, work  # noqa: F401


def git_status(folder: Path) -> str:
    return subprocess.run(["git", "-C", folder, "status", "--porcelain"], capture_output=True, text=True, check=True).stdout


def report_text(**extra) -> str:
    base = {"summary": "Zrobione.", "report": "r", "findings": [], "tests": [], "errors": [], "next_steps": [], "outcome": "success", "question": "",
            "artifacts": []}
    return json.dumps({**base, **extra}, ensure_ascii=False)


@pytest.fixture
def app(work):  # noqa: F811
    """`work` z podłączonym do silnika menedżerem ról i dostawcami spoza rejestru, jak w aplikacji."""
    found = work.service.app
    work.engine.roles = found.roles
    work.engine.external = lambda pid: found.adapters[pid].provider()
    found.codex = work.service
    return work


class Talker(Provider):
    """Rozmowa trzeciego dostawcy: odpowiada przygotowanym tekstem i zapamiętuje zapytania."""
    id = name = "trzeci"

    def __init__(self):
        self.answer, self.requests = "odpowiedź trzeciego", []

    async def models(self):
        return []

    def default_models(self):
        return []

    async def stream(self, request):
        self.requests.append(request)
        yield Event("text", self.answer)
        yield Event("final", data={"blocks": None, "stop_reason": None, "model": f"trzeci:{request.model}", "usage": None})


def third(app) -> Talker:
    talker = Talker()
    adapter = FakeAdapter("trzeci")
    adapter.provider = lambda: talker
    app.service.app.adapters.register(adapter)
    return talker


def chat(app, **values):
    return app.store.create_conversation(**values)["id"]


def messages(app, cid):
    return app.store.thread(cid)


# ---- 1. zgoda na zrzut ekranu -------------------------------------------------
@pytest.mark.parametrize("claude,codex_may", [(True, False), (False, True)])
def test_01_screenshot_permission_follows_the_consultant(env, claude, codex_may):  # noqa: F811
    env.engine.grab = lambda: None
    env.cfg.update({"claude.can_look": claude, "codex.can_look": codex_may})
    cid = env.chat()
    leaf = env.store.add_message(cid, "user", "co widzisz?")["id"]
    for model, allowed in (("claude-sonnet-5-6", claude), ("plan:claude-sonnet-5-6", claude), ("codex:gpt-fake", codex_may)):
        assert (look.PROMPT in env.engine.build_request(cid, leaf, model).system) is allowed, model
        assert env.engine.may_look(model) is allowed


# ---- 2. odmowa użytkownika ------------------------------------------------------
def test_02_agent_cannot_rerun_work_the_user_refused(app):
    tasks = app.tasks
    app.cfg.set("tasks.autonomy", "manual")
    task = app.create("zapisz coś", "read", source="agent")
    assert task["status"] == "approval"
    tasks.reject(task["id"])
    app.cfg.set("tasks.autonomy", "autonomous")  # nawet gdy zasady pozwalałyby dziś ruszyć samo
    app.cfg.set("codex.workdir", str(app.folder))
    tasks.retry(task["id"], "agent")
    assert app.db.task(task["id"])["status"] == "approval" and not app.fake.jobs
    tasks.reject(task["id"])
    assert app.create("zapisz coś", "read", source="agent")["status"] == "approval"  # to samo jako nowe zlecenie
    tasks.retry(task["id"])  # użytkownik sam: to jest zgoda
    assert app.finished(task["id"])["status"] == "completed"


def test_02_task_cancelled_by_the_user_needs_consent_for_the_agent(app):
    app.cfg.set("codex.workdir", str(app.folder))
    app.tasks.pause(True)
    mine = app.create("a", source="agent")
    theirs = app.create("b", source="agent")
    app.tasks.cancel(mine["id"])
    app.tasks.cancel(theirs["id"], "agent")
    app.tasks.retry(mine["id"], "agent")
    app.tasks.retry(theirs["id"], "agent")
    assert [app.db.task(t["id"])["status"] for t in (mine, theirs)] == ["approval", "queued"]


# ---- 3. tryb Test nie pisze w projekcie ------------------------------------------
@pytest.mark.parametrize("isolation", ["worktree", "shared"])
def test_03_test_task_always_works_on_a_copy(app, tmp_path, isolation):
    folder = repo(tmp_path, "proj")
    (folder / "nowy.txt").write_text("niezatwierdzone")
    app.cfg.set("tasks.isolation", isolation)
    seen = {}

    async def scribble(job):
        seen.update(cwd=job.cwd, protect=job.protect, uncommitted=(Path(job.cwd) / "nowy.txt").exists())
        (Path(job.cwd) / "a.txt").write_text("zepsute przez test")
        return await outcome()(job)
    app.fake.script = scribble
    task = app.tasks.create("testy", {"goal": "testy", "operation": "test", "cwd": str(folder)})
    assert app.finished(task["id"])["status"] == "completed"
    assert seen["cwd"] != str(folder) and seen["protect"] == str(folder)
    assert (folder / "a.txt").read_text() == "stare\n" and git_status(folder) == "?? nowy.txt\n"
    assert seen["uncommitted"] is (isolation == "shared") and not Path(seen["cwd"]).exists()


def test_03_codex_test_chat_runs_on_a_disposable_copy(codex, tmp_path):  # noqa: F811
    codex.start()
    folder = repo(tmp_path, "proj")
    cid = codex.store.create_conversation(model="codex:gpt-fake", params={"access": "test"})["id"]
    project = codex.store.save_project({"name": "p", "folder": str(folder)})
    codex.store.update_conversation(cid, {"project_id": project["id"]})
    codex.engine.external = lambda pid: codex.service.adapter.provider()
    codex.engine.send(cid, "ZAPISZ:a.txt", [])
    codex.wait()
    started = codex.calls("turn/start")[-1]["params"]
    assert started["cwd"] != str(folder) and started["approvalPolicy"] == "never"
    assert started["sandboxPolicy"]["type"] == "workspaceWrite" and not started["sandboxPolicy"]["writableRoots"]
    assert (folder / "a.txt").read_text() == "stare\n" and not git_status(folder) and not Path(started["cwd"]).exists()


def test_03_sandbox_per_mode_and_refused_escalation(env, tmp_path):  # noqa: F811
    inside_tmp = str(tmp_path)  # oryginał w /tmp: katalog tymczasowy nie może być wtedy zapisywalny
    assert Policy("read").sandbox_policy()["type"] == "readOnly" and Policy("none").sandbox_policy()["type"] == "readOnly"
    assert Policy("test", "/x", protect=inside_tmp).sandbox_policy()["excludeSlashTmp"] is True

    async def yes(kind, detail):
        return True
    runner = Runner(None)
    for method in ("item/fileChange/requestApproval", "item/permissions/requestApproval", "applyPatchApproval"):
        answer = env.engine.submit(runner._ask(State(), Policy("test", "/x", approve=yes), lambda s: None, method, {})).result(5)
        assert "accept" not in json.dumps(answer) and "approved\"" not in json.dumps(answer), method


def test_03_claude_test_mode_asks_for_every_command(env):  # noqa: F811
    env.cfg.set("tools.mode", "full")
    asked = []

    async def refuse(cid, mid, tool, detail, always=None):
        asked.append(tool)
        return False
    env.engine._ask = refuse
    run = lambda access, tool: env.engine.submit(env.engine._approve("c", "m", tool, {"command": "touch x"}, access)).result(5)
    env.engine.scopes["c"] = ("plan", "write")  # `tools.mode` dotyczy narzędzi Claude
    assert run("write", "Bash") is True and run("test", "Read") is True and not asked
    assert run("test", "Bash") is False and asked == ["Bash"]


# ---- 4. ponowienie nie kasuje pracy -----------------------------------------------
def test_04_crash_keeps_partial_changes_for_review_and_retry(app, tmp_path):
    folder = repo(tmp_path, "proj")

    async def hang(job):
        (Path(job.cwd) / "czesc.txt").write_text("pół pracy")
        await __import__("asyncio").sleep(60)
    app.fake.script = hang
    task = app.tasks.create("funkcja", {"goal": "funkcja", "operation": "write", "cwd": str(folder)})
    tid = task["id"]
    until(lambda: (t := app.db.task(tid))["worktree"] and (Path(t["worktree"]) / "czesc.txt").exists(), "nie zapisał")
    # nagłe zamknięcie: w bazie zostaje „running”, a nikt nie obejrzał drzewa
    saved = dict(app.db.task(tid))
    app.tasks.cancel(tid)
    app.finished(tid)
    app.db.update_task(tid, status="running", integration="", spec=saved["spec"])
    app.db.recover()
    app.tasks.recover()
    found = app.db.task(tid)
    assert (found["status"], found["integration"]) == ("interrupted", "pending")
    tree = Path(found["worktree"])
    seen = []

    async def finish(job):
        seen.append((Path(job.cwd) / "czesc.txt").read_text())
        return await outcome()(job)
    app.fake.script = finish
    app.tasks.retry(tid)
    app.finished(tid, ("completed",))
    assert seen == ["pół pracy"] and (tree / "czesc.txt").exists()

    app.db.update_task(tid, status="failed")
    app.tasks.retry(tid, "agent", fresh=True)  # agent nie może zacząć od zera
    assert (tree / "czesc.txt").exists() or app.db.task(tid)["status"] == "approval"
    app.tasks.cancel(tid)
    until(lambda: tid not in app.tasks.running, "nie stanęło")
    app.db.update_task(tid, status="failed")
    app.tasks.pause(True)
    app.tasks.retry(tid, fresh=True)
    assert not app.db.task(tid)["worktree"] and not tree.exists()


# ---- 5. kontekst innego projektu ---------------------------------------------------
def test_05_context_and_dependencies_stay_in_their_project(app):
    one, two = (app.store.save_project({"name": n, "folder": str(app.folder)})["id"] for n in ("X", "Y"))
    app.fake.script = outcome(summary="SEKRET-PROJEKTU-X")
    first = app.create("analiza", project_id=one)
    app.finished(first["id"])
    other = app.create("inna analiza", project_id=two)
    same = app.create("kolejna analiza", project_id=one)
    assert "SEKRET-PROJEKTU-X" not in app.tasks.preview(other["id"]) and "SEKRET-PROJEKTU-X" in app.tasks.preview(same["id"])
    loose, talk = chat(app), chat(app)
    app.finished(app.create("z rozmowy", conversation_id=loose)["id"])
    assert "SEKRET" in app.tasks.preview(app.create("ta sama", conversation_id=loose)["id"])
    assert "SEKRET" not in app.tasks.preview(app.create("obca", conversation_id=talk)["id"])
    with pytest.raises(ValueError, match="innego projektu"):
        app.tasks.create("y", {"goal": "y", "depends": [first["id"]]}, project_id=two)


# ---- 6. zgoda nie przechodzi na innego wykonawcę -------------------------------------
def test_06_full_consent_is_bound_to_the_provider(app):
    other = FakeAdapter("drugi")
    app.service.app.adapters.register(other)
    app.tasks.pause(True)
    tid = app.create("praca")["id"]
    app.tasks.allow_all(tid)
    assert app.tasks.has_full(tid)
    app.db.update_task(tid, provider="drugi")  # choćby inną drogą niż `reassign`
    assert not app.tasks.has_full(tid)
    app.db.update_task(tid, provider="fake")
    app.tasks.reassign(tid, "drugi")
    assert not app.tasks.full


def test_06_fallback_never_widens_access(app):
    boxed = FakeAdapter("izolowany")
    boxed.capabilities = lambda: Capabilities(tasks=True, modes=("chat", "read", "test", "write"), sandbox=True, approvals=True)
    app.service.app.adapters.register(boxed)
    app.cfg.set("tasks.fallback", "fake")
    app.tasks.pause(True)
    write = app.tasks.create("zapis", {"goal": "zapis", "operation": "write", "cwd": str(app.folder)}, provider="izolowany")
    read = app.tasks.create("odczyt", {"goal": "odczyt", "cwd": str(app.folder)}, provider="izolowany")
    app.tasks.allow_all(read["id"])
    assert not app.tasks._fallback(app.db.task(write["id"])) and app.db.task(write["id"])["provider"] == "izolowany"
    assert app.tasks._fallback(app.db.task(read["id"])) and not app.tasks.full


# ---- 8. deduplikacja -------------------------------------------------------------
def test_08_only_the_very_same_request_is_merged(app):
    app.tasks.pause(True)
    one, two = chat(app), chat(app)
    project = app.store.save_project({"name": "p", "folder": str(app.folder)})["id"]
    first = app.create("przegląd", conversation_id=one)
    assert app.create("przegląd", conversation_id=one)["id"] == first["id"]
    distinct = [app.create("przegląd", conversation_id=two), app.create("przegląd", conversation_id=one, project_id=project),
                app.create("przegląd", conversation_id=one, role="reviewer", provider="fake"),
                app.tasks.create("przegląd", {"goal": "przegląd", "cwd": str(app.folder), "context": "inny"}, conversation_id=one),
                app.tasks.create("przegląd", {"goal": "przegląd", "cwd": str(app.folder), "criteria": "inne"}, conversation_id=one)]
    assert len({first["id"], *(t["id"] for t in distinct)}) == 6


# ---- 9. wybór konsultanta ----------------------------------------------------------
def test_09_consultant_without_claude_and_without_silent_switch(app):
    roles = app.service.app.roles
    assert app.engine.default_model().startswith("codex:")  # Claude nie jest zainstalowany: zostaje Codex
    roles.set("consultant", {"provider": "fake"})
    assert app.engine.default_model() == "fake:big"
    app.fake.ready = False
    with pytest.raises(ValueError):
        app.engine.default_model()
    cid = chat(app)
    with pytest.raises(ValueError):
        app.engine.send(cid, "cześć", [])
    assert not messages(app, cid) and cid not in app.engine.active()


# ---- 10 i 23. trzeci adapter i delegowanie z odpowiedzi konsultanta -------------------
def test_10_23_consultant_marker_reaches_the_assigned_worker(app):
    talker = third(app)
    roles = app.service.app.roles
    project = app.store.save_project({"name": "p", "folder": str(app.folder)})["id"]
    roles.set("consultant", {"provider": "trzeci"})
    talker.answer = 'Zlecam.\n<watek tytul="Audyt">Sprawdź pliki.</watek>'
    app.cfg.set("tools.folder", str(app.folder))
    app.cfg.set("tools.mode", "ask")
    cid = chat(app, project_id=project, params={"access": "read"})
    app.engine.send(cid, "zrób audyt", [])
    app.wait()
    task = until(lambda: (found := app.db.tasks()) and found[0], "brak zadania")
    assert (task["provider"], task["role"], task["title"], task["conversation_id"], task["source"]) == ("fake", "worker", "Audyt", cid, "claude")
    assert not app.store._all("SELECT id FROM conversations WHERE thread_of=?", cid)  # to nie wątek
    if task["status"] == "approval":
        app.tasks.approve(task["id"])
    app.finished(task["id"])
    assert app.fake.jobs and "Sprawdź pliki." in app.fake.jobs[0].prompt
    card = until(lambda: next((m for m in messages(app, cid) if m["kind"] == "task" and "Zrobione." in m["text"]), None), "brak karty")
    assert card["ref"] == task["id"] and app.db.task(task["id"])["delivered"]
    assert [m["kind"] for m in messages(app, cid)].count("task") == 1 and not [m for m in messages(app, cid) if m["kind"] == "codex"]
    assert talker.requests[0].model == "big"


def test_10_threads_stay_when_the_user_chooses_them(app):
    talker = third(app)
    roles = app.service.app.roles
    app.cfg.set("tasks.delegated", "threads")
    project = app.store.save_project({"name": "p"})["id"]
    roles.set("consultant", {"provider": "trzeci"})
    talker.answer = '<watek tytul="Wątek">treść</watek>'
    cid = chat(app, project_id=project)
    app.engine.send(cid, "cześć", [])
    app.wait()
    until(lambda: app.store._all("SELECT id FROM conversations WHERE thread_of=?", cid), "brak wątku")
    assert not app.db.tasks()


def test_23_unknown_provider_prefix_is_an_error(env):  # noqa: F811
    cid = env.chat(model="nieznany:model")
    with pytest.raises(ValueError, match="nieznany"):
        env.engine.send(cid, "cześć", [])
    assert not env.store.thread(cid) and not env.engine.active()


# ---- 11. zlecenie z pustego czatu ---------------------------------------------------
def test_11_first_task_creates_the_chat_and_takes_attachments(app):
    api_app = app.service.app
    api_app.desktop = None
    shot = app.media.add_image(picture(), "obraz")
    row = codex_api.task_create(api_app, {"goal": "opisz obraz", "attachments": [shot["id"]]}, from_chat=True)
    cid = row["conversation_id"]
    assert cid
    app.finished(row["id"])
    user, card = messages(app, cid)
    assert user["text"] == "opisz obraz" and [a["id"] for a in user["attachments"]] == [shot["id"]]
    assert card["kind"] == "task" and "Zrobione." in card["text"]
    assert [a["id"] for a in app.fake.jobs[0].attachments] == [shot["id"]]


# ---- 12 i 13. dostarczanie -----------------------------------------------------------
def delivering(app):
    app.engine.on_report = lambda ref, kind: app.service.report_posted(ref)


def reports(app, cid):
    return [m for m in messages(app, cid) if m["kind"] == "codex"]


def test_12_reading_a_result_does_not_take_it_from_the_user(app):
    delivering(app)
    source = chat(app)
    asked = app.store.add_message(source, "user", "pytanie")
    elsewhere = chat(app, thread_of=source, anchor_id=asked["id"])  # wątek tej samej rozmowy
    app.engine._reserved.add(source)  # rozmowa źródłowa właśnie odpowiada
    task = app.create("praca", conversation_id=source)
    app.finished(task["id"])
    bridge = app.service.claude_tools(elsewhere, None)
    assert app.engine.submit(bridge.call("task_result", {"task_id": task["id"]})).result(10)["isError"] is False
    assert not app.db.task(task["id"])["delivered"]
    app.engine._reserved.discard(source)
    app.engine._post_reports(source)
    assert len(reports(app, source)) == 1 and app.db.task(task["id"])["delivered"]


def test_13_crash_between_message_and_confirmation_gives_one_report(app):
    source = chat(app)

    def crash(ref, kind):
        raise OSError("zasilanie")
    app.engine.on_report = crash
    task = app.create("praca", conversation_id=source)
    app.finished(task["id"])
    until(lambda: task["id"] not in app.tasks.running, "nie skończyło")
    assert not reports(app, source) and not app.db.task(task["id"])["delivered"]  # obie rzeczy cofnięte razem
    delivering(app)
    app.service.deliver_missed()
    app.db.update_task(task["id"], delivered=0)  # choćby znacznik zginął, klucz nie dopuści powtórki
    app.service.deliver_missed()
    assert len(reports(app, source)) == 1 and app.db.task(task["id"])["delivered"]


def test_13_recovery_reaches_old_results_and_questions(app):
    delivering(app)
    source = chat(app)
    app.tasks.pause(True)
    ids = [app.create(f"zadanie {n}", conversation_id=source)["id"] for n in range(5)]
    with app.store.tx() as con:  # pięć najstarszych wyników, potem 250 nowszych bez rozmowy
        con.execute("UPDATE tasks SET status='completed' WHERE conversation_id=?", (source,))
        con.execute("UPDATE tasks SET status='input', question='który?' WHERE id=?", (ids[0],))
        con.executemany("INSERT INTO tasks(id,title,spec,status,source,created_at) VALUES(?,?,?,'completed','user',?)",
                        [(f"n{n}", "x", "{}", 4e9 + n) for n in range(250)])
    app.service.deliver_missed()
    app.service.deliver_missed()
    assert len(reports(app, source)) == 5 and "który?" in reports(app, source)[0]["text"]


# ---- 14. współpraca w rozmowie Codexa ------------------------------------------------
def test_14_follow_up_tasks_get_cards_in_codex_chats(app):
    cid = app.chats().create_conversation()["id"]
    first = app.create("praca", conversation_id=cid)
    app.finished(first["id"])
    review = app.service.collab.review(first["id"])
    app.finished(review["id"])
    cards = until(lambda: len(found := [m for m in app.chats().thread(cid) if m["kind"] == "task" and m["text"]]) == 2 and found, "brak kart")
    assert [c["ref"] for c in cards] == [first["id"], review["id"]]


def test_14_missing_card_is_rebuilt_after_restart(app):
    cid = app.chats().create_conversation()["id"]
    app.service.engine._reserved.add(cid)
    task = app.create("praca", conversation_id=cid)
    app.finished(task["id"])
    app.service.work._waiting.clear()  # restart: kolejka kart była tylko w pamięci
    app.service.engine._reserved.discard(cid)
    app.service.work.recover()
    assert [m["ref"] for m in app.chats().thread(cid) if m["kind"] == "task"] == [task["id"]]


# ---- 15. ocena wyniku ------------------------------------------------------------
@pytest.mark.parametrize("text,status,verdict", [
    ('{"summary": "tylko streszczenie"}', "completed", "unknown"),
    ('{"summary": "x", "outcome": "unknown"}', "completed", "unknown"),
    ('{"summary": "x", "outcome": "success", "errors": "nie lista"}', "completed", "unknown"),
    (report_text(errors=["coś"]), "completed", "partial"),
    (report_text(outcome="failed"), "failed", "failed"),
    (report_text(), "completed", "success"),
])
def test_15_only_a_confirmed_result_counts_as_success(app, text, status, verdict):
    async def answer(job):
        return Outcome(text=text, finished_turns=1)
    app.fake.script = answer
    task = app.finished(app.create("cel")["id"])
    assert (task["status"], task["outcome"]) == (status, verdict)


def test_15_unconfirmed_work_blocks_changes_and_can_be_retried(app, tmp_path):
    from agentrelay.tasks.api import overview

    app.fake.script = outcome(outcome="partial")
    first = app.finished(app.create("krok 1")["id"])
    then = app.tasks.create("krok 2", {"goal": "krok 2", "operation": "write", "cwd": str(repo(tmp_path)), "depends": [first["id"]]})
    assert app.finished(then["id"])["status"] == "blocked"
    assert overview(app.service.app)["attention"] >= 1
    app.tasks.pause(True)
    app.tasks.retry(first["id"])
    assert app.db.task(first["id"])["status"] == "queued"


# ---- 16. instrukcje i wysiłek roli ---------------------------------------------------
def test_16_project_role_instructions_and_effort_reach_the_request(app):
    from agentrelay.services.api import roles_set

    api_app = app.service.app
    api_app.emit = lambda *a: None
    api_app.roles.project_roles = app.store.project_roles
    one, two = (app.store.save_project({"name": n})["id"] for n in ("jeden", "dwa"))
    roles_set(api_app, "consultant", {"instructions": "TYLKO-JEDEN", "effort": "high"}, one)
    build = lambda pid, **params: app.engine.build_request(c := chat(app, project_id=pid, params=params),
                                                           app.store.add_message(c, "user", "x")["id"], "claude-sonnet-5-6")
    assert "TYLKO-JEDEN" in build(one).system and "TYLKO-JEDEN" not in build(two).system
    assert build(one).effort == "high" and build(two).effort == "medium" and build(one, effort="low").effort == "low"


# ---- 17. przegląd przez rolę Reviewer ------------------------------------------------
def test_17_review_button_uses_the_reviewer_role(app):
    app.service.app.roles.set("reviewer", {"provider": "fake", "instructions": "SUROWO"})

    async def judge(job):
        return Outcome(text=json.dumps({"summary": "Wygląda dobrze.", "findings": [], "not_checked": ""}), finished_turns=1)
    app.fake.script = judge
    assert app.service.reviews.describe() == {"ready": True, "name": "Fake", "problem": ""}
    project = app.store.save_project({"name": "p", "folder": str(app.folder)})["id"]
    cid = chat(app, project_id=project)
    user = app.store.add_message(cid, "user", "zrób")
    reply = app.store.add_message(cid, "assistant", "zrobiłem", user["id"])
    rid = app.service.reviews.start(cid, reply["id"])
    row = until(lambda: (r := app.service.reviews._row(rid))["status"] != "running" and r, "review trwa")
    assert row["status"] == "done", row["error"]
    job = app.fake.jobs[-1]
    assert job.mode == "read" and "SUROWO" in job.instructions_text and "findings" in job.schema["properties"]
    assert not app.calls("turn/start")  # Codex nie był proszony
    api_app = app.service.app
    made = codex_api.review_message(api_app, cid, reply["id"])
    assert (made["role"], made["provider"]) == ("reviewer", "fake")


# ---- 18. anulowanie kończy procesy sesji -----------------------------------------------
@pytest.mark.parametrize("how", ["cancel", "timeout", "handoff"])
def test_18_stopping_a_codex_task_cleans_its_terminals(app, how):
    if how == "timeout":
        app.tasks.normalize = (lambda original: lambda spec: {**original(spec), "timeout": 2})(app.tasks.normalize)
    task = app.create("POLECENIE CZEKAJ:nigdy", provider="codex")
    until(lambda: app.calls("turn/start"), "nie ruszyło")
    until(lambda: app.db.task(task["id"])["chat_id"] and app.db.chat(app.db.task(task["id"])["chat_id"])["thread_id"], "bez sesji")
    session = app.db.chat(app.db.task(task["id"])["chat_id"])["thread_id"]
    if how == "cancel":
        app.tasks.cancel(task["id"])
    elif how == "handoff":
        app.service.collab.handoff(task["id"], "fake")
    cleaned = until(lambda: app.calls("thread/backgroundTerminals/clean"), "terminale zostały", )
    assert [c["params"]["threadId"] for c in cleaned] == [session] and app.calls("turn/interrupt")


# ---- 19. porównanie modeli -----------------------------------------------------------
def test_19_summary_gets_both_answers_and_rivals_do_not_see_each_other(app):
    other = FakeAdapter("drugi")
    app.service.app.adapters.register(other)
    app.cfg.update({"tasks.context": "minimal", "tasks.workers": 1})
    app.fake.script = outcome(summary="OPINIA-PIERWSZA", report="PEŁNY-RAPORT-A")
    other.script = outcome(summary="OPINIA-DRUGA")
    project = app.store.save_project({"name": "p", "folder": str(app.folder)})["id"]
    made = app.service.collab.compare("porównaj", ["fake", "drugi"], None, project, str(app.folder))
    app.finished(made[-1]["id"])
    summary = app.db.task(made[-1]["id"])["sent"]
    assert "OPINIA-PIERWSZA" in summary and "OPINIA-DRUGA" in summary and "PEŁNY-RAPORT-A" in summary
    app.cfg.set("tasks.context", "project")
    for task in made[:2]:
        assert "OPINIA-PIERWSZA" not in app.tasks.preview(task["id"]) and "OPINIA-DRUGA" not in app.tasks.preview(task["id"])


# ---- 20. wznowienie sesji --------------------------------------------------------------
def test_20_resume_continues_the_native_session(app):
    task = app.create("CZEKAJ:dalej", provider="codex")
    tid = task["id"]
    until(lambda: app.calls("turn/start"), "nie ruszyło")
    until(lambda: app.db.task(tid)["chat_id"] and app.db.chat(app.db.task(tid)["chat_id"])["thread_id"], "bez sesji")
    session = app.db.chat(app.db.task(tid)["chat_id"])["thread_id"]
    app.tasks.cancel(tid)
    app.finished(tid)
    until(lambda: tid not in app.tasks.running, "jeszcze pracuje")
    assert app.tasks.session_actions(app.db.task(tid)) == {"can_resume": True, "can_open": True}
    command, _ = app.tasks.open_session(tid)
    assert command[1:3] == ["resume", session]
    (app.bin / "dalej").write_text("")
    app.service.runner.loaded.clear()  # jak po restarcie: proces nie ma już tej sesji w pamięci
    app.tasks.resume(tid)
    app.finished(tid, ("completed", "failed"))
    assert [c["params"]["threadId"] for c in app.calls("thread/resume")] == [session]
    again = app.calls("turn/start")[-1]["params"]
    assert again["threadId"] == session and "Dokończ je od miejsca" in again["input"][0]["text"]
    assert len(app.calls("thread/start")) == 1


# ---- 21. duże artefakty ------------------------------------------------------------
@pytest.mark.parametrize("extra", [0, 1])
def test_21_big_artifacts_survive_the_removed_tree(app, tmp_path, extra):
    folder = repo(tmp_path, "proj")
    size = artifacts.COPY_LIMIT + extra
    seen = {}

    async def build(job):
        seen["cwd"] = job.cwd
        with (Path(job.cwd) / "build.zip").open("wb") as handle:
            handle.truncate(size)
        return await outcome(artifacts=["build.zip"])(job)
    app.fake.script = build
    task = app.tasks.create("build", {"goal": "build", "operation": "test", "cwd": str(folder)})
    app.finished(task["id"])
    until(lambda: task["id"] not in app.tasks.running, "nie skończyło")
    [row] = app.tasks.artifacts.list(task["id"])
    assert not Path(seen["cwd"]).exists() and row["durable"] and Path(row["file"]).stat().st_size == size


def test_21_big_file_in_the_users_folder_is_marked_as_not_copied(app):
    async def build(job):
        with (Path(job.cwd) / "wielki.zip").open("wb") as handle:
            handle.truncate(artifacts.COPY_LIMIT + 1)
        return await outcome(artifacts=["wielki.zip"])(job)
    app.fake.script = build
    app.cfg.set("tasks.isolation", "shared")
    task = app.finished(app.create("build", "write")["id"])
    [row] = app.tasks.artifacts.list(task["id"])
    assert not row["durable"] and row["file"] == str(app.folder / "wielki.zip")


# ---- 22. Task Center przy tysiącach zadań ----------------------------------------------
def test_22_filters_counts_and_pages_cover_every_task(app):
    from agentrelay.tasks.api import listing, overview

    project = app.store.save_project({"name": "stary"})["id"]
    with app.store.tx() as con:
        con.executemany("INSERT INTO tasks(id,title,spec,status,source,created_at,provider,seen) VALUES(?,?,?,?,'user',?,?,1)",
                        [(f"t{n}", f"zadanie {n}", json.dumps({"goal": "g", "operation": "read", "kind": "analyze", "cwd": ""}), "completed",
                          1000 + n, "fake") for n in range(3000)])
        con.execute("UPDATE tasks SET status='approval', title='Najstarsza Łódź', spec=json_set(spec,'$.project',?), provider='codex' "
                    "WHERE id='t0'", (project,))
    api_app = app.service.app
    assert overview(api_app)["attention"] == 1
    assert listing(api_app, filter="attention")["total"] == 1
    for terms in ({"query": "lodz"}, {"project": project}, {"provider": "codex"}):
        assert [t["id"] for t in listing(api_app, **terms)["tasks"]] == ["t0"], terms
    with app.store.tx() as con:  # indeks nadąża za zmianami
        con.execute("UPDATE tasks SET title='Żółw', result=? WHERE id='t5'", (json.dumps({"summary": "znaleziony potem"}),))
    for query in ("zolw", "znaleziony"):
        assert [t["id"] for t in listing(api_app, query=query)["tasks"]] == ["t5"], query
    page = listing(api_app, offset=2900)
    assert page["total"] == 3000 and len(page["tasks"]) == 100 and page["tasks"][-1]["id"] == "t0"
    assert "result" not in page["tasks"][0] and "spec" not in page["tasks"][0]
