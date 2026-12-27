"""Rozmowa w ramach planu Claude (Pro, Max…) przez oficjalny program Claude Code zalogowany kontem użytkownika.

Aplikacja uruchamia niezmieniony `claude -p` i czyta jego wynik. Nie widzi, nie kopiuje i nie zapisuje
tokenów; logowaniem zajmuje się wyłącznie Claude Code. Program działa bez narzędzi, więc nie ma dostępu do plików
ani poleceń, i bez zapisywania sesji.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import time
from contextlib import aclosing
from pathlib import Path
from typing import Any, AsyncIterator

from .. import paths
from .base import Event, ModelInfo, Provider, ProviderError, Request

log = logging.getLogger(__name__)

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
MODELS = [
    ModelInfo("claude-sonnet-5-6", "Sonnet 5.6 · plan", 1_000_000, 128_000, efforts=EFFORTS),
    ModelInfo("claude-opus-5-6", "Opus 5.6 · plan", 1_000_000, 128_000, efforts=EFFORTS),
    ModelInfo("claude-haiku-5-5", "Haiku 5.5 · plan", 1_000_000, 128_000, efforts=EFFORTS),
    ModelInfo("claude-fable-5-2", "Fable 5.2 · plan", 1_000_000, 128_000, efforts=EFFORTS),
]
FORMAT_NOTE = ("Wiadomość użytkownika zawiera całą dotychczasową rozmowę w znacznikach <turn role=\"user\"> i <turn role=\"assistant\"> "
               "(assistant to Twoje wcześniejsze odpowiedzi). Odpowiedz na ostatnią turę użytkownika samą treścią, bez znaczników i bez wspominania o tym formacie.")
LINE_LIMIT = 64 * 1024 * 1024


def executable() -> str | None:
    """Z menu lub ze Steam PATH bywa ubogi, więc sprawdzamy też stałe miejsce instalacji."""
    if custom := os.environ.get("CLAUDE_OVERLAY_CLAUDE"):
        return custom if os.access(custom, os.X_OK) else None
    local = Path.home() / ".local" / "bin" / "claude"
    return shutil.which("claude") or (str(local) if os.access(local, os.X_OK) else None)


def environment(**extra: str) -> dict[str, str]:
    """Bez kluczy i ustawień API z otoczenia: ta ścieżka ma korzystać wyłącznie z logowania claude.ai."""
    keep = {"CLAUDE_CONFIG_DIR", "CLAUDE_OVERLAY_CLAUDE"}
    env = {k: v for k, v in os.environ.items() if k in keep or not k.startswith(("ANTHROPIC_", "CLAUDE", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHON"))}
    return {**env, **extra}


def status() -> dict[str, Any]:
    """Czy Claude Code jest zainstalowany i zalogowany planem claude.ai. Nie wysyła zapytań do modelu."""
    program = executable()
    result = {"installed": bool(program), "ready": False, "type": ""}
    if not program:
        return result
    try:
        done = subprocess.run([program, "auth", "status"], env=environment(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        info = json.loads(done.stdout)
        result["ready"] = bool(info.get("loggedIn")) and info.get("authMethod") == "claude.ai"
        result["type"] = str(info.get("subscriptionType") or "")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        log.warning("Nie odczytano stanu Claude Code: %s", type(exc).__name__)
    return result


class ClaudeCodeProvider(Provider):
    id = "plan"
    name = "Plan Claude (Claude Code)"

    def default_models(self) -> list[ModelInfo]:
        return [ModelInfo(**{**m.__dict__, "id": f"{self.id}:{m.id}"}) for m in MODELS]

    async def models(self) -> list[ModelInfo]:
        return self.default_models()

    # ---- żądanie -------------------------------------------------------------
    def _files(self, attachments: list[dict]) -> list[dict]:
        out: list[dict] = []
        for a in attachments:
            if a["kind"] == "text":
                out.append({"type": "text", "text": f"<file name={json.dumps(a['name'], ensure_ascii=False)}>\n{self.read_text(a)}\n</file>"})
                continue
            out.append({"type": "text", "text": f"Załącznik: {a['name']}"})
            kind, mime = ("image", a["mime"]) if a["kind"] == "image" else ("document", "application/pdf")
            out.append({"type": kind, "source": {"type": "base64", "media_type": mime, "data": self.read_b64(a)}})
        return out

    def content(self, req: Request) -> list[dict]:
        """CLI przyjmuje tylko nową wiadomość, więc historię przekazujemy w jej treści.

        Każda tura jest osobnym blokiem o stałym zapisie, także ostatnia: dzięki temu następne zapytanie
        zaczyna się identycznie i trafia w pamięć podręczną, co oszczędza limit planu.
        """
        blocks = self._files(req.context_files)
        for turn in req.turns:
            if turn.role == "user":
                blocks += self._files(turn.attachments)
            if turn.text.strip() or turn.role == "user":
                blocks.append({"type": "text", "text": f"<turn role=\"{turn.role}\">\n{turn.text}\n</turn>"})
        return blocks

    def command(self, program: str, req: Request) -> list[str]:
        args = [program, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--no-session-persistence", "--safe-mode", "--setting-sources", "", "--strict-mcp-config", "--tools", "", "--disable-slash-commands",
                "--permission-prompts", "none", "--thinking-display", "summarized" if req.show_thinking else "omitted",
                "--model", req.model, "--system-prompt", f"{req.system.strip()}\n\n{FORMAT_NOTE}".strip()]
        return args + (["--effort", req.effort] if req.effort in EFFORTS else [])

    # ---- strumień ------------------------------------------------------------
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        program = executable()
        if not program:
            raise ProviderError("no_plan", "Nie znaleziono Claude Code, przez który działa Twój plan. Zainstaluj go i zaloguj się albo wybierz model z API.")
        message = {"type": "user", "message": {"role": "user", "content": await asyncio.to_thread(self.content, request)}, "parent_tool_use_id": None, "session_id": ""}
        payload = json.dumps(message, ensure_ascii=False).encode() + b"\n"
        folder = paths.private_dir(paths.cache_dir() / "claude-code")  # pusty katalog: żadnych cudzych CLAUDE.md
        process = await asyncio.create_subprocess_exec(
            *self.command(program, request), cwd=folder, env=environment(CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(request.max_tokens)),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=LINE_LIMIT, start_new_session=True)

        async def feed() -> None:
            try:
                process.stdin.write(payload)
                await process.stdin.drain()
                process.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass  # przyczynę poda wynik programu

        feeder = asyncio.create_task(feed())
        try:
            async with aclosing(self._read(process, request)) as events:
                async for event in events:
                    yield event
        finally:
            feeder.cancel()
            await self._end(process)

    async def _read(self, process: asyncio.subprocess.Process, request: Request) -> AsyncIterator[Event]:
        text, model, reason, limit = [], request.model, None, None
        timeout = float(self.setting("claude.timeout"))
        while True:
            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout)
            except asyncio.TimeoutError:
                raise ProviderError("timeout", "Claude Code zbyt długo nie odpowiada.", retryable=True) from None
            if not line:
                raise ProviderError("network", "Claude Code zakończył się bez odpowiedzi. Sprawdź internet i logowanie.", retryable=True)
            try:
                data = json.loads(line)
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "system" and data.get("subtype") == "init":
                if data.get("apiKeySource", "none") != "none":
                    raise ProviderError("no_plan", "Claude Code używa klucza API zamiast logowania claude.ai. Przerywam, żeby nie naliczyć opłat.")
                yield Event("start", data={"limits": {}, "request_id": None, "prefix_hash": None})
            elif kind == "stream_event" and not data.get("parent_tool_use_id"):
                event = data["event"]
                if event["type"] == "message_start":
                    model = event["message"].get("model") or model
                elif event["type"] == "content_block_start":
                    yield Event("phase", "thinking" if "thinking" in event["content_block"]["type"] else "text")
                elif event["type"] == "content_block_delta":
                    delta = event["delta"]
                    if delta["type"] == "text_delta":
                        text.append(delta["text"])
                        yield Event("text", delta["text"])
                    elif delta["type"] == "thinking_delta" and delta.get("thinking"):
                        yield Event("thinking", delta["thinking"])
                elif event["type"] == "message_delta":
                    reason = event["delta"].get("stop_reason") or reason
            elif kind == "rate_limit_event":
                limit = data.get("rate_limit_info") or {}
                yield Event("limits", data={"plan": self.windows(limit)})
                if limit.get("isUsingOverage"):
                    yield Event("notice", "Limit planu się skończył. Ta odpowiedź korzysta z płatnego dodatkowego użycia, które masz włączone na koncie Claude.")
            elif kind == "result":
                if data.get("is_error"):
                    raise self.failure(data, limit)
                usage = {k: v for k, v in (data.get("usage") or {}).items() if isinstance(v, int)}
                yield Event("final", data={"blocks": [{"type": "text", "text": "".join(text)}], "stop_reason": reason or data.get("stop_reason") or "end_turn",
                                           "stop_details": None, "model": f"{self.id}:{model}", "usage": usage})
                return

    @staticmethod
    def windows(info: dict) -> list[dict]:
        return [{"window": name, "used": w.get("utilization") or 0, "resets": w.get("resetsAt") or 0}
                for name, w in (info.get("unifiedWindows") or {}).items() if isinstance(w, dict)]

    @staticmethod
    def failure(data: dict, limit: dict | None) -> ProviderError:
        status, detail = data.get("api_error_status"), str(data.get("result") or "")[:300]
        if status == 429 or limit and limit.get("status") == "rejected":
            resets = (limit or {}).get("resetsAt")
            when = f" Odnowi się {time.strftime('%d.%m o %H:%M', time.localtime(resets))}." if resets else ""
            return ProviderError("rate_limit", f"Wykorzystano limit planu Claude.{when}", retryable=True)
        if status in (401, 403) or "/login" in detail:
            return ProviderError("no_plan", "Claude Code nie jest zalogowany. Uruchom w terminalu polecenie „claude”, wpisz /login i spróbuj ponownie.")
        if status == 404:
            return ProviderError("model", "Ten model nie jest dostępny w Twoim planie. Wybierz inny.")
        if status == 529 or status and status >= 500:
            return ProviderError("overloaded", "Serwery Claude są chwilowo przeciążone. Spróbuj ponownie za chwilę.", retryable=True)
        return ProviderError("request", f"Claude Code zgłosił błąd. {detail}".strip(), retryable=True)

    @staticmethod
    async def _end(process: asyncio.subprocess.Process) -> None:
        """Kończy program razem z procesami potomnymi, także przy zatrzymaniu odpowiedzi."""
        for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 2)):
            if process.returncode is not None:
                return
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), wait)
            except asyncio.TimeoutError:
                continue
