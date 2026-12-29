"""Metody modułu Codex dla interfejsu. Strona nigdy nie podaje ścieżek: katalogi wybiera natywny dialog."""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import PAD_ACTIONS
from ..i18n import tr
from ..services.api import rpc
from . import context
from .chats import REFINE
from .client import CodexError
from .runner import failure

if TYPE_CHECKING:
    from ..app import App

EDITABLE = {"title": str, "pinned": bool, "model": str, "effort": str, "kind": str, "project_id": (str, type(None)), "prompt": str}


def _wait(app: App, coro, timeout: float = 60):
    try:
        return app.engine.submit(coro).result(timeout)
    except CodexError as exc:
        raise ValueError(failure(exc)["message"]) from None


@rpc("codex.boot")
def boot(app: App, view: str) -> dict:
    s = app.codex
    return {"view": view, "settings": app.config.all(), "state": s.state(), "projects": app.store.projects(), "game_mode": app.game_mode,
            "chats": s.db.chats(), "docked": app.windows.docked(), "pad_actions": PAD_ACTIONS}


@rpc("codex.state")
def state(app: App) -> dict:
    return app.codex.state()


@rpc("codex.refresh")
def refresh(app: App) -> dict:
    """Ponowne wykrycie instalacji i logowania."""
    _wait(app, app.codex.redetect())
    return app.codex.state()


@rpc("codex.usage")
def usage(app: App, force: bool = False) -> dict:
    s = app.codex
    if force or time.time() - s.usage_data["updated"] > 30:
        _wait(app, s.refresh_usage())
    return s.usage_data


# ---- rozmowy -----------------------------------------------------------------
@rpc("codex.chats")
def chats(app: App, query: str = "") -> list:
    active = set(app.codex.chats.active())
    return [{**c, "active": c["id"] in active} for c in app.codex.db.chats(query)]


def _chat(app: App, cid: str) -> dict:
    s = app.codex
    chat = s.db.chat(cid)
    live = dict(s.chats.live)
    messages = [{**m, **live[m["id"]]} if m["status"] == "streaming" and m["id"] in live else m for m in s.db.messages(cid)]
    draft = chat.pop("draft") or {}
    files = [app.store.attachment(a) for a in draft.get("attachments", [])]
    return {"chat": chat, "messages": messages, "busy": cid in s.chats.active(), "draft": {"text": draft.get("text", ""), "attachments": files}}


@rpc("codex.open")
def open_chat(app: App, id: str) -> dict:
    return _chat(app, id)


@rpc("codex.new")
def new_chat(app: App, kind: str = "chat", project_id: str | None = None) -> dict:
    if kind not in ("chat", "workshop"):
        raise ValueError(tr("common.unknown_mode"))
    values = {"project_id": project_id} if project_id else {}
    if project_id:
        folder = app.store.project(project_id)["folder"]
        values["cwd"] = folder if folder and Path(folder).is_dir() else ""
    return _chat(app, app.codex.db.create_chat(kind, **values)["id"])


@rpc("codex.send")
def send(app: App, id: str, text: str, attachments: list) -> dict:
    result = app.codex.chats.send(id, text, attachments)
    app.codex.db.update_chat(id, draft={})
    app.codex.emit_chat(id)
    return result


@rpc("codex.stop")
def stop(app: App, id: str) -> None:
    app.codex.chats.stop(id)


@rpc("codex.edit")
def edit(app: App, id: str, message: str, text: str, attachments: list) -> None:
    app.codex.chats.edit(id, message, text, attachments)
    app.codex.emit_chat(id)


@rpc("codex.retry")
def retry(app: App, id: str) -> None:
    app.codex.chats.retry(id)
    app.codex.emit_chat(id)


@rpc("codex.draft")
def draft(app: App, id: str, text: str, attachments: list) -> None:
    app.codex.db.update_chat(id, draft={"text": text, "attachments": attachments} if text or attachments else {})


@rpc("codex.update")
def update(app: App, id: str, changes: dict) -> None:
    s = app.codex
    for key, value in changes.items():
        if key not in EDITABLE or not isinstance(value, EDITABLE[key]):
            raise ValueError(tr("store.field", key=key))
    if changes.get("kind") not in (None, "chat", "workshop") or "kind" in changes and s.db.chat(id)["kind"] == "task":
        raise ValueError(tr("common.unknown_mode"))
    if "title" in changes:
        changes["title"] = changes["title"].strip()[:200] or tr("common.new_chat")
    if "pinned" in changes:
        changes["pinned"] = int(changes["pinned"])
    s.db.update_chat(id, **changes)
    s.emit_chat(id)
    s.emit_lists()


