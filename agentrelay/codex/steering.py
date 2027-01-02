"""Wtrącenia i FORCE trwającej tury Codexa.

Wysyłka `turn/steer` idzie osobno od nasłuchu, więc spóźniona odpowiedź Codexa nie wstrzymuje przerwania. Każda wysłana
prośba zostaje rozliczona, zanim rozmowa albo zadanie uzna wiadomość za niedostarczoną, więc nie pójdzie drugi raz.
"""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Callable

from ..providers.base import FORCE_NOTE
from .client import CodexError
from .runner import State

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)


def _item(text: str) -> dict:
    return {"type": "text", "text": text, "text_elements": []}


async def steer(service: CodexService, state: State, uid: str, item: dict) -> bool:
    """Czy Codex przyjął tę wiadomość do trwającej tury."""
    try:
        await service.client.request("turn/steer", {"threadId": state.thread_id, "expectedTurnId": state.turn_id,
                                                    "clientUserMessageId": uid, "input": [item]})
    except CodexError as exc:
        if uid not in state.recorded:
            log.info("Codex nie przyjął wtrącenia (%s)", exc.kind)
            return False
        log.info("Codex zapisał wtrącenie w turze, choć nie odpowiedział poprawnie (%s)", exc.kind)
    return True


class Steering:
    """Wtrącenia jednej odpowiedzi w rozmowie, przez wszystkie jej tury."""

    def __init__(self, service: CodexService, state: State, inbox: asyncio.Queue | None, notify: Callable[[], None]):
        self.service, self.state, self.inbox, self.notify = service, state, inbox, notify
        self.open: set[str] = set()  # odebrane od silnika, model jeszcze ich nie uwzględnił
        self.held: list[tuple[str, str]] = []  # nie weszły do tury
        self.force = False
        self._carried: list[str] = []  # w treści rozpoczynanej tury
        self._tasks: list[asyncio.Task] = []
        self._over = asyncio.Event()
        self._outbox: asyncio.Queue = asyncio.Queue()

    def begin(self) -> None:
        """Numer tury jest znany: można przyjmować wtrącenia i FORCE."""
        self.state.injected += self._carried
        self.state.taken.update(self._carried)
        self._carried = []
        if self.inbox is None or self._tasks:
            return
        self._over, self._outbox = asyncio.Event(), asyncio.Queue()
        self._tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._send())]

    async def end(self) -> None:
        """Koniec tury: czeka na odpowiedź na wysłane prośby i zbiera to, co przyszło w ostatniej chwili."""
        if self._tasks:
            reader, sender = self._tasks
            self._over.set()
            await reader
            self._outbox.put_nowait(None)
            await sender
            self._tasks = []
        while self.inbox is not None and not self.inbox.empty():
            uid, text = self.inbox.get_nowait()
            if uid is None:
                self.force = True
            else:
                self.open.add(uid)
                self.held.append((uid, text))

    def resume(self) -> list[dict] | None:
        """Treść następnej tury, gdy FORCE każe ją zacząć; None: odpowiedź się skończyła."""
        state = self.state
        if not (state.status == "stopped" and state.interrupted or state.status == "done" and self.force and self.open):
            return None
        self._carried = [uid for uid, _ in self.held]
        items = [_item(t) for t in (FORCE_NOTE, *(text for _, text in self.held))]
        self.held, self.force = [], False
        return items

    async def cancel(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def _read(self) -> None:
        while not self._over.is_set():
            get, stop = asyncio.ensure_future(self.inbox.get()), asyncio.ensure_future(self._over.wait())
            try:
                await asyncio.wait((get, stop), return_when=asyncio.FIRST_COMPLETED)
            finally:
                stop.cancel()
                if not get.done():
                    get.cancel()  # wiadomość, której nie odebraliśmy, zostaje w skrzynce
            if not get.done() or get.cancelled():
                return
            uid, text = get.result()
            if uid is not None:
                self.open.add(uid)
                self._outbox.put_nowait((uid, text))
                continue
            await asyncio.sleep(0)  # to, co przyszło przed FORCE, zdąży wyjść do Codexa przed przerwaniem
            self.force = True
            if not self._over.is_set():
                await self.service.runner.interrupt(self.state)

    async def _send(self) -> None:
        """Po jednej naraz, w kolejności. Po FORCE niewysłane idą już w treści następnej tury."""
        while (got := await self._outbox.get()) is not None:
            uid, text = got
            if not self.force and await steer(self.service, self.state, uid, _item(text)):
                self.state.injected.append(uid)
                self.notify()
            else:
                self.held.append(got)
