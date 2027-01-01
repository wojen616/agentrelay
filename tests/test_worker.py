"""Przejście z Chat do Workera: instrukcja rozpoznania intencji, katalog zadania, kontekst i załączniki (atrapa Codexa)."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_codex import codex, repo  # noqa: F401  (fixtury)
from test_core import env, picture, xdg  # noqa: F401

from claude_overlay.codex import api

TEXT = "sprawdz co zostalo zakonczone z threadow claude, pokomituj co sie da, wypchnij na git i zainstaluj najnowsza wersje"


@pytest.fixture
def worker(codex, tmp_path):  # noqa: F811
    codex.start()
    app = codex.service.app
    app.codex = codex.service

    def create(spec=None, **options):
        return api.task_create(app, {"goal": TEXT, "operation": "write", "kind": "implement", **(spec or {})}, **options)

    def folder(name):
        return str(repo(tmp_path, name))  # zapis w izolacji wymaga repozytorium Git

    codex.__dict__.update(app=app, create=create, folder=folder)
    return codex


def chat_with_folder(worker, path, **options):
    cid = worker.chats().create_conversation(**options)["id"]
    worker.chats().set_fields(cid, cwd=path)
    return cid


def test_folder_chosen_for_the_chat_reaches_the_task(worker):
    """Regresja: przycisk pokazywał folder rozmowy, a zlecenie go nie czytało („Wybierz folder roboczy dla zadania”)."""
    root = Path(worker.folder("claude_ui"))
    path = root / "claude_overlay"  # jak u użytkownika: podfolder repozytorium
    path.mkdir()
    task = worker.create(source_chat=chat_with_folder(worker, str(path)))
    assert task["cwd"] == str(path) and task["operation"] == "write"
    assert task["conversation_id"] == task["chat"] and task["chat"]  # zadanie należy do rozmowy, z której wyszło
    assert worker.finished(task["id"])["status"] == "completed", worker.service.db.task(task["id"])
    row = worker.service.db.task(task["id"])
    started = [c["params"] for c in worker.calls("thread/start") if c["params"]["sandbox"] == "workspace-write"]
    tree = worker.service.worktrees_dir() / task["id"]  # drzewo bez zmian jest już sprzątnięte
    assert row["repo"] == str(root) and started[-1]["cwd"] == str(tree / "claude_overlay"), (row, started)


def test_folder_precedence_chat_then_project_then_default(worker):
    chosen, of_project, default = (worker.folder(n) for n in ("rozmowy", "projektu", "domyslny"))
    project = worker.store.save_project({"name": "Gra", "folder": of_project})["id"]
    worker.cfg.set("codex.workdir", default)
    assert worker.create({"goal": "a"}, source_chat=chat_with_folder(worker, chosen), project_id=project)["cwd"] == chosen
    assert worker.create({"goal": "b"}, source_chat=worker.chats().create_conversation(project)["id"], project_id=project)["cwd"] == of_project
    assert worker.create({"goal": "c"}, source_chat=worker.chats().create_conversation()["id"])["cwd"] == default
    assert worker.create({"goal": "d"})["cwd"] == default


def test_missing_folder_is_still_reported(worker):
    with pytest.raises(ValueError, match="Wybierz folder"):
        worker.create(source_chat=worker.chats().create_conversation()["id"])
    with pytest.raises(ValueError, match="Nie ma takiego folderu"):
        worker.create(source_chat=chat_with_folder(worker, "/nie/ma/takiego"))
    assert not worker.service.db.tasks()


def test_attachments_reach_codex_and_survive_cleanup(worker):
    path = worker.folder("p")
    note = worker.media.add_bytes(b"notatka z zalacznika\n", "n.txt")
    image = worker.media.add_image(picture(), "obraz")
    task = worker.create({"attachments": [note["id"], image["id"]]}, source_chat=chat_with_folder(worker, path))
    worker.finished(task["id"])
    items = worker.calls("turn/start")[-1]["params"]["input"]
    assert [i["type"] for i in items].count("localImage") == 1
    text = "\n".join(i.get("text", "") for i in items)
    assert TEXT in text and "notatka z zalacznika" in text and "- n.txt" in text
    used = {a["id"] for a in worker.store.orphan_attachments(time.time() + 60)}
    assert not used & {note["id"], image["id"]}


def test_only_chat_asks_the_model_to_recognise_work(worker):
    _, reply = worker.reply(TEXT)
    assert reply["text"].endswith('<tryb_worker operacja="write"/>')
    assert "tryb_worker" in worker.calls("thread/start")[-1]["params"]["developerInstructions"]
    _, reply = worker.reply(TEXT, mode="workshop")
    assert "tryb_worker" not in reply["text"]
    assert "tryb_worker" not in worker.calls("thread/start")[-1]["params"]["developerInstructions"]


def test_handover_context_is_the_chat_before_the_message(worker):
    cid, _ = worker.reply("Pracujemy nad overlayem")
    worker.reply(TEXT, cid)
    worker.reply("i jeszcze to: pokomituj", cid)
    source = [m for m in worker.chats().thread(cid) if m["role"] == "user"][-1]
    text = api.handover_context(worker.app, cid, source["id"])
    assert "Użytkownik: Pracujemy nad overlayem" in text and f"Użytkownik: {TEXT}" in text and "Codex: codex0" in text
    assert "i jeszcze to" not in text and "tryb_worker" not in text
    first = worker.chats().thread(cid)[0]
    assert api.handover_context(worker.app, cid, first["id"]) == ""
    with pytest.raises(ValueError):
        api.handover_context(worker.app, worker.chats().create_conversation()["id"], source["id"])