@rpc("codex.delete")
def delete(app: App, id: str) -> None:
    if id in app.codex.chats.active():
        raise ValueError(tr("api.stop_chat_first"))
    app.codex.db.delete_chat(id)
    app.codex.emit("codex_deleted", {"chat": id})
    app.codex.emit_lists()


@rpc("codex.pick_folder", gui=True)
def pick_folder(app: App, id: str | None = None, reset: bool = False) -> str | None:
    """Katalog rozmowy albo, bez `id`, domyślny katalog roboczy modułu."""
    s = app.codex
    current = (s.db.chat(id)["cwd"] if id else app.config["codex.workdir"]) or str(Path.home())
    choice = None if reset else app.desktop.pick_directory(tr("files.work_folder"), current)
    if not reset and not choice:
        return None
    path = "" if reset else app.desktop.take_paths(choice["token"])[0]
    if id:
        s.db.update_chat(id, cwd=path)
        s.emit_chat(id)
    else:
        app.config.set("codex.workdir", path)
        app.settings_changed({"codex.workdir"})
    return path


@rpc("codex.pick_program", gui=True)
def pick_program(app: App, reset: bool = False) -> None:
    token = None if reset else app.desktop.pick_open(f"Codex (codex*);;{tr('files.all')} (*)", Path.home() / ".local" / "bin")
    if reset or token:
        app.config.set("codex.path", "" if reset else app.desktop.take_paths(token)[0])
        app.settings_changed({"codex.path"})


# ---- sesje z samego Codexa ----------------------------------------------------
@rpc("codex.sessions")
def sessions(app: App, query: str = "") -> list:
    """Sesje zapisane przez Codexa (także z terminala), przez oficjalne `thread/list`."""
    app.codex.require_active()
    params = {"limit": 40, "sortKey": "updated_at", "sourceKinds": ["cli", "vscode", "appServer"]}
    if query.strip():
        params["searchTerm"] = query.strip()
    data = _wait(app, app.codex.client.request("thread/list", params))["data"]
    return [{"id": t["id"], "title": (t.get("name") or t.get("preview") or t["id"])[:120], "cwd": t.get("cwd") or "", "updated": t.get("updatedAt"),
             "imported": app.codex.db.chat_by_thread(t["id"])} for t in data if not t.get("ephemeral")]


@rpc("codex.import")
def import_session(app: App, thread: str) -> dict:
    s = app.codex
    s.require_active()
    if known := s.db.chat_by_thread(thread):
        return _chat(app, known)
    info = _wait(app, s.client.request("thread/read", {"threadId": thread}))["thread"]
    turns = _wait(app, s.client.request("thread/turns/list", {"threadId": thread, "limit": 100, "sortDirection": "asc", "itemsView": "full"}))["data"]
    title = " ".join((info.get("name") or info.get("preview") or thread).split())[:80]
    chat = s.db.create_chat("chat", thread_id=thread, title=title, cwd=info.get("cwd") or "")
    for turn in turns:
        said, answered = [], []
        for item in turn.get("items") or []:
            if item.get("type") == "userMessage":
                said += [c.get("text", "") for c in item.get("content") or [] if c.get("type") == "text"]
            elif item.get("type") == "agentMessage":
                answered.append(item.get("text", ""))
        if said:
            s.db.add_message(chat["id"], "user", "\n\n".join(said), turn_id=turn.get("id"), created_at=turn.get("startedAt"))
        if answered:
            s.db.add_message(chat["id"], "assistant", "\n\n".join(answered), turn_id=turn.get("id"), created_at=turn.get("completedAt"))
    s.emit_lists()
    return _chat(app, chat["id"])


# ---- Prompt Workshop -----------------------------------------------------------
@rpc("codex.refine")
def refine(app: App, id: str, action: str, prompt: str) -> None:
    if action not in REFINE or not prompt.strip():
        raise ValueError(tr("common.empty_message"))
    s = app.codex
    s.db.save_prompt(prompt, id)
    s.db.update_chat(id, prompt=prompt, kind="workshop")
    s.chats.send(id, f"{REFINE[action]}\n\n````prompt\n{prompt}\n````", [])
    s.emit_chat(id)


@rpc("codex.prompt_save")
def prompt_save(app: App, id: str, text: str) -> None:
    app.codex.db.update_chat(id, prompt=text)


@rpc("codex.versions")
def versions(app: App, id: str) -> list:
    return app.codex.db.prompts(id)


