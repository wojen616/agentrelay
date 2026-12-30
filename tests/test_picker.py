"""Selektor projektu w trybie mini: kolejność według użycia, szkice i niezapisana aktywna rozmowa."""
from __future__ import annotations

import time
from types import SimpleNamespace

from claude_overlay.config import Config
from claude_overlay.services import api
from test_core import env, xdg  # noqa: F401  (fixtury)


def fake_app(env):
    app = SimpleNamespace(store=env.store, config=env.cfg, current=None, emit=lambda *a: None)
    return app, api.Scope(app)


def test_projects_report_last_use(env):
    old, new = (env.store.save_project({"name": n})["id"] for n in ("Stary", "Nowy"))
    by_use = lambda: [p["id"] for p in sorted(env.store.projects(), key=lambda p: -p["used_at"])]
    assert by_use() == [new, old]
    time.sleep(.01)
    cid = env.store.create_conversation(old)["id"]
    assert by_use() == [old, new]
    time.sleep(.01)
    env.store.save_project({"description": "zmiana"}, new)
    assert by_use() == [new, old]
    time.sleep(.01)
    env.store.mark_opened(cid)
    assert by_use() == [old, new]


def test_unsent_chat_stays_active_after_restart(env):
    app, scope = fake_app(env)
    pid = env.store.save_project({"name": "P"})["id"]
    cid = env.store.create_conversation()["id"]
    api.set_current(scope, None, pid)
    assert app.current is None and api.pending_chat(app) == {"project_id": pid}
    assert api.pending_chat(SimpleNamespace(store=env.store, config=Config(), current=None)) == {"project_id": pid}  # zapisane na dysku
    api.set_current(scope, None)
    assert api.pending_chat(app) == {"project_id": None}
    api.set_current(scope, cid)
    assert app.current == cid and api.pending_chat(app) is None
    api.set_current(scope, None, pid)
    env.store.delete_project(pid)
    assert api.pending_chat(app) == {"project_id": None}


def test_each_project_keeps_its_own_draft(env):
    app, scope = fake_app(env)
    pid = env.store.save_project({"name": "P"})["id"]
    api.draft_save(scope, f"new:{pid}", "w projekcie", [])
    api.draft_save(scope, "new", "poza", [])
    assert api.draft_get(scope, f"new:{pid}")["text"] == "w projekcie" and api.draft_get(scope, "new")["text"] == "poza"
    assert api.Scope(app, "codex").draft_key(f"new:{pid}") == f"codex:new:{pid}"
    env.store.delete_project(pid)
    assert env.store.draft(f"new:{pid}")["text"] == "" and env.store.draft("new")["text"] == "poza"
