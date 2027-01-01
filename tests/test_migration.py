"""Migracja z Claude Overlay na kopii danych w tymczasowych katalogach XDG."""
import json
import sqlite3
import zipfile

import pytest

from agentrelay import legacy, migration, paths
from agentrelay.core.media import Media
from agentrelay.core.store import Store


@pytest.fixture
def old(tmp_path, monkeypatch):
    for var, name in (("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(var, str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    data = tmp_path / "data" / legacy.APP_ID
    store = Store(data)
    project = store.save_project({"name": "LightRec", "context": "ustalenia"})
    chat = store.create_conversation(project["id"])
    first = store.add_message(chat["id"], "user", "pytanie o wydajność")
    store.add_message(chat["id"], "assistant", "odpowiedź", first["id"])
    store.save_draft("new", "szkic", [])
    # WAL zostaje niescalony, jak po działającej aplikacji.
    (data / "attachments" / "ab").mkdir(parents=True)
    (data / "attachments" / "ab" / "plik.txt").write_text("załącznik")
    config = tmp_path / "config" / legacy.APP_ID
    config.mkdir(parents=True)
    (config / "settings.json").write_text(json.dumps({"appearance.theme": "light", "shortcuts.keys": {"toggle": "Ctrl+Alt+K"}}))
    (tmp_path / "state" / legacy.APP_ID / "review" / "repo").mkdir(parents=True)
    (tmp_path / "state" / legacy.APP_ID / "review" / "repo" / "HEAD").write_text("x")
    (tmp_path / "state" / legacy.APP_ID / "codex-worktrees" / "abc").mkdir(parents=True)
    yield {"store": store, "data": data, "config": config, "chat": chat["id"]}
    store.close()


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.name.endswith("-shm")}


def test_copies_everything_and_leaves_old_untouched(old):
    before = snapshot(old["data"]) | snapshot(old["config"])
    report = migration.run()
    assert report["state"] == "done" and report["rows"]["messages"] == 2 and report["rows"]["projects"] == 1
    assert snapshot(old["data"]) | snapshot(old["config"]) == before
    store = Store(paths.default_data_dir())
    assert [m["text"] for m in store.thread(old["chat"])] == ["pytanie o wydajność", "odpowiedź"]
    assert store.projects()[0]["name"] == "LightRec"
    assert store.draft("new")["text"] == "szkic"
    store.close()
    assert (paths.default_data_dir() / "attachments" / "ab" / "plik.txt").read_text() == "załącznik"
    assert json.loads((paths.config_dir() / "settings.json").read_text())["appearance.theme"] == "light"
    assert (paths.state_dir() / "review" / "repo" / "HEAD").is_file()
    assert report["worktrees_left_in_place"] == [str(paths.state_dir().with_name(legacy.APP_ID) / "codex-worktrees" / "abc")]
    assert {"history.sqlite3", "settings.json"} <= set(zipfile.ZipFile(report["backup"]).namelist())


def test_runs_once(old):
    migration.run()
    store = Store(paths.default_data_dir())
    store.save_draft("new", "zmienione po migracji", [])
    store.close()
    assert not migration.needed()
    migration.run()
    store = Store(paths.default_data_dir())
    assert store.draft("new")["text"] == "zmienione po migracji"
    assert len(store.conversations()) == 1
    store.close()


@pytest.mark.parametrize("stage", ["_data", "_settings", "_copy_tree"])
def test_interrupted_migration_resumes(old, monkeypatch, stage):
    def boom(*args, **kwargs):
        raise OSError("przerwano")
    with monkeypatch.context() as m:
        m.setattr(migration, stage, boom)
        with pytest.raises(OSError):
            migration.run()
    assert migration.needed()
    report = migration.run()
    assert report["state"] == "done"
    store = Store(paths.default_data_dir())
    assert len(store.thread(old["chat"])) == 2
    store.close()
    assert len(list((paths.config_dir() / "backups").glob("*.zip"))) == 1


def test_never_overwrites_existing_new_data(old):
    store = Store(paths.default_data_dir())
    store.save_draft("new", "nowa aplikacja", [])
    store.close()
    assert migration.run()["data"] == "kept-existing"
    store = Store(paths.default_data_dir())
    assert store.draft("new")["text"] == "nowa aplikacja"
    store.close()


def test_damaged_database_stops_without_marker(old):
    old["store"].close()
    for name in ("history.sqlite3-wal", "history.sqlite3-shm"):
        (old["data"] / name).unlink(missing_ok=True)
    (old["data"] / "history.sqlite3").write_bytes(b"to nie jest baza" * 100)
    with pytest.raises((sqlite3.DatabaseError, migration.MigrationError)):
        migration.run()
    assert not (paths.default_data_dir() / "history.sqlite3").exists()
    assert migration.status().get("state") != "done"


def test_nothing_to_migrate(tmp_path, monkeypatch):
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(var, str(tmp_path / var))
    assert not migration.needed()
    assert migration.run() == {}
