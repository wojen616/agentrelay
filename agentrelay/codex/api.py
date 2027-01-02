"""Metody modułu Codex dla interfejsu. Strona nigdy nie podaje ścieżek: katalogi wybiera natywny dialog."""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..desktop import links
from ..i18n import tr
from ..services import handoff  # noqa: F401  (rejestruje metody „handoff.*”)
from ..services.api import MODES, Scope, lists, new_conversation, rpc
from ..tasks import artifacts
from . import context, memory
from .client import CodexError
from .engine import REFINE
from .runner import failure

if TYPE_CHECKING:
    from ..app import App

def _wait(app: App, coro, timeout: float = 60):
    try:
        return app.engine.submit(coro).result(timeout)
    except CodexError as exc:
        raise ValueError(failure(exc)["message"]) from None


def scope(app: App) -> Scope:
    """Rozmowy Codexa: ten sam zestaw metod co w Claude, na osobnej historii i silniku."""
    return Scope(app, "codex")


@rpc("codex.boot")
def boot(app: App, view: str) -> dict:
    s = scope(app)
    return {"view": view, "settings": app.config.all(), "state": app.codex.state(), "lists": lists(s), "active": s.engine.active(),
            "current": s.current, "game_mode": app.game_mode, "eye": s.eye, "docked": app.windows.docked(),
            "shortcuts": {}}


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


# ---- rozmowy (reszta metod jest wspólna z Claude: services/api.py) --------------
@rpc("codex.chat.create")
def create_chat(app: App, options: dict | None = None) -> dict:
    """Rozmowa zapisana przed pierwszą wiadomością: gdy trzeba jej katalogu roboczego albo edytora promptu."""
    options = options or {}
    mode = options.get("mode") or "chat"
    if mode not in MODES:
        raise ValueError(tr("common.unknown_mode"))
    s = scope(app)
    return s.store.create_conversation(options.get("project_id"), options.get("model"), params=options.get("params"), mode=mode)


@rpc("codex.pick_folder", gui=True)
def pick_folder(app: App, id: str | None = None, reset: bool = False) -> str | None:
    """Katalog rozmowy albo, bez `id`, domyślny katalog roboczy modułu. `reset` przywraca domyślny (projektu lub modułu)."""
    s = scope(app)
    current = (s.store.conversation(id)["cwd"] if id else app.config["codex.workdir"]) or str(Path.home())
    choice = None if reset else app.desktop.pick_directory(tr("files.work_folder"), current)
    if not reset and not choice:
        return None
    path = "" if reset else app.desktop.take_paths(choice["token"])[0]
    if id:
        s.store.set_fields(id, cwd=path)
        s.emit("conversation", s.store.conversation(id))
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
    store = scope(app).store
    return [{"id": t["id"], "title": (t.get("name") or t.get("preview") or t["id"])[:120], "cwd": t.get("cwd") or "", "updated": t.get("updatedAt"),
             "imported": store.conversation_by_session(t["id"])} for t in data if not t.get("ephemeral")]


@rpc("codex.import")
def import_session(app: App, thread: str, project_id: str | None = None) -> dict:
    """Sesja z Codexa staje się rozmową; kolejne wiadomości ją wznawiają. Zwraca rozmowę."""
    app.codex.require_active()
    s = scope(app)
    store = s.store
    if known := store.conversation_by_session(thread):
        return store.conversation(known)
    info = _wait(app, app.codex.client.request("thread/read", {"threadId": thread}))["thread"]
    turns = _wait(app, app.codex.client.request("thread/turns/list", {"threadId": thread, "limit": 100, "sortDirection": "asc", "itemsView": "full"}))["data"]
    title = " ".join((info.get("name") or info.get("preview") or thread).split())[:80]
    with store.tx():
        chat = store.create_conversation(project_id, cwd=info.get("cwd") or "")
        parent = None
        for turn in turns:
            said, answered = [], []
            for item in turn.get("items") or []:
                if item.get("type") == "userMessage":
                    said += [memory.strip(c.get("text", "")) for c in item.get("content") or [] if c.get("type") == "text"]
                elif item.get("type") == "agentMessage":
                    answered.append(memory.strip(item.get("text", "")))
            if said:
                parent = store.add_message(chat["id"], "user", "\n\n".join(said), parent, turn_id=turn.get("id"), created_at=turn.get("startedAt"))["id"]
            if answered:
                parent = store.add_message(chat["id"], "assistant", "\n\n".join(answered), parent, session=thread, turn_id=turn.get("id"),
                                           created_at=turn.get("completedAt"))["id"]
        store.update_conversation(chat["id"], {"title": title or tr("common.new_chat")})
    s.emit("lists", {})
    return store.conversation(chat["id"])


