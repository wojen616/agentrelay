"""Metody udostępnione frontendowi. Każda ma jawną sygnaturę; reszta aplikacji jest niedostępna z JS."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import __version__, paths
from ..config import EFFORTS, SHORTCUTS
from ..core import transfer
from ..core.media import BadFile
from ..core.secrets import hint
from ..desktop import links
from ..i18n import tr
from ..providers import claude_code
from ..tasks.store import UNFINISHED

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


MODES = ("chat", "workshop")  # tryby rozmowy Codexa; Claude ma tylko „chat”


class Scope:
    """Na czym działają wspólne metody: historia, silnik i okna jednego modułu (Claude albo Codex)."""

    def __init__(self, app: App, module: str = "claude"):
        self.app, self.module, self.claude = app, module, module == "claude"

    @property
    def store(self):
        return self.app.store if self.claude else self.app.codex.engine.store

    @property
    def engine(self):
        return self.app.engine if self.claude else self.app.codex.engine

    def emit(self, name: str, payload: Any) -> None:
        self.app.emit(name, payload, "" if self.claude else "codex")

    @property
    def current(self) -> str | None:
        return self.app.current if self.claude else self.app.codex.current

    @current.setter
    def current(self, value: str | None) -> None:
        if self.claude:
            self.app.current = value
        else:
            self.app.codex.current = value

    @property
    def eye(self) -> bool:
        return self.app.eye if self.claude else self.app.codex.eye

    @eye.setter
    def eye(self, on: bool) -> None:
        if self.claude:
            self.app.eye = on
        else:  # osobno: włączenie w jednym module nie może wysyłać ekranu drugiemu dostawcy
            self.app.codex.eye = on

    def draft_key(self, key: str) -> str:
        """Szkic nowej rozmowy i nowego wątku jest osobny w każdym module."""
        return f"codex:{key}" if not self.claude and (key == "new" or key.startswith(("new:", "side:"))) else key


def _own_conversations(s: Scope, args: dict) -> None:
    """Numer rozmowy z drugiego modułu to błąd: jego silnik nie może czytać, zmieniać ani wysyłać tej historii."""
    for cid in (args.get("id"), (args.get("options") or {}).get("thread_of")):
        row = isinstance(cid, str) and s.app.store._one("SELECT module FROM conversations WHERE id=?", cid)
        if row and row["module"] != s.module:
            raise ValueError(tr("api.other_module"))


def shared(name: str, gui: bool = False):
    """Rejestruje metodę dla obu modułów: `name` dla Claude i `codex.name` dla Codexa."""
    def wrap(fn: Callable) -> Callable:
        def bind(module: str) -> Callable:
            def run(app: App, **args: Any) -> Any:
                s = Scope(app, module)
                if name.startswith(("chat.", "thread.")):
                    _own_conversations(s, args)
                return fn(s, **args)
            return run
        METHODS[name] = (bind("claude"), gui)
        METHODS[f"codex.{name}"] = (bind("codex"), gui)
        return fn
    return wrap


# ---- stan --------------------------------------------------------------------
@rpc("app.boot")
def boot(app: App, view: str) -> dict:
    return {"version": __version__, "view": view, "settings": app.config.all(), "models": app.models, "efforts": EFFORTS, "consultants": app.consultants(),
            "unsent": pending_chat(app), "held": app.config["session.held"], "shortcuts": {k: {"label": v[1], "can_global": v[3]} for k, v in SHORTCUTS.items()}, "key": key_state(app), "active": app.engine.active(), "current": app.current, "limits": app.engine.limits,
            "game_mode": app.game_mode, "eye": app.eye, "lists": lists(Scope(app)), "codex": app.codex.state()}


@rpc("providers.list")
def providers_list(app: App) -> list:
    """Dostawcy z ich stanem, możliwościami i modelami: interfejs pokazuje tylko to, co naprawdę działa."""
    return app.adapters.describe()


@rpc("providers.refresh")
def providers_refresh(app: App) -> list:
    for adapter in app.adapters:
        app.engine.submit(adapter.refresh()).result(90)
    app.emit("models", app.models)
    return app.adapters.describe()


# ---- role i profile -------------------------------------------------------------
@rpc("roles.get")
def roles_get(app: App, project_id: str | None = None) -> dict:
    return app.roles.describe(project_id)


def _roles_changed(app: App) -> dict:
    state = app.roles.describe()
    app.emit("roles", state)
    app.emit("settings", app.config.all())
    return state


def _changing_roles(app: App, change: Callable[[], None], chat: str | None = None, follow: bool = False) -> dict:
    # RPC wykonuje pula wątków. Dwa zapisy nie mogą odczytać tego samego starego słownika ról.
    with app.engine._syncing:
        return _apply_roles(app, change, chat, follow)


def _apply_roles(app: App, change: Callable[[], None], chat: str | None, follow: bool) -> dict:
    row = chat and app.store._one("SELECT module FROM conversations WHERE id=?", chat)
    if row and row["module"] != "claude":
        raise ValueError(tr("api.other_module"))
    before = app.engine.defaults()
    change()
    held = app.engine.hold_defaults(before, chat)
    if held:
        app.emit("defaults", held)
    if row and follow:
        _follow_consultant(app, chat, before)
    return {**_roles_changed(app), "held": held}


def _follow_consultant(app: App, cid: str, before: dict) -> None:
    conv = app.store.conversation(cid)
    # Także starszy frontend może przysłać follow=True. Tylko czat bez przypisania i bez odpowiedzi.
    if conv["thread_of"] or conv["model"] or cid in app.engine.active() or app.engine.last_model(cid):
        return
    try:
        model = app.engine.default_model(conv["project_id"])
    except ValueError:
        return
    params = {**conv["params"]}
    previous = conv["model"] or app.engine.last_model(cid) or before.get(conv["project_id"]) or ""
    if access := app.engine.kept_access(previous, model, params.get("access", "")):
        params["access"] = access
    conv = app.store.update_conversation(cid, {"model": model, "params": params})
    app.emit("conversation", app.engine.pin_conversation(conv))


@rpc("roles.set")
def roles_set(app: App, role: str, values: dict, project_id: str | None = None, chat: str | None = None, follow: bool = False) -> dict:
    if not set(values) <= {"provider", "model", "effort", "instructions"} and not (project_id and values == {"inherit": True}):
        raise ValueError(tr("api.bad_args"))
    change = (lambda: _set_project_role(app, project_id, role, values)) if project_id else (lambda: app.roles.set(role, values))
    return _changing_roles(app, change, chat, follow and role == "consultant")


def _set_project_role(app: App, project_id: str, role: str, values: dict) -> None:
    app.roles.check(role)
    own = app.store.project_roles(project_id)
    if values == {"inherit": True}:
        # Powrót do globalnych bez kasowania lokalnej pamięci modeli.
        own[role] = app.roles.updated(role, own.get(role, {}), {"provider": ""})
        own[role].pop("auto", None)
        own[role].pop("effort", None)
    else:
        own[role] = app.roles.updated(role, own.get(role, {}), values, project_id)
    app.store.save_project_roles(project_id, own)


@rpc("roles.swap")
def roles_swap(app: App, first: str = "consultant", second: str = "worker", project_id: str | None = None,
               chat: str | None = None, follow: bool = False) -> dict:
    """W projekcie zamiana dotyczy tylko jego przypisań."""
    def change() -> None:
        if not project_id:
            return app.roles.swap(first, second)
        with app.store.tx():
            for role, values in app.roles.swapped(first, second, project_id).items():
                _set_project_role(app, project_id, role, values)
    return _changing_roles(app, change, chat, follow and "consultant" in (first, second))


@rpc("roles.consultant")
def roles_consultant(app: App, project_id: str | None = None) -> dict:
    """Model i wysiłek, którymi konsultant tego projektu naprawdę odpowie."""
    model = app.engine.default_model(project_id)
    return {"model": model, "effort": app.engine.effort_for({"params": {}, "project_id": project_id}, model)}


@rpc("roles.assign_all")
def roles_assign_all(app: App, provider: str) -> dict:
    return _changing_roles(app, lambda: app.roles.assign_all(provider))


@rpc("roles.add")
def roles_add(app: App, id: str, name: str) -> dict:
    app.roles.add_custom(id, name)
    return _roles_changed(app)


@rpc("roles.remove")
def roles_remove(app: App, id: str) -> dict:
    app.roles.remove_custom(id)
    return _roles_changed(app)


@rpc("profiles.save")
def profiles_save(app: App, name: str) -> dict:
    app.roles.save_profile(name)
    return _roles_changed(app)


@rpc("profiles.load")
def profiles_load(app: App, name: str) -> dict:
    return _changing_roles(app, lambda: app.roles.load_profile(name))


@rpc("profiles.delete")
def profiles_delete(app: App, name: str) -> dict:
    app.roles.delete_profile(name)
    return _roles_changed(app)


@shared("app.lists")
def lists(s: Scope) -> dict:
    store = s.store
    return {"conversations": store.conversations(), "folders": store.folders(), "projects": store.projects()}


@shared("app.current")
def get_current(s: Scope) -> str | None:
    return s.current


@rpc("app.pending")
def pending_chat(app: App) -> dict | None:
    """Projekt niezapisanej nowej rozmowy, gdy to ona jest aktywna."""
    pending = None if app.current else app.config["session.pending"]
    if not pending:
        return None
    known = {p["id"] for p in app.store.projects()}
    return {"project_id": pending["project_id"] if pending["project_id"] in known else None}


@shared("app.set_current")
def set_current(s: Scope, id: str | None, project: str | None = None) -> None:
    """`project`: projekt niezapisanej jeszcze rozmowy (`id` puste)."""
    if id:
        s.store.mark_opened(id)
        if s.store.clear_seen(id):
            s.emit("activity_changed", {})
    if s.claude and (id or s.current):  # niezapisana rozmowa, której dotyczył zachowany tryb, została porzucona
        s.app.config.set("session.held", {})
    s.current = id
    if s.claude:
        s.app.config.set("session.pending", None if id else {"project_id": project})


@rpc("app.diagnostics", gui=True)
def diagnostics(app: App) -> dict:
    return app.diagnostics()


@rpc("app.quit", gui=True)
def quit_app(app: App) -> None:
    app.quit()


# ---- rozmowy -----------------------------------------------------------------
@shared("chat.open")
def chat_open(s: Scope, id: str) -> dict:
    store = s.store
    live, active = dict(s.engine.live), id in s.engine.active()
    messages = [{**m, **live[m["id"]]} if m["status"] == "streaming" and m["id"] in live else m for m in store.thread(id)]
    review = s.app.codex.reviews.view(id, messages) if s.claude else None
    return {"conversation": store.conversation(id), "review": review, "messages": messages, "active": active, "draft": store.draft(id), "usage": store.usage_total(id),
            "ask": s.engine.pending(id), "wait": s.engine.waiting(id), "queue": s.engine.queued(id), "threads": threads(s, id),
            "interjections": s.engine.interjections(id)}


def threads(s: Scope, cid: str) -> list[dict]:
    return thread_states(s, s.store.threads(cid))


@shared("thread.all")
def thread_all(s: Scope) -> list[dict]:
    return thread_states(s, s.store.all_threads())


def thread_states(s: Scope, rows: list[dict]) -> list[dict]:
    """Dokłada do wątków to, co wie silnik i aplikacja, a czego nie ma w bazie."""
    active = set(s.engine.active())
    out = []
    for t in rows:
        asking = bool(s.engine.pending(t["id"]))
        attention = "ask" if asking else "" if t["id"] in active else t["attention"]
        out.append({**t, "active": t["id"] in active, "asking": asking, "attention": attention, "unread": t["id"] in s.app.unread})
    return out


STATES = ("working", "asking", "error", "paused", "unread")
ATTENTION_STATES = {"question": "asking", "interrupted": "asking", "unfinished": "asking", "error": "error", "unread": "unread"}
TASK_STATES = {"starting": "working", "running": "working", "approval": "asking", "input": "asking", "queued": "paused", "paused": "paused",
               "rate_limited": "paused"}


@shared("activity.get")
def activity(s: Scope) -> dict:
    """Co się dzieje w rozmowach: `threads` dla każdej rozmowy osobno, `chats` razem z jej wątkami,
    `recent` czas ostatniej aktywności oznaczonych czatów.

    Liczone z tego, co i tak śledzą silnik, baza i kolejka Workera. Interfejs pyta tylko po zdarzeniu o zmianie.
    """
    found: list[tuple[str, str, str]] = []  # (rozmowa, główny czat, stan)
    active = set(s.engine.active())
    for cid in active:
        try:
            parent = s.store.conversation(cid)["thread_of"]
        except KeyError:  # usunięta w międzyczasie
            continue
        found.append((cid, parent or cid, "asking" if s.engine.pending(cid) else "working"))
    for row in s.store.marked():
        state = "paused" if row["waiting"] else ATTENTION_STATES.get(row["attention"])
        if state and row["id"] not in active:
            found.append((row["id"], row["thread_of"] or row["id"], state))
    for task in s.store.chat_tasks():
        state = TASK_STATES[task["status"]]
        if state != "paused" or s.app.codex.active_module:  # przy wyłączonym module kolejka stoi i nic nie zapowiada
            found.append((task["id"], task["thread_of"] or task["id"], state))
    seen = {cid for cid, _, _ in found}
    for cid in set(s.app.unread) - seen:  # wątki z odpowiedzią, której nikt nie widział
        try:
            conv = s.store.conversation(cid)
        except KeyError:
            continue
        if conv["module"] == s.module and not conv["archived"]:
            found.append((cid, conv["thread_of"] or cid, "unread"))
    out: dict[str, dict] = {"chats": {}, "threads": {}}
    for cid, chat, state in found:
        for group, key in (("threads", cid), ("chats", chat)):
            out[group].setdefault(key, dict.fromkeys(STATES, 0))[state] += 1
    out["recent"] = s.store.last_activity(list(out["chats"]))
    return out


@shared("thread.viewing", gui=True)
def thread_viewing(s: Scope, view: str, id: str | None = None) -> None:
    s.app.viewing[view] = id
    if id in s.app.unread:
        s.app.unread.discard(id)
        s.emit("activity_changed", {})
        parent = s.store.conversation(id)["thread_of"]
        s.emit("thread", {"conversation": parent})


@shared("thread.done")
def thread_done(s: Scope, id: str, done: bool) -> None:
    if done and id in s.engine.active():
        raise ValueError(tr("api.thread_busy"))
    s.store.set_done(id, done)
    if done:  # zakończony wątek nie powinien sam wrócić do pracy
        s.engine.drop_wait(id)
    s.emit("thread", {"conversation": s.store.conversation(id)["thread_of"]})


@shared("chat.archived")
def chat_archived(s: Scope) -> list:
    return s.store.conversations(archived=True)


def _require_still(s: Scope, ids: list[str]) -> None:
    """Rozmowa z pracą w toku albo zawieszoną zostaje w swoim projekcie: jej kontekst powstał w nim."""
    active = set(s.engine.active())
    if any(cid in active or s.store.wait(cid) or s.engine.queued(cid) for cid in ids):
        raise ValueError(tr("api.move_busy"))
    # Zadanie w tle jeszcze odda tu swój wynik, więc rozmowa musi na niego poczekać w swoim projekcie.
    marks, unfinished = ",".join("?" * len(ids)), ",".join("?" * len(UNFINISHED))
    if ids and s.app.store._one(
            f"SELECT 1 AS x FROM tasks WHERE status IN ({unfinished}) AND (conversation_id IN ({marks}) "
            f"OR json_extract(spec,'$.chat') IN ({marks}) OR id IN (SELECT ref FROM messages WHERE kind='task' AND conversation_id IN ({marks}))) "
            f"UNION ALL SELECT 1 FROM outbox WHERE conversation_id IN ({marks}) LIMIT 1", *UNFINISHED, *ids, *ids, *ids, *ids):
        raise ValueError(tr("api.move_tasks"))


def _keep_access(s: Scope, before: dict, changes: dict) -> dict:
    """Zmiana modelu nie poszerza dostępu. Rozszerzenie to osobny wybór trybu."""
    params = changes.get("params", before["params"])
    if params.get("access", "") != before["params"].get("access", ""):  # użytkownik właśnie sam wybrał tryb
        return changes
    try:
        model = changes["model"] or s.engine.default_model(before["project_id"])
        previous = before["model"] or s.engine.default_model(before["project_id"])
        access = s.engine.kept_access(previous, model, params.get("access", ""))
    except ValueError:
        return changes
    return changes if access == params.get("access", "") else {**changes, "params": {**params, "access": access}}


@rpc("chat.kept_access")
def chat_kept_access(app: App, model: str, previous: str = "", access: str = "", project_id: str | None = None) -> str:
    """To samo dla rozmowy, której jeszcze nie ma w bazie."""
    default = app.engine.default_model(project_id)
    return app.engine.kept_access(previous or default, model or default, access)


@shared("chat.update")
def chat_update(s: Scope, id: str, changes: dict) -> dict:
    if changes.get("mode") not in (None, *MODES):
        raise ValueError(tr("common.unknown_mode"))
    before = s.store.conversation(id)
    if changes.get("model") and before["model"] and "params" not in changes:
        if s.engine.provider_id(before["model"]) != s.engine.provider_id(changes["model"]):
            changes = {**changes, "params": {k: v for k, v in before["params"].items() if k != "effort"}}
    if "project_id" in changes and changes["project_id"] != before["project_id"]:
        root = before["thread_of"] or id
        _require_still(s, [root, *(t["id"] for t in s.store.threads(root))])
    if s.claude and "params" in changes and changes["params"].get("access", "") != before["params"].get("access", ""):
        try:
            provider = s.engine.provider_id(changes.get("model") or before["model"] or s.engine.default_model(before["project_id"]))
            changes = {**changes, "params": {**changes["params"], "access_for": provider}}
        except ValueError:
            pass
    elif s.claude and "model" in changes:
        changes = _keep_access(s, before, changes)
    with s.store.tx():
        conv = s.store.update_conversation(id, changes)
        if changes.get("model") and conv["model"] != before["model"]:
            s.store.set_fields(id, default_effort=s.engine.default_effort(conv["project_id"], conv["model"]))
            conv = s.store.conversation(id)
    s.emit("lists", {})
    s.emit("conversation", conv)
    return conv


@shared("chat.delete")
def chat_delete(s: Scope, id: str) -> None:
    family = [id, *(t["id"] for t in s.store.threads(id))]
    if set(family) & set(s.engine.active()):
        raise ValueError(tr("api.stop_chat_first"))
    if s.claude:
        s.app.codex.reviews.drop(family)
    s.store.delete_conversation(id)
    for cid in family:
        s.engine.queue.pop(cid, None)
        s.app.unread.discard(cid)
    if s.current == id:
        s.current = None
    s.emit("deleted", {"id": id})
    s.emit("lists", {})


@shared("chat.duplicate")
def chat_duplicate(s: Scope, id: str, upto: str | None = None) -> dict:
    conv = s.store.duplicate_conversation(id, upto)
    s.emit("lists", {})
    return conv


@shared("chat.search")
def chat_search(s: Scope, query: str) -> list:
    return s.store.search(query)


def new_conversation(s: Scope, options: dict, adopt: bool = True) -> dict:
    """Rozmowa z tego, co przygotowano w edytorze: przy pierwszej wiadomości i przy pierwszym zadaniu tak samo."""
    mode = options.get("mode") or "chat"
    if mode not in MODES:
        raise ValueError(tr("common.unknown_mode"))
    parent = options.get("thread_of")
    conv = s.store.create_conversation(options.get("project_id"), options.get("model"), params=options.get("params"),
                                       thread_of=parent, anchor_id=options.get("anchor_id"), mode=mode)
    try:
        fallback = "" if s.claude else s.app.codex.adapter.resolve("", "")[0]
        conv = s.engine.pin_conversation(conv, fallback)
    except ValueError:
        # Można zlecić zadanie także bez dostępnego konsultanta. Wysyłka do niego zwróci właściwy błąd.
        pass
    if adopt and s.claude and not parent:
        s.store.adopt_consultation(conv["id"])
    return conv


@shared("chat.send")
def chat_send(s: Scope, id: str | None, text: str, attachments: list, options: dict | None = None) -> dict:
    options = options or {}
    if not text.strip() and not attachments:
        raise ValueError(tr("common.empty_message"))
    parent = options.get("thread_of")
    if not id and not s.claude:
        s.app.codex.require_active()  # bez tego zostałaby pusta rozmowa
    cid = id or new_conversation(s, options)["id"]
    reply = s.engine.send(cid, text, attachments)
    if id or not options.get("panel"):  # panel ma własny klucz szkicu; „new” należy do okna Codexa
        project = options.get("project_id")
        s.store.save_draft(id or s.draft_key(f"side:{parent}" if parent else f"new:{project}" if project else "new"), "", [])
    if not s.store.conversation(cid)["thread_of"] and not options.get("panel"):  # wątek i panel nie zmieniają rozmowy widocznej w oknie
        s.current = cid
        if s.claude:
            s.app.config.set("session.pending", None)
    s.emit("lists", {})
    return {"conversation": cid, "message": reply["id"]}


@shared("chat.edit")
def chat_edit(s: Scope, id: str, message: str, text: str, attachments: list) -> None:
    s.engine.edit(id, message, text, attachments)
    s.emit("lists", {})


@shared("chat.retry")
def chat_retry(s: Scope, id: str, message: str) -> None:
    s.engine.retry(id, message)


@shared("chat.continue")
def chat_continue(s: Scope, id: str) -> None:
    s.engine.resume(id)


@shared("chat.stop")
def chat_stop(s: Scope, id: str) -> None:
    s.engine.stop(id)


@shared("chat.resume_now")
def chat_resume_now(s: Scope, id: str) -> None:
    s.engine.resume_now(id)


@shared("chat.cancel_wait")
def chat_cancel_wait(s: Scope, id: str) -> None:
    s.engine.cancel_wait(id)


@shared("chat.queue")
def chat_queue(s: Scope, id: str, text: str, attachments: list) -> bool:
    restarted = bool(s.engine.enqueue(id, text, attachments))  # True: zamiast do kolejki poszła do nowej generacji promptu
    s.store.save_draft(id, "", [])
    return restarted


@shared("chat.interject")
def chat_interject(s: Scope, id: str, text: str) -> None:
    if not s.engine.interject(id, text):
        s.engine.enqueue(id, text, [])
    s.store.save_draft(id, "", [])


@shared("chat.force")
def chat_force(s: Scope, id: str) -> bool:
    return s.engine.force(id)  # False: model zdążył już uwzględnić wtrącenie albo skończył


@shared("chat.unqueue")
def chat_unqueue(s: Scope, id: str, item: str) -> dict | None:
    found = s.engine.unqueue(id, item)
    return found and {"text": found["text"], "attachments": [s.store.attachment(a) for a in found["attachments"]]}


@shared("chat.interject_queued")
def chat_interject_queued(s: Scope, id: str, item: str) -> None:
    found = s.engine.unqueue(id, item)
    if found and not s.engine.interject(id, found["text"]):
        s.engine.enqueue(id, found["text"], found["attachments"])


@shared("chat.resume_queue")
def chat_resume_queue(s: Scope, id: str) -> None:
    s.engine.dispatch(id)


@shared("chat.answer")
def chat_answer(s: Scope, id: str, ask: str, decision: str) -> None:
    s.engine.answer(id, ask, decision)


@shared("chat.variant")
def chat_variant(s: Scope, id: str, message: str) -> None:
    if id in s.engine.active():
        raise ValueError(tr("api.wait_generation"))
    s.store.select_variant(id, message)
    s.emit("thread", {"conversation": id})


@shared("draft.save")
def draft_save(s: Scope, key: str, text: str, attachments: list) -> None:
    s.store.save_draft(s.draft_key(key), text, attachments)


@shared("draft.get")
def draft_get(s: Scope, key: str) -> dict:
    return s.store.draft(s.draft_key(key))


# ---- foldery i projekty ------------------------------------------------------
@shared("folder.save")
def folder_save(s: Scope, name: str, id: str | None = None) -> dict:
    row = s.store.save_folder(name, id)
    s.emit("lists", {})
    return row


@shared("folder.delete")
def folder_delete(s: Scope, id: str) -> None:
    s.store.delete_folder(id)
    s.emit("lists", {})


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
    for s in (Scope(app), Scope(app, "codex")):
        _require_still(s, [r["id"] for r in app.store._all("SELECT id FROM conversations WHERE project_id=? AND module=?", id, s.module)])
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
@shared("shot.take", gui=True)
def shot_take(s: Scope, mode: str = "region") -> None:
    if mode not in ("region", "screen", "all"):
        raise ValueError(tr("common.unknown_mode"))
    s.app.desktop.take_screenshot(mode, "" if s.claude else "codex")


@rpc("screen.grab")
def screen_grab(app: App) -> dict:
    return app.grab_screen()


@shared("screen.look", gui=True)
def screen_look(s: Scope) -> None:
    s.app.trigger("look" if s.claude else "look_codex")


@shared("screen.eye")
def screen_eye(s: Scope, on: bool) -> None:
    s.eye = bool(on)
    s.emit("eye", {"on": s.eye})


# ---- linki -------------------------------------------------------------------
def link_bases(app: App, conversation: str | None, task: str | None) -> list[Path]:
    """Katalogi, względem których czytamy ścieżki z rozmowy: od najbliższego do ogólnych."""
    found: list[str] = []
    try:
        if task:
            row = app.codex.db.task(task)
            found += [row["worktree"], row["spec"]["cwd"], row["repo"]]
        if conversation:
            conv = app.store.conversation(conversation)
            chats = [conv]
            for key in ("thread_of", "memory_of", "consult_of"):
                if (other := conv.get(key)) and other != "new":
                    chats.append(app.store.conversation(other))
            found += [c["cwd"] for c in chats]
            found += [app.store.project(c["project_id"])["folder"] for c in chats if c["project_id"]]
            found += [r["root"] for r in app.store._all("SELECT root FROM work_segments WHERE conversation_id=? ORDER BY created_at DESC LIMIT 1", conv["id"])]
    except KeyError:  # usunięte w międzyczasie
        pass
    found += [app.config["tools.folder"], app.config["codex.workdir"], str(Path.home())]
    return [Path(f) for f in dict.fromkeys(found) if f and Path(f).is_dir()]


@rpc("links.resolve")
def links_resolve(app: App, runs: list, conversation: str | None = None, task: str | None = None) -> list:
    """Dla każdego fragmentu tekstu: ile jego początku to istniejący plik lub katalog. Bez tego nie ma linku."""
    bases = link_bases(app, conversation, task)
    return [links.resolve(str(run), bases) for run in runs[:400]]


@rpc("links.open", gui=True)
def links_open(app: App, target: str, conversation: str | None = None, task: str | None = None, reveal: bool = False) -> None:
    links.open_target(target, link_bases(app, conversation, task), reveal)


# ---- okna --------------------------------------------------------------------
@rpc("window.action", gui=True)
def window_action(app: App, view: str, action: str, value: Any = None) -> Any:
    return app.windows.action(view, action, value)


@rpc("settings.set", gui=True)
def settings_set(app: App, values: dict) -> dict:
    # Role i profile mają własne metody, które sprawdzają dostawców.
    values = {k: v for k, v in values.items() if k not in ("data.dir", "tools.folder", "codex.path", "codex.workdir", "session.pending", "session.defaults", "session.held", "roles", "profiles")}

    def save() -> None:
        app.config.update(values)
        app.settings_changed(set(values))
    if values.keys() & {"claude.model", "claude.effort", "codex.model", "codex.effort"}:  # domyślny model to też zmiana konsultanta: dostęp rozmów się nie poszerza
        _changing_roles(app, save)
    else:
        save()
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
    app.fetch_api_models()
    return app.models


# ---- dane --------------------------------------------------------------------
@rpc("data.info")
def data_info(app: App) -> dict:
    d = app.store.directory
    size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    cache = sum(f.stat().st_size for f in paths.cache_dir().rglob("*") if f.is_file())
    backups = sorted((d / "backups").glob("*.zip"), reverse=True)
    return {"dir": str(d), "size": size, "cache": cache, "log": str(paths.state_dir() / "agentrelay.log"),
            "backups": [{"name": b.name, "size": b.stat().st_size} for b in backups]}


@shared("data.export_pick", gui=True)
def export_pick(s: Scope, format: str, id: str | None = None) -> str | None:
    if format not in ("md", "txt", "json"):
        raise ValueError(tr("api.unknown_format"))
    title = s.store.conversation(id)["title"] if id else f"agentrelay-{datetime.now():%Y-%m-%d}"
    return s.app.desktop.pick_save(f"{transfer.safe_name(title)}.{format}")


@shared("data.export")
def export(s: Scope, token: str, format: str, id: str | None = None) -> str:
    target = Path(s.app.desktop.take_paths(token)[0])
    if format == "json":  # „eksportuj wszystko” obejmuje oba moduły
        stores = [s.store] if id else [s.app.store, s.app.store.view("codex")]
        ids = [id] if id else [c["id"] for store in stores for flag in (False, True) for c in store.conversations(flag)]
        content = transfer.export_json(s.store, s.app.media, ids)
    elif id:
        content = transfer.export_text(s.store, id, format == "md")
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
