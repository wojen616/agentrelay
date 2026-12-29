"""Rozmowy z Codexem (Chat i Prompt Workshop): niezależna historia, strumień, edycja, załączniki."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from typing import TYPE_CHECKING

from .. import paths
from ..i18n import tr
from . import context
from .client import CodexError
from .runner import Policy, State, failure

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)
CHAT_NOTE = ("Jesteś rozmówcą i konsultantem w nakładce na pulpicie. W tej rozmowie nie masz narzędzi: nie modyfikujesz plików, nie uruchamiasz "
             "poleceń i nie zaczynasz implementacji. Jeśli użytkownik chce pracy na plikach, zaproponuj tryb Worker albo przekazanie zadania Claude.")
WORKSHOP_NOTE = (f"{CHAT_NOTE} Pracujesz w Prompt Workshop: razem z użytkownikiem dopracowujesz zlecenie dla Claude (asystenta, który wykona pracę). "
                 "Wykrywaj sprzeczności i brakujące informacje, oceniaj wykonalność, proponuj etapy i kryteria ukończenia, pilnuj, żeby kontekst był "
                 "zwięzły. Gdy przedstawiasz gotową lub poprawioną wersję zlecenia, umieść ją w całości w bloku ```prompt … ``` (dokładnie jednym). "
                 "Pytania i komentarze pisz poza blokiem.")
REFINE = {"improve": "Popraw poniższy prompt: doprecyzuj cele, usuń sprzeczności, dodaj brakujące kryteria ukończenia.",
          "shorten": "Skróć poniższy prompt bez utraty wymagań.",
          "expand": "Rozbuduj poniższy prompt: etapy, przypadki brzegowe, kryteria ukończenia."}
PROMPT_BLOCK = re.compile(r"^(`{3,})prompt[^\n]*\n(.*)\n\1[ \t]*$", re.MULTILINE | re.DOTALL)
SAVE_EVERY = 1.0


def extract_prompt(text: str) -> str:
    """Ostatni blok ```prompt z odpowiedzi; czterema apostrofami model może objąć prompt z kodem w środku."""
    found = list(PROMPT_BLOCK.finditer(text))
    return found[-1][2].strip() if found else ""


class Chats:
    def __init__(self, service: CodexService):
        self.service = service
        self._busy: set[str] = set()
        self._tasks: dict[str, asyncio.Task] = {}
        self._lock = threading.Lock()
        self.live: dict[str, dict] = {}  # świeższa niż baza treść odpowiedzi w toku

    @property
    def db(self):
        return self.service.db

    def active(self) -> list[str]:
        with self._lock:
            return list(self._busy)

    def send(self, cid: str, text: str, attachments: list[str]) -> dict:
        if not text.strip() and not attachments:
            raise ValueError(tr("common.empty_message"))
        self.service.require_active()
        chat = self.db.chat(cid)
        if chat["kind"] == "task":
            raise ValueError(tr("codex.task_session"))
        files = [self.service.app.store.attachment(a) for a in attachments]
        if any(a["kind"] == "pdf" for a in files):
            raise ValueError(tr("codex.no_pdf"))
        with self._lock:
            if cid in self._busy:
                raise ValueError(tr("engine.busy"))
            self._busy.add(cid)
        try:
            user = self.db.add_message(cid, "user", text, attachments=attachments)
            model = chat["model"] or self.service.config["codex.model"]
            effort = chat["effort"] or self.service.config["codex.effort"]
            reply = self.db.add_message(cid, "assistant", status="streaming", model=model, effort=effort)
        except BaseException:
            with self._lock:
                self._busy.discard(cid)
            raise
        loop = self.service.app.engine.loop

        def launch() -> None:
            task = self._tasks[cid] = loop.create_task(self._generate(cid, user["id"], reply["id"], model, effort))
            task.add_done_callback(lambda _: self._release(cid, reply["id"]))
        loop.call_soon_threadsafe(launch)
        self.service.emit_lists()
        return {"chat": cid, "message": reply["id"]}

    def stop(self, cid: str) -> None:
        def cancel() -> None:
            if task := self._tasks.get(cid):
                task.cancel()
        self.service.app.engine.loop.call_soon_threadsafe(cancel)

    def edit(self, cid: str, mid: str, text: str, attachments: list[str]) -> dict:
        """Cofa sesję Codexa przed edytowaną turę. Gdy się nie da, zaczyna nową sesję z zapisem rozmowy."""
        if cid in self.active():
            raise ValueError(tr("api.wait_generation"))
        message = self.db.message(mid)
        if message["chat_id"] != cid or message["role"] != "user":
            raise ValueError(tr("common.bad_message"))
        chat = self.db.chat(cid)
        if chat["thread_id"]:
            reverted = False
            if message["turn_id"]:
                try:
                    self.service.app.engine.submit(self._revert(chat["thread_id"], message["turn_id"])).result(30)
                    reverted = True
                except Exception as exc:
                    log.info("Cofnięcie sesji nieudane: %s", type(exc).__name__)
            if not reverted:
                self.db.update_chat(cid, thread_id=None)
        self.db.truncate(cid, mid)
        self.service.emit_chat(cid)
        return self.send(cid, text, attachments)

    async def _revert(self, thread: str, turn: str) -> None:
        client = self.service.client
        if thread not in self.service.runner.loaded:
            await client.request("thread/resume", {"threadId": thread, "excludeTurns": True, "approvalPolicy": "never", "sandbox": "read-only"})
        await client.request("thread/revert", {"threadId": thread, "beforeTurnId": turn})
        self.service.runner.loaded.pop(thread, None)

    def retry(self, cid: str) -> dict:
        messages = self.db.messages(cid)
        last = next((m for m in reversed(messages) if m["role"] == "user"), None)
        if not last:
            raise ValueError(tr("engine.nothing_to_continue"))
        return self.edit(cid, last["id"], last["text"], [a["id"] for a in last["attachments"]])

    # ---- generowanie -----------------------------------------------------------
    def policy(self, chat: dict, model: str, effort: str) -> Policy:
        developer = [WORKSHOP_NOTE if chat["kind"] == "workshop" else CHAT_NOTE]
        if chat["project_id"] and self.service.config["codex.context"] == "project":
            project = self.service.app.store.project(chat["project_id"])
            developer += [context.clip(project[k]) for k in ("instructions", "context") if project[k].strip()]
        cwd = chat["cwd"] or self.service.config["codex.workdir"] or str(paths.private_dir(paths.cache_dir() / "codex-chat"))
        return Policy("none", cwd, model, effort, "\n\n".join(developer))

    def items(self, message: dict, history: list[dict]) -> list[dict]:
        media = self.service.app.media
        parts, images = [], []
        if history:  # nowa sesja po stronie Codexa, a rozmowa już trwała
            turns = "\n\n".join(f"<turn role=\"{m['role']}\">\n{m['text']}\n</turn>" for m in history if m["text"])
            parts.append(f"Dotychczasowa rozmowa (dla kontekstu):\n\n{context.clip(turns, 60_000)}\n\nBieżąca wiadomość:")
        for a in message["attachments"]:
            if a["kind"] == "text":
                parts.append(f"<file name={json.dumps(a['name'], ensure_ascii=False)}>\n{media.read(a).decode('utf-8')}\n</file>")
            else:
                images.append({"type": "localImage", "path": str(media.path(a))})
        parts.append(message["text"])
        text = "\n\n".join(p for p in parts if p.strip())
        return images + ([{"type": "text", "text": text, "text_elements": []}] if text else [])

    async def _generate(self, cid: str, user: str, mid: str, model: str, effort: str) -> None:
        state = State()
        loop = asyncio.get_running_loop()
        saved = 0.0

        def changed(s: State) -> None:
            nonlocal saved
            snapshot = s.snapshot()
            self.live[mid] = snapshot
            self.service.emit("codex_stream", {"chat": cid, "message": mid, **snapshot, "tokens": s.tokens})
            if loop.time() - saved >= SAVE_EVERY:
                saved = loop.time()
                self.db.update_message(mid, text=s.text, thinking=s.thinking, ops=snapshot["ops"])

        try:
            chat = self.db.chat(cid)
            policy = self.policy(chat, model, effort)
            state.thread_id, new = await self.service.runner.open_thread(chat["thread_id"], policy)
            if state.thread_id != chat["thread_id"]:
                self.db.update_chat(cid, thread_id=state.thread_id)
            messages = self.db.messages(cid)
            history = [m for m in messages if m["id"] not in (user, mid)] if new else []
            items = await asyncio.to_thread(self.items, self.db.message(user), history)
            await self.service.runner.run(state, items, policy, changed)
            if state.turn_id:
                self.db.update_message(user, turn_id=state.turn_id)
        except asyncio.CancelledError:
            state.status = "stopped"
        except CodexError as exc:
            state.status, state.error = "error", failure(exc)
        except Exception as exc:
            log.error("Rozmowa z Codexem: %s", type(exc).__name__)
            state.status, state.error = "error", {"kind": "internal", "message": tr("common.internal_error"), "retryable": True}
        finally:
            if self.service.closing and state.status == "stopped" or state.status == "streaming":
                state.status = "interrupted"
            try:
                self.db.update_message(mid, text=state.text, thinking=state.thinking, ops=list(state.ops.values()), status=state.status,
                                       error=state.error, usage=state.usage, turn_id=state.turn_id or None,
                                       **({"model": state.model} if state.model else {}))
                if state.tokens:
                    self.db.update_chat(cid, tokens=state.tokens)
                if state.status == "done" and self.db.chat(cid)["kind"] == "workshop" and (prompt := extract_prompt(state.text)):
                    old = self.db.chat(cid)["prompt"]
                    self.db.save_prompt(old, cid)
                    self.db.update_chat(cid, prompt=prompt)
                    self.db.save_prompt(prompt, cid)
                if state.error and state.error["kind"] == "rate_limit":
                    self.service.app.engine.loop.create_task(self.service.refresh_usage())
            except Exception:
                log.exception("Nie zapisano odpowiedzi Codexa")

    def _release(self, cid: str, mid: str) -> None:
        self._tasks.pop(cid, None)
        self.live.pop(mid, None)
        if self.db.message(mid)["status"] == "streaming":  # zadanie nie zdążyło ruszyć
            self.db.update_message(mid, status="interrupted" if self.service.closing else "stopped")
        with self._lock:
            self._busy.discard(cid)
        self.service.emit_chat(cid)
        self.service.emit_lists()

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