# ---- Prompt Workshop -----------------------------------------------------------
@rpc("codex.refine")
def refine(app: App, id: str, action: str, prompt: str) -> None:
    if action not in REFINE or not prompt.strip():
        raise ValueError(tr("common.empty_message"))
    s = scope(app)
    app.codex.require_active()
    app.codex.db.save_prompt(prompt, id)
    s.store.set_fields(id, prompt=prompt, mode="workshop")
    s.engine.send(id, f"{REFINE[action]}\n\n````prompt\n{prompt}\n````", [])
    s.emit("conversation", s.store.conversation(id))


@rpc("codex.prompt_save")
def prompt_save(app: App, id: str, text: str) -> None:
    scope(app).store.set_fields(id, prompt=text)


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


# ---- pamięć wątku --------------------------------------------------------------
@rpc("memory.get")
def memory_get(app: App, id: str) -> list:
    """`id`: rozmowa z Codexem albo czat Claude."""
    found = memory.entries(app.store, memory.scope_of(app.store, id), app.engine.active())
    return [{k: e[k] for k in ("id", "group", "state", "text")} for e in found]


@rpc("memory.clear")
def memory_clear(app: App, id: str) -> None:
    memory.clear(app.store, memory.scope_of(app.store, id))
    app.emit("toast", {"text": tr("memory.cleared"), "kind": "info"})


# ---- zadania i panel agentów ---------------------------------------------------
def _summary(app: App, task: dict) -> dict:
    spec = task["spec"]
    return {**app.codex.tasks.session_actions(task),
            **{k: task[k] for k in ("id", "title", "status", "stage", "source", "priority", "integration", "created_at", "started_at",
                                     "finished_at", "error", "model", "conversation_id", "chat_id", "resume_at", "provider", "role", "effort",
                                     "outcome", "question", "heartbeat", "seen", "group_id", "parent_id")},
            "full_access": app.codex.tasks.has_full(task["id"]), "asks_each_command": app.codex.tasks.asks_each_command(task), "project": spec.get("project"), "chat": spec.get("chat"), "operation": spec["operation"], "kind": spec["kind"], "cwd": spec["cwd"], "files": spec["files"], "depends": spec["depends"],
            "initiator": spec.get("by") or "", "ask_id": spec.get("ask_id") or ""}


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
        reply = app.store._one("SELECT model FROM messages WHERE conversation_id=? AND role='assistant' AND status='streaming' "
                               "ORDER BY created_at DESC, rowid DESC LIMIT 1", cid)
        adapter = app.adapters.for_model(reply["model"] if reply else conv["model"] or "")
        claude.append({"id": cid, "provider": adapter.id if adapter else "claude", "title": conv["title"], "thread_of": conv["thread_of"], "stage": app.engine.stages.get(cid, ""),
                       "asking": bool(asking), "since": app.engine.started.get(cid)})
    asks = {tid: entry[0] for tid, entry in s.tasks.asks.items()}
    return {"tasks": [{**_summary(app, t), "ask": asks.get(t["id"])} for t in s.db.tasks(limit=100)], "claude": claude, "paused": s.tasks.paused,
            "usage": s.usage_data, "active": s.active_module}


@rpc("codex.task")
def task(app: App, id: str) -> dict:
    s = app.codex
    row = s.db.task(id)
    messages = s.db.messages(row["chat_id"]) if row["chat_id"] else []
    reply = next((m for m in reversed(messages) if m["role"] == "assistant"), None)
    tokens = s.db.chat(row["chat_id"])["tokens"] if row["chat_id"] else None
    # Dopóki zadanie nie ruszyło, pokazujemy treść, jaka poszłaby teraz, a nie tę z chwili zlecenia.
    live = row["status"] in ("queued", "paused", "rate_limited") or row["status"] == "approval" and id not in s.tasks.asks
    sent, context_seen = s.tasks.shown(row, approved=row["status"] != "approval") if live else (row["sent"], "")
    history = s.tasks.history(row)
    return {**_summary(app, row), "context_changed": bool(row["spec"].get("context_changed")), "attempts": row["attempts"],
            "instructions": row["instructions"], "sent": sent, "context_seen": context_seen, "history": history,
            "current_attempt": row["attempts"] if row["started_at"] else 0, "artifacts": s.tasks.artifacts.list(id), "result": row["result"], "tokens": tokens, "worktree": row["worktree"],
            "branch": row["branch"], "output": reply and {k: reply[k] for k in ("text", "thinking", "ops", "status")},
            "ask": s.tasks.asks[id][0] if id in s.tasks.asks else None}


