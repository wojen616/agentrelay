"""Role, profile i budżet kontekstu na testowych dostawcach."""
from __future__ import annotations

import pytest
from test_core import env, xdg  # noqa: F401

from agentrelay.config import Config
from agentrelay.core import context
from agentrelay.core.roles import Roles
from agentrelay.providers.adapters import Adapters
from agentrelay.providers.base import Turn
from fakes import FakeAdapter


@pytest.fixture
def roles(xdg):  # noqa: F811
    adapters = Adapters()
    adapters.register(FakeAdapter("claude"))
    adapters.register(FakeAdapter("codex"))
    own = {}
    built = Roles(Config(), adapters, lambda pid: own.get(pid, {}))
    built.own = own
    return built


def who(roles, role, **options):
    return roles.resolve(role, **options).adapter.id


def test_defaults_need_no_configuration(roles):
    assert who(roles, "consultant") == "claude" and who(roles, "worker") == "codex"
    assert who(roles, "reviewer", author="codex") == "claude" and who(roles, "reviewer", author="claude") == "codex"


def test_one_provider_can_hold_every_role(roles):
    for pid in ("claude", "codex"):
        roles.assign_all(pid)
        assert {who(roles, r) for r in roles.ids()} == {pid}


def test_any_role_any_provider_and_swap(roles):
    roles.set("consultant", {"provider": "codex", "instructions": "krótko"})
    roles.set("worker", {"provider": "claude", "model": "claude:big", "effort": "high"})
    assert (who(roles, "consultant"), who(roles, "worker")) == ("codex", "claude")
    roles.swap()
    assert (who(roles, "consultant"), who(roles, "worker")) == ("claude", "codex")
    assert roles.entry("consultant")["model"] == "claude:big" and roles.entry("consultant")["instructions"] == "krótko"


def test_profiles_switch_the_whole_team(roles):
    roles.set("consultant", {"provider": "codex"})
    roles.set("worker", {"provider": "claude"})
    roles.save_profile("A")
    roles.swap()
    roles.save_profile("B")
    roles.load_profile("A")
    assert who(roles, "consultant") == "codex" and roles.config["roles.profile"] == "A"
    roles.load_profile("B")
    assert who(roles, "consultant") == "claude"
    roles.delete_profile("B")
    assert roles.describe()["profiles"] == ["A"]


def test_project_overrides_global(roles):
    roles.set("worker", {"provider": "codex"})
    roles.own["p"] = {"worker": {"provider": "claude"}}
    assert who(roles, "worker", project_id="p") == "claude" and who(roles, "worker") == "codex"


def test_custom_roles_and_missing_providers(roles):
    roles.add_custom("docs_writer", "Dokumentalista")
    roles.set("docs_writer", {"provider": "claude"})
    assert who(roles, "docs_writer") == "claude"
    roles.adapters["claude"].ready = False
    with pytest.raises(ValueError, match="nie jest teraz dostępny"):
        roles.resolve("docs_writer")
    assert who(roles, "consultant") == "codex"  # brak jednego dostawcy: automat bierze drugiego
    roles.adapters["codex"].ready = False
    with pytest.raises(ValueError, match="żaden dostawca"):
        roles.resolve("consultant")
    roles.remove_custom("docs_writer")
    assert "docs_writer" not in roles.ids()


def test_short_history_is_sent_unchanged():
    turns = [Turn("user", "a"), Turn("assistant", "b"), Turn("user", "c")]
    assert context.fit(turns, 10_000) == (turns, 0)


def test_long_history_becomes_a_digest_with_a_stable_boundary():
    turns = [Turn("user" if i % 2 == 0 else "assistant", f"wiadomość {i} " + "x" * 900) for i in range(101)]
    kept, cut = context.fit(turns, 4000)
    assert cut > 0 and cut % context.STEP == 0 and kept[0].role == "user"
    assert "Skrót wcześniejszej części" in kept[0].text and kept[-1].text == turns[-1].text
    assert sum(context.cost(t) for t in kept) < 5000
    more = turns + [Turn("assistant", "y"), Turn("user", "z")]
    assert context.fit(more, 4000)[1] == cut  # granica nie przesuwa się przy każdej wiadomości


def test_project_consultant_model_is_used_by_the_engine(roles):
    from types import SimpleNamespace

    from agentrelay.services.engine import Engine

    roles.own["p1"] = {"consultant": {"provider": "codex", "model": "codex:big"}}
    engine = SimpleNamespace(roles=roles, config=roles.config)
    assert Engine.default_model(engine, "p1") == "codex:big"
    assert Engine.default_model(engine) == roles.config["claude.model"]
