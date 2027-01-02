"""Regresje A–K. Prawdziwy silnik i zapis SQLite, lokalne atrapy CLI Claude i Codex."""
import asyncio
import json
import shutil
from pathlib import Path

import pytest

from agentrelay.config import Config
from agentrelay.core.roles import Roles
from agentrelay.core.store import Store
from agentrelay.providers.adapter import same_model
from agentrelay.providers.claude_adapter import ClaudeAdapter
from agentrelay.services import api
from test_codex import codex, env, until  # noqa: F401
from test_review_fixes import app, chat  # noqa: F401
from test_review_round4 import rpc, window
from test_tasks import work  # noqa: F401

SONNET = "plan:claude-sonnet-5-6"
OPUS = "plan:claude-opus-5-6"
MINI = "codex:gpt-fake-mini"


@pytest.fixture
def team(app, tmp_path, monkeypatch):  # noqa: F811
    main = window(app)
    main.roles.project_roles = app.store.project_roles
    program = tmp_path / "claude"
    shutil.copy(Path(__file__).with_name("fake_claude.py"), program)
    monkeypatch.setenv("AGENTRELAY_CLAUDE", str(program))
    plan = {"installed": True, "ready": True, "type": "max"}
    main.adapters.register(ClaudeAdapter(app.cfg.__getitem__, app.engine, lambda: plan, lambda: False, lambda: []))
    app.cfg.set("claude.model", SONNET)
    app.main, app.roles = main, main.roles
    app.choose = lambda role, **values: rpc("roles.set", app, role=role, values=values)
    app.argv = lambda: [json.loads(line)["argv"] for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    return app


def check_claude(argv, model, effort):
    assert argv[argv.index("--model") + 1] == model.removeprefix("plan:")
    assert argv[argv.index("--effort") + 1] == effort


def test_a_sonnet_thread_and_worker_keep_their_cli_arguments(team):
    team.choose("worker", provider="claude", model=SONNET, effort="high")
    parent = chat(team, model=SONNET)
    anchor = team.store.add_message(parent, "user", "start")["id"]
    cid = chat(team, thread_of=parent, anchor_id=anchor, task=1)
    team.engine.send(cid, "pierwsza", [])
    team.wait()
    rpc("roles.set", team, role="consultant", values={"provider": "codex"}, chat=parent, follow=True)
    for c in (parent, cid):
        assert team.store.conversation(c)["model"] == SONNET
    team.engine.send(cid, "druga", [])
    team.wait()
    assert team.finished(team.create()["id"])["provider"] == "claude"
    first, second, worker = team.argv()
    check_claude(first, SONNET, "medium")
    check_claude(second, SONNET, "medium")
    check_claude(worker, SONNET, "high")
    assert len(team.store.thread(cid)) == 4 and not team.calls("thread/start")


def test_b_manual_consultant_and_reviewer_ignore_worker(team):
    team.choose("consultant", provider="claude", model=SONNET, effort="low")
    team.choose("reviewer", provider="codex", model=MINI, effort="high")
    for provider in ("codex", "claude", ""):
        team.choose("worker", provider=provider)
        assert api.roles_consultant(team.main) == {"model": SONNET, "effort": "low"}
        assert team.service.reviews.reviewer(author="codex")[1:3] == ("gpt-fake-mini", "high")


def test_c_round_trip_uses_saved_model_and_effort_in_app_server(team):
    team.choose("consultant", provider="claude", model=SONNET, effort="low")
    team.choose("consultant", provider="codex", model=MINI, effort="high")
    team.choose("consultant", provider="claude")
    assert api.roles_consultant(team.main) == {"model": SONNET, "effort": "low"}
    team.choose("consultant", provider="codex")
    team.engine.send(chat(team), "test", [])
    team.wait()
    turn = team.calls("turn/start")[-1]["params"]
    assert (turn["model"], turn["effort"]) == ("gpt-fake-mini", "high")


def test_d_two_roles_on_one_provider(team):
    team.choose("consultant", provider="claude", model=OPUS, effort="high")
    team.choose("worker", provider="claude", model=SONNET, effort="low")
    team.choose("consultant", model="plan:claude-haiku-5-5")
    assert team.tasks.executor("worker", None, "", "", "", "read")[:3] == ("claude", "claude-sonnet-5-6", "low")


def test_e_auto_is_reversible_and_review_depends_on_author(team):
    team.choose("reviewer", provider="codex", model=MINI, effort="high")
    team.choose("reviewer", provider="")
    before = team.cfg.path.read_bytes()
    assert team.roles.resolve("reviewer", author="codex").adapter.id != "codex"
    assert team.roles.resolve("reviewer", author="claude").model == MINI
    assert team.cfg.path.read_bytes() == before
    team.choose("reviewer", provider="codex")
    assert team.service.reviews.reviewer(author="codex")[1:3] == ("gpt-fake-mini", "high")


def test_f_defaults_do_not_move_chats_and_local_model_change_still_works(team):
    conv = api.new_conversation(api.Scope(team.main), {})
    team.cfg.set("claude.model", OPUS)
    team.choose("consultant", provider="codex", model=MINI)
    assert team.store.conversation(conv["id"]) == conv and conv["model"] == SONNET
    rpc("chat.update", team, id=conv["id"], changes={"model": OPUS})
    team.engine.send(conv["id"], "test", [])
    team.wait()
    check_claude(team.argv()[0], OPUS, "medium")
    assert team.engine.default_model() == MINI


def test_g_live_worker_keeps_one_session_and_original_parameters(team):
    team.choose("worker", provider="codex", model=MINI, effort="high")
    task = team.create("CZEKAJ:koniec")
    until(lambda: team.calls("turn/start"), "start tury")
    original = team.db.task(task["id"])
    team.choose("consultant", provider="codex", model="codex:gpt-fake", effort="low")
    (team.bin / "koniec").touch()
    done = team.finished(task["id"])
    assert done["status"] == "completed" and done["chat_id"] == original["chat_id"]
    assert len(team.calls("thread/start")) == len(team.calls("turn/start")) == 1
    turn = team.calls("turn/start")[0]["params"]
    assert (turn["model"], turn["effort"]) == (done["model"], done["effort"]) == ("gpt-fake-mini", "high")


def test_h_legacy_profile_project_and_unpinned_history_survive_restart(team):
    project = team.store.save_project({"name": "projekt"})["id"]
    legacy = {"consultant": {"provider": "claude", "model": SONNET, "effort": "low", "instructions": "krótko"}}
    team.cfg.update({"roles": legacy, "profiles": {"stary": legacy}})
    team.store.save_project_roles(project, legacy)
    cid = chat(team, project_id=project)
    mid = team.store.add_message(cid, "assistant", "stara", model=OPUS, session="stara-sesja")["id"]
    team.engine.pin_history()
    for provider in ("codex", "", "claude"):
        values = {"provider": provider}
        if provider == "codex":
            values.update(model=MINI, effort="high")
        rpc("roles.set", team, role="consultant", values=values, project_id=project)
    team.choose("consultant", provider="codex", model=MINI, effort="high")
    team.roles.save_profile("nowy")
    db = Store(team.store.directory)
    try:
        roles = Roles(Config(team.cfg.path), team.main.adapters, db.project_roles)
        assert roles.consultant_model() == MINI and roles.consultant_model(project) == SONNET
        assert roles.entry("consultant", project, "codex")["effort"] == "high"
        assert db.conversation(cid)["model"] == OPUS and db.message(mid)["session"] == "stara-sesja"
        roles.load_profile("stary")
        assert roles.entry("consultant") == legacy["consultant"]
        roles.load_profile("nowy")
        roles.set("consultant", {"provider": "claude"})
        assert roles.entry("consultant") == legacy["consultant"]
    finally:
        db.close()


def test_i_late_model_list_cannot_replace_the_latest(team, monkeypatch):
    async def race():
        pending = []

        async def request(method, params):
            future = asyncio.get_running_loop().create_future()
            pending.append(future)
            return await future

        monkeypatch.setattr(team.service.client, "request", request)
        old = asyncio.create_task(team.service.refresh_models())
        await asyncio.sleep(0)
        team.choose("consultant", provider="claude")
        team.choose("consultant", provider="codex", model=MINI)
        new = asyncio.create_task(team.service.refresh_models())
        await asyncio.sleep(0)
        for future, task, name in ((pending[1], new, "new"), (pending[0], old, "old")):
            future.set_result({"data": [{"model": name}]})
            await task

    asyncio.run(race())
    assert team.service.models[0]["id"] == "new" and team.engine.default_model() == MINI


def test_j_empty_or_incomplete_list_does_not_change_choices(team):
    team.choose("consultant", provider="codex", model=MINI)
    team.choose("worker", provider="codex", model="codex:gpt-fake")
    before = team.cfg["roles"]
    for models in (team.service.models[:1], []):
        team.service.models = models
        team.roles.describe()
        team.engine.sync_defaults()
        assert team.cfg["roles"] == before and team.engine.default_model() == MINI
    team.engine.send(chat(team), "test", [])
    team.wait()
    assert team.calls("turn/start")[0]["params"]["model"] == "gpt-fake-mini"


def test_reported_release_date_is_not_another_model():
    assert same_model(SONNET, "plan:claude-sonnet-5-6-20260101") and same_model("claude-sonnet-5-6", SONNET)
    assert not same_model(SONNET, OPUS) and not same_model(SONNET, MINI)


def test_k_dropdown_and_explicit_swap_are_different(team):
    team.choose("worker", provider="claude", model=SONNET, effort="high", instructions="wykonaj")
    team.choose("consultant", provider="codex", model=MINI, effort="low", instructions="doradź")
    assert team.roles.entry("worker")["model"] == SONNET
    rpc("roles.swap", team)
    assert api.roles_consultant(team.main) == {"model": SONNET, "effort": "high"}
    assert team.roles.entry("consultant")["instructions"] == "doradź"
    assert team.tasks.executor("worker", None, "", "", "", "read") == ("codex", "gpt-fake-mini", "low", "wykonaj")
