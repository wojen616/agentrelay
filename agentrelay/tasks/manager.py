"""Kolejka zadań w tle, wspólna dla wszystkich dostawców: priorytety, zależności, limit równoległych, izolacja, limity
konta, zgody, dodatkowe instrukcje, ponawianie, odzyskiwanie po restarcie i integracja zmian.

Zadania biegną w pętli silnika, więc nic nie czeka na nie w interfejsie ani w odpowiedzi konsultanta. Wykonawcy nie
dostają narzędzia do zlecania pracy, a wyniki same nie uruchamiają kolejnych odpowiedzi: pętli nie ma z czego zrobić.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import paths
from ..codex import context, isolation, permissions
from ..codex.client import CodexError
from ..codex.runner import failure
from ..i18n import tr
from ..providers.adapter import Job, Outcome, same_model
from .artifacts import Artifacts, find
from .store import ACTIVE, DONE, RETRYABLE, STOPPED_BY, UNFINISHED, retryable

if TYPE_CHECKING:
    from ..codex.service import CodexService

log = logging.getLogger(__name__)
TICK = 3.0
MAX_UNFINISHED = 25
OUTCOMES = ("success", "partial", "failed")
MAX_CHAIN = 4  # przekazania, przeglądy i poprawki jednego zadania: dalej decyduje użytkownik osobnym zleceniem
HEARTBEAT = 5.0
STAMP_LIMIT = 200_000  # plików w folderze zadania, których stan pamiętamy przed próbą
TEXT_FIELDS = ("goal", "description", "context", "constraints", "criteria", "output")
# Błędy, przy których nie wiadomo nic o pracy: urwało się połączenie z wykonawcą.
DISCONNECTED = ("closed", "start", "not_installed", "network", "no_plan", "unavailable")


def stopped_by_user(spec: dict) -> bool:
    """Odmowa, anulowanie albo przekazanie pracy dalej przez użytkownika: agent nie wznowi jej bez nowej zgody."""
    return bool(spec.get("refused")) or spec.get("cancelled_by") in STOPPED_BY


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


def stamp(path: Path) -> tuple[int, int] | None:
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_mtime_ns, found.st_size


def stamps(tree: str, limit: int = STAMP_LIMIT) -> tuple[dict[str, tuple[int, int]], bool]:
    """(stan plików katalogu bez .git, czy objął wszystkie), pod rozwiązanymi ścieżkami, tak jak zwraca je
    `artifacts.find`."""
    found = {}
    for folder, dirs, names in os.walk(Path(tree).resolve()):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            if len(found) >= limit:
                return found, False
            path = Path(folder, name)
            found[str(path)] = stamp(path)
    return found, True


class Tasks:
    max_chain = MAX_CHAIN

    def __init__(self, service: CodexService):
        self.service = service
        self.running: dict[str, asyncio.Task] = {}
        self.asks: dict[str, tuple[dict, asyncio.Future]] = {}  # zgody w trakcie pracy
        self.stages: dict[str, str] = {}
        self.paused = False
        self.granted: set[tuple[str, str]] = set()  # „zawsze w tym folderze”; nie przeżywa zamknięcia aplikacji
        # Pełna zgoda: zadanie → (dostawca, tryb), dla których ją dano. Każdy powrót do kolejki ją zdejmuje.
        self.full: dict[str, tuple[str, str]] = {}
        self.wakes: dict[str, asyncio.Event] = {}  # działające zadania; sygnał o nowej instrukcji
        self.sealed: set[str] = set()  # zadania domykające wynik: instrukcji już nie przyjmą
        self.forcing: set[str] = set()  # FORCE jeszcze niewykonany
        self._beat: dict[str, float] = {}
        self._asking: dict[str, asyncio.Lock] = {}  # jedno pytanie o zgodę naraz w każdym zadaniu
        self._waiters: dict[str, list[asyncio.Event]] = {}
        self._watch: Any = None
        self.artifacts = Artifacts(lambda: service.app.store)
        self._roots: dict[str, str] = {}  # folder zadania → katalog jego repozytorium
        self._before: dict[str, tuple[dict[str, tuple[int, int]], bool]] = {}  # pliki folderu, zanim ruszył wykonawca
        self._gate = threading.RLock()  # jedna decyzja o zgodzie naraz
        self.undelivered = False  # czyjś wynik nie trafił do rozmowy: pętla spróbuje jeszcze raz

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
        # Po awarii nikt nie sprawdził drzew: częściowe zmiany muszą być widoczne do przejrzenia.
        for row in self.db.store._all("SELECT id FROM tasks WHERE worktree!='' AND integration='' AND status IN "
                                      f"({','.join('?' * len(DONE))})", *DONE):
            task = self.db.task(row["id"])
            if self._has_changes(task):
                self.db.update_task(task["id"], integration="pending")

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
        if spec.get("brief"):  # automatyczny skrót rozmowy: trafia do wykonawcy tylko przy polityce `project`
            out["brief"] = str(spec["brief"])[:40_000]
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
               model: str = "", effort: str = "", parent_id: str = "", group_id: str = "", answer_to: str | None = None,
               card: bool | None = None, ask: bool = True, limit: str | None = None, context_seen: str = "",
               isolation_mode: str = "") -> dict:
        """source: user (kliknął sam, więc to jest zgoda) albo agent (`claude`, `agent`: obowiązuje poziom autonomii).
        `limit`: tryb rozmowy, z której zleca agent; praca ponad niego czeka na zgodę bez względu na poziom autonomii.
        Dostawcę i model bierzemy z roli, chyba że zlecający podał je sam. Rozmowa z Codexem zawsze dostaje kartę
        zadania; zwykła tylko na życzenie (`card`), a bez karty wynik wraca do niej jako wiadomość."""
        if source == "claude" and not self.config["codex.delegation"]:
            raise ValueError(tr("task.delegation_off"))
        spec = {**self.normalize(spec), "project": project_id, "isolation": isolation_mode or self.config["tasks.isolation"]}
        for dep in spec["depends"]:
            self._check_dependency(self.db.task(dep), project_id, conversation_id, source)
        model = model or spec["model"]
        provider, model, effort, instructions = self.executor(role, project_id, provider, model, effort or spec["effort"], spec["operation"])
        spec.update(model=model, effort=effort, instructions_text=instructions)
        if not self.adapter_for(provider).capabilities().pdf and any(a["kind"] == "pdf" for a in self._files(spec)):
            raise ValueError(tr("codex.no_pdf"))
        open_tasks = self.db.tasks(UNFINISHED)
        if len(open_tasks) >= MAX_UNFINISHED:
            raise ValueError(tr("codex.too_many"))
        # Podwójne kliknięcie i powtórzone wywołanie nie tworzą drugiej pracy. „To samo” to identyczna specyfikacja,
        # wykonawca i odbiorca wyniku: inna rozmowa, projekt, kontekst czy rola to osobne zlecenie.
        same = {"conversation_id": conversation_id, "role": role, "provider": provider, "model": model, "effort": effort,
                "parent_id": parent_id, "group_id": group_id}
        skipped = {"refused", *(("context", "brief") if spec.get("chat") else ())}  # w rozmowie to jej własny skrót
        for task in open_tasks:
            if source == "user" and task["source"] != "user":  # kliknięcie użytkownika nie może utknąć w zadaniu czekającym na zgodę
                continue
            if all(task[k] == v for k, v in same.items()) and all(task["spec"].get(k) == v for k, v in spec.items() if k not in skipped):
                return task
        if parent_id and len(self.chain(parent_id)) >= MAX_CHAIN:
            raise ValueError(tr("task.chain_too_long", count=MAX_CHAIN))
        title = " ".join((title or spec["goal"]).split())[:80]
        # Użytkownik zatwierdził konkretny podgląd: jeśli od tego czasu coś doszło, najpierw pokazujemy to na nowo.
        pending = {"id": "", "title": title, "spec": spec, "conversation_id": conversation_id, "group_id": group_id, "provider": provider,
                   "model": model, "effort": effort, "role": role}
        text, seen, fixed = self.snapshot(pending)  # jeden odczyt: to samo sprawdzamy, zapisujemy i wyślemy
        if context_seen and context_seen != seen:
            raise ValueError(tr("task.context_review"))
        refused = source != "user" and self._refused(parent_id, spec)
        if refused:
            spec["refused"] = True
        agent = source != "user"
        status = "approval" if agent and (refused or permissions.exceeds(spec["operation"], limit) or self._needs_consent(spec, roots)) else "queued"
        spec.update(seen_context=seen, frozen=fixed)
        if agent:
            spec["by"] = self._initiator(conversation_id, project_id)
        if status == "approval":
            spec["ask_id"] = uuid.uuid4().hex
        task = self.db.create_task(title, spec, status, source, max(-2, min(2, int(priority))), conversation_id, sent=text,
                                   provider=provider, role=role, model=model, effort=effort, parent_id=parent_id, group_id=group_id)
        self.service.event("task.created", task["id"])
        if conversation_id and (card or card is None and self.service.work.conversation(conversation_id)):
            self.service.work.link(conversation_id, task["id"], answer_to, ask)
        self._changed(task["id"])
        if status == "approval":
            self.service.event("task.approval_required", task["id"])
            self.service.notify(tr("codex.note_approval", title=title), task["id"], "approval")
        self.kick()
        return self.db.task(task["id"])

    def _initiator(self, conversation_id: str | None, project_id: str | None) -> str:
        """Dostawca konsultanta, który zleca: ten z trwającej (ostatniej) odpowiedzi rozmowy."""
        if not conversation_id:
            return ""
        store = self.service.app.store
        row = store._one("SELECT model FROM messages WHERE conversation_id=? AND role='assistant' AND coalesce(model,'')!='' "
                         "ORDER BY created_at DESC, rowid DESC LIMIT 1", conversation_id)
        try:
            model = row["model"] if row else store.conversation(conversation_id)["model"] or self.service.app.engine.default_model(project_id)
        except (KeyError, ValueError):
            return ""
        adapters = getattr(self.service.app, "adapters", None)
        found = adapters.for_model(model) if adapters else None
        return found.id if found else ""

    def _check_dependency(self, other: dict, project_id: str | None, conversation_id: str | None, source: str) -> None:
        """Zależność przenosi wynik, więc nie wychodzi poza projekt, a bez projektu poza rozmowę."""
        if other["spec"].get("project") != project_id:
            raise ValueError(tr("task.other_project"))
        if project_id:
            return
        mine, theirs = self.service.root(conversation_id), self.service.root(other["conversation_id"])
        # Dwa zadania bez rozmowy łączy tylko sam użytkownik; agent zawsze zleca z rozmowy.
        if mine != theirs or not mine and source != "user":
            raise ValueError(tr("task.other_chat"))

    def _needs_consent(self, spec: dict, roots: list[str] | None = None) -> bool:
        """Bramka dla pracy, którą uruchamia agent (zlecenie i ponowienie)."""
        roots = [*(roots or []), self.config["codex.workdir"]]
        verdict = permissions.decide(spec["operation"], spec["cwd"], self.config["tasks.autonomy"], roots, self.granted)
        return verdict == "ask" or spec["operation"] == "write" and spec.get("isolation") == "shared"

    def _refused(self, parent_id: str, spec: dict) -> bool:
        """Czy użytkownik zatrzymał już tę pracę (odmową albo anulowaniem): to samo zlecenie albo zadanie, z którego
        ono wyrasta."""
        for depth, tid in enumerate(self.chain(parent_id)):
            other = self.db.task(tid)["spec"]
            if stopped_by_user(other) and (depth == 0 or other.get("cancelled_by") != "moved"):
                return True
        return self.db.stopped_by_user(spec)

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
            adapters = getattr(self.service.app, "adapters", None)
            adapter = (adapters and adapters.for_model(model)) or self.adapter_for(model.partition(":")[0])
        assigned, chosen, reasoning, instructions = self.service.assignment(role, project_id, adapter.id if adapter else "")
        adapter = adapter or assigned
        if not adapter.status().ready or not adapter.capabilities().tasks:
            self.service.explain_unavailable(adapter)
        if operation not in adapter.capabilities().modes:
            raise ValueError(tr("task.mode_unsupported", provider=adapter.name, mode=operation))
        if not model and chosen and adapter.owns(chosen):
            model = adapter.model_name(chosen)
        if model and ":" in model:
            model = model.partition(":")[2]
        # Domyślne wartości rozstrzygamy teraz: to one trafiają do podglądu, odcisku i specyfikacji.
        model, effort = adapter.resolve(model, effort or reasoning)
        return adapter.id, model, effort, instructions

    def reassign(self, tid: str, provider: str, model: str = "") -> None:
        """Inny wykonawca dla zadania, które teraz nie biegnie. Uprawnienia i zatwierdzona treść zostają te same."""
        task = self.db.task(tid)
        if tid in self.running:
            raise ValueError(tr("task.stop_before_change"))
        provider, model, effort, _ = self.executor(task["role"], task["spec"].get("project"), provider, model, "", task["spec"]["operation"])
        self.full.pop(tid, None)  # zgoda dotyczyła poprzedniego wykonawcy
        spec = {k: v for k, v in task["spec"].items() if k != "resume"}
        spec.update(model=model, effort=effort)
        new = {**task, "provider": provider, "model": model, "effort": effort, "spec": spec}
        if task["status"] == "approval":  # nic jeszcze nie zatwierdzono: użytkownik zobaczy nową całość
            changes = self._seal(new)[1]
        else:
            text, seen, _ = self.snapshot(new, spec.get("frozen"))
            changes = {"sent": text, "spec": {**spec, "seen_context": seen}}
        self.db.update_task(tid, provider=provider, model=model, effort=effort, **changes)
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
        self.full.pop(tid, None)
        changes = self._seal({**task, "spec": spec})[1]
        self.db.update_task(tid, status="queued", question="", outcome="", result=None, finished_at=None, delivered=0, seen=0, error=None,
                            chat_id=None, **changes)
        self.service.work.sync(tid)
        self._changed(tid)
        self.kick()

    def preview(self, tid: str) -> str:
        """To, co dostanie wykonawca; użytkownik może to obejrzeć przed zgodą i po fakcie."""
        task = self.db.task(tid)
        return self.shown(task, approved=task["status"] != "approval")[0]

    def draft(self, title: str, spec: dict, project_id: str | None, conversation_id: str | None, role: str, provider: str, model: str) -> dict:
        """Podgląd zlecenia, które jeszcze nie powstało."""
        spec = {**self.normalize(spec), "project": project_id, "isolation": self.config["tasks.isolation"]}
        provider, model, effort, instructions = self.executor(role, project_id, provider, model or spec["model"], spec["effort"], spec["operation"])
        spec.update(model=model, effort=effort, instructions_text=instructions)
        if not self.adapter_for(provider).capabilities().pdf and any(a["kind"] == "pdf" for a in self._files(spec)):
            raise ValueError(tr("codex.no_pdf"))
        text, seen = self.shown({"id": "", "title": " ".join((title or spec["goal"]).split())[:80], "spec": spec, "provider": provider,
                                 "model": model, "effort": effort, "role": role, "conversation_id": conversation_id, "group_id": ""})
        return {"text": text, "context_seen": seen}

    @staticmethod
    def shared(spec: dict) -> bool:
        """Sposób izolacji jest częścią zlecenia: zmiana ustawienia nie dotyczy zadań już przyjętych."""
        return spec.get("isolation") == "shared"

    def isolated(self, spec: dict) -> bool:
        return spec["operation"] == "test" or spec["operation"] == "write" and not self.shared(spec)

    # Pola, które decydują o tym, co i gdzie zostanie wykonane.
    SEEN = ("goal", "description", "context", "constraints", "criteria", "output", "brief", "previous", "kind", "operation", "files",
            "depends", "cwd", "timeout", "attachments", "isolation")

    def shown(self, task: dict, approved: bool = False) -> tuple[str, str]:
        """(treść do wglądu z instrukcjami roli i parametrami wykonania, odcisk tego wszystkiego). `approved`: to, co
        dostanie zadanie czekające już w kolejce, a nie to, co złożyłoby się teraz."""
        return self.snapshot(task, task["spec"].get("frozen") if approved else None)[:2]

    def snapshot(self, task: dict, frozen: dict | None = None) -> tuple[str, str, dict]:
        """Jedna migawka: (treść, odcisk, części zamrażane razem ze zgodą), wszystko z tego samego odczytu."""
        spec = task["spec"]
        policy = self.config["tasks.context"]
        text, moving = self._compose(task, self.isolated(spec), frozen, policy)
        rules, reports, _, diff = moving
        instructions = spec.get("instructions_text", "")
        if instructions:
            text += f"\n\n## Instrukcje roli (przekazywane osobno)\n{instructions}"
        run = [*(task.get(k) or "" for k in ("title", "provider", "model", "effort", "role")), *(spec.get(k) or "" for k in self.SEEN)]
        if task.get("provider"):
            text += f"\n\n## Wykonanie (nie jest częścią treści)\n{self._execution(task)}"
        seen = json.dumps([run, *moving, instructions], ensure_ascii=False, default=str)
        own = spec.get("diff_of") not in (spec.get("depends") or [])  # diff zależności dopiero powstanie
        fixed = {"policy": policy, "rules": rules, "reports": reports,
                 "diff": hashlib.sha256(diff.encode()).hexdigest() if spec.get("diff_of") and own else ""}
        return text, hashlib.sha256(seen.encode()).hexdigest()[:16], fixed

    def _execution(self, task: dict) -> str:
        spec = task["spec"]
        who = " · ".join(p for p in (self.adapter_for(task["provider"]).name, task.get("model"), task.get("effort")) if p)
        where = "bez folderu" if not spec.get("cwd") else spec["cwd"]
        how = "osobna kopia (worktree)" if self.isolated(spec) else "bezpośrednio w folderze" if spec["operation"] == "write" else "odczyt w folderze"
        lines = [f"Wykonawca: {who}", f"Folder: {where}", f"Sposób pracy: {how}"]
        if names := [a["name"] for a in self._files(spec)]:
            lines.append(f"Załączniki: {', '.join(names)}")
        return "\n".join(lines)

    def _compose(self, task: dict, isolated: bool, frozen: dict | None = None, policy: str = "") -> tuple[str, tuple]:
        """(treść dla wykonawcy, części zależne od stanu aplikacji). `frozen`: reguły projektu i wcześniejsze wyniki
        w kształcie, który użytkownik zatwierdził; wyniki jawnych zależności dochodzą zawsze, gdy są gotowe."""
        spec, project = task["spec"], None
        depends = spec.get("depends") or []
        policy = policy or self.config["tasks.context"]
        if frozen:
            # Zaostrzenie ustawienia działa od razu, poluzowanie dopiero przy nowym zatwierdzeniu.
            policy = "minimal" if "minimal" in (policy, frozen["policy"]) else frozen["policy"]
            project = dict(zip(("instructions", "context"), frozen["rules"])) if frozen["rules"] else None
            reports = frozen["reports"]
        else:
            if spec.get("project"):
                try:
                    project = self.service.app.store.project(spec["project"])
                except KeyError:
                    pass
            # Wcześniejsze wyniki tylko z tego samego projektu (bez projektu: z tej samej rozmowy). Zadanie z rozmowy ma jej
            # wyniki w kontekście, a uczestnik porównania nie widzi odpowiedzi pozostałych.
            reports = self.db.earlier_results(task, depends)
        reports = [list(r) for r in reports]  # w tym samym kształcie co po zapisie w bazie
        inputs = []
        for dep in depends:
            other = self.db.task(dep)
            if result := other["result"]:
                body = [result.get("summary", ""), result.get("report", "")]
                body += ["\n".join(f"- {i}" for i in result[k]) for k in ("findings", "tests", "errors") if result.get(k)]
                inputs.append((f"{other['title']} ({self.adapter_for(other['provider']).name})",
                               "\n\n".join(p for p in dict.fromkeys(body) if p)))
        names = [a["name"] for a in self._files(spec)]
        text = context.build(task["title"], {**spec, "attachment_names": names}, project, reports, policy, isolated, inputs)
        diff = self.service.collab.diff_text(spec["diff_of"]) if spec.get("diff_of") else ""
        if diff:
            text += f"\n\n## Zmiany do przejrzenia\n```diff\n{diff}\n```"
        rules = [(project or {}).get(k) or "" for k in ("instructions", "context")] if policy == "project" else []
        return text, (rules, reports if policy == "project" else [], inputs, diff)

    def _freeze(self, task: dict) -> dict:
        """Części treści, które mogłyby się zmienić w kolejce, w obecnym kształcie."""
        return self.snapshot(task)[2]

    def _diff_changed(self, task: dict) -> bool:
        seen = (task["spec"].get("frozen") or {}).get("diff")
        return bool(seen) and seen != hashlib.sha256(self.service.collab.diff_text(task["spec"]["diff_of"]).encode()).hexdigest()

    def _files(self, spec: dict) -> list[dict]:
        return [self.service.app.store.attachment(a) for a in spec.get("attachments") or []]

    def approve(self, tid: str, remember: bool = False, everything: bool = False, ask: str | None = None, context_seen: str = "") -> None:
        """`everything`: pełna zgoda na to zadanie. `ask`: numer prośby, na którą odpowiada kliknięcie (także tej sprzed
        startu). `context_seen`: odcisk podglądu, który użytkownik ma przed oczami."""
        with self._gate:
            if self._stale(tid, ask):
                return
            entry = self.asks.get(tid)
            task = self.db.task(tid)
            if entry:
                if everything:
                    self.allow_all(tid)
                return self._answer(tid, entry[0]["id"], True)
            if task["status"] != "approval":
                raise ValueError(tr("codex.not_waiting"))
            # Przed startem: bez widocznego podglądu liczy się treść z chwili, gdy zadanie poprosiło o zgodę.
            current, changes = self._seal(task)
            if current != (context_seen or task["spec"].get("seen_context") or current):
                self.db.update_task(tid, **changes)
                self._changed(tid)
                raise ValueError(tr("task.context_review"))
            if everything:
                self.allow_all(tid)
            if remember and task["spec"]["cwd"]:
                self.granted.add((task["spec"]["cwd"], task["spec"]["operation"]))
            spec = {k: v for k, v in changes["spec"].items() if k not in ("refused", "cancelled_by", "rerun", "ask_id")}
            if "rerun" in task["spec"]:  # dopiero teraz poprzedni wynik ustępuje nowej próbie
                return self._rerun({**task, "spec": spec}, "user", False, False, approved=True)
            self.db.update_task(tid, status="queued", spec=spec, sent=changes["sent"])
        self._changed(tid)
        self.kick()

    def _seal(self, task: dict) -> tuple[str, dict]:
        """(odcisk, pola do zapisania): treść w obecnym kształcie jako obejrzana; to ona pójdzie do wykonawcy."""
        task = {**task, "spec": {k: v for k, v in task["spec"].items() if k != "frozen"}}
        text, seen, fixed = self.snapshot(task)
        return seen, {"sent": text, "spec": {**task["spec"], "seen_context": seen, "frozen": fixed}}

    def reject(self, tid: str, ask: str | None = None) -> None:
        with self._gate:
            if self._stale(tid, ask):
                return
            if entry := self.asks.get(tid):
                return self._answer(tid, entry[0]["id"], False)
            task = self.db.task(tid)
            if task["status"] != "approval":
                raise ValueError(tr("codex.not_waiting"))
            if "rerun" in task["spec"]:
                return self._keep_previous(task, True)
            spec = {k: v for k, v in task["spec"].items() if k != "ask_id"}
            self.db.update_task(tid, spec={**spec, "refused": True})  # odmowa zostaje przy zadaniu i jego następcach
            self._finish(tid, "cancelled", {"kind": "rejected", "message": tr("codex.rejected")})

    def _stale(self, tid: str, ask: str | None) -> bool:
        """Spóźnione kliknięcie nie może zatwierdzić innej prośby. Pytanie wykonawcy wymaga swojego numeru; `ask` None
        to wywołanie z wnętrza aplikacji, które dotyczy tylko zgody na start."""
        if entry := self.asks.get(tid):
            return ask != entry[0]["id"]
        return ask is not None and ask != self.db.task(tid)["spec"].get("ask_id", "")

    def _answer(self, tid: str, ask: str, allowed: bool) -> None:
        def resolve() -> None:
            entry = self.asks.get(tid)
            if entry and entry[0]["id"] == ask and not entry[1].done():
                entry[1].set_result(allowed)
        self.loop.call_soon_threadsafe(resolve)

    # ---- pełna zgoda --------------------------------------------------------------
    def allow_all(self, tid: str) -> None:
        task = self.db.task(tid)
        self.full[tid] = (task["provider"], task["spec"]["operation"])
        if (entry := self.asks.get(tid)) and not self.asks_always(task, entry[0]["tool"]):
            self._answer(tid, entry[0]["id"], True)
        self._changed(tid)

    def revoke(self, tid: str) -> None:
        """Działa od następnej prośby; już uruchomionych działań nie cofa."""
        self.full.pop(tid, None)
        self._changed(tid)

    def has_full(self, tid: str) -> bool:
        if tid not in self.full:
            return False
        task = self.db.task(tid)
        return self.full[tid] == (task["provider"], task["spec"]["operation"])

    def asks_each_command(self, task: dict) -> bool:
        """Tryb Test u wykonawcy bez piaskownicy: polecenie może pisać poza kopią, więc zgoda jest na każde osobno."""
        return task["spec"]["operation"] == "test" and not self.adapter_for(task["provider"]).capabilities().sandbox

    def asks_always(self, task: dict, kind: str) -> bool:
        return kind == "claude_Bash" and self.asks_each_command(task)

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

    def cancel(self, tid: str, by: str = "user") -> None:
        """`by`: kto anuluje. „user” i „moved” (użytkownik przekazał pracę dalej) blokują ponowienie przez agenta."""
        task = self.db.task(tid)
        if task["status"] == "approval" and "rerun" in task["spec"] and tid not in self.running:
            return self._keep_previous(task, by == "user")
        if task["status"] in UNFINISHED:
            self.db.update_task(tid, spec={**task["spec"], "cancelled_by": by})
            task = self.db.task(tid)
        if running := self.running.get(tid):
            self.loop.call_soon_threadsafe(running.cancel)
        elif task["status"] in UNFINISHED:
            if task["status"] == "approval" and by == "user":  # rezygnacja przed startem to też odmowa
                self.db.update_task(tid, spec={**task["spec"], "refused": True})
            self._finish(tid, "cancelled")

    def _keep_previous(self, task: dict, refused: bool) -> None:
        """Ponowienie, na które nie ma zgody: zadanie wraca do poprzedniego stanu z wynikiem i plikami bez zmian."""
        spec = {k: v for k, v in task["spec"].items() if k not in ("rerun", "ask_id")}
        if refused:
            spec["refused"] = True
        self.db.update_task(task["id"], status=task["spec"]["rerun"], spec=spec)
        self.service.event("task.message", task["id"], {"text": tr("task.rerun_rejected")})
        self.service.work.sync(task["id"])
        self._changed(task["id"])

    def retry(self, tid: str, source: str = "user", roots: list[str] | None = None, fresh: bool = False, limit: str | None = None) -> None:
        """`source` inny niż „user”: ponowienie od agenta. Obowiązują je te same zgody co zlecenie, a po odmowie
        albo anulowaniu przez użytkownika zawsze czeka na nową. Dopóki jej nie ma, poprzedni wynik zostaje."""
        task = self.db.task(tid)
        if not retryable(task):
            raise ValueError(tr("codex.not_waiting"))
        spec = task["spec"]
        self.db.record_attempt(task, new_only=True)  # np. przerwane restartem: nikt go jeszcze nie zapisał
        stopped = task["status"] == "cancelled" and spec.get("cancelled_by", "user") in STOPPED_BY
        if source != "user" and (stopped or spec.get("refused") or permissions.exceeds(spec["operation"], limit)
                                 or self._needs_consent(spec, roots)):
            changes = self._seal({**task, "spec": {**spec, "rerun": task["status"], "ask_id": uuid.uuid4().hex}})[1]
            self.db.update_task(tid, status="approval", **changes)
            self.service.event("task.approval_required", tid, key=f"approval:{tid}:{task['attempts']}")
            self.service.notify(tr("codex.note_approval", title=task["title"]), tid, "approval")
            self._changed(tid)
            return
        self._rerun(task, source, fresh, stopped)

    def _rerun(self, task: dict, source: str, fresh: bool, stopped: bool, approved: bool = False) -> None:
        tid, spec = task["id"], dict(task["spec"])
        if stopped or source == "user":
            spec.pop("cancelled_by", None)
        if source == "user":
            spec.pop("refused", None)
        # Częściowa praca zostaje w drzewie i następna próba ją rozwija. Zaczęcie od zera (`fresh`) to osobna
        # decyzja użytkownika: tylko ona odrzuca niezastosowane zmiany. Artefakty poprzednich prób zostają zawsze.
        fresh = fresh and source == "user"
        kept = not fresh and self._has_changes(task)
        if fresh:
            self._drop_tree(task)
            spec.pop("inherited", None)
        elif kept:
            spec["inherited"] = True
        elif not spec.get("inherited"):
            self._drop_tree(task)
        task = self.db.task(tid)
        self.full.pop(tid, None)  # ponowienie to nowa sesja: zgody trzeba udzielić na nowo
        self.sealed.discard(tid)
        if task["instructions"]:  # nowa sesja nie pamięta instrukcji, więc dostanie je jeszcze raz
            self.db.update_task(tid, instructions=[{**i, "status": "waiting"} for i in task["instructions"]])
        if task["conversation_id"]:
            self.service.mark_chat(task["conversation_id"], "")
        spec.pop("session_provider", None)
        new = {**task, "spec": spec}
        if approved:  # treść zatwierdzona przed chwilą, nie składana od nowa
            changes = {"spec": spec, "sent": self.snapshot(new, spec.get("frozen"))[0]}
        else:
            changes = self._seal(new)[1]
        self.db.update_task(tid, status="queued", error=None, result=None, stage="", resume_at=None,
                            finished_at=None, started_at=None, delivered=0, seen=0, outcome="", question="",
                            source="agent" if source != "user" else task["source"], chat_id=None, usage=None,
                            integration="pending" if kept or spec.get("inherited") and task["worktree"] else "", **changes)
        self.service.work.sync(tid)
        self._changed(tid)
        self.kick()

    def _has_changes(self, task: dict) -> bool:
        """Czy drzewo zadania z zapisem ma coś, czego szkoda. Gdy nie da się sprawdzić, zakładamy, że ma."""
        if not task["worktree"] or task["spec"]["operation"] != "write" or not Path(task["worktree"]).is_dir():
            return False
        try:
            return bool(isolation.changes(task["worktree"], task["base"])["files"])
        except (isolation.GitError, OSError, subprocess.SubprocessError):
            return True

    def history(self, task: dict) -> list[dict]:
        """Wcześniejsze próby: wszystko, czego nie pokazuje sam rekord zadania."""
        return [r for r in self.db.attempts(task["id"])
                if not (r["attempt"] == task["attempts"] and r["result"] == task["result"] and r["status"] == task["status"])]

    # Po ponowieniu, które jeszcze nie ruszyło, numer próby jest stary: takie pliki nie są „aktualne”.
    def current_artifacts(self, task: dict) -> list[dict]:
        return self.artifacts.list(task["id"], task["attempts"]) if task["started_at"] else []

    def session_of(self, task: dict) -> str:
        """Numer sesji dostawcy z ostatniego wykonania, jeśli wykonał je obecny dostawca."""
        if not task["chat_id"] or task["spec"].get("session_provider") != task["provider"]:
            return ""
        try:
            return self.db.chat(task["chat_id"])["thread_id"] or ""
        except KeyError:
            return ""

    def session_actions(self, task: dict) -> dict:
        """Co naprawdę można zrobić z natywną sesją tego zadania."""
        session = self.session_of(task)
        able = self.adapter_for(task["provider"]).capabilities() if session else None
        return {"can_resume": bool(able and able.resume and task["status"] in RETRYABLE),
                "can_open": bool(able and able.open_session and task["id"] not in self.running)}

    def resume(self, tid: str) -> None:
        """Ta sama sesja i to samo drzewo, w odróżnieniu od ponowienia, które zaczyna nową rozmowę z wykonawcą."""
        task = self.db.task(tid)
        if not self.session_actions(task)["can_resume"]:
            raise ValueError(tr("task.cannot_resume"))
        self.db.update_task(tid, spec={**task["spec"], "resume": self.session_of(task)})
        self.retry(tid)

    def open_session(self, tid: str) -> tuple[list[str], str]:
        """(polecenie, katalog) dla terminala."""
        task = self.db.task(tid)
        if not self.session_actions(task)["can_open"]:
            raise ValueError(tr("task.cannot_resume"))
        folder = next((f for f in (task["worktree"], task["spec"]["cwd"]) if f and Path(f).is_dir()), str(self._scratch(tid)))
        command = self.adapter_for(task["provider"]).session_command(self.session_of(task), folder)
        if not command:
            raise ValueError(tr("task.cannot_resume"))
        return command, folder

    def pause(self, on: bool) -> None:
        self.paused = bool(on)
        self.service.emit_tasks()
        self.kick()

    # ---- planowanie ---------------------------------------------------------------
    def pump(self) -> None:
        if self.service.closing:
            return
        if self.undelivered:
            self.undelivered = False
            self._tell(self.service.deliver_missed)
            self._tell(self.service.app.engine.retry_reports)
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
            needed = [self.db.task(d) for d in spec.get("depends") or []]
            states = [t["status"] for t in needed]
            if any(s in ("failed", "cancelled", "blocked", "interrupted", "disconnected") for s in states):
                self._finish(tid, "blocked", {"kind": "dependency", "message": tr("codex.dependency_failed")})
                continue
            # Na niepewnym wyniku wolno czytać i go sprawdzać, ale nie budować dalszych zmian.
            if spec["operation"] != "read" and any(t["status"] == "completed" and t["outcome"] != "success" for t in needed):
                self._finish(tid, "blocked", {"kind": "dependency", "message": tr("codex.dependency_unconfirmed")})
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
            if self._diff_changed(task):  # zmiany do przejrzenia są inne niż te, na które była zgoda
                changes = self._seal({**task, "spec": {**spec, "ask_id": uuid.uuid4().hex}})[1]
                self.db.update_task(tid, status="approval", stage="", **changes)
                self.service.event("task.approval_required", tid, key=f"approval:{tid}:{task['attempts']}:diff")
                self.service.notify(tr("codex.note_approval", title=task["title"]), tid, "approval")
                self._changed(tid)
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
            provider, model, effort, _ = self.executor(task["role"], task["spec"].get("project"), target, "", "", task["spec"]["operation"])
            other = self.adapter_for(provider)
            source = self.adapter_for(task["provider"])
            # Wykonawca z piaskownicą nie odda pracy z poleceniami lub zapisem takiemu, który jej nie ma.
            wider = source.capabilities().sandbox and not other.capabilities().sandbox and task["spec"]["operation"] != "read"
            if wider or other.limit_exhausted():
                return False
        except (ValueError, KeyError):
            return False
        # Instrukcje i kontekst zostają te, które zatwierdzono: inny dostawca nie dostaje niczego nowego.
        spec = {**task["spec"], "model": model, "effort": effort, "fell_back": task["provider"],
                "inherited": bool(task["worktree"])}
        self.full.pop(task["id"], None)
        self.db.record_attempt(task, new_only=True)
        self.db.update_task(task["id"], provider=provider, model=model, effort=effort, spec=spec, status="queued", stage="", error=None,
                            resume_at=None, finished_at=None, chat_id=None)
        self.service.event("task.message", task["id"], {"text": tr("task.fell_back", provider=other.name)})
        self.service.notify(tr("task.note_fallback", title=task["title"], provider=other.name), task["id"], "limit")
        self._changed(task["id"])
        self.kick()
        return True

    def _reserved_by_other(self, spec: dict) -> bool:
        """Dwa zadania z zapisem w tym samym folderze nie biegną naraz, jeśli ich zakresy się nakładają."""
        if spec["operation"] == "read":
            return False
        others = [s for s in (self.db.task(tid)["spec"] for tid in self.running) if s["operation"] != "read"]
        mine = self._claimed(spec) if others else []
        return any(other["cwd"] == spec["cwd"] and isolation.overlaps(spec["files"], other["files"])
                   or mine and isolation.overlaps(mine, self._claimed(other)) for other in others)

    def _claimed(self, spec: dict) -> list[str]:
        """Rzeczywiste ścieżki, które zadanie może zmieniać. Zakres plików liczy się od katalogu repozytorium."""
        folder = spec["cwd"]
        if not folder:
            return []
        if folder not in self._roots:
            self._roots[folder] = isolation.repo_of(folder) or folder
        root = Path(self._roots[folder]).resolve()
        return [str(root / f.removeprefix("./").rstrip("/")) for f in spec["files"]] or [str(Path(folder).resolve())]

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
        self.db.update_task(tid, status="running", stage="prepare", started_at=time.time(), heartbeat=time.time(), attempts=task["attempts"] + 1, error=None,
                            chat_id=None, usage=None)
        wake = self.wakes[tid] = asyncio.Event()
        self.sealed.discard(tid)
        self.service.event("task.started", tid)
        self._changed(tid)
        try:
            adapter = self.adapter_for(task["provider"])
            resume = spec.get("resume", "")
            # Znacznik wznowienia jest jednorazowy; zapamiętujemy za to, czyja będzie sesja tego wykonania.
            self.db.update_task(tid, spec={**{k: v for k, v in spec.items() if k != "resume"}, "session_provider": task["provider"]})
            cwd, note = await asyncio.to_thread(self._prepare, tid)
            task = self.db.task(tid)
            frozen = task["spec"].get("frozen")
            prompt = self._compose(task, bool(task["worktree"]), frozen)[0]
            if task["worktree"] or not spec["cwd"] or spec["operation"] != "read":
                self._before[tid] = await asyncio.to_thread(stamps, task["worktree"] or cwd)
            if frozen and self._freeze(task) != frozen:
                self.db.update_task(tid, spec={**task["spec"], "context_changed": True})
                self.service.event("task.message", tid, {"text": tr("task.context_changed")})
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
                      spawned=lambda pid: self.db.update_task(tid, pid=process_identity(pid)),
                      protect=task["repo"] if task["worktree"] else "", resume_session=resume)
            log.info("Start zadania %s: provider=%s model=%s effort=%s", tid, adapter.id, job.model, job.effort)
            out, result = Outcome(status="stopped"), {}
            try:
                while True:
                    out = await adapter.execute(job)
                    result = await asyncio.to_thread(self._collect, tid, out, note)
                    if out.status != "done" or not self._waiting(tid):
                        break
                    job.prompt = "\n\n".join((prompt, f"Dotychczasowy wynik:\n{result['summary']}"))
            finally:
                self.db.update_message(reply["id"], text=self._render(self._parse(out.last_text() or out.text)) if out.text else "", thinking=out.thinking,
                                       ops=out.ops, usage=out.usage, status="stopped" if out.status == "streaming" else out.status, error=out.error)
                if out.model and not same_model(job.model, out.model):
                    self.db.update_message(reply["id"], model=out.model)
                    self.service.event("task.message", tid, {"text": tr("roles.actual", requested=job.model or tr("roles.model_default"), actual=out.model)})
                if out.tokens:
                    self.db.update_chat(chat["id"], tokens=out.tokens)
            error = out.error
            # Po udanej turze nie zaczynamy od zera: zrobiona praca zostaje, a limit kończy zadanie jako nieudane.
            if error and error["kind"] == "rate_limit" and not out.finished_turns:
                await self.service.refresh_usage()
                if self._fallback(self.db.task(tid)):
                    return
                await asyncio.to_thread(self._keep_or_drop, tid)
                self.db.update_task(tid, status="rate_limited", stage="exhausted", error=error, resume_at=adapter.limit_resets() or time.time() + 900)
                self.db.record_attempt(self.db.task(tid))
                self.service.event("provider.limit_reached", tid, {"provider": task["provider"]})
                self._changed(tid)
                return
            self.sealed.add(tid)
            await asyncio.to_thread(self._settle, tid, result)
            if out.status == "done" and result.get("question"):
                self.db.update_task(tid, question=result["question"], result=result, usage=out.tokens, stage="", finished_at=None)
                self.db.update_task(tid, status="input")
                self.db.record_attempt(self.db.task(tid))
                self.service.event("task.input_required", tid, {"question": result["question"]})
                self._tell(lambda: self.service.notify(tr("task.note_input", title=task["title"]), tid, "input"))
                self._tell(lambda: self.service.task_finished(self.db.task(tid)))
                self._changed(tid)
            elif out.status == "done":
                verdict = self.outcome(result)
                if verdict == "failed":  # koniec bez błędów, ale cel nieosiągnięty: to porażka także dla filtrów i zależności
                    message = " ".join(result["summary"].split())[:400] or tr("task.outcome_failed")
                    self._finish(tid, "failed", {"kind": "outcome", "message": message}, result=result, usage=out.tokens, outcome=verdict)
                else:
                    self._finish(tid, "completed", result=result, usage=out.tokens, outcome=verdict)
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
            self._before.pop(tid, None)
            self.forcing.discard(tid)
            self.drop_ask(tid)

    @staticmethod
    def outcome(result: dict) -> str:
        """Koniec techniczny to jeszcze nie sukces: liczy się ocena wykonawcy i zgłoszone błędy."""
        stated = result.get("outcome")
        if stated in ("partial", "failed"):
            return stated
        if not result.get("structured") or stated != "success":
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
        # „Bez izolacji” dotyczy tylko zapisu: Test ma diagnozować, więc zawsze dostaje kopię.
        if spec["operation"] == "read" or spec["operation"] == "write" and self.shared(spec):
            self.db.update_task(tid, repo=repo or "")
            return folder, []
        if not repo:
            raise ValueError(tr("codex.needs_git"))
        tree, seeded = self._tree(task, repo)
        inside = isolation.folder_in(tree, repo, folder)
        return str(inside), sorted(isolation.dirty(repo) - seeded)[:30]

    @staticmethod
    def _scratch(tid: str) -> Path:
        return paths.private_dir(paths.private_dir(paths.cache_dir() / "codex-empty") / tid)

    def _tree(self, task: dict, repo: str) -> tuple[str, set[str]]:
        """(drzewo robocze zadania, niezacommitowane pliki użytkownika, które w nim są). Kolejny krok rozmowy zaczyna
        od tego, co zostawiły poprzednie: od ich niezintegrowanego drzewa albo od plików już nałożonych na projekt."""
        tid, spec = task["id"], task["spec"]
        if task["worktree"] and Path(task["worktree"]).is_dir() and (spec.get("inherited") or task["integration"] == "pending"):
            return task["worktree"], set()  # ponowienie: praca poprzedników została przy tym zadaniu
        chat = spec.get("chat")
        # Drzewo przejęte przez następne zadanie nosi dalej nazwę poprzedniego, a po przerwaniu mógł zostać katalog,
        # o którym baza nie wie. Nowa próba nigdy nie dostaje zajętej ścieżki.
        name = tid
        folder = self.service.worktrees_dir()
        while self.db.owns_tree(str(folder / name)) or (folder / name).exists() or isolation.has_branch(repo, name):
            name = f"{tid}-{uuid.uuid4().hex[:6]}"
        history = self.db.related(tid, repo, chat, spec.get("takeover"), spec.get("project"))
        pending = next((t for t in sorted(history, key=lambda t: t["finished_at"] or 0, reverse=True)
                        if t["integration"] == "pending" and t["worktree"] and t["id"] not in self.running and Path(t["worktree"]).is_dir()), None)
        if pending and spec["operation"] == "write":  # przejmuje drzewo: do integracji trafi całość zmian
            with self.db.store.tx():
                self.db.update_task(tid, repo=repo, worktree=pending["worktree"], branch=pending["branch"], base=pending["base"],
                                    integration="pending", spec={**spec, "inherited": True})
                self.db.update_task(pending["id"], worktree="", branch="", integration="continued")
            self._changed(pending["id"])
            return pending["worktree"], set()
        test = spec["operation"] == "test"
        if pending:  # testy biegną na kopii (artefakty nie brudzą zmian), odczyt też niczego w oryginale nie rusza
            tree, branch, base = isolation.create(repo, name, self.service.worktrees_dir(), pending["base"], private=test)
            isolation.copy_changes(pending["worktree"], pending["base"], tree)
            seeded: set[str] = set()
        else:
            tree, branch, base = isolation.create(repo, name, self.service.worktrees_dir(), private=test)
            applied = {f for t in history if t["integration"] == "applied" and t["result"] for f in t["result"].get("files_changed") or []}
            # Przy wyłączonej izolacji Test widział niezatwierdzone pliki; kopia ma je mieć nadal.
            shared = spec["operation"] == "test" and self.shared(spec)
            seeded = isolation.dirty(repo) if shared else applied & isolation.dirty(repo)
            if seeded:
                base = isolation.seed(repo, tree, seeded)
        self.db.update_task(tid, repo=repo, worktree=tree, branch=branch, base=base)
        if pending or seeded:
            self.db.update_task(tid, spec={**spec, "seeded": True})
        return tree, seeded

    def _collect(self, tid: str, state: Outcome, hidden: list[str]) -> dict:
        """Wynik zadania; niczego jeszcze nie sprząta, bo po nim może przyjść kolejna instrukcja."""
        task = self.db.task(tid)
        data = self._parse(state.last_text())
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
        transient = task["worktree"] or ("" if task["spec"]["cwd"] else str(self._scratch(tid)))
        files = find(roots, result.get("artifacts") or [], changed, task["started_at"] or 0)
        # Sama deklaracja i świeża data niczego nie dowodzą: liczy się zmiana względem stanu sprzed próby. Odczyt
        # w folderze użytkownika niczego nie tworzy, więc nie ma stanu i nie ma artefaktów.
        before, complete = self._before.get(tid, ({}, False))
        files = [f for f in files if (str(f) in before and before[str(f)] != stamp(f)) or (str(f) not in before and complete)]
        self._keep_artifacts(task, files, diff, transient)
        return result

    def _keep_artifacts(self, task: dict, files: list[Path], diff: str, transient: str) -> None:
        rows = self.artifacts.replace(task["id"], task["attempts"], files, diff, transient)
        for row in rows:
            self.service.event("task.artifact_created", task["id"], {"name": row["name"], "kind": row["kind"], "durable": row["durable"]},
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
    def _report_in(text: str) -> tuple[dict | None, bool]:
        """(ostatni obiekt raportu w tekście, czy zamyka odpowiedź). Liczy się kolejność wystąpienia, nie układ JSON."""
        decoder, found, end, at = json.JSONDecoder(), None, 0, 0
        while (start := text.find("{", at)) >= 0:
            try:
                data, stop = decoder.raw_decode(text, start)
            except ValueError:
                at = start + 1
                continue
            if isinstance(data, dict) and isinstance(data.get("summary"), str):
                found, end = data, stop
            at = stop
        return found, bool(found) and text[end:].strip() in ("", "```")

    @classmethod
    def _parse(cls, text: str) -> dict:
        """Raport z odpowiedzi. `structured` tylko wtedy, gdy zgadza się ze schematem, wprost ocenia wynik i kończy
        odpowiedź: po dopisku albo dalszej turze bez raportu sukces jest niepotwierdzony."""
        lists = [k for k, v in context.SCHEMA["properties"].items() if v["type"] == "array"]
        texts = [k for k, v in context.SCHEMA["properties"].items() if v["type"] == "string"]
        data, closing = cls._report_in(text)
        if data:
            found = {k: [str(i) for i in data[k]] if isinstance(data.get(k), list) else [] for k in lists}
            found.update({k: data[k] if isinstance(data.get(k), str) else "" for k in texts})
            if found["outcome"] not in OUTCOMES:
                found["outcome"] = ""
            valid = (closing and found["outcome"] and found["summary"].strip() and all(k in data for k in context.SCHEMA["required"])
                     and all(isinstance(data[k], str) for k in texts)
                     and all(isinstance(data[k], list) and all(isinstance(i, str) for i in data[k]) for k in lists))
            return {**found, "structured": bool(valid)}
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
        covered = lambda: self.has_full(tid) and not self.asks_always(self.db.task(tid), kind)
        if covered():
            return True
        async with self._asking.setdefault(tid, asyncio.Lock()):
            if covered():  # zgoda udzielona przy poprzednim pytaniu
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
                self.db.update_task(tid, integration="pending", spec={**task["spec"], "inherited": True})
            elif not task["spec"].get("inherited"):
                self._drop_tree(task)
                self.db.update_task(tid, integration="")
        except Exception:
            log.warning("Nie posprzątano drzewa roboczego zadania")

    def _drop_tree(self, task: dict) -> None:
        if task["worktree"] and not self.artifacts.holds(task["id"], task["worktree"]):
            isolation.remove(task["repo"], task["worktree"], task["branch"])
            self.db.update_task(task["id"], worktree="", branch="")

    def _finish(self, tid: str, status: str, error: dict | None = None, **changes: Any) -> None:
        self.stages.pop(tid, None)
        if waiting := self._waiting(tid):
            self._mark(tid, {i["id"] for i in waiting}, "dropped")
        self.db.update_task(tid, status=status, stage="", error=error, finished_at=time.time(), **changes)
        self.db.record_attempt(self.db.task(tid))
        self._changed(tid)
        task = self.db.task(tid)
        self.db.update_task(tid, pid="")
        self.service.event(f"task.{status}", tid, {"outcome": task["outcome"], **({"error": error["message"]} if error else {})},
                           key=f"{status}:{tid}:{task['attempts']}")
        for event in self._waiters.pop(tid, []):
            self.loop.call_soon_threadsafe(event.set)
        self._tell(lambda: self._announce(task, status))
        self._tell(lambda: self.service.task_finished(task))

    def _tell(self, deliver) -> None:
        """Wynik jest już zapisany. Błąd przekazania go dalej zostawia go do ponownej wysyłki i niczego w nim nie zmienia."""
        try:
            deliver()
        except Exception:
            log.exception("Nie dostarczono wyniku zadania")
            self.undelivered = True

    def _announce(self, task: dict, status: str) -> None:
        tid = task["id"]
        if status in ("completed", "failed", "blocked", "disconnected", "interrupted") and not self.service.closing:
            note = "failed" if status in ("disconnected", "interrupted") else status
            if status == "completed" and task["outcome"] in ("partial", "unknown"):
                note = task["outcome"]
            files = len(self.artifacts.list(tid, task["attempts"])) if status == "completed" else 0
            text = tr(f"codex.note_{note}", title=task["title"]) + (f" · {tr('task.note_files', count=files)}" if files else "")
            kind = "completed" if status == "completed" else "crash" if status in ("disconnected", "interrupted") else "failed"
            self.service.notify(text, tid, kind, files)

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
