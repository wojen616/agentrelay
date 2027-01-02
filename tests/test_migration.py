"""Migracja z Claude Overlay na kopii danych w tymczasowych katalogach XDG."""
import json
import sqlite3
import zipfile

import pytest

from agentrelay import legacy, migration, paths
from agentrelay.config import Config
from agentrelay.core import db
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
    """Obca baza w nowym miejscu to konflikt: obie zostają, konfiguracja się nie przełącza."""
    store = Store(paths.default_data_dir())
    store.save_draft("new", "nowa aplikacja", [])
    store.close()
    with pytest.raises(migration.MigrationError, match="inna baza"):
        migration.run()
    assert migration.status().get("state") != "done" and not (paths.config_dir() / "settings.json").exists()
    assert (old["data"] / "history.sqlite3").is_file()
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


def old_database(folder, schema=13):
    """Baza w kształcie sprzed przebudowy (schemat 13), zrobiona samym SQL, a nie obecnym `Store`."""
    folder.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(folder / "history.sqlite3", isolation_level=None)
    con.create_function("fold", 1, db.fold, deterministic=True)
    for script in db.MIGRATIONS[:schema]:
        con.executescript(script)
    con.execute(f"PRAGMA user_version={schema}")
    con.execute("INSERT INTO conversations(id,title,created_at,updated_at,opened_at) VALUES('c1','Stara',1,1,1)")
    con.execute("INSERT INTO messages(id,conversation_id,role,text,created_at) VALUES('m1','c1','user','z własnego katalogu',1)")
    con.execute("UPDATE conversations SET leaf_id='m1'")
    con.execute("INSERT INTO codex_tasks(id,title,spec,status,source,created_at) VALUES('t1','Audyt','{}','completed','user',1)")
    con.close()


def tables(database):
    con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        return con.execute("PRAGMA user_version").fetchone()[0], {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


@pytest.mark.parametrize("interrupt", [None, "_data", "_settings"])
def test_custom_data_folder_is_copied_and_never_opened_in_place(old, tmp_path, monkeypatch, interrupt):
    custom = tmp_path / "dysk" / legacy.APP_ID
    old_database(custom)
    (old["config"] / "settings.json").write_text(json.dumps({"data.dir": str(custom)}))
    if interrupt:
        with monkeypatch.context() as m:
            m.setattr(migration, interrupt, lambda *a, **k: (_ for _ in ()).throw(OSError("przerwano")))
            with pytest.raises(OSError):
                migration.run()
    report = migration.run()
    target = tmp_path / "dysk" / "agentrelay"
    assert report["state"] == "done" and report["data_dir"] == str(target)
    assert Config().data_dir() == target
    store = Store(target)  # to tutaj AgentRelay zmienia schemat
    assert [m["text"] for m in store.thread("c1")] == ["z własnego katalogu"]
    assert store._one("SELECT title FROM tasks WHERE id='t1'")["title"] == "Audyt"
    store.close()
    version, names = tables(custom / "history.sqlite3")
    assert version == 13 and "codex_tasks" in names and "tasks" not in names  # dawna aplikacja nadal ją otworzy
    archive = zipfile.ZipFile(report["backup"])
    archive.extract("history.sqlite3", tmp_path / "z-kopii")
    assert tables(tmp_path / "z-kopii" / "history.sqlite3")[0] == 13  # kopia to ta baza, której naprawdę używano


def test_missing_custom_data_folder_stops_the_migration(old, tmp_path):
    (old["config"] / "settings.json").write_text(json.dumps({"data.dir": str(tmp_path / "odlaczony")}))
    with pytest.raises(migration.MigrationError):
        migration.run()
    assert not (paths.config_dir() / "settings.json").exists() and not (paths.default_data_dir() / "history.sqlite3").exists()
