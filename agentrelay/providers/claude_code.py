"""Rozmowa w ramach planu Claude (Pro, Max…) przez oficjalny program Claude Code zalogowany kontem użytkownika.

Aplikacja uruchamia niezmieniony `claude -p` i czyta jego wynik. Nie widzi, nie kopiuje i nie zapisuje
tokenów; logowaniem zajmuje się wyłącznie Claude Code. Domyślnie program działa bez narzędzi. Po włączeniu dostępu
w ustawieniach dostaje pliki i polecenia, a o każdą zgodę pyta nas przez stdin/stdout. Sesji nie zapisuje.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import time
import uuid
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

from .. import paths
from ..i18n import tr
from .base import FORCE_NOTE, Event, ModelInfo, Provider, ProviderError, Request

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
TOOLS = "Bash,Read,Edit,Write,NotebookEdit,Glob,Grep,WebFetch,WebSearch"
# Tryby pracy egzekwuje sam program: narzędzia spoza listy dla niego nie istnieją.
ACCESS_TOOLS = {"chat": "", "read": "Read,Glob,Grep", "test": "Bash,Read,Glob,Grep", "write": TOOLS}
TOOLS_NOTE = ("Działasz w nakładce na pulpicie i masz dostęp do plików oraz poleceń na komputerze użytkownika. Zmiany mogą wymagać jego zgody; "
              "gdy odmówi, nie próbuj tego obejść inną drogą. Jeśli projekt, nad którym pracujesz, ma plik CLAUDE.md, najpierw go przeczytaj. "
              "Zapis rozmowy nie zawiera wyników narzędzi z wcześniejszych tur, więc w razie potrzeby sprawdź je ponownie. "
              "Procesy uruchomione w tle kończą się razem z odpowiedzią.")
DENIED = "Użytkownik nie zgodził się na to działanie. Nie ponawiaj go i nie obchodź odmowy."
LINE_LIMIT = 64 * 1024 * 1024
# Gdyby program nie przysłał `rate_limit_event`: wyczerpany limit planu widać po treści wyniku.
LIMIT_TEXT = re.compile(r"usage limit reached(?:\|(\d+))?|hit your (?:[\w-]+ )?limit", re.IGNORECASE)


def executable() -> str | None:
    """Z menu lub ze Steam PATH bywa ubogi, więc sprawdzamy też stałe miejsce instalacji."""
    if custom := os.environ.get("AGENTRELAY_CLAUDE"):
        return custom if os.access(custom, os.X_OK) else None
    local = Path.home() / ".local" / "bin" / "claude"
    return shutil.which("claude") or (str(local) if os.access(local, os.X_OK) else None)


def environment(**extra: str) -> dict[str, str]:
    """Bez kluczy i ustawień API z otoczenia: ta ścieżka ma korzystać wyłącznie z logowania claude.ai."""
    keep = {"CLAUDE_CONFIG_DIR", "AGENTRELAY_CLAUDE"}
    env = {k: v for k, v in os.environ.items() if k in keep or not k.startswith(("ANTHROPIC_", "CLAUDE", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHON"))}
    return {**env, **extra}


def describe(tool: str, args: dict) -> str:
    """Pełny opis działania do okna zgody. Niczego nie skracamy: użytkownik ma widzieć dokładnie to, na co się zgadza."""
    if tool == "Bash":
        return str(args.get("command", ""))
    if tool == "Edit":
        mark = lambda sign, text: "\n".join(sign + line for line in str(text).split("\n"))
        every = "\n" + tr("plan.all_occurrences") if args.get("replace_all") else ""
        return f"{args.get('file_path', '')}{every}\n{mark('- ', args.get('old_string', ''))}\n{mark('+ ', args.get('new_string', ''))}"
    if tool == "Write":
        return f"{args.get('file_path', '')}\n{args.get('content', '')}"
    if tool in ("Read", "WebSearch"):
        return str(args.get("file_path") or args.get("query") or "")
    return json.dumps(args, ensure_ascii=False, indent=2)


def label(tool: str, args: dict) -> str:
    """Jedna linia do podglądu na żywo i dziennika działań."""
    if tool.startswith("mcp__"):
        tool = tool.split("__")[-1].replace("_", " ")
    what = next((str(args[k]) for k in ("title", "task_id", "command", "file_path", "notebook_path", "pattern", "url", "query") if args.get(k)), "")
    what = " ".join(what.replace("`", "'").split())
    return f"{tool}: {what[:200]}{'…' if len(what) > 200 else ''}" if what else tool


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


def usage() -> dict[str, Any]:
    """Limity planu, te same co w „/usage”. Nie wysyła zapytania do modelu, więc nie zużywa limitu."""
    program = executable()
    if not program:
        raise ValueError(tr("plan.no_program"))
    requests = (("init", {"subtype": "initialize"}), ("usage", {"subtype": "get_usage", "skip_behaviors": True}))
    lines = "".join(json.dumps({"type": "control_request", "request_id": i, "request": r}) + "\n" for i, r in requests)
    args = [program, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--safe-mode", "--setting-sources", "", "--strict-mcp-config", "--tools", ""]
    try:
        done = subprocess.run(args, cwd=paths.private_dir(paths.cache_dir() / "claude-code"), env=environment(), input=lines,
                              capture_output=True, text=True, timeout=30)
        for line in done.stdout.splitlines():
            data = json.loads(line)
            if data.get("type") == "control_response" and data["response"].get("request_id") == "usage":
                return parse_usage(data["response"]["response"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        log.warning("Nie odczytano limitów planu: %s", type(exc).__name__)
    raise ValueError(tr("plan.usage_failed"))


def parse_usage(data: dict) -> dict[str, Any]:
    rates = data.get("rate_limits")
    if not rates:
        raise ValueError("brak limitów")
    limits = []
    for item in rates.get("limits") or []:
        scope = ((item.get("scope") or {}).get("model") or {}).get("display_name")
        label = {"session": tr("plan.current_session"), "weekly_all": tr("plan.all_models")}.get(item["kind"]) or scope or item["kind"]
        resets = item.get("resets_at")
        limits.append({"group": item.get("group") or "weekly", "label": label, "percent": item.get("percent") or 0,
                       "resets": datetime.fromisoformat(resets).timestamp() if resets else 0})
    extra = rates.get("extra_usage") or {}
    scale = 10 ** (extra.get("decimal_places") if extra.get("decimal_places") is not None else 2)
    money = lambda value: None if value is None else value / scale
    return {"plan": str(data.get("subscription_type") or ""), "limits": limits, "fetched": time.time(),
            "extra": {"enabled": bool(extra.get("is_enabled")), "used": money(extra.get("used_credits")),
                      "limit": money(extra.get("monthly_limit")), "currency": extra.get("currency") or "USD"}}


@dataclass
class Live:
    """Co dosłano działającemu programowi i na jakim to jest etapie."""
    waiting: set[str] = field(default_factory=set)  # wysłane, jeszcze nieprzyjęte przez program
    taken: set[str] = field(default_factory=set)  # przyjęte, model jeszcze nie odpowiada z nimi w kontekście
    notes: set[str] = field(default_factory=set)  # dopiski FORCE (nie są wtrąceniami)
    forced: bool = False


class ClaudeCodeProvider(Provider):
    id = "plan"
    name = tr("plan.name")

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

    def tools(self, req: Request) -> bool:
        if req.approve is None:
            return False
        return bool(ACCESS_TOOLS[req.access]) if req.access else self.setting("tools.mode") != "off"

    def folder(self, tools: bool, project: str = "") -> Path:
        if not tools:
            return paths.private_dir(paths.cache_dir() / "claude-code")  # pusty katalog: żadnych cudzych CLAUDE.md
        folder = Path(project or self.setting("tools.folder") or Path.home())
        if not folder.is_dir():
            if project:
                raise ProviderError("folder", tr("plan.no_project_folder", folder=folder))
            raise ProviderError("folder", tr("plan.no_work_folder", folder=folder))
        return folder

    def command(self, program: str, req: Request) -> list[str]:
        tools = self.tools(req)
        where = f"Folder z plikami projektu to {req.folder} i jest to Twój katalog roboczy." if tools and req.folder else ""
        system = "\n\n".join(s for s in (req.system.strip(), TOOLS_NOTE if tools else "", where, FORMAT_NOTE) if s)
        args = [program, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--replay-user-messages", "--no-session-persistence", "--safe-mode", "--setting-sources", "", "--strict-mcp-config", "--tools", (ACCESS_TOOLS.get(req.access) or TOOLS) if tools else "", "--disable-slash-commands",
                *(("--permission-mode", "manual", "--permission-prompts", "host", "--permission-prompt-tool", "stdio") if tools else ("--permission-prompts", "none")),
                "--thinking-display", "summarized" if req.show_thinking else "omitted",
                "--model", req.model, "--append-system-prompt" if tools else "--system-prompt", system]
        if req.mcp:  # serwer typu `sdk` działa także w --safe-mode; o zgody w jego narzędziach pyta sama aplikacja
            name = req.mcp.name
            args += ["--mcp-config", json.dumps({"mcpServers": {name: {"type": "sdk", "name": name}}}), "--allowedTools", f"mcp__{name}"]
        return args + (["--effort", req.effort] if req.effort in EFFORTS else [])

    # ---- strumień ------------------------------------------------------------
    @staticmethod
    def user_line(content: list[dict], **extra: str) -> bytes:
        message = {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None, "session_id": "", **extra}
        return json.dumps(message, ensure_ascii=False).encode() + b"\n"

    def followup(self, text: str, uid: str, live: Live) -> bytes:
        """`next`: program dołącza wiadomość przy najbliższej przerwie tury (po narzędziu), niczego nie przerywając."""
        live.waiting.add(uid)
        return self.user_line([{"type": "text", "text": text}], uuid=uid, priority="next")

    def note(self, live: Live) -> bytes:
        uid = str(uuid.uuid4())
        live.notes.add(uid)
        return self.followup(FORCE_NOTE, uid, live)

    async def stream(self, request: Request) -> AsyncIterator[Event]:
        program = executable()
        if not program:
            raise ProviderError("no_plan", tr("plan.not_installed"))
        payload = self.user_line(await asyncio.to_thread(self.content, request))
        if request.mcp:
            payload = json.dumps({"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}}).encode() + b"\n" + payload
        tools = self.tools(request)
        folder = self.folder(tools, request.folder)
        process = await asyncio.create_subprocess_exec(
            *self.command(program, request), cwd=folder, env=environment(CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(request.max_tokens)),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=LINE_LIMIT, start_new_session=True)
        if request.spawned:
            request.spawned(process.pid)

        async def feed() -> None:
            try:
                process.stdin.write(payload)
                await process.stdin.drain()
                # Wejście zostaje otwarte: tą drogą idą zgody i wtrącenia użytkownika.
                while request.inbox is not None:
                    uid, text = await request.inbox.get()
                    if uid is None:
                        # FORCE. Najpierw dopisek, potem przerwanie: wiadomości z kolejki programu ruszają razem w następnej turze,
                        # w tym samym procesie, więc z całym dotychczasowym kontekstem.
                        live.forced = True
                        interrupt = {"type": "control_request", "request_id": str(uuid.uuid4()), "request": {"subtype": "interrupt"}}
                        process.stdin.write(self.note(live) + json.dumps(interrupt).encode() + b"\n")
                    else:
                        process.stdin.write(self.followup(text, uid, live))
                    await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass  # przyczynę poda wynik programu

        live = Live()
        feeder = asyncio.create_task(feed())
        try:
            async with aclosing(self._read(process, request, live)) as events:
                async for event in events:
                    yield event
        finally:
            feeder.cancel()
            await self._end(process)

    async def _read(self, process: asyncio.subprocess.Process, request: Request, live: Live) -> AsyncIterator[Event]:
        # Prośby programu (zgody, narzędzia aplikacji) obsługujemy obok czytania: czekanie na użytkownika nie może wstrzymać
        # strumienia, bo wtedy FORCE nie doczekałby się potwierdzenia przerwania.
        answers: dict[str, asyncio.Task] = {}
        turn = asyncio.Lock()  # jedno pytanie o zgodę naraz

        async def answer(data: dict) -> None:
            try:
                async with turn:
                    await self._answer(process, request, data)
            except Exception:
                log.exception("Nie odpowiedziano programowi")
                process.stdin.write(json.dumps({"type": "control_response", "response": {
                    "request_id": data["request_id"], "subtype": "error", "error": "Internal error"}}).encode() + b"\n")

        try:
            async with aclosing(self._events(process, request, live, answers, answer)) as events:
                async for event in events:
                    yield event
        finally:
            for task in answers.values():
                task.cancel()
            await asyncio.gather(*answers.values(), return_exceptions=True)

    async def _events(self, process, request: Request, live: Live, answers: dict, answer) -> AsyncIterator[Event]:
        armed: set[str] = set()  # wtrącenia, które są w kontekście właśnie zaczętej odpowiedzi modelu
        usage: dict[str, int] = {}
        text, model, reason, limit = [], request.model, None, None
        timeout = float(self.setting("claude.timeout"))
        while True:
            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout)
            except asyncio.TimeoutError:
                if any(not task.done() for task in answers.values()):  # czekamy na użytkownika, nie na program
                    continue
                raise ProviderError("timeout", tr("plan.timeout"), retryable=True) from None
            if not line:
                if limit and limit.get("status") == "rejected":
                    raise self.failure({}, limit)
                raise ProviderError("network", tr("plan.no_answer"), retryable=True)
            try:
                data = json.loads(line)
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "system" and data.get("subtype") == "init":
                if data.get("apiKeySource", "none") != "none":
                    raise ProviderError("no_plan", tr("plan.api_key_in_use"))
                yield Event("start", data={"limits": {}, "request_id": None, "prefix_hash": None})
            elif kind == "stream_event" and not data.get("parent_tool_use_id"):
                event = data["event"]
                if event["type"] == "message_start":
                    model = event["message"].get("model") or model
                    armed = set() if live.notes & live.waiting else set(live.taken)  # po FORCE liczy się dopiero tura z dopiskiem
                elif event["type"] == "content_block_start":
                    block = event["content_block"]["type"]
                    for uid in armed & live.taken:  # to jest sygnał „uwzględniono”: model odpowiada z wtrąceniem w kontekście
                        live.taken.discard(uid)
                        yield Event("considered", uid)
                    if block == "text" and text:  # tekst przed użyciem narzędzia i po nim to osobne akapity
                        text.append("\n\n")
                        yield Event("text", "\n\n")
                    yield Event("phase", "thinking" if "thinking" in block else "text")
                elif event["type"] == "content_block_delta":
                    delta = event["delta"]
                    if delta["type"] == "text_delta":
                        text.append(delta["text"])
                        yield Event("text", delta["text"])
                    elif delta["type"] == "thinking_delta" and delta.get("thinking"):
                        yield Event("thinking", delta["thinking"])
                elif event["type"] == "message_delta":
                    reason = event["delta"].get("stop_reason") or reason
            elif kind == "assistant" and not data.get("parent_tool_use_id"):
                for block in data["message"]["content"]:
                    if block["type"] == "tool_use":
                        yield Event("tool", label(block["name"], block["input"]))
            elif (kind == "user" and data.get("isReplay") and data.get("uuid") in live.waiting
                  or kind == "command_lifecycle" and data.get("state") == "started" and data.get("command_uuid") in live.waiting):
                uid = data.get("command_uuid") or data["uuid"]
                live.waiting.discard(uid)
                if uid not in live.notes:
                    live.taken.add(uid)
                    yield Event("injected", uid)
            elif kind == "control_request":
                answers[data["request_id"]] = asyncio.create_task(answer(data))
            elif kind == "control_cancel_request":
                if task := answers.pop(data.get("request_id"), None):
                    task.cancel()
            elif kind == "rate_limit_event":
                limit = data.get("rate_limit_info") or {}
                yield Event("limits", data={"plan": self.windows(limit)})
                if limit.get("isUsingOverage"):
                    yield Event("notice", tr("plan.overage"))
            elif kind == "result":
                aborted = live.forced and str(data.get("terminal_reason") or "").startswith("aborted")  # przerwaliśmy sami
                if data.get("is_error") and not aborted:
                    raise self.failure(data, limit)
                for k, v in (data.get("usage") or {}).items():
                    if isinstance(v, int):
                        usage[k] = usage.get(k, 0) + v
                if aborted:
                    for task in answers.values():
                        task.cancel()
                    if not live.waiting:  # dopisek wszedł jeszcze do przerwanej tury: bez drugiego praca by stanęła
                        process.stdin.write(self.note(live))
                        await process.stdin.drain()
                    continue
                if live.waiting:  # wtrącenie przyszło za późno na tę turę: program odpowie na nie w następnej
                    continue
                yield Event("final", data={"blocks": [{"type": "text", "text": "".join(text)}], "stop_reason": reason or data.get("stop_reason") or "end_turn",
                                           "stop_details": None, "model": f"{self.id}:{model}", "usage": usage})
                return

    @staticmethod
    async def _answer(process: asyncio.subprocess.Process, request: Request, data: dict) -> None:
        """Pytanie o zgodę. Brak wyraźnego „tak” zawsze oznacza odmowę."""
        ask, reply = data["request"], {"request_id": data["request_id"]}
        if ask.get("subtype") == "can_use_tool":
            allowed = request.approve is not None and await request.approve(ask["tool_name"], ask["input"])
            message = allowed if isinstance(allowed, str) else DENIED  # napis: odmowa z podanym powodem
            reply |= {"subtype": "success", "response": {"behavior": "allow", "updatedInput": ask["input"]} if allowed is True else {"behavior": "deny", "message": message}}
        elif ask.get("subtype") == "mcp_message" and request.mcp and ask.get("server_name") == request.mcp.name:
            reply |= {"subtype": "success", "response": {"mcp_response": await request.mcp.handle(ask["message"])}}
        else:
            reply |= {"subtype": "error", "error": "Unsupported request"}
        try:
            process.stdin.write(json.dumps({"type": "control_response", "response": reply}, ensure_ascii=False).encode() + b"\n")
            await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # przyczynę poda wynik programu

    @staticmethod
    def windows(info: dict) -> list[dict]:
        return [{"window": name, "used": w.get("utilization") or 0, "resets": w.get("resetsAt") or 0}
                for name, w in (info.get("unifiedWindows") or {}).items() if isinstance(w, dict)]

    @staticmethod
    def failure(data: dict, limit: dict | None) -> ProviderError:
        status, detail = data.get("api_error_status"), str(data.get("result") or "")[:300]
        rejected = bool(limit) and limit.get("status") == "rejected"
        said = LIMIT_TEXT.search(detail)
        if status == 429 or rejected or said:
            # `resetsAt` przy przyjętym zapytaniu to koniec okna, nie blokady; wtedy godziny nie znamy.
            resets = limit.get("resetsAt") if rejected else float(said[1]) if said and said[1] else None
            when = tr("plan.resets", when=time.strftime(tr("plan.resets_format"), time.localtime(resets))) if resets else ""
            return ProviderError("rate_limit", tr("plan.limit_reached") + when, retryable=True, resets=resets)
        if status in (401, 403) or "/login" in detail:
            return ProviderError("no_plan", tr("plan.not_logged_in"))
        if status == 404:
            return ProviderError("model", tr("plan.no_model"))
        if status == 529 or status and status >= 500:
            return ProviderError("overloaded", tr("plan.overloaded"), retryable=True)
        return ProviderError("request", tr("plan.error", detail=detail).strip(), retryable=True)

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