@rpc("codex.version_add")
def version_add(app: App, id: str, text: str) -> None:
    app.codex.db.save_prompt(text, id)


@rpc("codex.templates")
def templates(app: App) -> list:
    return app.codex.db.prompts(template=True)


@rpc("codex.template_save")
def template_save(app: App, title: str, text: str) -> None:
    if not title.strip() or not text.strip():
        raise ValueError(tr("store.empty_name"))
    app.codex.db.save_prompt(text, title=title.strip(), template=True)


@rpc("codex.prompt_delete")
def prompt_delete(app: App, id: str) -> None:
    app.codex.db.delete_prompt(id)


# ---- zadania i panel agentów ---------------------------------------------------
def _summary(task: dict) -> dict:
    spec = task["spec"]
    return {**{k: task[k] for k in ("id", "title", "status", "stage", "source", "priority", "integration", "created_at", "started_at",
                                     "finished_at", "error", "model", "conversation_id", "chat_id", "resume_at")},
            "operation": spec["operation"], "kind": spec["kind"], "cwd": spec["cwd"], "files": spec["files"], "depends": spec["depends"]}


@rpc("codex.tasks")
def tasks(app: App) -> dict:
    s = app.codex
    claude = []
    for cid in app.engine.active():
        try:
            conv = app.store.conversation(cid)
        except KeyError:
            continue
        asking = app.engine.pending(cid)
        claude.append({"id": cid, "title": conv["title"], "thread_of": conv["thread_of"], "stage": app.engine.stages.get(cid, ""),
                       "asking": bool(asking), "since": app.engine.started.get(cid)})
    asks = {tid: entry[0] for tid, entry in s.tasks.asks.items()}
    return {"tasks": [{**_summary(t), "ask": asks.get(t["id"])} for t in s.db.tasks(limit=100)], "claude": claude, "paused": s.tasks.paused,
            "usage": s.usage_data, "active": s.active_module}


@rpc("codex.task")
def task(app: App, id: str) -> dict:
    s = app.codex
    row = s.db.task(id)
    messages = s.db.messages(row["chat_id"]) if row["chat_id"] else []
    reply = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
    tokens = s.db.chat(row["chat_id"])["tokens"] if row["chat_id"] else None
    return {**_summary(row), "sent": row["sent"], "result": row["result"], "tokens": tokens, "worktree": row["worktree"],
            "branch": row["branch"], "output": reply and {k: reply[k] for k in ("text", "thinking", "ops", "status")},
            "ask": s.tasks.asks[id][0] if id in s.tasks.asks else None}


@rpc("codex.task_folder", gui=True)
def task_folder(app: App) -> dict | None:
    return app.desktop.pick_directory(tr("files.work_folder"), app.config["codex.workdir"] or str(Path.home()))


@rpc("codex.task_create")
def task_create(app: App, spec: dict, title: str = "", priority: int = 0, folder: str = "", project_id: str | None = None,
                conversation_id: str | None = None) -> dict:
    """`folder`: token z natywnego dialogu; bez niego folder projektu albo domyślny katalog modułu."""
    spec = {k: v for k, v in spec.items() if k != "cwd"}
    cwd = app.desktop.take_paths(folder)[0] if folder else ""
    if not cwd and project_id:
        cwd = app.store.project(project_id)["folder"]
    if not cwd and (spec.get("kind") not in ("consult", "plan") or spec.get("operation", "read") != "read"):
        cwd = app.config["codex.workdir"]
    row = app.codex.tasks.create(title, {**spec, "cwd": cwd}, "user", priority, conversation_id, project_id=project_id)
    return _summary(row)


@rpc("codex.task_preview")
def task_preview(app: App, spec: dict, title: str = "", project_id: str | None = None) -> str:
    """Co zostanie przekazane do OpenAI, zanim zadanie powstanie."""
    project = app.store.project(project_id) if project_id else None
    fields = {k: str(spec.get(k) or "") for k in ("goal", "description", "context", "constraints", "criteria", "output")}
    spec = {**fields, "operation": spec.get("operation", "read"), "kind": spec.get("kind", "analyze"), "files": spec.get("files") or []}
    return context.build(title or fields["goal"][:60], spec, project, [], app.config["codex.context"],
                         spec["operation"] != "read" and app.config["codex.isolation"] == "worktree")


@rpc("codex.task_approve")
def task_approve(app: App, id: str, remember: bool = False) -> None:
    app.codex.tasks.approve(id, remember)


