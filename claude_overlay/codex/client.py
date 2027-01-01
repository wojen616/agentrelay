"""Klient App Server: JSON-RPC po stdin/stdout, jeden proces na całą aplikację.

Wszystko biegnie w pętli asyncio silnika. Zdarzenia rozmowy trafiają do kolejki zarejestrowanej pod jej `threadId`,
prośby serwera (zgody) do funkcji zarejestrowanej razem z nią. Gdy proces padnie, każda czekająca rozmowa
dostaje zdarzenie `closed`, a następne zapytanie uruchamia go od nowa.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from typing import Any, Awaitable, Callable

from .. import __version__
from .detect import environment

log = logging.getLogger(__name__)
LINE_LIMIT = 64 * 1024 * 1024
REQUEST_TIMEOUT = 60
# Odpowiedzi na prośby, których nie obsługujemy albo których nikt nie może rozstrzygnąć: zawsze odmowa.
REFUSALS = {
    "item/commandExecution/requestApproval": {"decision": "decline"},
    "item/fileChange/requestApproval": {"decision": "decline"},
    "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
    "item/tool/requestUserInput": {"answers": {}},
    "mcpServer/elicitation/request": {"action": "decline", "content": None, "_meta": None},
    "execCommandApproval": {"decision": "denied"},
    "applyPatchApproval": {"decision": "denied"},
}


class CodexError(Exception):
    def __init__(self, message: str, kind: str = "codex"):
        super().__init__(message)
        self.kind = kind


class AppServer:
    def __init__(self, program: Callable[[], str | None], on_notification: Callable[[str, dict], None] = lambda *_: None):
        self.program, self.on_notification = program, on_notification
        self.process: asyncio.subprocess.Process | None = None
        self.routes: dict[str, tuple[asyncio.Queue, Callable[[str, dict], Awaitable[dict]] | None]] = {}
        self._pending: dict[int, asyncio.Future] = {}
        self._counter = 0
        self._starting = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self.restarts = 0

    def alive(self) -> bool:
        return self.process is not None and self.process.returncode is None

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def start(self) -> None:
        async with self._starting:
            if self.alive():
                return
            program = self.program()
            if not program:
                raise CodexError("not_installed", "not_installed")
            try:
                self.process = await asyncio.create_subprocess_exec(
                    program, "app-server", env=environment(program), cwd=os.path.expanduser("~"), limit=LINE_LIMIT, start_new_session=True,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            except OSError as exc:
                raise CodexError(type(exc).__name__, "start") from exc
            self._spawn(self._read(self.process))
            try:
                await self._call("initialize", {"clientInfo": {"name": "claude_overlay", "title": "Claude Overlay", "version": __version__},
                                                "capabilities": {"experimentalApi": True}})  # m.in. kończenie poleceń po FORCE
                await self._write({"method": "initialized", "params": {}})
            except BaseException:
                await self._end(self.process)
                raise

    async def request(self, method: str, params: dict | None = None, timeout: float = REQUEST_TIMEOUT) -> Any:
        await self.start()
        return await self._call(method, params or {}, timeout)

    async def _call(self, method: str, params: dict, timeout: float = REQUEST_TIMEOUT) -> Any:
        self._counter += 1
        number = self._counter
        future = self._pending[number] = asyncio.get_running_loop().create_future()
        try:
            await self._write({"id": number, "method": method, "params": params})
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            raise CodexError(method, "timeout") from None
        finally:
            self._pending.pop(number, None)

    async def _write(self, message: dict) -> None:
        if not self.alive():
            raise CodexError("closed", "closed")
        try:
            self.process.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            await self.process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise CodexError("closed", "closed") from exc

    def subscribe(self, thread: str, handler: Callable[[str, dict], Awaitable[dict]] | None = None) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self.routes[thread] = queue, handler
        return queue

    def unsubscribe(self, thread: str) -> None:
        self.routes.pop(thread, None)

    async def _read(self, process: asyncio.subprocess.Process) -> None:
        try:
            while line := await process.stdout.readline():
                try:
                    self._handle(json.loads(line))
                except Exception:
                    log.exception("Niezrozumiała wiadomość App Server")
        except (ValueError, ConnectionResetError) as exc:
            log.error("Przerwany odczyt App Server: %s", type(exc).__name__)
        finally:
            if process is self.process:  # proces padł sam: następne zapytanie uruchomi nowy
                self.process = None
                self.restarts += 1
                self._closed()
                self._spawn(self._end(process))

    def _handle(self, data: dict) -> None:
        method, number = data.get("method"), data.get("id")
        if method is None:
            future = self._pending.get(number)
            if future and not future.done():
                if error := data.get("error"):
                    future.set_exception(CodexError(str(error.get("message") or error.get("code")), "request"))
                else:
                    future.set_result(data.get("result"))
            return
        params = data.get("params") or {}
        route = self.routes.get(params.get("threadId") or params.get("conversationId") or "")
        if number is not None:
            self._spawn(self._serve(number, method, params, route[1] if route else None))
        elif route:
            route[0].put_nowait((method, params))
        else:
            self.on_notification(method, params)

    async def _serve(self, number: Any, method: str, params: dict, handler) -> None:
        """Prośba serwera. Błąd po naszej stronie oznacza odmowę, nigdy zgodę."""
        reply: dict = {"id": number}
        try:
            if method not in REFUSALS:
                reply["error"] = {"code": -32601, "message": "Unsupported request"}
            else:
                reply["result"] = await handler(method, params) if handler else REFUSALS[method]
        except Exception:
            log.exception("Prośba %s nieobsłużona", method)
            reply["result"] = REFUSALS[method]
        try:
            await self._write(reply)
        except CodexError:
            pass

    def _closed(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(CodexError("closed", "closed"))
        for queue, _ in self.routes.values():
            queue.put_nowait(("closed", {}))

    async def _end(self, process: asyncio.subprocess.Process | None) -> None:
        if not process:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if process.returncode is not None:
                return
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), 2)
            except asyncio.TimeoutError:
                continue

    async def close(self) -> None:
        process, self.process = self.process, None
        if process:
            self._closed()
            await self._end(process)
