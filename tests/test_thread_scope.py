"""Zbiorcza lista wątków (zakres „Wszystkie” w kolumnie wątków): zapytanie, metoda dla strony i zapis wyboru."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from claude_overlay.config import Config
from claude_overlay.core.store import Store
from claude_overlay.services import api


@pytest.fixture(autouse=True)
def xdg(tmp_path, monkeypatch):
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))


def chat(store, project=None, at=1.0, text="czat"):
    cid = store.create_conversation(project_id=project)["id"]
    return cid, store.add_message(cid, "user", text, created_at=at)["id"]


def thread(store, parent, at, text="wątek"):
    cid = store.create_conversation(thread_of=parent[0], anchor_id=parent[1])["id"]
    store.add_message(cid, "user", text, created_at=at)
    return cid


def test_all_threads_across_projects_newest_first(tmp_path):
    store = Store(tmp_path)
    alfa, beta = store.save_project({"name": "Alfa"}), store.save_project({"name": "Beta"})
    a, b, c = chat(store, alfa["id"]), chat(store, beta["id"]), chat(store)
    archived = chat(store)
    middle, newest, oldest = thread(store, a, 200), thread(store, b, 300), thread(store, c, 100)
    hidden = thread(store, archived, 400)
    store.update_conversation(archived[0], {"archived": True})
    store.create_conversation(thread_of=a[0], anchor_id=a[1])  # pusty wątek się nie liczy
    rows = store.all_threads()
    assert [r["id"] for r in rows] == [newest, middle, oldest] and hidden not in [r["id"] for r in rows]
    assert [(r["project"], r["chat"]) for r in rows] == [("Beta", b[0]), ("Alfa", a[0]), (None, c[0])]

    store.add_message(oldest, "user", "nowa wiadomość", created_at=500)
    assert store.all_threads()[0]["id"] == oldest, "nowa aktywność przenosi na górę"
    store.set_done(middle, True)
    assert [r["id"] for r in store.all_threads()] == [oldest, newest, middle], "zakończenie nie zmienia daty"

    store.update_conversation(a[0], {"project_id": beta["id"]})  # wątek idzie za czatem
    assert next(r for r in store.all_threads() if r["id"] == middle)["project"] == "Beta"
    store.delete_project(beta["id"])
    assert {r["project"] for r in store.all_threads()} == {None}
    assert [r["id"] for r in store.threads(a[0])] == [middle], "lista jednej rozmowy bez zmian"
    store.close()


def test_method_adds_live_state_and_keeps_modules_apart(tmp_path):
    claude = Store(tmp_path)
    codex = claude.view("codex")
    mine, theirs = thread(claude, chat(claude), 10), thread(codex, chat(codex), 20)
    engine = SimpleNamespace(active=lambda: [mine], pending=lambda cid: None)
    app = SimpleNamespace(store=claude, engine=engine, unread={mine}, codex=SimpleNamespace(engine=SimpleNamespace(store=codex, active=lambda: [], pending=lambda cid: {"id": "x"})))
    row, = api.METHODS["thread.all"][0](app)
    assert (row["id"], row["active"], row["unread"], row["attention"]) == (mine, True, True, "")
    row, = api.METHODS["codex.thread.all"][0](app)
    assert (row["id"], row["active"], row["attention"]) == (theirs, False, "ask")
    claude.close()


@pytest.mark.parametrize("key", ["appearance.threads_scope", "codex.threads_scope"])
def test_scope_setting_is_remembered_and_defaults_to_project(key):
    assert Config()[key] == "project"
    Config().update({key: "all"})
    assert Config()[key] == "all"
    with pytest.raises(ValueError):
        Config().update({key: "cokolwiek"})
    assert Config()[key] == "all"
