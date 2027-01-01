"""Przekazywanie gotowych promptów z Codexa do Claude: wspólne dla panelu „Ask Codex” i okna Codexa.

Wersja promptu to blok `prompt` w odpowiedzi (wiadomość + numer bloku). Jej załączniki to te, które użytkownik dał
Codexowi na tej samej gałęzi rozmowy przed tą odpowiedzią. Po bezpośrednim wysłaniu zlecenia do Claude wcześniejsze
załączniki należą już do zamkniętego zadania: nadal je widać, ale domyślnie nie są zaznaczone.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..codex import prompts
from ..i18n import tr
from .api import Scope, activity, rpc

if TYPE_CHECKING:
    from ..app import App

NEW = "new"  # cel: nowa rozmowa Claude


def _codex(app: App):
    return app.store.view("codex")


def _available(app: App, row: dict) -> bool:
    return app.media.path(row).is_file()


def _versions(app: App, conversation: str, leaf: str | None) -> list[dict]:
    """Wszystkie prompty na gałęzi kończącej się w `leaf`, z załącznikami i zapamiętanym wyborem."""
    store = _codex(app)
    if store.conversation(conversation)["module"] != "codex":
        raise ValueError(tr("common.bad_message"))
    saved = store.handoffs(conversation)
    given: dict[str, dict] = {}  # sha → załącznik, w kolejności dodawania; ten sam plik tylko raz
    closed: set[str] = set()
    carried: dict = {}  # ręczne odznaczenia i usunięcia przechodzą na następne wersje
    out: list[dict] = []
    for m in store.thread(conversation, leaf):
        if m["role"] == "user":
            for a in m["attachments"]:
                closed.discard(a["sha"])  # dodany ponownie należy do bieżącego zadania
                given.setdefault(a["sha"], a)
            continue
        if m["status"] == "streaming":
            continue
        sent = False
        for index, block in enumerate(prompts.blocks(m["text"])):
            row = saved.get((m["id"], index))
            state = row["state"] if row else {}
            own = {"enabled": state.get("enabled", carried.get("enabled", True)),
                   "on": {**carried.get("on", {}), **state.get("on", {})},
                   "removed": state["removed"] if "removed" in state else carried.get("removed", []),
                   "target": state.get("target")}
            if row and row["state"]:
                carried = own
            out.append({**block, "message": m["id"], "block": index, "version": len(out) + 1, "choice": own,
                        "files": list(given.values()), "old": set(closed),
                        "sent": row and row["sent_at"] and {"chat": row["sent_to"], "at": row["sent_at"]}})
            sent = sent or bool(row and row["sent_at"])
        if sent:
            closed = set(given)
            carried = {}
    return out


def _checked(version: dict, a: dict) -> bool:
    choice = version["choice"]
    if a["kind"] == "image" and not choice["enabled"]:
        return False
    return choice["on"].get(a["id"], a["sha"] not in version["old"])


def _title(app: App, chat: str | None) -> str:
    try:
        return app.store.conversation(chat)["title"] if chat else ""
    except KeyError:
        return ""


def _card(app: App, version: dict) -> dict:
    removed = set(version["choice"]["removed"])
    items = [{**a, "checked": _checked(version, a), "old": a["sha"] in version["old"], "available": _available(app, a)}
             for a in version["files"] if a["id"] not in removed]
    sent = version["sent"]
    return {**{k: version[k] for k in ("from", "to", "text", "message", "block", "version")}, "items": items,
            "removed": sum(a["id"] in removed for a in version["files"]), "enabled": version["choice"]["enabled"],
            "target": version["choice"]["target"], "sent": sent and {**sent, "title": _title(app, sent["chat"])}}


def _latest(app: App, conversation: str, message: str | None, block: int | None) -> dict | None:
    """Wskazana wersja; bez `message` ostatnia na widocznej gałęzi (przycisk edytora promptu)."""
    if message:
        m = _codex(app).message(message)
        if m["conversation_id"] != conversation:
            raise ValueError(tr("common.bad_message"))
        found = next((v for v in _versions(app, conversation, message) if v["message"] == message and v["block"] == block), None)
        if not found:
            raise ValueError(tr("handoff.gone"))
        return found
    versions = _versions(app, conversation, None)
    return versions[-1] if versions else None


@rpc("handoff.cards")
def cards(app: App, conversation: str, message: str) -> list:
    return [_card(app, v) for v in _versions(app, conversation, message) if v["message"] == message]


@rpc("handoff.targets")
def targets(app: App) -> dict:
    return {"current": app.current, "chats": [{"id": c["id"], "title": c["title"]} for c in app.store.conversations()],
            "activity": activity(Scope(app))}  # stany czatów Claude także dla okna Codexa


@rpc("handoff.select")
def select(app: App, conversation: str, message: str, block: int, changes: dict) -> None:
    """`changes`: enabled, check ({id: bool}), remove (id), restore, target (id, 'new' albo None = aktywny czat)."""
    version = _latest(app, conversation, message, block)
    choice = version["choice"]
    known = {a["id"] for a in version["files"]}
    if "enabled" in changes:
        choice["enabled"] = bool(changes["enabled"])
    choice["on"] = {**choice["on"], **{i: bool(v) for i, v in (changes.get("check") or {}).items() if i in known}}
    if changes.get("remove") in known:
        choice["removed"] = [*choice["removed"], changes["remove"]]
    if changes.get("restore"):
        choice["removed"] = []
    if "target" in changes:
        choice["target"] = changes["target"]
    _codex(app).save_handoff(message, block, choice)
    app.emit("handoff", {"conversation": conversation})


def _check_target(app: App, target: str) -> None:
    if target == NEW:
        return
    try:
        conv = app.store.conversation(target)
    except KeyError:
        conv = None
    if not conv or conv["module"] != "claude" or conv["thread_of"] or conv["archived"]:
        raise ValueError(tr("handoff.no_target"))


def _project(app: App, conversation: str) -> str | None:
    return _codex(app).conversation(conversation)["project_id"]


@rpc("handoff.deliver", gui=True)
def deliver(app: App, conversation: str, target: str, run: bool, message: str | None = None, block: int | None = None,
            text: str | None = None, options: dict | None = None, allow_missing: bool = False, adopt: bool = False,
            window: bool = False, reveal: bool = False) -> dict:
    """Przekazuje prompt z załącznikami do czatu `target`.

    `run`: wysyła od razu (nie rusza szkicu czatu); bez niego tekst i pliki wracają do edytora, a z okna Codexa
    (`window`) idą do okna Claude. Brak któregoś pliku zatrzymuje całość, dopóki `allow_missing` tego nie dopuści.
    `text` zastępuje treść bloku (ręcznie poprawiony prompt w edytorze warsztatu).
    """
    _check_target(app, target)
    version = _latest(app, conversation, message, block)
    text = text if text is not None else version["text"] if version else ""
    if version:
        removed = set(version["choice"]["removed"])
        chosen = [a for a in version["files"] if a["id"] not in removed and _checked(version, a)]
    else:  # prompt napisany ręcznie: wszystko, co dostał Codex w tej rozmowie
        chosen = list({a["sha"]: a for m in _codex(app).thread(conversation) if m["role"] == "user" for a in m["attachments"]}.values())
    missing = [a["name"] for a in chosen if not _available(app, a)]
    if missing and not allow_missing:
        return {"missing": missing}
    chosen = [a for a in chosen if _available(app, a)]
    if not text.strip() and not chosen:
        raise ValueError(tr("common.empty_message"))
    out = {"text": text, "attachments": chosen, "chat": target, "queued": False}
    if not run:
        if window:
            app.current = None if target == NEW else target  # inaczej pokazywane okno wróciłoby do poprzedniego czatu
            app.send_to_claude({"text": text, "attachments": chosen, "target": target})
        return out
    ids = [a["id"] for a in chosen]
    if target == NEW:
        options = options or {}
        target = app.store.create_conversation(options.get("project_id", _project(app, conversation)), options.get("model"),
                                               params=options.get("params"))["id"]
        try:
            app.engine.send(target, text, ids)
        except BaseException:
            app.store.delete_conversation(target)
            raise
        if adopt:
            app.store.adopt_consultation(target)
    elif target in app.engine.active():  # tak jak w edytorze: wiadomość czeka, aż czat skończy
        app.engine.enqueue(target, text, ids)
        out["queued"] = True
    else:
        app.engine.send(target, text, ids)
    if version:
        _codex(app).save_handoff(version["message"], version["block"], sent_to=target, sent_text=text)
    app.emit("handoff", {"conversation": conversation})
    app.emit("lists", {})
    if reveal:
        app.current = target
        app.send_to_claude({"open": target})
    return {**out, "chat": target, "title": _title(app, target)}


# ---- panel „Ask Codex” w oknie Claude -------------------------------------------
@rpc("handoff.panel")
def panel(app: App, chat: str) -> dict:
    return {"conversation": app.store.consultation(chat), "eye": app.codex.eye}


@rpc("handoff.bind")
def bind(app: App, chat: str, conversation: str | None) -> None:
    app.store.bind_consultation(chat, conversation)


@rpc("handoff.shot", gui=True)
def shot(app: App, mode: str, view: str) -> None:
    if mode not in ("region", "screen", "all") or view not in ("overlay", "full"):
        raise ValueError(tr("common.unknown_mode"))
    app.desktop.take_screenshot(mode, f"panel:{view}")


@rpc("handoff.open_window", gui=True)
def open_window(app: App, conversation: str | None = None) -> None:
    if conversation:
        _codex(app).conversation(conversation)
    app.show_codex({"open": conversation} if conversation else None)
