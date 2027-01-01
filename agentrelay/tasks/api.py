"""Metody Task Center: przegląd, lista z filtrami, „przeczytane” i działania, których nie ma w `codex.task_*`."""
from __future__ import annotations

import shlex
import shutil
import subprocess
from typing import TYPE_CHECKING

from ..codex.detect import environment
from ..services.api import rpc
from .store import ACTIVE, ERRORS, UNFINISHED

if TYPE_CHECKING:
    from ..app import App

FILTERS = {"all": (), "active": ACTIVE, "waiting": ("queued", "paused", "rate_limited"), "attention": ("approval", "input", *ERRORS),
           "completed": ("completed",), "failed": ERRORS}


def needs_attention(task: dict) -> bool:
    """Czeka na decyzję albo skończyło się błędem, którego użytkownik jeszcze nie widział."""
    return task["status"] in ("approval", "input") or task["status"] in ERRORS and not task["seen"]


def row(app: App, task: dict) -> dict:
    """Wiersz listy: bez wyniku i treści zlecenia, bo te czyta się dopiero po rozwinięciu."""
    spec, result = task["spec"], task["result"] or {}
    asking = app.codex.tasks.asks.get(task["id"])
    return {**{k: task[k] for k in ("id", "title", "status", "stage", "source", "priority", "integration", "created_at", "started_at",
                                     "finished_at", "error", "provider", "role", "model", "outcome", "question", "heartbeat", "seen",
                                     "conversation_id", "group_id", "parent_id", "resume_at")},
            "project": spec.get("project"), "operation": spec["operation"], "kind": spec["kind"], "cwd": spec["cwd"],
            "summary": (result.get("summary") or "")[:400], "ask": asking[0] if asking else None,
            "full_access": app.codex.tasks.has_full(task["id"])}


@rpc("tasks.overview")
def overview(app: App, project: str = "") -> dict:
    tasks = [t for t in app.codex.db.tasks(limit=500) if not project or t["spec"].get("project") == project]
    return {"active": [row(app, t) for t in tasks if t["status"] in (*ACTIVE, "approval", "input")][:20],
            "running": sum(t["status"] in ACTIVE for t in tasks),
            "queued": sum(t["status"] in FILTERS["waiting"] for t in tasks),
            "attention": sum(needs_attention(t) for t in tasks),
            "unseen": sum(t["status"] == "completed" and not t["seen"] for t in tasks),
            "paused": app.codex.tasks.paused}


@rpc("tasks.list")
def listing(app: App, filter: str = "all", project: str = "", provider: str = "", query: str = "", limit: int = 100) -> dict:
    needle = query.casefold().strip()

    def match(task: dict) -> bool:
        if filter == "attention" and not needs_attention(task):
            return False
        if project and task["spec"].get("project") != (None if project == "none" else project):
            return False
        if provider and task["provider"] != provider:
            return False
        return not needle or needle in " ".join((task["id"], task["title"], task["spec"]["goal"], (task["result"] or {}).get("summary", ""))).casefold()

    found = [t for t in app.codex.db.tasks(FILTERS.get(filter, ()), 1000) if match(t)]
    return {"tasks": [row(app, t) for t in found[:max(1, min(500, int(limit)))]], "total": len(found)}


@rpc("tasks.seen")
def seen(app: App, id: str = "") -> None:
    """Bez `id`: wszystkie zakończone."""
    ids = [id] if id else [t["id"] for t in app.codex.db.tasks(("completed", "cancelled", *ERRORS), 1000) if not t["seen"]]
    for tid in ids:
        if not app.codex.db.task(tid)["seen"]:
            app.codex.db.update_task(tid, seen=1)
    if ids:
        app.codex.emit_tasks()


@rpc("tasks.resume")
def resume(app: App, id: str) -> None:
    app.codex.tasks.resume(id)


@rpc("tasks.open_session", gui=True)
def open_session(app: App, id: str) -> dict:
    command, folder = app.codex.tasks.open_session(id)
    return {"opened": open_terminal(command, folder), "command": shlex.join(command)}


def open_terminal(command: list[str], folder: str) -> bool:
    """Program dostawcy w nowym oknie terminala, bez kluczy API z naszego środowiska."""
    for terminal in (["konsole", "--workdir", folder, "-e"], ["gnome-terminal", f"--working-directory={folder}", "--"], ["x-terminal-emulator", "-e"]):
        if shutil.which(terminal[0]):
            subprocess.Popen([*terminal, *command], cwd=folder, env=environment(command[0]), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return False


@rpc("tasks.answer")
def answer(app: App, id: str, text: str) -> None:
    app.codex.tasks.answer(id, text)


@rpc("tasks.hold")
def hold(app: App, id: str, on: bool) -> None:
    app.codex.tasks.hold(id, on)


@rpc("tasks.reassign")
def reassign(app: App, id: str, provider: str, model: str = "") -> None:
    app.codex.tasks.reassign(id, provider, model)


@rpc("tasks.handoff")
def handoff(app: App, id: str, provider: str = "", note: str = "") -> dict:
    return row(app, app.codex.collab.handoff(id, provider, note))


@rpc("tasks.review")
def review(app: App, id: str, provider: str = "") -> dict:
    return row(app, app.codex.collab.review(id, provider))


@rpc("tasks.fix")
def fix(app: App, id: str, note: str = "", verify: bool = True) -> dict:
    return row(app, app.codex.collab.fix(id, note, verify))


def _place(app: App, conversation_id: str | None, project_id: str | None) -> tuple[str | None, str]:
    """(projekt, katalog) nowej analizy: z rozmowy, z której ją zlecono."""
    if conversation_id:
        project_id = project_id or app.store.conversation(conversation_id)["project_id"]
    folder = app.store.project(project_id)["folder"] if project_id else ""
    return project_id, folder or app.config["codex.workdir"]


@rpc("tasks.opinion")
def opinion(app: App, question: str, provider: str = "", context: str = "", conversation_id: str | None = None,
            project_id: str | None = None) -> dict:
    project_id, folder = _place(app, conversation_id, project_id)
    return row(app, app.codex.collab.opinion(question, provider, context, conversation_id, project_id, folder))


@rpc("tasks.compare")
def compare(app: App, goal: str, providers: list, conversation_id: str | None = None, project_id: str | None = None,
            summarize: bool = True) -> list[dict]:
    project_id, folder = _place(app, conversation_id, project_id)
    made = app.codex.collab.compare(goal, [str(p) for p in providers], conversation_id, project_id, folder, summarize)
    return [row(app, t) for t in made]


@rpc("projects.summary")
def project_summary(app: App, id: str | None = None) -> dict:
    return app.codex.project_summary(id)