@rpc("codex.task_reject")
def task_reject(app: App, id: str) -> None:
    app.codex.tasks.reject(id)


@rpc("codex.task_cancel")
def task_cancel(app: App, id: str) -> None:
    app.codex.tasks.cancel(id)


@rpc("codex.task_retry")
def task_retry(app: App, id: str) -> None:
    app.codex.tasks.retry(id)


@rpc("codex.pause")
def pause(app: App, on: bool) -> None:
    app.codex.tasks.pause(on)


@rpc("codex.task_diff")
def task_diff(app: App, id: str) -> dict:
    state = app.codex.tasks.review(id)
    return {**state, "diff": context.clip(state["diff"], 200_000)}


@rpc("codex.task_apply")
def task_apply(app: App, id: str, allow_outside: bool = False) -> list:
    return app.codex.tasks.apply(id, allow_outside)


@rpc("codex.task_discard")
def task_discard(app: App, id: str) -> None:
    app.codex.tasks.discard(id)


@rpc("codex.review_message")
def review_message(app: App, conversation: str, message: str) -> dict:
    """„Ask Codex for Review” przy odpowiedzi Claude: kliknięcie jest zgodą na przekazanie tej treści."""
    m = app.store.message(message)
    if m["conversation_id"] != conversation or not m["text"].strip():
        raise ValueError(tr("common.bad_message"))
    project_id = app.store.conversation(conversation)["project_id"]
    cwd = app.store.project(project_id)["folder"] if project_id else app.config["codex.workdir"]
    spec = {"goal": tr("codex.review_goal"), "kind": "review", "operation": "read", "context": context.clip(m["text"], 40_000),
            "cwd": cwd if cwd and Path(cwd).is_dir() else ""}
    return _summary(app.codex.tasks.create(tr("codex.review_title"), spec, "user", 0, conversation, project_id=project_id))


@rpc("codex.shot", gui=True)
def shot(app: App, mode: str = "region") -> None:
    if mode not in ("region", "screen", "all"):
        raise ValueError(tr("common.unknown_mode"))
    app.desktop.take_screenshot(mode, "codex")


@rpc("codex.show_task", gui=True)
def show_task(app: App, id: str) -> None:
    app.codex.db.task(id)
    app.show_codex({"task": id})


@rpc("codex.open_settings", gui=True)
def open_settings(app: App) -> None:
    app.send_to_claude({"settings": "codex"})


# ---- okno i przekazywanie między agentami ---------------------------------------
@rpc("codex.window", gui=True)
def window(app: App, action: str) -> None:
    w = app.windows
    if action == "open":
        app.show_codex()
    elif action == "dock":
        app.config.set("codex.docked", not app.config["codex.docked"])
        app.settings_changed({"codex.docked"})
        app.show_codex()
    elif action == "compact":
        app.config.set("codex.compact", not app.config["codex.compact"])
        app.settings_changed({"codex.compact"})
    elif action == "pin":
        app.config.set("codex.always_on_top", not app.config["codex.always_on_top"])
        app.settings_changed({"codex.always_on_top"})
    elif action == "minimize":
        w.minimize_codex()
    elif action == "close":
        w.close_codex()
    else:
        raise ValueError(tr("window.unknown_action"))


@rpc("codex.to_claude", gui=True)
def to_claude(app: App, text: str, attachments: list | None = None, new_session: bool = False, run: bool = False) -> None:
    """Domyślnie tekst ląduje w edytorze Claude do sprawdzenia; `run` wysyła od razu."""
    rows = [app.store.attachment(a) for a in attachments or []]
    app.send_to_claude({"text": text, "attachments": rows, "new": bool(new_session), "run": bool(run)})


@rpc("codex.from_claude", gui=True)
def from_claude(app: App, conversation: str, message: str, kind: str = "chat", fragment: str = "") -> None:
    """„Send to Codex”: treść i załączniki trafiają do edytora Codexa; nic nie idzie dalej bez kliknięcia Wyślij.
    Zaznaczony fragment idzie zamiast całej wiadomości, bez załączników."""
    m = app.store.message(message)
    if m["conversation_id"] != conversation:
        raise ValueError(tr("common.bad_message"))
    quoted = (fragment.strip() or m["text"].strip()).replace("\n", "\n> ")
    app.show_codex({"text": f"{tr('codex.from_claude')}\n\n> {quoted}\n\n" if quoted else "", "attachments": [] if fragment.strip() else m["attachments"], "kind": kind,
                    "project_id": app.store.conversation(conversation)["project_id"]})
