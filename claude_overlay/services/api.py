"""Metody udostępnione frontendowi. Każda ma jawną sygnaturę; reszta aplikacji jest niedostępna z JS."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import __version__, paths
from ..config import EFFORTS, PAD_ACTIONS, SHORTCUTS
from ..core import transfer
from ..core.media import BadFile
from ..core.secrets import hint
from ..i18n import tr
from ..providers import claude_code

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
METHODS: dict[str, tuple[Callable, bool]] = {}


def rpc(name: str, gui: bool = False):
    """gui=True: metoda dotyka okien, schowka lub dialogów i musi biec w wątku głównym."""
    def wrap(fn: Callable) -> Callable:
        METHODS[name] = (fn, gui)
        return fn
    return wrap


# ---- stan --------------------------------------------------------------------
@rpc("app.boot")
def boot(app: App, view: str) -> dict:
    return {"version": __version__, "view": view, "settings": app.config.all(), "models": app.models, "efforts": EFFORTS,
            "shortcuts": {k: {"label": v[1], "can_global": v[3]} for k, v in SHORTCUTS.items()}, "pad_actions": PAD_ACTIONS,
            "key": key_state(app), "active": app.engine.active(), "current": app.current, "limits": app.engine.limits,
            "game_mode": app.game_mode, "eye": app.eye, "lists": lists(app), "codex": app.codex.state()}


@rpc("app.lists")
def lists(app: App) -> dict:
    s = app.store
    return {"conversations": s.conversations(), "folders": s.folders(), "projects": s.projects()}


@rpc("app.current")
def get_current(app: App) -> str | None:
    return app.current


@rpc("app.set_current")
def set_current(app: App, id: str | None) -> None:
    if id:
        app.store.mark_opened(id)
    app.current = id


@rpc("app.diagnostics", gui=True)
def diagnostics(app: App) -> dict:
    return app.diagnostics()


@rpc("app.quit", gui=True)
def quit_app(app: App) -> None:
    app.quit()


# ---- rozmowy -----------------------------------------------------------------
@rpc("chat.open")
def chat_open(app: App, id: str) -> dict:
    s = app.store
    live, active = dict(app.engine.live), id in app.engine.active()
    messages = [{**m, **live[m["id"]]} if m["status"] == "streaming" and m["id"] in live else m for m in s.thread(id)]
    return {"conversation": s.conversation(id), "messages": messages, "active": active, "draft": s.draft(id), "usage": s.usage_total(id),
            "ask": app.engine.pending(id), "wait": app.engine.waiting(id), "queue": app.engine.queued(id), "threads": threads(app, id)}


def threads(app: App, cid: str) -> list[dict]:
    active = set(app.engine.active())
    out = []
    for t in app.store.threads(cid):
        asking = bool(app.engine.pending(t["id"]))
        attention = "ask" if asking else "" if t["id"] in active else t["attention"]
        out.append({**t, "active": t["id"] in active, "asking": asking, "attention": attention, "unread": t["id"] in app.unread})
    return out


@rpc("thread.viewing", gui=True)
def thread_viewing(app: App, view: str, id: str | None = None) -> None:
    app.viewing[view] = id
    if id in app.unread:
        app.unread.discard(id)
        parent = app.store.conversation(id)["thread_of"]
        app.emit("thread", {"conversation": parent})


@rpc("thread.done")
def thread_done(app: App, id: str, done: bool) -> None:
    if done and id in app.engine.active():
        raise ValueError(tr("api.thread_busy"))
    app.store.set_done(id, done)
    if done:  # zakończony wątek nie powinien sam wrócić do pracy
        app.engine.drop_wait(id)
    app.emit("thread", {"conversation": app.store.conversation(id)["thread_of"]})


@rpc("chat.archived")
def chat_archived(app: App) -> list:
    return app.store.conversations(archived=True)


@rpc("chat.update")
def chat_update(app: App, id: str, changes: dict) -> dict:
    conv = app.store.update_conversation(id, changes)
    app.emit("lists", {})
    app.emit("conversation", conv)
    return conv


@rpc("chat.delete")
def chat_delete(app: App, id: str) -> None:
    family = [id, *(t["id"] for t in app.store.threads(id))]
    if set(family) & set(app.engine.active()):
        raise ValueError(tr("api.stop_chat_first"))
    app.store.delete_conversation(id)
    for cid in family:
        app.engine.queue.pop(cid, None)
        app.unread.discard(cid)
    if app.current == id:
        app.current = None
    app.emit("deleted", {"id": id})
    app.emit("lists", {})


@rpc("chat.duplicate")
def chat_duplicate(app: App, id: str, upto: str | None = None) -> dict:
    conv = app.store.duplicate_conversation(id, upto)
    app.emit("lists", {})
    return conv


@rpc("chat.search")
def chat_search(app: App, query: str) -> list:
    return app.store.search(query)


@rpc("chat.send")
def chat_send(app: App, id: str | None, text: str, attachments: list, options: dict | None = None) -> dict:
    options = options or {}
    if not text.strip() and not attachments:
        raise ValueError(tr("common.empty_message"))
    parent = options.get("thread_of")
    cid = id or app.store.create_conversation(options.get("project_id"), options.get("model"), params=options.get("params"),
                                              thread_of=parent, anchor_id=options.get("anchor_id"))["id"]
    reply = app.engine.send(cid, text, attachments)
    app.store.save_draft(id or (f"side:{parent}" if parent else "new"), "", [])
    if not app.store.conversation(cid)["thread_of"]:  # wątek nie zastępuje rozmowy widocznej w oknie
        app.current = cid
    app.emit("lists", {})
    return {"conversation": cid, "message": reply["id"]}


@rpc("chat.edit")
def chat_edit(app: App, id: str, message: str, text: str, attachments: list) -> None:
    app.engine.edit(id, message, text, attachments)
    app.emit("lists", {})


@rpc("chat.retry")
def chat_retry(app: App, id: str, message: str) -> None:
    app.engine.retry(id, message)


@rpc("chat.continue")
def chat_continue(app: App, id: str) -> None:
    app.engine.resume(id)


@rpc("chat.stop")
def chat_stop(app: App, id: str) -> None:
    app.engine.stop(id)


@rpc("chat.resume_now")
def chat_resume_now(app: App, id: str) -> None:
    app.engine.resume_now(id)


@rpc("chat.cancel_wait")
def chat_cancel_wait(app: App, id: str) -> None:
    app.engine.cancel_wait(id)


@rpc("chat.queue")
def chat_queue(app: App, id: str, text: str, attachments: list) -> None:
    app.engine.enqueue(id, text, attachments)
    app.store.save_draft(id, "", [])


@rpc("chat.interject")
def chat_interject(app: App, id: str, text: str) -> None:
    if not app.engine.interject(id, text):
        app.engine.enqueue(id, text, [])
    app.store.save_draft(id, "", [])


@rpc("chat.unqueue")
def chat_unqueue(app: App, id: str, item: str) -> dict | None:
    found = app.engine.unqueue(id, item)
    return found and {"text": found["text"], "attachments": [app.store.attachment(a) for a in found["attachments"]]}


@rpc("chat.interject_queued")
def chat_interject_queued(app: App, id: str, item: str) -> None:
    found = app.engine.unqueue(id, item)
    if found and not app.engine.interject(id, found["text"]):
        app.engine.enqueue(id, found["text"], found["attachments"])


@rpc("chat.resume_queue")
def chat_resume_queue(app: App, id: str) -> None:
    app.engine.dispatch(id)


@rpc("chat.answer")
def chat_answer(app: App, id: str, ask: str, decision: str) -> None:
    app.engine.answer(id, ask, decision)


@rpc("chat.variant")
def chat_variant(app: App, id: str, message: str) -> None:
    if id in app.engine.active():
        raise ValueError(tr("api.wait_generation"))
    app.store.select_variant(id, message)
    app.emit("thread", {"conversation": id})


@rpc("draft.save")
def draft_save(app: App, key: str, text: str, attachments: list) -> None:
    app.store.save_draft(key, text, attachments)


@rpc("draft.get")
def draft_get(app: App, key: str) -> dict:
    return app.store.draft(key)


# ---- foldery i projekty ------------------------------------------------------
@rpc("folder.save")
def folder_save(app: App, name: str, id: str | None = None) -> dict:
    row = app.store.save_folder(name, id)
    app.emit("lists", {})
    return row


@rpc("folder.delete")
def folder_delete(app: App, id: str) -> None:
    app.store.delete_folder(id)
    app.emit("lists", {})


@rpc("project.get")
def project_get(app: App, id: str) -> dict:
    return app.store.project(id)


@rpc("project.pick_folder", gui=True)
def project_pick_folder(app: App, start: str = "") -> dict | None:
    return app.desktop.pick_directory(tr("files.project_folder"), start if Path(start).is_dir() else str(Path.home()))


@rpc("project.save")
def project_save(app: App, values: dict, id: str | None = None, folder: str | None = None) -> dict:
    """`folder`: token z natywnego dialogu, "" odpina folder, None nic nie zmienia. Samej ścieżki strona nie może podać."""
    values = {k: v for k, v in values.items() if k != "folder"}
    if folder is not None:
        values["folder"] = app.desktop.take_paths(folder)[0] if folder else ""
    row = app.store.save_project(values, id)
    app.emit("lists", {})
    return row


@rpc("project.delete")
def project_delete(app: App, id: str) -> None:
    app.store.delete_project(id)
    app.emit("lists", {})


@rpc("project.files")
def project_files(app: App, id: str, attachments: list) -> dict:
    row = app.store.set_project_files(id, attachments)
    app.emit("lists", {})
    return row


# ---- załączniki --------------------------------------------------------------
def add_files(app: App, files: list) -> dict:
    added, errors = [], []
    for f in files:
        try:
            added.append(app.media.add_file(f))
        except BadFile as exc:
            errors.append(str(exc))
    return {"attachments": added, "errors": errors, "text": ""}


@rpc("files.pick", gui=True)
def files_pick(app: App) -> dict:
    return app.desktop.pick_files()


@rpc("files.add")
def files_add(app: App, token: str) -> dict:
    """Ścieżki wybiera użytkownik w natywnym dialogu; strona zna tylko jednorazowy token."""
    return add_files(app, app.desktop.take_paths(token))


@rpc("files.text")
def files_text(app: App, id: str) -> dict:
    row = app.store.attachment(id)
    if row["kind"] != "text":
        raise ValueError(tr("api.no_text_preview"))
    text = app.media.read(row).decode("utf-8")
    return {"text": text[:200_000], "truncated": len(text) > 200_000}


@rpc("files.open", gui=True)
def files_open(app: App, id: str) -> None:
    app.desktop.open_file(app.media.path(app.store.attachment(id)))


@rpc("clipboard.read", gui=True)
def clipboard_read(app: App) -> dict:
    return app.desktop.read_clipboard()


@rpc("clipboard.add")
def clipboard_add(app: App, token: str) -> dict:
    return app.desktop.take_clipboard(token)


@rpc("clipboard.write", gui=True)
def clipboard_write(app: App, text: str) -> None:
    app.desktop.write_clipboard(text)


# ---- screenshoty -------------------------------------------------------------
@rpc("shot.take", gui=True)
def shot_take(app: App, mode: str = "region") -> None:
    if mode not in ("region", "screen", "all"):
        raise ValueError(tr("common.unknown_mode"))
    app.desktop.take_screenshot(mode)


@rpc("screen.grab")
def screen_grab(app: App) -> dict:
    return app.grab_screen()


@rpc("screen.look", gui=True)
def screen_look(app: App) -> None:
    app.trigger("look")


@rpc("screen.eye")
def screen_eye(app: App, on: bool) -> None:
    app.eye = bool(on)
    app.emit("eye", {"on": app.eye})


# ---- okna --------------------------------------------------------------------
@rpc("window.action", gui=True)
def window_action(app: App, view: str, action: str, value: Any = None) -> Any:
    return app.windows.action(view, action, value)


@rpc("keyboard.show", gui=True)
def keyboard_show(app: App) -> bool:
    return app.desktop.show_keyboard()


# ---- ustawienia --------------------------------------------------------------
@rpc("settings.set", gui=True)
def settings_set(app: App, values: dict) -> dict:
    values = {k: v for k, v in values.items() if k not in ("data.dir", "tools.folder", "codex.path", "codex.workdir")}
    app.config.update(values)
    app.settings_changed(set(values))
    return app.config.all()


@rpc("tools.folder", gui=True)
def tools_folder(app: App, reset: bool = False) -> None:
    """Folder roboczy Claude; zmienia go tylko natywny dialog albo powrót do katalogu domowego."""
    choice = None if reset else app.desktop.pick_directory(tr("files.work_folder"), app.config["tools.folder"] or str(Path.home()))
    if reset or choice:
        app.config.set("tools.folder", "" if reset else app.desktop.take_paths(choice["token"])[0])
        app.settings_changed({"tools.folder"})


@rpc("shortcuts.status", gui=True)
def shortcuts_status(app: App) -> dict:
    return app.shortcuts.status()


@rpc("shortcuts.check", gui=True)
def shortcuts_check(app: App, action: str, keys: str) -> dict:
    return app.shortcuts.check(action, keys)


def key_state(app: App) -> dict:
    key = app.vault.peek("anthropic")
    return {"loaded": app.key_loaded, "present": bool(key), "hint": hint(key) if key else "", "persistent": app.vault.persistent, "plan": app.plan}


@rpc("plan.usage")
def plan_usage(app: App, force: bool = False) -> dict:
    """Krótka pamięć podręczna: oba okna pytają o to samo."""
    cached = app.usage_cache
    if cached and time.time() - cached["fetched"] < (10 if force else 60):
        return cached
    app.usage_cache = claude_code.usage()
    return app.usage_cache


@rpc("key.state")
def key_get(app: App) -> dict:
    return key_state(app)


@rpc("key.set")
def key_set(app: App, key: str) -> dict:
    key = key.strip()
    if not key.startswith("sk-ant-") or len(key) < 20 or any(c.isspace() for c in key):
        raise ValueError(tr("api.bad_key"))
    if key.startswith("sk-ant-admin"):
        raise ValueError(tr("api.admin_key"))
    app.vault.set("anthropic", key)
    app.emit("models", app.models)
    state = key_state(app)
    app.emit("key", state)
    return state


@rpc("key.delete")
def key_delete(app: App) -> dict:
    try:
        app.vault.delete("anthropic")
    finally:
        app.emit("key", key_state(app))
    return key_state(app)


@rpc("plan.check")
def plan_check(app: App) -> dict:
    app.refresh_plan()
    app.adopt_plan()
    app.emit("models", app.models)
    app.emit("key", key_state(app))
    return app.plan


@rpc("models.refresh")
def models_refresh(app: App) -> list:
    app.set_models(app.engine.fetch_models())
    return app.models


# ---- dane --------------------------------------------------------------------
@rpc("data.info")
def data_info(app: App) -> dict:
    d = app.store.directory
    size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    cache = sum(f.stat().st_size for f in paths.cache_dir().rglob("*") if f.is_file())
    backups = sorted((d / "backups").glob("*.zip"), reverse=True)
    return {"dir": str(d), "size": size, "cache": cache, "log": str(paths.state_dir() / "claude-overlay.log"),
            "backups": [{"name": b.name, "size": b.stat().st_size} for b in backups]}


@rpc("data.export_pick", gui=True)
def export_pick(app: App, format: str, id: str | None = None) -> str | None:
    if format not in ("md", "txt", "json"):
        raise ValueError(tr("api.unknown_format"))
    title = app.store.conversation(id)["title"] if id else f"claude-overlay-{datetime.now():%Y-%m-%d}"
    return app.desktop.pick_save(f"{transfer.safe_name(title)}.{format}")


@rpc("data.export")
def export(app: App, token: str, format: str, id: str | None = None) -> str:
    target = Path(app.desktop.take_paths(token)[0])
    if format == "json":
        ids = [id] if id else [c["id"] for flag in (False, True) for c in app.store.conversations(flag)]
        content = transfer.export_json(app.store, app.media, ids)
    elif id:
        content = transfer.export_text(app.store, id, format == "md")
    else:
        raise ValueError(tr("api.export_all_json"))
    target.write_text(content, "utf-8")
    return str(target)


@rpc("data.import_pick", gui=True)
def import_pick(app: App) -> str | None:
    return app.desktop.pick_open(tr("files.chats_filter"))


@rpc("data.import")
def import_data(app: App, token: str) -> list:
    ids = transfer.import_file(app.store, app.media, Path(app.desktop.take_paths(token)[0]))
    app.emit("lists", {})
    return ids


@rpc("data.backup")
def backup(app: App) -> str:
    target = app.store.directory / "backups" / f"{tr('backup.manual_prefix')}-{datetime.now():%Y-%m-%d-%H%M%S}.zip"
    return str(transfer.backup(app.store, app.media, target))


@rpc("data.restore_pick", gui=True)
def restore_pick(app: App) -> str | None:
    return app.desktop.pick_open(tr("files.backup_filter"), app.store.directory / "backups")


@rpc("data.restore", gui=True)
def restore(app: App, token: str) -> None:
    app.restore_backup(Path(app.desktop.take_paths(token)[0]))


@rpc("data.move_pick", gui=True)
def move_pick(app: App) -> dict | None:
    return app.desktop.pick_directory()


@rpc("data.move", gui=True)
def move(app: App, token: str) -> str:
    return app.move_data(Path(app.desktop.take_paths(token)[0]))


@rpc("data.clear_cache")
def clear_cache(app: App) -> dict:
    return {"bytes": app.media.clear_cache(), "attachments": app.media.collect_garbage()}


# ---- integracja z systemem ---------------------------------------------------
@rpc("system.state")
def system_state(app: App) -> dict:
    from ..desktop import integration
    return {"autostart": integration.autostart_enabled(), "installed": integration.desktop_file().exists(), "steam": integration.steam_available()}


@rpc("system.autostart")
def system_autostart(app: App, enabled: bool) -> bool:
    from ..desktop import integration
    integration.set_autostart(bool(enabled))
    return integration.autostart_enabled()


@rpc("system.add_to_steam")
def system_add_to_steam(app: App) -> None:
    from ..desktop import integration
    integration.add_to_steam()


def dispatch(app: App, method: str, raw: str) -> str:
    """Wykonuje metodę i zawsze zwraca JSON: {ok, value} albo {ok, error}."""
    try:
        args = json.loads(raw)
        if not isinstance(args, dict):
            raise ValueError(tr("api.bad_args"))
        value = METHODS[method][0](app, **args)
        return json.dumps({"ok": True, "value": value}, ensure_ascii=False)
    except Exception as exc:
        from ..providers.base import ProviderError
        if isinstance(exc, ProviderError):
            message = str(exc)
        elif isinstance(exc, (ValueError, RuntimeError)) and not isinstance(exc, json.JSONDecodeError):
            message = str(exc)
        elif isinstance(exc, KeyError) and exc.args and " " in str(exc.args[0]):
            message = str(exc.args[0])
        elif isinstance(exc, OSError):
            message = tr("api.file_error", detail=exc.strerror or type(exc).__name__)
        else:
            log.exception("RPC %s nie powiodło się", method)
            message = tr("common.internal_error")
        return json.dumps({"ok": False, "error": message}, ensure_ascii=False)
