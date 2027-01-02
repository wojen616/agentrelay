"""Jedna tura Codexa: start lub wznowienie sesji, strumień zdarzeń, zatrzymanie i błędy.

Uprawnienia narzuca sandbox i polityka zatwierdzeń przekazane serwerowi, nie instrukcja dla modelu.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..i18n import tr
from .client import REFUSALS, AppServer, CodexError

# Funkcje, których nie dajemy nigdzie: łączniki i wtyczki mogłyby wysyłać dane na zewnątrz, a pozostałe
# działają poza sandboxem albo pozwalałyby Codexowi samemu zlecać pracę dalej.
ALWAYS_OFF = ("multi_agent", "multi_agent_v2", "apps", "plugins", "hooks", "computer_use", "browser_use", "browser_use_external",
              "in_app_browser", "image_generation", "goals")
NO_COMMANDS = ("shell_tool", "unified_exec", "shell_snapshot")
LIMIT_ERRORS = ("usageLimitExceeded", "rateLimitExceeded")
FLUSH = 0.06
log = logging.getLogger(__name__)


@dataclass
class Policy:
    """operation: none (rozmowa: bez poleceń i zapisu), read, test, write."""
    operation: str = "none"
    cwd: str = ""
    model: str = ""
    effort: str = ""
    developer: str = ""
    schema: dict | None = None
    approve: Callable[[str, str], Awaitable[bool]] | None = None  # (rodzaj, opis) → zgoda użytkownika
    off_servers: tuple[str, ...] = ()  # serwery MCP z konfiguracji, których ta sesja nie dostaje
    protect: str = ""  # oryginał kopii, na której pracujemy; gdy leży w katalogu tymczasowym, ten przestaje być zapisywalny

    def sandbox_mode(self) -> str:
        return "workspace-write" if self.operation in ("test", "write") else "read-only"

    def sandbox_policy(self) -> dict:
        if self.sandbox_mode() == "read-only":
            return {"type": "readOnly", "networkAccess": False}
        under = lambda root: bool(self.protect and root) and Path(self.protect).resolve().is_relative_to(Path(root).resolve())
        return {"type": "workspaceWrite", "writableRoots": [], "networkAccess": False,
                "excludeTmpdirEnvVar": under(os.environ.get("TMPDIR")), "excludeSlashTmp": under("/tmp")}

    def escalates(self) -> bool:
        """Czy ten tryb w ogóle pozwala prosić o wyjście poza piaskownicę. Read i Test: nigdy."""
        return self.operation == "write"

    def approval(self) -> str:
        return "on-request" if self.escalates() and self.approve else "never"

    def config(self) -> dict[str, Any]:
        off = ALWAYS_OFF + (NO_COMMANDS if self.operation == "none" else ())
        return {**{f"features.{name}": False for name in off}, **{f"mcp_servers.{name}.enabled": False for name in self.off_servers}}

    def thread_params(self) -> dict[str, Any]:
        params = {"cwd": self.cwd, "approvalPolicy": self.approval(), "sandbox": self.sandbox_mode(), "config": self.config(),
                  "developerInstructions": self.developer or None, "approvalsReviewer": "user"}
        return {**params, "model": self.model} if self.model else params

    def signature(self) -> str:
        return json.dumps([self.cwd, self.operation, self.developer], ensure_ascii=False)


@dataclass
class State:
    """Bieżący stan odpowiedzi; to samo trafia do bazy i na ekran."""
    thread_id: str = ""
    turn_id: str = ""
    texts: dict[str, str] = field(default_factory=dict)
    last: str = ""  # ostatnia wiadomość modelu; wykonawca zadań czyści ją przed każdą turą
    thoughts: dict[str, str] = field(default_factory=dict)
    ops: dict[str, dict] = field(default_factory=dict)
    tokens: dict | None = None
    usage: dict | None = None
    model: str = ""
    stage: str = "wait"
    status: str = "streaming"
    error: dict | None = None
    injected: list[str] = field(default_factory=list)  # wtrącenia przyjęte przez Codexa, jeszcze nie pokazane
    taken: set[str] = field(default_factory=set)  # zapisane w historii sesji, model jeszcze nie odpowiada z nimi w kontekście
    recorded: set[str] = field(default_factory=set)  # numery wtrąceń, które Codex zapisał w turze
    considered: list[str] = field(default_factory=list)  # model zaczął kolejny element już z nimi; jeszcze nie odebrane
    interrupted: bool = False  # turę przerwał FORCE, więc po niej rusza następna
    compacted: bool = False  # Codex streścił historię sesji, więc szczegóły pamięci trzeba podać jeszcze raz
    asking: int = 0  # prośby o zgodę w toku; Codex potrafi wysłać kilka naraz
    before_asking: str = ""

    @property
    def text(self) -> str:
        return "\n\n".join(t for t in self.texts.values() if t)

    @property
    def thinking(self) -> str:
        return "\n\n".join(t for t in self.thoughts.values() if t)

    def snapshot(self) -> dict:
        return {"text": self.text, "thinking": self.thinking, "ops": list(self.ops.values()), "stage": self.stage}


def operation_of(item: dict) -> dict | None:
    kind = item.get("type")
    if kind == "commandExecution":
        return {"type": "command", "label": item.get("command") or "", "status": item.get("status"), "exit": item.get("exitCode"),
                "output": (item.get("aggregatedOutput") or "")[-4000:]}
    if kind == "fileChange":
        changes = item.get("changes") or []
        return {"type": "file", "label": ", ".join(c.get("path", "") for c in changes), "status": item.get("status"),
                "output": "\n".join(c.get("diff", "") for c in changes)[:8000]}
    if kind == "webSearch":
        return {"type": "search", "label": item.get("query") or "", "status": "completed"}
    if kind == "mcpToolCall":
        return {"type": "tool", "label": f"{item.get('server')}: {item.get('tool')}", "status": item.get("status")}
    return None


def describe_error(error: dict | None) -> dict:
    """Błąd tury w postaci, którą rozumie reszta aplikacji."""
    error = error or {}
    info = error.get("codexErrorInfo")
    name = info if isinstance(info, str) else next(iter(info or {}), "")
    detail = str(error.get("message") or name)[:400]
    if name in LIMIT_ERRORS or name.endswith("SpendLimitExceeded"):
        return {"kind": "rate_limit", "message": tr("codex.err_limit"), "retryable": True}
    if name == "unauthorized":
        return {"kind": "auth", "message": tr("codex.err_auth")}
    if name == "serverOverloaded":
        return {"kind": "overloaded", "message": tr("codex.err_overloaded"), "retryable": True}
    if name == "contextWindowExceeded":
        return {"kind": "context", "message": tr("codex.err_context")}
    return {"kind": name or "error", "message": tr("codex.err_other", detail=detail), "retryable": True}


def failure(exc: CodexError) -> dict:
    key = {"not_installed": "codex.err_missing", "start": "codex.err_start", "closed": "codex.err_closed", "timeout": "codex.err_timeout"}.get(exc.kind)
    return {"kind": exc.kind, "message": tr(key) if key else tr("codex.err_other", detail=str(exc)[:400]), "retryable": exc.kind != "not_installed"}


class Runner:
    def __init__(self, client: AppServer):
        self.client = client
        self.loaded: dict[str, str] = {}  # sesje załadowane w bieżącym procesie i z jakimi uprawnieniami
        self._generation = -1

    async def _ready(self) -> None:
        await self.client.start()
        if self._generation != self.client.restarts:  # nowy proces nie ma załadowanych sesji
            self.loaded.clear()
            self._generation = self.client.restarts

    async def fork(self, thread_id: str, turn_id: str, policy: Policy) -> str:
        """Nowa sesja z historią `thread_id` do tury `turn_id` włącznie; oryginał zostaje bez zmian."""
        await self._ready()
        forked = await self.client.request("thread/fork", {"threadId": thread_id, "lastTurnId": turn_id, "excludeTurns": True,
                                                           **policy.thread_params()})
        thread_id = forked["thread"]["id"]
        self.loaded[thread_id] = policy.signature()
        return thread_id

    async def open_thread(self, thread_id: str | None, policy: Policy) -> tuple[str, bool]:
        """Zwraca (threadId, czy to nowa sesja). Sesja, której Codex nie ma, zaczyna się od nowa."""
        await self._ready()
        if thread_id:
            if self.loaded.get(thread_id) == policy.signature():
                return thread_id, False
            try:
                if thread_id in self.loaded:
                    await self.client.request("thread/unsubscribe", {"threadId": thread_id})
                await self.client.request("thread/resume", {"threadId": thread_id, "excludeTurns": True, **policy.thread_params()})
                self.loaded[thread_id] = policy.signature()
                return thread_id, False
            except CodexError as exc:
                if exc.kind != "request":
                    raise
        started = await self.client.request("thread/start", policy.thread_params())
        thread_id = started["thread"]["id"]
        self.loaded[thread_id] = policy.signature()
        return thread_id, True

    async def interrupt(self, state: State) -> None:
        """FORCE: kończy trwającą turę; historia sesji, także przyjęte wtrącenia i zmiany w plikach, zostaje."""
        state.interrupted = True  # przed prośbą: koniec tury może przyjść przed odpowiedzią na nią
        if not await self._interrupt_turn(state):
            state.interrupted = False  # tura skończyła się sama
            return
        await self._clean_terminals(state.thread_id)

    async def _interrupt_turn(self, state: State) -> bool:
        try:
            await asyncio.wait_for(self.client.request("turn/interrupt", {"threadId": state.thread_id, "turnId": state.turn_id}), 5)
            return True
        except (CodexError, asyncio.TimeoutError) as exc:
            log.info("Codex nie przerwał tury (%s)", getattr(exc, "kind", "timeout"))
            return False

    async def _clean_terminals(self, thread_id: str) -> None:
        """Samo przerwanie tury zostawia działające polecenie przy życiu; kończymy procesy tej jednej sesji."""
        try:
            await asyncio.wait_for(self.client.request("thread/backgroundTerminals/clean", {"threadId": thread_id}), 5)
        except (CodexError, asyncio.TimeoutError) as exc:
            log.warning("Codex nie zakończył poleceń sesji (%s)", getattr(exc, "kind", "timeout"))

    async def _stop(self, state: State) -> None:
        """Anulowanie, limit czasu, przekazanie i zamknięcie: tura i wszystko, co uruchomiła."""
        if state.turn_id:
            await self._interrupt_turn(state)
        await self._clean_terminals(state.thread_id)

    async def run(self, state: State, items: list[dict], policy: Policy, changed: Callable[[State], None]) -> State:
        """Prowadzi turę do końca. Anulowanie zadania asyncio przerywa ją po stronie Codexa."""
        queue = self.client.subscribe(state.thread_id, lambda method, params: self._ask(state, policy, changed, method, params))
        try:
            params = {"threadId": state.thread_id, "input": items, "cwd": policy.cwd, "approvalPolicy": policy.approval(),
                      "sandboxPolicy": policy.sandbox_policy(), "summary": "auto"}
            if policy.model:
                params["model"] = policy.model
            if policy.effort:
                params["effort"] = policy.effort
            if policy.schema:
                params["outputSchema"] = policy.schema
            starting = asyncio.ensure_future(self.client.request("turn/start", params))
            try:
                started = await asyncio.shield(starting)
            except asyncio.CancelledError:  # prośba już poszła: czekamy na numer tury, żeby było co przerwać
                try:
                    state.turn_id = (await asyncio.wait_for(starting, 5))["turn"]["id"]
                except (CodexError, asyncio.TimeoutError):
                    pass
                raise
            state.turn_id = started["turn"]["id"]
            changed(state)  # numer tury trzeba zapisać od razu, żeby po awarii było co wznowić
            last = 0.0
            while True:
                try:
                    method, data = await asyncio.wait_for(queue.get(), FLUSH)
                except asyncio.TimeoutError:
                    method, data = "", {}
                if method == "closed":
                    raise CodexError("closed", "closed")
                if method and self._apply(state, method, data):
                    break
                now = time.monotonic()
                if now - last >= FLUSH:
                    changed(state)
                    last = now
        except asyncio.CancelledError:
            state.status = "stopped"
            try:  # drugie anulowanie nie może urwać sprzątania w połowie
                await asyncio.shield(self._stop(state))
            except asyncio.CancelledError:
                pass
            raise
        except CodexError as exc:
            state.status, state.error = "error", failure(exc)
        finally:
            self.client.unsubscribe(state.thread_id)
            for op in state.ops.values():
                if op.get("status") == "inProgress":
                    op["status"] = "interrupted"
        changed(state)
        return state

    def _apply(self, state: State, method: str, data: dict) -> bool:
        """Zwraca True, gdy tura się skończyła."""
        if (turn := data.get("turnId")) and turn != state.turn_id:
            return False
        if method == "item/agentMessage/delta":
            state.stage = "text"
            state.texts[data["itemId"]] = state.texts.get(data["itemId"], "") + data["delta"]
            state.last = state.texts[data["itemId"]]
        elif method == "item/reasoning/summaryTextDelta":
            state.stage = "thinking"
            key = f"{data['itemId']}:{data.get('summaryIndex', 0)}"
            state.thoughts[key] = state.thoughts.get(key, "") + data["delta"]
        elif method in ("item/started", "item/completed"):
            item = data.get("item") or {}
            state.compacted = state.compacted or item.get("type") == "contextCompaction"
            # Wtrącenie (`userMessage` z naszym numerem) trafia do historii przed następnym zapytaniem do modelu, więc pierwszy
            # element, który model zaczyna po nim, powstaje już z nim w kontekście.
            if item.get("type") == "userMessage":
                if uid := item.get("clientId"):
                    state.recorded.add(uid)
                    if method == "item/started":
                        state.taken.add(uid)
            elif method == "item/started" and state.taken:
                state.considered += state.taken
                state.taken.clear()
            if op := operation_of(item):
                state.ops[item["id"]] = op
                state.stage = f"op:{op['label'][:160]}" if method == "item/started" else "wait"
            elif item.get("type") == "agentMessage" and method == "item/completed":
                state.texts[item["id"]] = item.get("text") or state.texts.get(item["id"], "")
                state.last = state.texts[item["id"]]
        elif method == "thread/compacted":
            state.compacted = True
        elif method == "turn/plan/updated":
            step = next((s["step"] for s in data.get("plan") or [] if s.get("status") == "inProgress"), "")
            if step:
                state.stage = f"op:{step[:160]}"
        elif method == "thread/tokenUsage/updated":
            usage = data.get("tokenUsage") or {}
            last, total = usage.get("last") or {}, usage.get("total") or {}
            state.tokens = {"context_used": last.get("totalTokens"), "context_window": usage.get("modelContextWindow"), "total": total}
            state.usage = last
        elif method == "model/rerouted":
            state.model = data.get("toModel") or state.model
        elif method == "error" and data.get("willRetry"):
            state.stage = "retry"
        elif method == "turn/completed":
            turn = data.get("turn") or {}
            if turn.get("id") != state.turn_id:
                return False
            status = turn.get("status")
            state.status = {"completed": "done", "interrupted": "stopped"}.get(status, "error")
            if state.status == "error":
                state.error = describe_error(turn.get("error"))
            return True
        return False

    async def _ask(self, state: State, policy: Policy, changed: Callable, method: str, params: dict) -> dict:
        """Prośba o wyjście poza przyznane uprawnienia. Bez zgody użytkownika zawsze odmowa.

        Zgoda to zawsze jednorazowe „accept” (i uprawnienia tylko na turę): pełną zgodę na rozmowę pamięta nakładka,
        więc jej cofnięcie działa od następnej prośby. `acceptForSession` obejmowałby tylko podobne działania i nie da się go cofnąć.
        """
        refusal = REFUSALS[method]
        # Nadrzędnie nad zgodami i pełnym dostępem: każda taka prośba to więcej niż Read i Test (polecenie poza
        # piaskownicą może pisać gdziekolwiek), więc nie trafia nawet do użytkownika.
        if not policy.approve or not policy.escalates():
            return refusal
        request = permission_request(state, method, params)
        if not request:
            return refusal
        kind, detail, granted = request
        if not state.asking:
            state.before_asking, state.stage = state.stage, "approval"
        state.asking += 1
        changed(state)
        try:
            allowed = await policy.approve(kind, detail)
        finally:
            state.asking -= 1
            if not state.asking and state.stage == "approval":
                state.stage = state.before_asking
            changed(state)
        return granted if allowed else refusal


def permission_request(state: State, method: str, params: dict) -> tuple[str, str, dict] | None:
    """(rodzaj, opis dla użytkownika, odpowiedź oznaczająca zgodę). None: to nie jest prośba o uprawnienie."""
    lines = lambda *parts: "\n".join(str(x) for x in parts if x)
    reason, cwd = params.get("reason"), params.get("cwd")
    if method == "item/commandExecution/requestApproval":
        network = params.get("networkApprovalContext")
        what = params.get("command") or (f"{network.get('protocol')}://{network.get('host')}" if network else "")
        return "codex_command", lines(reason, cwd, what), {"decision": "accept"}
    if method == "item/fileChange/requestApproval":
        op = state.ops.get(params.get("itemId"), {})
        return "codex_files", lines(reason, cwd, params.get("grantRoot"), op.get("label"), op.get("output")), {"decision": "accept"}
    if method == "item/permissions/requestApproval":
        wanted = {k: v for k, v in (params.get("permissions") or {}).items() if v is not None}
        return "codex_permissions", lines(reason, cwd, json.dumps(wanted, ensure_ascii=False, indent=1)), {"permissions": wanted, "scope": "turn"}
    if method == "mcpServer/elicitation/request":
        # Tylko samo potwierdzenie. Formularza z polami albo logowania w przeglądarce nie da się „zatwierdzić” za użytkownika.
        if params.get("mode") == "url" or (params.get("requestedSchema") or {}).get("properties"):
            return None
        return "codex_mcp", lines(params.get("serverName"), params.get("message")), {"action": "accept", "content": {}, "_meta": None}
    if method == "item/tool/requestUserInput":  # tak o zgodę na narzędzie MCP pytają też niektóre wersje
        questions = params.get("questions") or []
        if not questions or not all(str(q.get("id", "")).startswith("mcp_tool_call_approval") for q in questions):
            return None
        return "codex_mcp", lines(*(q.get("question") for q in questions)), {"answers": {q["id"]: {"answers": ["Allow"]} for q in questions}}
    if method == "execCommandApproval":
        return "codex_command", lines(reason, cwd, " ".join(params.get("command") or [])), {"decision": "approved"}
    if method == "applyPatchApproval":
        return "codex_files", lines(reason, params.get("grantRoot"), *(params.get("fileChanges") or {})), {"decision": "approved"}
    return None
