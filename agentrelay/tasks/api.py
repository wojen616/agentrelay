"""Metody Task Center: przegląd, lista z filtrami, „przeczytane” i działania, których nie ma w `codex.task_*`."""
from __future__ import annotations

import shlex
import shutil
import subprocess
from typing import TYPE_CHECKING

from ..codex.detect import environment
from ..services.api import rpc
from .store import ATTENTION, ERRORS, FILTERS

if TYPE_CHECKING:
    from ..app import App

PAGE = 100
FINISHED = ("completed", "cancelled", *ERRORS)



def row(app: App, task: dict) -> dict:
    """Wiersz listy z `summaries` (albo z pełnego rekordu zadania): wynik i zlecenie czyta się dopiero po rozwinięciu."""
    if "spec" in task:
        spec, result = task["spec"], task["result"] or {}
        task = {**task, "project": spec.get("project"), "operation": spec["operation"], "kind": spec["kind"], "cwd": spec["cwd"],
                "session_provider": spec.get("session_provider"), "summary": (result.get("summary") or "")[:400],
                "initiator": spec.get("by"), "ask_id": spec.get("ask_id")}
    asking = app.codex.tasks.asks.get(task["id"])
    session = app.codex.tasks.session_actions({**task, "spec": {"session_provider": task["session_provider"]}})
    return {**{k: task[k] for k in ("id", "title", "status", "stage", "source", "priority", "integration", "created_at", "started_at",
                                     "finished_at", "error", "provider", "role", "model", "outcome", "question", "heartbeat", "seen",
                                     "conversation_id", "group_id", "parent_id", "resume_at", "project", "operation", "kind", "cwd", "attempts")},
            **session, "summary": task["summary"] or "", "initiator": task["initiator"] or "", "ask_id": task["ask_id"] or "", "ask": asking[0] if asking else None,
            "asks_each_command": app.codex.tasks.asks_each_command({"provider": task["provider"], "spec": {"operation": task["operation"]}}),
            "full_access": app.codex.tasks.has_full(task["id"])}


@rpc("tasks.overview")
def overview(app: App, project: str = "") -> dict:
    db = app.codex.db
    counts = db.tally({"running": FILTERS["active"], "queued": FILTERS["waiting"], "attention": ATTENTION,
                       "unseen": "status='completed' AND seen=0"}, project or None)
    live = db.summaries("status IN ('starting','running','approval','input')", project=project or None, limit=20)
    return {"active": [row(app, t) for t in live], **counts, "paused": app.codex.tasks.paused}


@rpc("tasks.list")
def listing(app: App, filter: str = "all", project: str = "", provider: str = "", query: str = "", limit: int = PAGE,
            offset: int = 0) -> dict:
    db, where = app.codex.db, FILTERS.get(filter, "1")
    terms = {"project": project or None, "provider": provider, "query": query}
    found = db.summaries(where, **terms, limit=max(1, min(500, int(limit))), offset=max(0, int(offset)))
    return {"tasks": [row(app, t) for t in found], "total": db.count(where, **terms), "page": PAGE}


@rpc("tasks.seen")
def seen(app: App, id: str = "") -> None:
    """Bez `id`: wszystkie zakończone."""
    sql = f"UPDATE tasks SET seen=1 WHERE seen=0 AND status IN ({','.join('?' * len(FINISHED))})"
    with app.codex.db.store.tx() as con:
        changed = con.execute(sql + (" AND id=?" if id else ""), (*FINISHED, *([id] if id else []))).rowcount
    if id and not changed:  # otwarte zadanie, które jeszcze trwa
        changed = int(not app.codex.db.task(id)["seen"])
        if changed:
            app.codex.db.update_task(id, seen=1)
    if changed:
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


@rpc("tasks.handoff_preview")
def tasks_handoff_preview(app: App, id: str, provider: str = "") -> dict:
    return app.codex.collab.handoff_preview(id, provider)


@rpc("tasks.handoff")
def handoff(app: App, id: str, provider: str = "", note: str = "") -> dict:
    return row(app, app.codex.collab.handoff(id, provider, note))


@rpc("tasks.review")
def review(app: App, id: str, provider: str = "") -> dict:
    return row(app, app.codex.collab.review(id, provider))


@rpc("tasks.fix_preview")
def tasks_fix_preview(app: App, id: str) -> dict:
    return app.codex.collab.fix_preview(id)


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
