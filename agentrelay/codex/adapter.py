"""Codex jako dostawca: wykrycie i modele (z `CodexService`), zadania w tle przez App Server i rozmowy w głównym oknie.

Główne okno (silnik rozmów aplikacji) dostaje `CodexChat`: sesja na jedną odpowiedź, a historia idzie w treści,
więc rozmowę można w dowolnej chwili przenieść między dostawcami. Okno Codexa nadal korzysta z sesji wznawianych
(`provider.CodexProvider`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, AsyncIterator

from ..i18n import tr
from ..providers.adapter import Adapter, Capabilities, Job, Outcome, Status
from ..providers.base import FORCE_NOTE, Event, ModelInfo, Provider, ProviderError, Request
from . import context, isolation, usage
from .client import CodexError
from .provider import attachment_items, usage_of
from .runner import Policy, State, failure

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)
HISTORY_LIMIT = 60_000
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,79}")
RESUME_NOTE = ("Poprzednie wykonanie tego zadania przerwano. Dokończ je od miejsca, w którym stanęło: sprawdź, co już jest zrobione, "
               "i nie powtarzaj tego. Zakończ raportem z całego zadania w wymaganym formacie.")
TEST_NOTE = ("Tryb Test: pracujesz na jednorazowej kopii repozytorium. Uruchamiaj testy i diagnostykę; zmiany plików znikną razem "
             "z kopią i nie trafią do projektu.")
INSTRUCTION = ("[Dodatkowa instrukcja od użytkownika do trwającego zadania. Uwzględnij ją przy najbliższej okazji i kontynuuj pracę, "
               "zachowując to, co już zrobiłeś. Raport końcowy ma obejmować całe zadanie.]")
OPERATIONS = {"": "none", "chat": "none", "read": "read", "test": "test", "write": "write"}


def text_item(text: str) -> dict:
    return {"type": "text", "text": text, "text_elements": []}


def instructed(items: list[dict]) -> dict:
    return text_item("\n\n".join([INSTRUCTION, *(i["text"] for i in items)]))


class CodexAdapter(Adapter):
    id, name, color = "codex", "Codex", "#4fd1c5"

    def __init__(self, service: CodexService):
        self.service = service
        self._chat = CodexChat(service)

    def status(self) -> Status:
        s, i = self.service, self.service.info
        if not s.config["codex.enabled"]:
            return Status(bool(i["installed"]), False, i["version"], tr("codex.disabled"))
        detail = "" if s.active_module else tr("codex.err_missing" if not i["installed"] else "codex.err_auth" if i["auth"] != "ready" else "codex.err_no_server")
        return Status(bool(i["installed"]), s.active_module, i["version"], detail or str(s.account.get("plan") or ""))

    async def refresh(self) -> None:
        await self.service.redetect()

    def capabilities(self) -> Capabilities:
        on = self.service.active_module
        return Capabilities(chat=on, tasks=on, modes=("chat", "read", "test", "write") if on else (), sandbox=True, approvals=True,
                            resume=bool(self.service.info["resume"]), open_session=bool(self.service.info["resume"]), interject=True, usage=self.service.account.get("type") == "chatgpt",
                            effort=True)

    def models(self) -> list[dict]:
        if not self.service.active_module:
            return []
        return [{"id": f"codex:{m['id']}", "name": m["name"], "efforts": m["efforts"], "images": m["images"], "default": m["default"],
                 "context": 0, "max_output": 0} for m in self.service.models]

    def provider(self) -> Provider:
        return self._chat

    def session_command(self, session: str, cwd: str) -> list[str]:
        program = self.service.info["path"]
        return [program, "resume", session, "--cd", cwd] if program and SESSION_ID.fullmatch(session) else []

    def limit_left(self) -> float | None:
        return usage.remaining(self.service.usage_data)

    def resolve(self, model: str, effort: str) -> tuple[str, str]:
        config = self.service.config
        model = model or config["codex.model"] or next((self.model_name(m["id"]) for m in self.models() if m.get("default")), "")
        return model, effort or config["codex.effort"]

    def limit_resets(self) -> float | None:
        return usage.resets_at(self.service.usage_data)

    def limit_exhausted(self) -> bool:
        return usage.exhausted(self.service.usage_data)

    async def execute(self, job: Job) -> Outcome:
        """Tura za turą w jednej sesji: instrukcje dodane w trakcie idą do trwającej tury albo do następnej."""
        s = self.service
        s.require_active()
        model = job.model or s.config["codex.model"]
        effort = job.effort or s.config["codex.effort"]
        policy = Policy(job.mode, job.cwd, model, effort, developer=job.instructions_text, schema=job.schema, approve=job.approve,
                        protect=job.protect)
        state = State()
        out = Outcome()
        carried: set[str] = set()  # instrukcje w treści rozpoczynanej tury

        def changed(st: State) -> None:
            if st.considered:
                job.mark(set(st.considered), "seen")
                st.considered.clear()
            if carried and st.turn_id:
                st.taken.update(carried)
                job.mark(set(carried), "sent")
                carried.clear()
            job.progress(stage=st.stage, thinking=st.thinking, ops=list(st.ops.values()))

        async def work(items: list[dict]) -> None:
            if not state.thread_id:
                state.thread_id, fresh = await s.runner.open_thread(job.resume_session or None, policy)
                job.session(state.thread_id)
                if job.resume_session and not fresh:  # sesja pamięta zlecenie: wystarczy poprosić o dokończenie
                    items = [text_item(RESUME_NOTE), *(i for i in items if i.get("type") == "text" and i["text"].startswith(INSTRUCTION))]
            await s.runner.run(state, items, policy, changed)

        async def turn(items: list[dict], instructions: list[dict]) -> None:
            state.turn_id, state.status, state.error, state.stage, state.interrupted = "", "streaming", None, "wait", False
            carried.clear()
            carried.update(i["id"] for i in instructions)
            over = asyncio.Event()
            state.last = ""
            steering = asyncio.create_task(self._steer(job, state, over))
            try:
                await asyncio.wait_for(work(items), job.timeout)
                over.set()
                job.wake.set()
                await steering  # wysłana właśnie instrukcja musi dostać odpowiedź, inaczej poszłaby drugi raz
            except asyncio.TimeoutError:
                state.status, state.error = "error", {"kind": "timeout", "message": tr("codex.task_timeout", seconds=int(job.timeout)), "retryable": True}
            finally:
                out.final = state.last
                if not steering.done():
                    steering.cancel()
                    await asyncio.gather(steering, return_exceptions=True)

        try:
            extra = job.waiting()
            images, files = await asyncio.to_thread(attachment_items, s.app.media, job.attachments)
            await turn([*images, text_item(job.prompt), *map(text_item, files), *([instructed(extra)] if extra else [])], extra)
            # Instrukcje, których trwająca tura nie zdążyła przyjąć, idą następną w tej samej sesji.
            while state.status == "done" or state.status == "stopped" and state.interrupted:
                out.finished_turns += 1  # po przerwanej turze też jest praca, której nie wolno wyrzucić
                forced = job.forcing() and (state.interrupted or job.unseen())
                job.forced()
                extra = job.waiting()
                if not extra and not forced:
                    break
                await turn([*([text_item(FORCE_NOTE)] if forced else []), *([instructed(extra)] if extra else [])], extra)
        except CodexError as exc:
            state.status, state.error = "error", failure(exc)
        finally:
            out.status = "stopped" if state.status == "streaming" else state.status
            out.text, out.thinking, out.ops = state.text, state.thinking, list(state.ops.values())
            out.usage, out.tokens, out.error = state.usage, state.tokens, state.error
        return out

    async def _steer(self, job: Job, state: State, over: asyncio.Event) -> None:
        """Podaje instrukcje trwającej turze. Odrzucone czekają: spróbujemy ponownie albo pójdą następną turą."""
        while not over.is_set():
            job.wake.clear()
            if state.turn_id and state.status == "streaming":
                for item in job.waiting():
                    try:
                        await self.service.client.request("turn/steer", {"threadId": state.thread_id, "expectedTurnId": state.turn_id,
                                                                         "clientUserMessageId": item["id"], "input": [instructed([item])]})
                    except CodexError as exc:
                        log.info("Codex nie przyjął instrukcji (%s)", exc.kind)
                        break
                    job.mark({item["id"]}, "sent")
                if job.forcing() and not state.interrupted and not over.is_set():
                    await self.service.runner.interrupt(state)
                    self.service.tasks.drop_ask(job.task_id)  # pytanie z przerwanej tury jest nieaktualne
            try:
                await asyncio.wait_for(job.wake.wait(), 1)
            except asyncio.TimeoutError:
                pass


class CodexChat(Provider):
    """Rozmowa z Codexem w silniku głównego okna, bez zapisu sesji po stronie Codexa."""

    id, name = "codex", "Codex"

    def __init__(self, service: CodexService):
        self.service = service

    async def models(self) -> list[ModelInfo]:
        return self.default_models()

    def tools(self, request: Request) -> bool:
        """Czy ta odpowiedź może zmieniać pliki użytkownika (Test pracuje na kopii, Odczyt niczego nie zmienia)."""
        return request.access == "write"

    def folder(self, tools: bool, project: str = "") -> Path:
        return Path(project or self.service.config["tools.folder"] or self.service.config["codex.workdir"] or self.service.scratch_dir())

    def default_models(self) -> list[ModelInfo]:
        return [ModelInfo(f"codex:{m['id']}", m["name"], images=m["images"], efforts=m["efforts"]) for m in self.service.models]

    def items(self, request: Request) -> list[dict]:
        media = self.service.app.media
        images: list[dict] = []
        parts: list[str] = []

        def attach(rows: list[dict]) -> None:
            found, texts = attachment_items(media, rows)
            images.extend(found)
            parts.extend(texts)

        if request.context_files:
            parts.append("Pliki projektu:")
            attach(request.context_files)
        *earlier, last = request.turns
        said = []
        for turn in earlier:
            if turn.role == "user" and turn.attachments:
                attach(turn.attachments)
            if turn.text.strip():
                said.append(f"<turn role=\"{turn.role}\">\n{turn.text}\n</turn>")
        if said:
            parts.append(f"Dotychczasowa rozmowa (dla kontekstu):\n\n{context.tail(chr(10).join(said), HISTORY_LIMIT)}\n\nBieżąca wiadomość:")
        attach(last.attachments)
        parts.append(last.text)
        text = "\n\n".join(p for p in parts if p.strip())
        return images + ([text_item(text)] if text else [])

    def _copy(self, folder: str) -> tuple[str, str, tuple[str, str, str]]:
        """(katalog w kopii, oryginalne repozytorium, argumenty usunięcia kopii). Kopia ma też niezatwierdzone pliki."""
        repo = isolation.repo_of(folder) if self.service.config["tasks.git"] else None
        if not repo:
            raise ProviderError("folder", tr("codex.test_needs_git"))
        try:
            tree, branch, _ = isolation.create(repo, f"chat-{uuid.uuid4().hex[:12]}", self.service.worktrees_dir(), private=True)
            try:
                isolation.seed(repo, tree, isolation.dirty(repo))
                inside = isolation.folder_in(tree, repo, folder)
            except (isolation.GitError, OSError):
                isolation.remove(repo, tree, branch)
                raise
        except (isolation.GitError, OSError) as exc:
            raise ProviderError("folder", str(exc)) from exc
        return str(inside), repo, (repo, tree, branch)

    async def stream(self, request: Request) -> AsyncIterator[Event]:
        s = self.service
        if not s.active_module:
            raise ProviderError("unavailable", s.adapter.status().detail)
        operation = OPERATIONS[request.access]
        approve = None
        if request.approve and operation != "none":
            approve = lambda kind, detail: request.approve(kind, {"detail": detail})
        # Bez folderu projektu praca na plikach idzie w folderze roboczym z ustawień; sama rozmowa w pustym katalogu.
        cwd = request.folder or operation != "none" and (s.config["tools.folder"] or s.config["codex.workdir"]) or str(s.scratch_dir())
        model = request.model.partition(":")[2] if request.model.startswith("codex:") else request.model
        developer, protect, copy = request.system, "", None
        if operation == "test":  # rozmowa nie ma drzewa zadania, więc dostaje jednorazową kopię na czas odpowiedzi
            cwd, protect, copy = await asyncio.to_thread(self._copy, cwd)
            approve = None  # zgoda na wyjście poza piaskownicę pozwoliłaby pisać w oryginale
            developer = f"{developer}\n\n{TEST_NOTE}"
        policy = Policy(operation, cwd, model, request.effort, developer=developer, approve=approve, protect=protect)
        state = State()
        updates: asyncio.Queue = asyncio.Queue()
        sent = {"text": "", "thinking": ""}
        seen: set[str] = set()
        held: list[tuple[str, str]] = []
        force = False
        task = reader = None

        async def read() -> None:
            nonlocal force
            while True:
                uid, text = await request.inbox.get()
                if uid is None:
                    force = True
                    await s.runner.interrupt(state)
                    continue
                try:
                    await s.client.request("turn/steer", {"threadId": state.thread_id, "expectedTurnId": state.turn_id, "clientUserMessageId": uid,
                                                          "input": [text_item(text)]})
                except CodexError:
                    held.append((uid, text))
                    continue
                state.injected.append(uid)
                updates.put_nowait(True)

        try:
            items = await asyncio.to_thread(self.items, request)
            state.thread_id, _ = await s.runner.open_thread(None, policy)
            yield Event("start", data={"prefix_hash": None, "limits": {}})
            while True:
                task = asyncio.create_task(s.runner.run(state, items, policy, lambda _: updates.put_nowait(True)))
                task.add_done_callback(lambda _: updates.put_nowait(False))
                running = True
                while running:
                    running = await updates.get()
                    if request.inbox is not None and state.turn_id and reader is None:
                        reader = asyncio.create_task(read())
                    while state.injected:
                        yield Event("injected", state.injected.pop(0))
                    while state.considered:
                        yield Event("considered", state.considered.pop(0))
                    for key in ("thinking", "text"):
                        now = getattr(state, key)
                        if len(now) > len(sent[key]) and now.startswith(sent[key]):
                            yield Event(key, now[len(sent[key]):])
                            sent[key] = now
                    for oid, op in list(state.ops.items()):
                        if oid not in seen:
                            seen.add(oid)
                            yield Event("tool", " ".join(op["label"].split())[:200] or op["type"])
                await task
                if not (state.status == "stopped" and state.interrupted or state.status == "done" and force and held):
                    break
                items = [text_item(t) for t in (FORCE_NOTE, *(text for _, text in held))]
                for uid, _ in held:
                    state.injected.append(uid)
                held.clear()
                force = False
                state.turn_id, state.status, state.error, state.stage, state.interrupted = "", "streaming", None, "wait", False
        except CodexError as exc:
            state.status, state.error = "error", failure(exc)
        finally:
            for pending in (reader, task):
                if pending and not pending.done():
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
            if copy:
                await asyncio.shield(asyncio.to_thread(isolation.remove, *copy))
        if state.status == "done":
            yield Event("final", data={"blocks": None, "stop_reason": None, "model": f"codex:{state.model or model}" if state.model or model else None,
                                       "usage": usage_of(state.usage)})
        elif state.status == "error":
            error = state.error or {"kind": "error", "message": tr("common.internal_error")}
            resets = None
            if error["kind"] == "rate_limit":
                await s.refresh_usage()
                resets = usage.resets_at(s.usage_data)
            raise ProviderError(error["kind"], error["message"], retryable=bool(error.get("retryable")), resets=resets)
