"""Codex jako dostawca dla silnika rozmów: sesja (wznowienie, rozgałęzienie albo nowa), tura i jej strumień.

Jedna odpowiedź w drzewie rozmowy to jedna tura Codexa zapisana jako (sesja, tura). Ciąg dalszy z końca sesji ją wznawia;
ponowienie, edycja, duplikat i wątek rozgałęziają ją od wskazanej tury (`thread/fork`), więc nic nie jest nadpisywane.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, AsyncIterator

from ..i18n import tr
from ..providers.base import Event, ModelInfo, Provider, ProviderError, Request
from . import context, memory, usage
from .client import CodexError
from .steering import Steering
from .runner import Policy, State, failure

if TYPE_CHECKING:
    from .engine import CodexEngine

log = logging.getLogger(__name__)
HISTORY_LIMIT = 60_000


@dataclass
class CodexRequest(Request):
    cid: str = ""
    mid: str = ""  # odpowiedź, którą to zapytanie tworzy
    policy: Policy = field(default_factory=Policy)
    prior: dict | None = None  # ostatnia odpowiedź z sesją przed bieżącą wiadomością
    history: list[dict] = field(default_factory=list)  # wiadomości po `prior`, których sesja nie zna
    earlier: list[dict] = field(default_factory=list)  # cała rozmowa przed bieżącą wiadomością, gdy sesji nie da się użyć
    entries: list[dict] = field(default_factory=list)  # pamięć wątku (memory.entries)


def usage_of(last: dict | None) -> dict | None:
    """Zużycie tury w kluczach wspólnych z Claude (wejście bez części z pamięci podręcznej)."""
    if not last:
        return None
    cached = last.get("cachedInputTokens") or 0
    return {"input_tokens": max(0, (last.get("inputTokens") or 0) - cached), "cache_read_input_tokens": cached,
            "output_tokens": last.get("outputTokens") or 0}


def attachment_items(media, rows: list[dict]) -> tuple[list[dict], list[str]]:
    """Załączniki w postaci dla App Server: obrazy jako elementy wejścia, pliki tekstowe jako fragmenty treści."""
    images: list[dict] = []
    texts: list[str] = []
    for a in rows:
        if a["kind"] == "text":
            texts.append(f"<file name={json.dumps(a['name'], ensure_ascii=False)}>\n{media.read(a).decode('utf-8')}\n</file>")
        elif a["kind"] == "image":
            images.append({"type": "localImage", "path": str(media.path(a))})
        else:
            texts.append(f"[Pominięty załącznik {a['name']}: Codex nie przyjmuje tego typu pliku.]")
    return images, texts


class CodexProvider(Provider):
    id, name = "codex", "Codex"

    def __init__(self, engine: CodexEngine):
        self.engine, self.service = engine, engine.service

    async def models(self) -> list[ModelInfo]:
        return self.default_models()

    def default_models(self) -> list[ModelInfo]:
        return [ModelInfo(m["id"], m["name"], images=m["images"], efforts=m["efforts"]) for m in self.service.models]

    # ---- treść tury ----------------------------------------------------------
    def items(self, request: CodexRequest, fresh: bool) -> list[dict]:
        media = self.service.app.media
        parts: list[str] = []
        images: list[dict] = []

        def attach(a: dict) -> None:
            found, texts = attachment_items(media, [a])
            images.extend(found)
            parts.extend(texts)

        if fresh and request.context_files:  # sesja po rozgałęzieniu lub wznowieniu już je zna
            parts.append("Pliki projektu:")
            for a in request.context_files:
                attach(a)
        history = request.earlier if fresh else request.history
        if history:
            turns = "\n\n".join(f"<turn role=\"{m['role']}\">\n{m['text']}\n</turn>" for m in history if m["text"])
            if turns:
                parts.append(f"Dotychczasowa rozmowa (dla kontekstu):\n\n{context.tail(turns, HISTORY_LIMIT)}\n\nBieżąca wiadomość:")
        for turn in request.turns:
            for a in turn.attachments:
                attach(a)
            parts.append(turn.text)
        text = "\n\n".join(p for p in parts if p.strip())
        return images + ([{"type": "text", "text": text, "text_elements": []}] if text else [])

    def remind(self, request: CodexRequest, fresh: bool) -> str:
        """Pamięć wątku dla tej tury: całość w nowej sesji, potem tylko to, czego sesja jeszcze nie zna."""
        known = None if fresh else (request.prior or {}).get("memory")
        block, sent = memory.render(request.entries, known)
        if sent is not None:
            self.engine.store.update_message(request.mid, memory={**sent, "ops": []})
        return block

    async def _open(self, request: CodexRequest) -> tuple[str, bool]:
        """(sesja, czy zaczyna od zera)."""
        runner, prior, policy = self.service.runner, request.prior, request.policy
        if prior:
            session = prior["session"].lstrip("=")
            tip = session == prior["session"] and prior["conversation_id"] == request.cid and not self.engine.store.session_moved_on(session, prior["id"])
            if tip:
                return await runner.open_thread(session, policy)
            try:
                return await runner.fork(session, prior["turn_id"], policy), False
            except CodexError as exc:
                if exc.kind != "request":  # sesji nie ma: zaczynamy nową z zapisem rozmowy
                    raise
                log.info("Nie rozgałęziono sesji Codexa")
        return await runner.open_thread(None, policy)

    # ---- strumień ------------------------------------------------------------
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        assert isinstance(request, CodexRequest)
        state = State()
        updates: asyncio.Queue = asyncio.Queue()
        sent = {"text": "", "thinking": ""}
        seen_ops: set[str] = set()
        stage, turn_saved = "", ""
        steering = Steering(self.service, state, request.inbox, lambda: updates.put_nowait(True))
        task = None
        try:
            state.thread_id, fresh = await self._open(request)
            block = await asyncio.to_thread(self.remind, request, fresh)
            items = await asyncio.to_thread(self.items, request, fresh)
            if block:  # przed treścią tury, po obrazach
                at = next((i for i, item in enumerate(items) if item["type"] == "text"), len(items))
                text = items[at]["text"] if at < len(items) else ""
                items[at:at + 1] = [{"type": "text", "text": f"{block}\n\n{text}".strip(), "text_elements": []}]
            yield Event("start", data={"prefix_hash": None, "limits": {}})
            while True:  # po FORCE kolejna tura w tej samej sesji
                task = asyncio.create_task(self.service.runner.run(state, items, request.policy, lambda s: updates.put_nowait(True)))
                task.add_done_callback(lambda _: updates.put_nowait(False))
                running = True
                while running:
                    running = await updates.get()
                    if state.turn_id and state.turn_id != turn_saved:  # od razu na dysk: po awarii wiemy, co wznowić
                        turn_saved = state.turn_id
                        self.engine.store.update_message(request.mid, session=state.thread_id, turn_id=state.turn_id)
                        steering.begin()
                    while state.injected:
                        yield Event("injected", state.injected.pop(0))
                    while state.considered:
                        uid = state.considered.pop(0)
                        steering.open.discard(uid)
                        yield Event("considered", uid)
                    for key, kind in (("thinking", "thinking"), ("text", "text")):
                        now = getattr(state, key)
                        if len(now) > len(sent[key]) and now.startswith(sent[key]):
                            yield Event(kind, now[len(sent[key]):])
                            sent[key] = now
                    for oid, op in list(state.ops.items()):
                        if oid not in seen_ops:
                            seen_ops.add(oid)
                            yield Event("tool", " ".join(op["label"].split())[:200] or op["type"])
                    if state.stage != stage:
                        stage = state.stage
                        if stage == "thinking":
                            yield Event("phase", "thinking")
                await task  # błąd spoza protokołu nie może zniknąć
                await steering.end()  # wysłane właśnie wtrącenie musi dostać odpowiedź, inaczej poszłoby drugi raz
                while state.injected:
                    yield Event("injected", state.injected.pop(0))
                while state.considered:
                    yield Event("considered", state.considered.pop(0))
                if (items := steering.resume()) is None:
                    break
                state.turn_id, state.status, state.error, state.stage, state.interrupted = "", "streaming", None, "wait", False
        except CodexError as exc:
            state.status, state.error = "error", failure(exc)
        finally:
            await steering.cancel()
            if task and not task.done():
                task.cancel()  # runner przerywa turę po stronie Codexa
                await asyncio.gather(task, return_exceptions=True)
        if state.compacted:
            self.engine.forget_sent(request.mid)
        if state.tokens:
            self.engine.store.set_fields(request.cid, tokens=state.tokens)
        if state.status == "done":
            yield Event("final", data={"blocks": None, "stop_reason": None, "model": state.model or request.model or None,
                                       "usage": usage_of(state.usage)})
        elif state.status == "error":
            error = state.error or {"kind": "error", "message": tr("common.internal_error")}
            resets = None
            if error["kind"] == "rate_limit":
                await self.service.refresh_usage()
                resets = usage.resets_at(self.service.usage_data)
            raise ProviderError(error["kind"], error["message"], retryable=bool(error.get("retryable")), resets=resets)