@rpc("tasks.events")
def task_events(app: App, id: str = "", after: int = 0) -> list[dict]:
    return app.events.list(id, after)


@rpc("artifacts.list")
def artifacts_list(app: App, task: str) -> list[dict]:
    return app.codex.tasks.artifacts.list(task)


@rpc("artifacts.preview")
def artifacts_preview(app: App, id: str, large: bool = False) -> dict:
    """Miniatura lub powiększenie obrazu jako data:, albo początek pliku tekstowego."""
    row = app.codex.tasks.artifacts.get(id)
    return artifacts.preview(Path(row["file"]), row["kind"], large)


@rpc("artifacts.open", gui=True)
def artifacts_open(app: App, id: str, folder: bool = False) -> None:
    row = app.codex.tasks.artifacts.get(id)
    links.open_artifact(Path(row["file"]), folder)


@rpc("codex.task_folder", gui=True)
def task_folder(app: App) -> dict | None:
    return app.desktop.pick_directory(tr("files.work_folder"), app.config["codex.workdir"] or str(Path.home()))


def _attachments(app: App, ids: list) -> list[dict]:
    return [app.store.attachment(str(a)) for a in ids]  # czy wykonawca przyjmie PDF, sprawdza menedżer zadań


@rpc("codex.handover_context")
def handover_context(app: App, id: str, message: str = "") -> str:
    """Rozmowa dla nowego zadania Workera: cała albo sprzed wiadomości przenoszonej z Chat. Trafia do pola kontekstu
    zadania, więc widać ją w podglądzie."""
    store = scope(app).store
    if not app.codex.work.conversation(id):  # historii głównego okna ta metoda nie czyta
        raise ValueError(tr("api.other_module"))
    if message and store.message(message)["conversation_id"] != id:
        raise ValueError(tr("common.bad_message"))
    if app.config["tasks.context"] == "minimal":  # „tylko treść zadania”: rozmowa nie wychodzi poza okno
        return ""
    return app.codex.work.brief(id, message or None)


@rpc("codex.task_create")
def task_create(app: App, spec: dict, title: str = "", priority: int = 0, folder: str = "", project_id: str | None = None,
                conversation_id: str | None = None, source_chat: str | None = None, answer_to: str | None = None, role: str = "worker",
                provider: str = "", model: str = "", effort: str = "", from_chat: bool = False, options: dict | None = None,
                module: str = "claude", context_seen: str = "") -> dict:
    """Katalog: `folder` (token z natywnego dialogu), katalog rozmowy `source_chat`, folder projektu, domyślny katalog modułu.

    Tę samą kolejność pokazuje przycisk folderu w edytorze. `source_chat` (rozmowa z Codexem) dostaje kartę zadania;
    `conversation_id` to czat Claude, do którego wróci raport. `answer_to`: wiadomość z Chat, którą zadanie wykonuje.
    `from_chat`: zlecenie z edytora czatu — powstaje w rozmowie (w razie potrzeby nowej) jako wiadomość i karta.
    `options`: ustawienia przygotowanej, jeszcze nieistniejącej rozmowy (model, tryb, wysiłek). `module`: okno, z którego
    przyszło zlecenie; w jego historii powstaje nowa rozmowa. `context_seen`: odcisk obejrzanego podglądu.
    """
    if module not in ("claude", "codex"):
        raise ValueError(tr("api.bad_args"))
    chosen = app.desktop.peek_path(folder) if folder else ""  # po błędzie walidacji ten sam wybór zostaje ważny
    spec, conversation_id = _order(app, spec, source_chat, conversation_id, project_id, chosen)
    chat = app.codex.work.conversation(source_chat)
    new = None
    if from_chat and not chat and not conversation_id:  # najpierw odbiorca wyniku, potem zlecenie
        # Rozmowa powstaje z tym, co wybrano w edytorze, tak samo jak przy pierwszej wiadomości.
        # Konsultacja i szkic panelu przechodzą do rozmowy dopiero, gdy zadanie naprawdę powstało.
        new = conversation_id = new_conversation(Scope(app, module), {**(options or {}), "project_id": project_id}, adopt=False)["id"]
        if module == "codex":  # jak przy każdym kolejnym zadaniu tej rozmowy: kolejność i przejmowanie zmian
            spec["chat"] = new
    try:
        row = app.codex.tasks.create(title, spec, "user", priority, conversation_id, project_id=project_id, role=role,
                                     provider=provider, model=model, effort=effort, answer_to=answer_to, card=True if from_chat else None,
                                     context_seen=context_seen)
    except Exception:
        if new:
            app.store.delete_conversation(new)
        raise
    if folder:
        app.desktop.take_paths(folder)
    if new:
        if module == "claude":
            app.store.adopt_consultation(new)
        app.emit("lists", {}, "codex" if module == "codex" else "")
    return _summary(app, row)


