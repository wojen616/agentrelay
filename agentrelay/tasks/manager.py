"""Kolejka zadań w tle, wspólna dla wszystkich dostawców: priorytety, zależności, limit równoległych, izolacja, limity
konta, zgody, dodatkowe instrukcje, ponawianie, odzyskiwanie po restarcie i integracja zmian.

Zadania biegną w pętli silnika, więc nic nie czeka na nie w interfejsie ani w odpowiedzi konsultanta. Wykonawcy nie
dostają narzędzia do zlecania pracy, a wyniki same nie uruchamiają kolejnych odpowiedzi: pętli nie ma z czego zrobić.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import paths
from ..codex import context, isolation, permissions
from ..codex.client import CodexError
from ..codex.runner import failure
from ..i18n import tr
from ..providers.adapter import Job, Outcome
from .artifacts import Artifacts, find
from .store import ACTIVE, DONE, RETRYABLE, UNFINISHED

if TYPE_CHECKING:
    from ..codex.service import CodexService

log = logging.getLogger(__name__)
TICK = 3.0
MAX_UNFINISHED = 25
MAX_CHAIN = 4  # przekazania, przeglądy i poprawki jednego zadania: dalej decyduje użytkownik osobnym zleceniem
HEARTBEAT = 5.0
TEXT_FIELDS = ("goal", "description", "context", "constraints", "criteria", "output")
# Błędy, przy których nie wiadomo nic o pracy: urwało się połączenie z wykonawcą.
DISCONNECTED = ("closed", "start", "not_installed", "network", "no_plan", "unavailable")


def process_identity(pid: int) -> str:
    """„numer:czas startu”. Sam numer mógłby po restarcie należeć do cudzego programu."""
    try:
        return f"{pid}:{Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]}"
    except (OSError, IndexError):
        return ""


def kill_orphan(identity: str) -> bool:
    """Kończy grupę procesów zadania, które przeżyło aplikację; tylko gdy to na pewno ten sam proces."""
    pid, _, _ = identity.partition(":")
    if not pid.isdigit() or process_identity(int(pid)) != identity:
        return False
    try:
        os.killpg(int(pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    return True


class Tasks:
    max_chain = MAX_CHAIN

    def __init__(self, service: CodexService):
        self.service = service
        self.running: dict[str, asyncio.Task] = {}
        self.asks: dict[str, tuple[dict, asyncio.Future]] = {}  # zgody w trakcie pracy
        self.stages: dict[str, str] = {}
        self.paused = False
        self.granted: set[tuple[str, str]] = set()  # „zawsze w tym folderze”; nie przeżywa zamknięcia aplikacji
        self.full: set[str] = set()  # zadania z pełną zgodą na wszystko; też tylko do zamknięcia aplikacji
        self.wakes: dict[str, asyncio.Event] = {}  # działające zadania; sygnał o nowej instrukcji
        self.sealed: set[str] = set()  # zadania domykające wynik: instrukcji już nie przyjmą
        self.forcing: set[str] = set()  # FORCE jeszcze niewykonany
        self._beat: dict[str, float] = {}
        self._asking: dict[str, asyncio.Lock] = {}  # jedno pytanie o zgodę naraz w każdym zadaniu
        self._waiters: dict[str, list[asyncio.Event]] = {}
        self._watch: Any = None
        self.artifacts = Artifacts(lambda: service.app.store)

    @property
    def db(self):
        return self.service.db

    @property
    def adapter_for(self):
        return self.service.adapter_for

    @property
    def config(self):
        return self.service.config

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return self.service.app.engine.loop

    def recover(self) -> None:
        """Po restarcie: kończy osierocone programy zadań uznanych za przerwane i sprząta ich numery."""
        for task in self.db.tasks(DONE, 500):
            if task["pid"]:
                if kill_orphan(task["pid"]):
                    log.warning("Zakończono osierocony proces zadania %s", task["id"])
                self.db.update_task(task["id"], pid="")

    def start(self) -> None:
        async def watch() -> None:
            while True:
                try:
                    self.pump()
                except Exception:
                    log.exception("Kolejka zadań Codexa")
                await asyncio.sleep(TICK)
        self._watch = self.service.app.engine.submit(watch())

    def kick(self) -> None:
        self.loop.call_soon_threadsafe(self.pump)

    # ---- zlecanie ---------------------------------------------------------------
    def normalize(self, spec: dict) -> dict:
        operation = spec.get("operation") or "read"
        if operation not in permissions.OPERATIONS:
            raise ValueError(tr("codex.bad_task", field="operation"))
        out: dict[str, Any] = {k: str(spec.get(k) or "").strip()[:40_000] for k in TEXT_FIELDS}
        if not out["goal"]:
            raise ValueError(tr("codex.bad_task", field="goal"))
        files = [str(f).strip().removeprefix("./") for f in spec.get("files") or [] if str(f).strip()]
        if any(f.startswith("/") or ".." in Path(f).parts for f in files):
            raise ValueError(tr("codex.bad_task", field="files"))
        folder = str(spec.get("cwd") or "").strip()
        if folder and not Path(folder).is_dir():
            raise ValueError(tr("codex.no_folder", folder=folder))
        if operation != "read" and not folder:
            raise ValueError(tr("codex.needs_folder"))
        depends = [str(d) for d in spec.get("depends") or []]
        for d in depends:
            self.db.task(d)
        timeout = spec.get("timeout") or self.config["tasks.timeout"]
        if spec.get("previous"):
            out["previous"] = str(spec["previous"])[:20_000]
        for key in ("takeover", "diff_of"):  # przekazanie pracy i przegląd cudzych zmian (tasks/collab.py)
            if spec.get(key):
                self.db.task(str(spec[key]))
                out[key] = str(spec[key])
        if spec.get("chat"):
            out["chat"] = str(spec["chat"])  # rozmowa z Codexem, w której to zadanie jest kolejnym krokiem
        return {**out, "operation": operation, "kind": str(spec.get("kind") or "analyze"), "files": files[:100], "depends": depends,
                "cwd": str(Path(folder).resolve()) if folder else "", "timeout": max(60, min(14400, int(timeout))),
                "model": str(spec.get("model") or ""), "effort": str(spec.get("effort") or ""),
                "attachments": [str(a) for a in spec.get("attachments") or []]}

    def create(self, title: str, spec: dict, source: str = "user", priority: int = 0, conversation_id: str | None = None,
               roots: list[str] | None = None, project_id: str | None = None, *, role: str = "worker", provider: str = "",
               model: str = "", effort: str = "", parent_id: str = "", group_id: str = "") -> dict:
        """source: user (kliknął sam, więc to jest zgoda) albo agent (`claude`, `agent`: obowiązuje poziom autonomii).
        Dostawcę i model bierzemy z roli, chyba że zlecający podał je sam."""
        spec = {**self.normalize(spec), "project": project_id}
        model = model or spec["model"]
        provider, model, effort, instructions = self.executor(role, project_id, provider, model, effort or spec["effort"], spec["operation"])
        spec.update(model=model, effort=effort, instructions_text=instructions)
        open_tasks = self.db.tasks(UNFINISHED)
        if len(open_tasks) >= MAX_UNFINISHED:
            raise ValueError(tr("codex.too_many"))
        for task in open_tasks:  # to samo zlecenie drugi raz nie tworzy drugiej pracy
            if task["provider"] == provider and task["group_id"] == group_id \
                    and all(task["spec"].get(k) == spec.get(k) for k in ("goal", "cwd", "operation", "description", "attachments", "chat")):
                return task
        if parent_id and len(self.chain(parent_id)) >= MAX_CHAIN:
            raise ValueError(tr("task.chain_too_long", count=MAX_CHAIN))
        title = " ".join((title or spec["goal"]).split())[:80]
        status = "queued"
        if source != "user":
            roots = [*(roots or []), self.config["codex.workdir"]]
            verdict = permissions.decide(spec["operation"], spec["cwd"], self.config["tasks.autonomy"], roots, self.granted)
            if verdict == "ask" or spec["operation"] == "write" and self.config["tasks.isolation"] == "shared":
                status = "approval"
        task = self.db.create_task(title, spec, status, source, max(-2, min(2, int(priority))), conversation_id,
                                   provider=provider, role=role, model=model, effort=effort, parent_id=parent_id, group_id=group_id)
        self.db.update_task(task["id"], sent=self.preview(task["id"]))
        self.service.event("task.created", task["id"])
        self._changed(task["id"])
        if status == "approval":
            self.service.event("task.approval_required", task["id"])
            self.service.notify(tr("codex.note_approval", title=title), task["id"], "approval")
        self.kick()
        return self.db.task(task["id"])

    def chain(self, tid: str) -> list[str]:
        """Zadanie i jego przodkowie (przekazania, przeglądy, poprawki)."""
        found: list[str] = []
        while tid and tid not in found:
            found.append(tid)
            try:
                tid = self.db.task(tid)["parent_id"]
            except KeyError:
                break
        return found

    def executor(self, role: str, project_id: str | None, provider: str, model: str, effort: str, operation: str) -> tuple[str, str, str, str]:
        """(dostawca, model, wysiłek, instrukcje roli). Rzuca, gdy wybrany nie umie tego zrobić."""
        adapter = self.adapter_for(provider) if provider else None
        if not adapter and model and ":" in model:
            adapter, model = self.adapter_for(model.partition(":")[0]), model.partition(":")[2]
        assigned, instructions = self.service.assignment(role, project_id, adapter.id if adapter else "")
        adapter = adapter or assigned
        if not adapter.status().ready or not adapter.capabilities().tasks:
            self.service.explain_unavailable(adapter)
        if operation not in adapter.capabilities().modes:
            raise ValueError(tr("task.mode_unsupported", provider=adapter.name, mode=operation))
        entry = self.service.role_entry(role, project_id)
        if not model and entry.get("model") and adapter.owns(entry["model"]):
            model = adapter.model_name(entry["model"])
        if model and ":" in model:
            model = model.partition(":")[2]
        return adapter.id, model, effort or entry.get("effort", ""), instructions

    def reassign(self, tid: str, provider: str, model: str = "") -> None:
        """Inny wykonawca dla zadania, które teraz nie biegnie. Uprawnienia zostają te same."""
        task = self.db.task(tid)
        if tid in self.running:
            raise ValueError(tr("task.stop_before_change"))
        provider, model, effort, instructions = self.executor(task["role"], task["spec"].get("project"), provider, model, "", task["spec"]["operation"])
        self.db.update_task(tid, provider=provider, model=model, effort=effort,
                            spec={**task["spec"], "model": model, "effort": effort, "instructions_text": instructions})
        self.service.event("task.message", tid, {"text": tr("task.reassigned", provider=provider)})
        self._changed(tid)
        self.kick()

    def hold(self, tid: str, on: bool) -> None:
        """Wstrzymanie zadania, które jeszcze czeka w kolejce; trwającej pracy nie da się zamrozić."""
        task = self.db.task(tid)
        if task["status"] != ("queued" if on else "paused"):
            raise ValueError(tr("task.only_queued"))
        self.db.update_task(tid, status="paused" if on else "queued")
        self._changed(tid)
        self.kick()

    def answer(self, tid: str, text: str) -> None:
        """Odpowiedź na pytanie zadania: wraca do kolejki z dotychczasowym przebiegiem i zmianami w plikach."""
        task = self.db.task(tid)
        if task["status"] != "input":
            raise ValueError(tr("codex.not_waiting"))
        text = text.strip()[:40_000]
        if not text:
            raise ValueError(tr("common.empty_message"))
        previous = "\n".join(p for p in ((task["result"] or {}).get("summary"), f"Twoje pytanie: {task['question']}", f"Odpowiedź użytkownika: {text}") if p)
        spec = {**task["spec"], "previous": "\n\n".join(p for p in (task["spec"].get("previous"), previous) if p), "inherited": bool(task["worktree"])}
        self.db.update_task(tid, status="queued", spec=spec, question="", outcome="", result=None, finished_at=None, delivered=0, seen=0, error=None)
        self.service.work.sync(tid)
        self._changed(tid)
        self.kick()

    def preview(self, tid: str) -> str:
        """Dokładnie to, co dostanie Codex; użytkownik może to obejrzeć przed zgodą i po fakcie."""
        task = self.db.task(tid)
        return self._prompt(task, self.config["tasks.isolation"] == "worktree" and task["spec"]["operation"] != "read")

    def _prompt(self, task: dict, isolated: bool) -> str:
        spec, project = task["spec"], None
        if spec.get("project"):
            try:
                project = self.service.app.store.project(spec["project"])
            except KeyError:
                pass
        # Zadanie z rozmowy ma jej wcześniejsze wyniki w kontekście; cudze z tego samego katalogu tylko by się powtarzały.
        reports = [(t["title"], t["result"]["summary"]) for t in self.db.tasks(("completed",), 50)
                   if t["id"] != task["id"] and spec["cwd"] and t["spec"].get("cwd") == spec["cwd"] and t["result"]
                   and not (spec.get("chat") and t["spec"].get("chat") == spec["chat"])][:3]
        for dep in spec.get("depends") or []:
            other = self.db.task(dep)
            if other["result"]:
                reports.append((other["title"], other["result"]["summary"]))
        names = [a["name"] for a in self._files(spec)]
        text = context.build(task["title"], {**spec, "attachment_names": names}, project, reports, self.config["tasks.context"], isolated)
        if spec.get("diff_of") and (diff := self.service.collab.diff_text(spec["diff_of"])):
            text += f"\n\n## Zmiany do przejrzenia\n```diff\n{diff}\n```"
        return text

    def _files(self, spec: dict) -> list[dict]:
        return [self.service.app.store.attachment(a) for a in spec.get("attachments") or []]

    def approve(self, tid: str, remember: bool = False, everything: bool = False, ask: str | None = None) -> None:
        """`everything`: pełna zgoda na to zadanie. `ask`: numer pytania, na które odpowiada kliknięcie."""
        if self._stale(tid, ask):
            return
        entry = self.asks.get(tid)
        task = self.db.task(tid)
        if not entry and task["status"] != "approval":
            raise ValueError(tr("codex.not_waiting"))
        if everything:
            self.allow_all(tid)
        if entry:
            return self._answer(tid, entry[0]["id"], True)
        if remember and task["spec"]["cwd"]:
            self.granted.add((task["spec"]["cwd"], task["spec"]["operation"]))
        self.db.update_task(tid, status="queued")
        self._changed(tid)
        self.kick()

    def reject(self, tid: str, ask: str | None = None) -> None:
        if self._stale(tid, ask):
            return
        if entry := self.asks.get(tid):
            return self._answer(tid, entry[0]["id"], False)
        if self.db.task(tid)["status"] != "approval":
            raise ValueError(tr("codex.not_waiting"))
        self._finish(tid, "cancelled", {"kind": "rejected", "message": tr("codex.rejected")})

    def _stale(self, tid: str, ask: str | None) -> bool:
        """Spóźnione kliknięcie nie może zatwierdzić następnego pytania."""
        entry = self.asks.get(tid)
        return bool(ask) and (not entry or entry[0]["id"] != ask)

    def _answer(self, tid: str, ask: str, allowed: bool) -> None:
        def resolve() -> None:
            entry = self.asks.get(tid)
            if entry and entry[0]["id"] == ask and not entry[1].done():
                entry[1].set_result(allowed)
        self.loop.call_soon_threadsafe(resolve)

    # ---- pełna zgoda --------------------------------------------------------------
    def allow_all(self, tid: str) -> None:
        self.db.task(tid)
        self.full.add(tid)
        if entry := self.asks.get(tid):
            self._answer(tid, entry[0]["id"], True)
        self._changed(tid)

    def revoke(self, tid: str) -> None:
        """Działa od następnej prośby; już uruchomionych działań nie cofa."""
        self.full.discard(tid)
        self._changed(tid)

    # ---- instrukcje w trakcie pracy -------------------------------------------------
    def interject(self, tid: str, text: str) -> dict:
        """Dodatkowa instrukcja dla niezakończonego zadania. Zapisana od razu, przekazana przy pierwszej okazji."""
        text = text.strip()[:40_000]
        if not text:
            raise ValueError(tr("common.empty_message"))

        async def add() -> dict:  # w pętli silnika, więc nie minie się z kończeniem zadania
            task = self.db.task(tid)
            if task["status"] not in UNFINISHED or task["status"] == "input" or tid in self.sealed:
                raise ValueError(tr("codex.task_over"))
            item = {"id": uuid.uuid4().hex, "text": text, "status": "waiting", "created_at": time.time()}
            self.db.update_task(tid, instructions=[*task["instructions"], item])
            if wake := self.wakes.get(tid):
                wake.set()
            self._changed(tid)
            return item
        return asyncio.run_coroutine_threadsafe(add(), self.loop).result(10)

    def force(self, tid: str) -> bool:
        """Przerywa bieżącą turę zadania, żeby instrukcje weszły od razu; sesja, pliki i polecenia sprzed przerwy zostają."""
        async def run() -> bool:
            task = self.db.task(tid)
            fresh = [i for i in task["instructions"] if i["status"] in ("waiting", "sent") and not i.get("forced")]
            if not fresh or tid not in self.wakes or tid in self.sealed:
                return False
            ids = {i["id"] for i in fresh}
            self.db.update_task(tid, instructions=[{**i, "forced": True} if i["id"] in ids else i for i in task["instructions"]])
            self.forcing.add(tid)
            self.wakes[tid].set()
            self._changed(tid)
            return True
        return asyncio.run_coroutine_threadsafe(run(), self.loop).result(10)

    def _unseen(self, tid: str) -> bool:
        return any(i["status"] in ("waiting", "sent") for i in self.db.task(tid)["instructions"])

    def _waiting(self, tid: str) -> list[dict]:
        return [i for i in self.db.task(tid)["instructions"] if i["status"] == "waiting"]

    def _mark(self, tid: str, ids: set[str], status: str) -> None:
        items = self.db.task(tid)["instructions"]
        keep = lambda i: i["status"] == "seen" and status == "sent"  # uwzględnionej nie cofamy do „przekazanej”
        self.db.update_task(tid, instructions=[{**i, "status": status} if i["id"] in ids and not keep(i) else i for i in items])
        self._changed(tid)

    def cancel(self, tid: str) -> None:
        task = self.db.task(tid)
        if running := self.running.get(tid):
            self.loop.call_soon_threadsafe(running.cancel)
        elif task["status"] in UNFINISHED:
            self._finish(tid, "cancelled")

    def retry(self, tid: str) -> None:
        task = self.db.task(tid)
        if task["status"] not in RETRYABLE:
            raise ValueError(tr("codex.not_waiting"))
        if not task["spec"].get("inherited"):  # przejęte zmiany poprzednich zadań zostają
            self._drop_tree(task)
        self.artifacts.drop(tid)
        self.full.discard(tid)  # ponowienie to nowa sesja Codexa: zgody trzeba udzielić na nowo
        self.sealed.discard(tid)
        if task["instructions"]:  # nowa sesja nie pamięta instrukcji, więc dostanie je jeszcze raz
            self.db.update_task(tid, instructions=[{**i, "status": "waiting"} for i in task["instructions"]])
        if task["conversation_id"]:
            self.service.mark_chat(task["conversation_id"], "")
        self.db.update_task(tid, status="queued", error=None, result=None, stage="", resume_at=None, finished_at=None, delivered=0, seen=0,
                            outcome="", question="",
                            integration="pending" if task["spec"].get("inherited") and task["worktree"] else "")
        self.service.work.sync(tid)
        self._changed(tid)
        self.kick()

    def pause(self, on: bool) -> None:
        self.paused = bool(on)
        self.service.emit_tasks()
        self.kick()

    # ---- planowanie ---------------------------------------------------------------
    def pump(self) -> None:
        if self.service.closing:
            return
        now = time.time()
        for task in self.db.tasks(("rate_limited",)):
            blocked = self._limit_block(task, now)
            # Rezerwa znika, gdy tylko przybędzie zapasu; po wyczerpaniu czekamy do odnowienia, żeby nie uderzać w limit w kółko.
            if not blocked and (task["stage"] == "reserve" or not task["resume_at"] or task["resume_at"] <= now):
                self.db.update_task(task["id"], status="queued", stage="", error=None, resume_at=None)
                self._changed(task["id"])
        queued = sorted(self.db.tasks(("queued",), MAX_UNFINISHED * 2), key=lambda t: (-t["priority"], t["created_at"]))
        for task in queued:
            tid, spec = task["id"], task["spec"]
            states = [self.db.task(d)["status"] for d in spec.get("depends") or []]
            if any(s in ("failed", "cancelled", "blocked", "interrupted", "disconnected") for s in states):
                self._finish(tid, "blocked", {"kind": "dependency", "message": tr("codex.dependency_failed")})
                continue
            adapter = self.adapter_for(task["provider"])
            if not adapter.status().ready:  # kolejka czeka, aż dostawca wróci; użytkownik może też wskazać innego
                self._stage(tid, "provider")
                continue
            if self.paused or len(self.running) >= int(self.config["tasks.workers"]):
                continue
            if any(s != "completed" for s in states):
                self._stage(tid, "dependencies")
                continue
            if blocked := self._limit_block(task, now):
                if self._fallback(task):
                    continue
                self.db.update_task(tid, status="rate_limited", stage=blocked, resume_at=adapter.limit_resets() or now + 900)
                self.service.notify(tr("task.note_limit", title=task["title"], provider=adapter.name), tid, "limit")
                self.service.event("provider.limit_reached", tid, {"provider": task["provider"]}, key=f"limit:{tid}:{task['attempts']}")
                self._changed(tid)
                continue
            # Kroki jednej rozmowy idą po kolei: następny ma widzieć pliki i wynik poprzedniego.
            if spec.get("chat") and any(self.db.task(t)["spec"].get("chat") == spec["chat"] for t in self.running):
                self._stage(tid, "previous")
                continue
            if self._reserved_by_other(spec):
                self._stage(tid, "files")
                continue
            self.db.update_task(tid, status="starting")
            self.running[tid] = handle = self.loop.create_task(self._run(tid))
            handle.add_done_callback(lambda _, t=tid: self._done(t))

    def _limit_block(self, task: dict, now: float) -> str:
        """Wyczerpany limit zatrzymuje wszystko; rezerwa dla użytkownika tylko zadania zlecone przez agenta."""
        adapter = self.adapter_for(task["provider"])
        if adapter.limit_exhausted():
            return "exhausted"
        left = adapter.limit_left()
        if task["source"] != "user" and left is not None and left < self.config["codex.reserve_percent"]:
            return "reserve"
        return ""

    def _fallback(self, task: dict) -> bool:
        """Opcjonalne (domyślnie wyłączone) przejęcie przez drugiego dostawcę, najwyżej raz na zadanie."""
        target = self.config["tasks.fallback"]
        if not target or target == task["provider"] or task["spec"].get("fell_back"):
            return False
        try:
            provider, model, effort, instructions = self.executor(task["role"], task["spec"].get("project"), target, "", "", task["spec"]["operation"])
            other = self.adapter_for(provider)
            if other.limit_exhausted():
                return False
        except (ValueError, KeyError):
            return False
        spec = {**task["spec"], "model": model, "effort": effort, "instructions_text": instructions, "fell_back": task["provider"],
                "inherited": bool(task["worktree"])}
        self.db.update_task(task["id"], provider=provider, model=model, effort=effort, spec=spec, status="queued", stage="", error=None,
                            resume_at=None, finished_at=None)
        self.service.event("task.message", task["id"], {"text": tr("task.fell_back", provider=other.name)})
        self.service.notify(tr("task.note_fallback", title=task["title"], provider=other.name), task["id"], "limit")
        self._changed(task["id"])
        self.kick()
        return True

    def _reserved_by_other(self, spec: dict) -> bool:
        """Dwa zadania z zapisem w tym samym folderze nie biegną naraz, jeśli ich zakresy się nakładają."""
        if spec["operation"] == "read":
            return False
        for tid in self.running:
            other = self.db.task(tid)["spec"]
            if other["operation"] != "read" and other["cwd"] == spec["cwd"] and isolation.overlaps(spec["files"], other["files"]):
                return True
        return False

    def reserved(self, path: str) -> str:
        """Tytuł działającego zadania, które zarezerwowało ten plik (dla zapisów Claude); pusty: wolny."""
        for tid in list(self.running):
            task = self.db.task(tid)
            spec = task["spec"]
            if spec["operation"] != "write" or not spec["files"] or not permissions.inside(path, [task["repo"] or spec["cwd"]]):
                continue
            relative = Path(path).resolve().relative_to(Path(task["repo"] or spec["cwd"]).resolve()).as_posix()
            if isolation.within(relative, spec["files"]):
                return task["title"]
        return ""

    def _stage(self, tid: str, stage: str) -> None:
        if self.db.task(tid)["stage"] != stage:
            self.db.update_task(tid, stage=stage)
            self._changed(tid)

    # ---- wykonanie -----------------------------------------------------------------
    async def _run(self, tid: str) -> None:
        task = self.db.task(tid)
        spec = task["spec"]
        self.db.update_task(tid, status="running", stage="prepare", started_at=time.time(), heartbeat=time.time(), attempts=task["attempts"] + 1, error=None)
        wake = self.wakes[tid] = asyncio.Event()
        self.sealed.discard(tid)
        self.service.event("task.started", tid)
        self._changed(tid)
        try:
            adapter = self.adapter_for(task["provider"])
            cwd, note = await asyncio.to_thread(self._prepare, tid)
            task = self.db.task(tid)
            prompt = self._prompt(task, bool(task["worktree"]))
            chat = self.db.create_chat("task", cwd=cwd, model=task["model"], effort=task["effort"], project_id=spec.get("project"), title=task["title"])
            self.db.add_message(chat["id"], "user", prompt)
            reply = self.db.add_message(chat["id"], "assistant", status="streaming", model=task["model"], effort=task["effort"])
            self.db.update_task(tid, chat_id=chat["id"], sent=prompt)

            def progress(stage: str = "", thinking: str = "", ops: list | None = None) -> None:
                now = time.monotonic()
                changed = bool(stage) and self.stages.get(tid) != stage
                if changed or now - self._beat.get(tid, 0) >= HEARTBEAT:
                    self._beat[tid] = now
                    self.stages[tid] = stage or self.stages.get(tid, "")
                    self.db.update_task(tid, stage=self.stages[tid], heartbeat=time.time())
                    self.db.update_message(reply["id"], thinking=thinking, ops=ops or [])
                    if changed and stage.startswith("op:"):
                        self.service.event("task.progress", tid, {"stage": stage[3:]})
                    self._changed(tid)

            job = Job(tid, task["title"], prompt, cwd, spec["operation"], task["model"], task["effort"], spec["timeout"],
                      instructions_text=spec.get("instructions_text", ""), attachments=self._files(spec), schema=context.SCHEMA,
                      approve=lambda kind, detail: self._approve(tid, kind, detail), wake=wake,
                      waiting=lambda: self._waiting(tid), unseen=lambda: self._unseen(tid),
                      mark=lambda ids, status: self._mark(tid, ids, status), forcing=lambda: tid in self.forcing,
                      forced=lambda: self.forcing.discard(tid), progress=progress,
                      session=lambda sid: self.db.update_chat(chat["id"], thread_id=sid),
                      spawned=lambda pid: self.db.update_task(tid, pid=process_identity(pid)))
            out, result = Outcome(status="stopped"), {}
            try:
                while True:
                    out = await adapter.execute(job)
                    result = await asyncio.to_thread(self._collect, tid, out, note)
                    if out.status != "done" or not self._waiting(tid):
                        break
                    job.prompt = "\n\n".join((prompt, f"Dotychczasowy wynik:\n{result['summary']}"))
            finally:
                self.db.update_message(reply["id"], text=self._render(self._parse(out.text)) if out.text else "", thinking=out.thinking,
                                       ops=out.ops, usage=out.usage, status="stopped" if out.status == "streaming" else out.status, error=out.error)
                if out.tokens:
                    self.db.update_chat(chat["id"], tokens=out.tokens)
            error = out.error
            # Po udanej turze nie zaczynamy od zera: zrobiona praca zostaje, a limit kończy zadanie jako nieudane.
            if error and error["kind"] == "rate_limit" and not out.finished_turns:
                await self.service.refresh_usage()
                if self._fallback(self.db.task(tid)):
                    return
                if not self.db.task(tid)["spec"].get("inherited"):
                    await asyncio.to_thread(self._drop_tree, self.db.task(tid))
                self.db.update_task(tid, status="rate_limited", stage="exhausted", error=error, resume_at=adapter.limit_resets() or time.time() + 900)
                self.service.event("provider.limit_reached", tid, {"provider": task["provider"]})
                self._changed(tid)
                return
            self.sealed.add(tid)
            await asyncio.to_thread(self._settle, tid, result)
            if out.status == "done" and result.get("question"):
                self.db.update_task(tid, question=result["question"], result=result, usage=out.tokens, stage="", finished_at=None)
                self.db.update_task(tid, status="input")
                self.service.event("task.input_required", tid, {"question": result["question"]})
                self.service.notify(tr("task.note_input", title=task["title"]), tid, "input")
                self.service.task_finished(self.db.task(tid))
                self._changed(tid)
            elif out.status == "done":
                self._finish(tid, "completed", result=result, usage=out.tokens, outcome=self.outcome(result))
            elif error and error["kind"] in DISCONNECTED:
                self.service.event("provider.disconnected", tid, {"provider": task["provider"]})
                self._finish(tid, "disconnected", error, result=result)
            else:
                self._finish(tid, "failed", error, result=result, outcome="failed")
        except asyncio.CancelledError:
            self._keep_or_drop(tid)
            if self.service.closing:
                self._finish(tid, "interrupted", {"kind": "restart", "message": tr("codex.task_restart")})
            else:
                self._finish(tid, "cancelled")
        except (CodexError, isolation.GitError, ValueError, OSError) as exc:
            self._keep_or_drop(tid)
            if isinstance(exc, CodexError):
                error = failure(exc)
                self._finish(tid, "disconnected" if error["kind"] in DISCONNECTED else "failed", error)
            else:
                self._finish(tid, "blocked", {"kind": "blocked", "message": str(exc)[:400]})
        except Exception:
            log.exception("Zadanie w tle")
            self._keep_or_drop(tid)
            self._finish(tid, "failed", {"kind": "internal", "message": tr("common.internal_error")})
        finally:
            self.wakes.pop(tid, None)
            self._beat.pop(tid, None)
            self.forcing.discard(tid)
            self.drop_ask(tid)

    @staticmethod
    def outcome(result: dict) -> str:
        """Koniec techniczny to jeszcze nie sukces: liczy się ocena wykonawcy i zgłoszone błędy."""
        stated = result.get("outcome")
        if stated in ("partial", "failed"):
            return stated
        if not result.get("structured"):
            return "unknown"
        return "partial" if result.get("errors") else "success"

    def _prepare(self, tid: str) -> tuple[str, list[str]]:
        """Katalog roboczy zadania. Zwraca (cwd, niezapisane w Git pliki użytkownika, których zadanie nie zobaczy)."""
        task = self.db.task(tid)
        spec = task["spec"]
        folder = spec["cwd"]
        if not folder:  # osobny pusty katalog na zadanie: to, co w nim powstanie, jest jego wynikiem
            return str(self._scratch(tid)), []
        repo = isolation.repo_of(folder) if self.config["tasks.git"] else None
        if spec["operation"] == "read" or self.config["tasks.isolation"] == "shared":
            self.db.update_task(tid, repo=repo or "")
            return folder, []
        if not repo:
            raise ValueError(tr("codex.needs_git"))
        tree, seeded = self._tree(task, repo)
        inside = Path(tree) / Path(folder).resolve().relative_to(Path(repo).resolve())
        inside.mkdir(parents=True, exist_ok=True)
        return str(inside), sorted(isolation.dirty(repo) - seeded)[:30]

    @staticmethod
    def _scratch(tid: str) -> Path:
        return paths.private_dir(paths.private_dir(paths.cache_dir() / "codex-empty") / tid)

    def _tree(self, task: dict, repo: str) -> tuple[str, set[str]]:
        """(drzewo robocze zadania, niezacommitowane pliki użytkownika, które w nim są). Kolejny krok rozmowy zaczyna
        od tego, co zostawiły poprzednie: od ich niezintegrowanego drzewa albo od plików już nałożonych na projekt."""
        tid, spec = task["id"], task["spec"]
        if task["worktree"] and Path(task["worktree"]).is_dir() and spec.get("inherited"):
            return task["worktree"], set()  # ponowienie: praca poprzedników została przy tym zadaniu
        chat = spec.get("chat")
        # Drzewo przejęte przez następne zadanie nosi dalej nazwę poprzedniego: jego ponowienie nie może go skasować.
        taken = {t["worktree"] for t in self.db.tasks(limit=1000) if t["id"] != tid and t["worktree"]}
        name = tid
        while str(self.service.worktrees_dir() / name) in taken:
            name += "r"
        takeover = spec.get("takeover")
        history = [t for t in self.db.tasks(limit=200) if t["id"] != tid and t["repo"] == repo
                   and (chat and t["spec"].get("chat") == chat or t["id"] == takeover)]
        pending = next((t for t in sorted(history, key=lambda t: t["finished_at"] or 0, reverse=True)
                        if t["integration"] == "pending" and t["worktree"] and t["id"] not in self.running and Path(t["worktree"]).is_dir()), None)
        if pending and spec["operation"] == "write":  # przejmuje drzewo: do integracji trafi całość zmian
            with self.db.store.tx():
                self.db.update_task(tid, repo=repo, worktree=pending["worktree"], branch=pending["branch"], base=pending["base"],
                                    integration="pending", spec={**spec, "inherited": True})
                self.db.update_task(pending["id"], worktree="", branch="", integration="continued")
            self._changed(pending["id"])
            return pending["worktree"], set()
        if pending:  # testy biegną na kopii (artefakty nie brudzą zmian), odczyt też niczego w oryginale nie rusza
            tree, branch, base = isolation.create(repo, name, self.service.worktrees_dir(), pending["base"])
            isolation.copy_changes(pending["worktree"], pending["base"], tree)
            seeded: set[str] = set()
        else:
            tree, branch, base = isolation.create(repo, name, self.service.worktrees_dir())
            applied = {f for t in history if t["integration"] == "applied" and t["result"] for f in t["result"].get("files_changed") or []}
            seeded = applied & isolation.dirty(repo)
            if seeded:
                base = isolation.seed(repo, tree, seeded)
        self.db.update_task(tid, repo=repo, worktree=tree, branch=branch, base=base)
        if pending or seeded:
            self.db.update_task(tid, spec={**spec, "seeded": True})
        return tree, seeded

    def _collect(self, tid: str, state: Outcome, hidden: list[str]) -> dict:
        """Wynik zadania; niczego jeszcze nie sprząta, bo po nim może przyjść kolejna instrukcja."""
        task = self.db.task(tid)
        data = self._parse(state.text)
        ops = state.ops
        result = {**data, "commands": [{"command": o["label"][:400], "exit_code": o.get("exit"), "status": o.get("status")}
                                       for o in ops if o["type"] == "command"][:60],
                  "files_changed": [], "diff_stat": "", "not_visible_to_codex": hidden}
        roots, changed, diff = [task["spec"]["cwd"] or str(self._scratch(tid))], [], ""
        if not task["worktree"]:
            result["files_changed"] = changed = [o["label"] for o in ops if o["type"] == "file"]
        else:
            found = isolation.changes(task["worktree"], task["base"])
            changed = [f["path"] for f in found["files"] if f["status"] != "D"]
            inner = Path(task["worktree"]) / Path(task["spec"]["cwd"]).resolve().relative_to(Path(task["repo"]).resolve())
            roots = [str(inner), task["worktree"]]
            if task["spec"]["operation"] == "write" and found["files"]:
                result.update(files_changed=[f["path"] for f in found["files"]], diff_stat=found["stat"])
                diff = found["patch"].decode("utf-8", "replace")[:2_000_000]
        self._keep_artifacts(task, find(roots, result.get("artifacts") or [], changed, task["started_at"] or 0), diff)
        return result

    def _keep_artifacts(self, task: dict, files: list[Path], diff: str) -> None:
        rows = self.artifacts.replace(task["id"], files, diff)
        for row in rows:
            self.service.event("task.artifact_created", task["id"], {"name": row["name"], "kind": row["kind"]},
                               key=f"artifact:{task['id']}:{task['attempts']}:{row['name']}:{row['size']}")

    def _settle(self, tid: str, result: dict) -> None:
        task = self.db.task(tid)
        if not task["worktree"]:
            return
        if task["spec"]["operation"] == "write" and result["files_changed"]:
            self.db.update_task(tid, integration="pending")
        else:  # testy zostawiają artefakty: nie są wynikiem i nie trafiają do projektu
            self._drop_tree(task)
            self.db.update_task(tid, integration="")

    @staticmethod
    def _parse(text: str) -> dict:
        try:  # ostatnia wiadomość tury ma postać ze schematu; wcześniejsze to komentarze w trakcie
            start = text.rindex('{"summary"') if '{"summary"' in text else text.index("{")
            data = json.JSONDecoder().raw_decode(text[start:])[0]
            if isinstance(data, dict) and "summary" in data:
                found = {k: data.get(k) or ([] if k not in ("summary", "report", "outcome", "question") else "") for k in context.SCHEMA["required"]}
                return {**found, "structured": True}
        except ValueError:
            pass
        summary = text.strip().split("\n\n")[-1][:700] if text.strip() else ""
        return {"summary": summary, "report": text.strip(), "findings": [], "tests": [], "errors": [], "next_steps": [], "outcome": "",
                "question": "", "artifacts": [], "structured": False}

    @staticmethod
    def _render(data: dict) -> str:
        """Wynik w postaci czytelnej dla człowieka."""
        parts = [data.get("summary", ""), data.get("report", "")]
        for key in ("findings", "tests", "errors", "next_steps"):
            if data.get(key):
                parts.append(f"**{tr(f'codex.result_{key}')}**\n" + "\n".join(f"- {item}" for item in data[key]))
        return "\n\n".join(p for p in dict.fromkeys(parts) if p)

    async def _approve(self, tid: str, kind: str, detail: str) -> bool:
        if tid in self.full:
            return True
        async with self._asking.setdefault(tid, asyncio.Lock()):
            if tid in self.full:  # zgoda udzielona przy poprzednim pytaniu
                return True
            if tid not in self.wakes:  # zadanie już się skończyło
                return False
            task = self.db.task(tid)
            future = self.loop.create_future()
            self.asks[tid] = {"task": tid, "id": uuid.uuid4().hex, "tool": kind, "detail": detail}, future
            self.db.update_task(tid, status="approval")
            self.service.event("task.approval_required", tid, {"tool": kind})
            self._changed(tid)
            self.service.notify(tr("codex.note_approval", title=task["title"]), tid, "approval")
            try:
                return await future
            finally:
                self.asks.pop(tid, None)
                if self.db.task(tid)["status"] == "approval":
                    self.db.update_task(tid, status="running")
                    self._changed(tid)

    def drop_ask(self, tid: str) -> None:
        """Tura lub zadanie się skończyły: nieodpowiedziane pytanie to odmowa."""
        entry = self.asks.get(tid)
        if entry and not entry[1].done():
            entry[1].set_result(False)

    def _keep_or_drop(self, tid: str) -> None:
        """Przerwane zadanie z zapisem: częściowe zmiany zostają do przejrzenia, puste drzewo znika."""
        try:
            task = self.db.task(tid)
            if task["worktree"] and task["spec"]["operation"] == "write" and isolation.changes(task["worktree"], task["base"])["files"]:
                self.db.update_task(tid, integration="pending")
            else:
                self._drop_tree(task)
                self.db.update_task(tid, integration="")
        except Exception:
            log.warning("Nie posprzątano drzewa roboczego zadania")

    def _drop_tree(self, task: dict) -> None:
        if task["worktree"]:
            isolation.remove(task["repo"], task["worktree"], task["branch"])
            self.db.update_task(task["id"], worktree="", branch="")

    def _finish(self, tid: str, status: str, error: dict | None = None, **changes: Any) -> None:
        self.stages.pop(tid, None)
        if waiting := self._waiting(tid):
            self._mark(tid, {i["id"] for i in waiting}, "dropped")
        self.db.update_task(tid, status=status, stage="", error=error, finished_at=time.time(), **changes)
        self._changed(tid)
        task = self.db.task(tid)
        self.db.update_task(tid, pid="")
        self.service.event(f"task.{status}", tid, {"outcome": task["outcome"], **({"error": error["message"]} if error else {})},
                           key=f"{status}:{tid}:{task['attempts']}")
        if status in ("completed", "failed", "blocked", "disconnected", "interrupted") and not self.service.closing:
            note = "failed" if status in ("disconnected", "interrupted") else status
            files = len(self.artifacts.list(tid)) if status == "completed" else 0
            text = tr(f"codex.note_{note}", title=task["title"]) + (f" · {tr('task.note_files', count=files)}" if files else "")
            kind = "completed" if status == "completed" else "crash" if status in ("disconnected", "interrupted") else "failed"
            self.service.notify(text, tid, kind, files)
        for event in self._waiters.pop(tid, []):
            self.loop.call_soon_threadsafe(event.set)
        self.service.task_finished(task)

    def _done(self, tid: str) -> None:
        self.running.pop(tid, None)
        if self.db.task(tid)["status"] in ("starting", "running", "queued") and self.db.task(tid)["started_at"] is None:
            self._finish(tid, "cancelled")  # anulowane, zanim ruszyło
        self.service.emit_tasks()
        self.pump()

    def _changed(self, tid: str) -> None:
        self.service.emit_tasks(tid)

    async def wait(self, tid: str, seconds: float) -> None:
        """Czeka na koniec zadania najwyżej `seconds`; reszta pętli działa dalej."""
        if seconds <= 0 or self.db.task(tid)["status"] in (*DONE, "input"):
            return
        event = asyncio.Event()
        self._waiters.setdefault(tid, []).append(event)
        try:
            await asyncio.wait_for(event.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    # ---- integracja zmian ----------------------------------------------------------
    def _working(self, tid: str) -> bool:
        """Czy zadanie jeszcze pracuje. Po zapisaniu wyniku przez chwilę figuruje w `running`, ale jest już skończone."""
        return tid in self.running and self.db.task(tid)["status"] in UNFINISHED

    def _pending(self, tid: str) -> dict:
        task = self.db.task(tid)
        if task["integration"] != "pending" or not task["worktree"] or self._working(tid):
            raise ValueError(tr("codex.no_changes"))
        chat = task["spec"].get("chat")
        if chat and any(self._working(t) and self.db.task(t)["spec"].get("chat") == chat for t in list(self.running)):
            raise ValueError(tr("codex.chat_working"))  # następny krok właśnie korzysta z tych zmian
        return task

    def review(self, tid: str) -> dict:
        task = self._pending(tid)
        return isolation.review(task["repo"], task["worktree"], task["base"], task["spec"]["files"])

    def apply(self, tid: str, allow_outside: bool = False) -> list[str]:
        task = self._pending(tid)
        if self.service.claude_writes_in(task["repo"]):
            raise ValueError(tr("codex.claude_busy"))
        files = isolation.apply(task["repo"], task["worktree"], task["base"], task["spec"]["files"], allow_outside)
        # Nałożone pliki muszą być znane następnym zadaniom także wtedy, gdy to zadanie przerwano przed raportem.
        self.db.update_task(tid, integration="applied", result={**(task["result"] or {}), "files_changed": files})
        self._drop_tree(self.db.task(tid))
        self.service.work.sync(tid)
        self._changed(tid)
        return files

    def discard(self, tid: str) -> None:
        task = self._pending(tid)
        self._drop_tree(task)
        self.db.update_task(tid, integration="discarded")
        self.service.work.sync(tid)
        self._changed(tid)

    async def shutdown(self) -> None:
        if self._watch:
            self._watch.cancel()
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