@rpc("codex.task_adopt")
def task_adopt(app: App, id: str) -> str:
    """Numer rozmowy, w której można omówić lub poprawić to zadanie."""
    return app.codex.work.adopt(id)


@rpc("codex.task_preview")
def task_preview(app: App, spec: dict, title: str = "", project_id: str | None = None, conversation_id: str | None = None,
                 role: str = "worker", provider: str = "", model: str = "", effort: str = "", source_chat: str | None = None,
                 folder: str = "") -> dict:
    """Co zostanie przekazane wykonawcy, zanim zadanie powstanie: składane tą samą drogą co właściwe zlecenie.
    `folder`: token folderu wybranego w formularzu (zostaje ważny dla zlecenia)."""
    spec, conversation_id = _order(app, spec, source_chat, conversation_id, project_id, app.desktop.peek_path(folder) if folder else "")
    return app.codex.tasks.draft(title, {**spec, "effort": effort}, project_id, conversation_id, role, provider, model)


def _order(app: App, spec: dict, source_chat: str | None, conversation_id: str | None, project_id: str | None, cwd: str) -> tuple[dict, str | None]:
    """Zlecenie z formularza: bez pól zarezerwowanych dla aplikacji, z załącznikami i katalogiem."""
    spec = {k: v for k, v in spec.items() if k not in ("cwd", "chat", "inherited", "seeded")}
    chat = app.codex.work.conversation(source_chat)
    if chat:  # wątek nie ma trybu Worker: zadanie należy do czatu, z którego wyrasta
        source_chat = chat["thread_of"] or chat["id"]
        spec["chat"], conversation_id = source_chat, source_chat
    spec["attachments"] = [a["id"] for a in _attachments(app, spec.get("attachments") or [])]
    if not cwd and source_chat:
        cwd = scope(app).store.conversation(source_chat)["cwd"]
    if not cwd and project_id:
        cwd = app.store.project(project_id)["folder"]
    if not cwd and (spec.get("kind") not in ("consult", "plan") or spec.get("operation", "read") != "read"):
        cwd = app.config["codex.workdir"]
    return {**spec, "cwd": cwd}, conversation_id


@rpc("codex.task_approve")
def task_approve(app: App, id: str, remember: bool = False, everything: bool = False, ask: str | None = None,
                 context_seen: str = "") -> None:
    app.codex.tasks.approve(id, remember, everything, ask or "", context_seen)


@rpc("codex.task_reject")
def task_reject(app: App, id: str, ask: str | None = None) -> None:
    app.codex.tasks.reject(id, ask or "")


@rpc("codex.task_revoke")
def task_revoke(app: App, id: str) -> None:
    app.codex.tasks.revoke(id)


@rpc("codex.task_interject")
def task_interject(app: App, id: str, text: str) -> None:
    app.codex.tasks.interject(id, text)


@rpc("codex.task_force")
def task_force(app: App, id: str) -> bool:
    return app.codex.tasks.force(id)


@rpc("codex.task_cancel")
def task_cancel(app: App, id: str) -> None:
    app.codex.tasks.cancel(id)


@rpc("codex.task_retry")
def task_retry(app: App, id: str, fresh: bool = False) -> None:
    app.codex.tasks.retry(id, fresh=bool(fresh))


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


# ---- review pracy Claude ---------------------------------------------------------
@rpc("review.start")
def review_start(app: App, conversation: str, message: str) -> str:
    return app.codex.reviews.start(conversation, message)


@rpc("review.states")
def review_states(app: App) -> dict:
    return app.codex.reviews.states()


@rpc("review.seen")
def review_seen(app: App, id: str) -> None:
    app.codex.reviews.seen(id)


@rpc("review.cancel")
def review_cancel(app: App, id: str) -> None:
    app.codex.reviews.cancel(id)


@rpc("review.fix")
def review_fix(app: App, id: str, findings: list) -> None:
    app.codex.reviews.fix(id, findings)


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
    reviewer = app.codex.reviews.reviewer(project_id, app.codex.reviews.author_of(conversation, message))[0]
    return _summary(app, app.codex.tasks.create(tr("codex.review_title"), spec, "user", 0, conversation, project_id=project_id,
                                                role="reviewer", provider=reviewer.id))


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
