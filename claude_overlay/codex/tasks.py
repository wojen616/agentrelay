"""Kolejka zadań delegowanych: priorytety, zależności, limit workerów, izolacja, limity, zgody i integracja.

Zadania biegną w pętli silnika, więc nic nie czeka na nie w interfejsie ani w odpowiedzi Claude. Codex nie dostaje
żadnego narzędzia do zlecania pracy, a wyniki same nie uruchamiają kolejnych odpowiedzi: pętli nie ma z czego zrobić.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import paths
from ..i18n import tr
from . import context, isolation, permissions, usage
from .client import CodexError
from .runner import Policy, State, failure
from .store import UNFINISHED

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)
TICK = 3.0
MAX_UNFINISHED = 25
DONE = ("completed", "failed", "cancelled", "blocked")
TEXT_FIELDS = ("goal", "description", "context", "constraints", "criteria", "output")


class Tasks:
    def __init__(self, service: CodexService):
        self.service = service
        self.running: dict[str, asyncio.Task] = {}
        self.asks: dict[str, tuple[dict, asyncio.Future]] = {}  # zgody w trakcie pracy
        self.stages: dict[str, str] = {}
        self.paused = False
        self.granted: set[tuple[str, str]] = set()  # „zawsze w tym folderze”; nie przeżywa zamknięcia aplikacji
        self._waiters: dict[str, list[asyncio.Event]] = {}
        self._watch: Any = None

    @property
    def db(self):
        return self.service.db

    @property
    def config(self):
        return self.service.config

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return self.service.app.engine.loop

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
        timeout = spec.get("timeout") or self.config["codex.task_timeout"]
        return {**out, "operation": operation, "kind": str(spec.get("kind") or "analyze"), "files": files[:100], "depends": depends,
                "cwd": str(Path(folder).resolve()) if folder else "", "timeout": max(60, min(14400, int(timeout))),
                "model": str(spec.get("model") or ""), "effort": str(spec.get("effort") or "")}

    def create(self, title: str, spec: dict, source: str = "user", priority: int = 0, conversation_id: str | None = None,
               roots: list[str] | None = None, project_id: str | None = None) -> dict:
        """source: user (kliknął sam, więc to jest zgoda) albo claude (obowiązuje poziom autonomii)."""
        self.service.require_active()
        spec = {**self.normalize(spec), "project": project_id}
        open_tasks = self.db.tasks(UNFINISHED)
        if len(open_tasks) >= MAX_UNFINISHED:
            raise ValueError(tr("codex.too_many"))
        for task in open_tasks:  # to samo zlecenie drugi raz nie tworzy drugiej pracy
            if all(task["spec"].get(k) == spec.get(k) for k in ("goal", "cwd", "operation", "description")):
                return task
        title = " ".join((title or spec["goal"]).split())[:80]
        status = "queued"
        if source != "user":
            roots = [*(roots or []), self.config["codex.workdir"]]
            verdict = permissions.decide(spec["operation"], spec["cwd"], self.config["codex.autonomy"], roots, self.granted)
            if verdict == "ask" or spec["operation"] == "write" and self.config["codex.isolation"] == "shared":
                status = "approval"
        task = self.db.create_task(title, spec, status, source, max(-2, min(2, int(priority))), conversation_id)
        self.db.update_task(task["id"], sent=self.preview(task["id"]))
        self._changed(task["id"])
        if status == "approval":
            self.service.notify(tr("codex.note_approval", title=title), task["id"])
        self.kick()
        return self.db.task(task["id"])

    def preview(self, tid: str) -> str:
        """Dokładnie to, co dostanie Codex; użytkownik może to obejrzeć przed zgodą i po fakcie."""
        task = self.db.task(tid)
        return self._prompt(task, self.config["codex.isolation"] == "worktree" and task["spec"]["operation"] != "read")

    def _prompt(self, task: dict, isolated: bool) -> str:
        spec, project = task["spec"], None
        if spec.get("project"):
            try:
                project = self.service.app.store.project(spec["project"])
            except KeyError:
                pass
        reports = [(t["title"], t["result"]["summary"]) for t in self.db.tasks(("completed",), 50)
                   if t["id"] != task["id"] and spec["cwd"] and t["spec"].get("cwd") == spec["cwd"] and t["result"]][:3]
        for dep in spec.get("depends") or []:
            other = self.db.task(dep)
            if other["result"]:
                reports.append((other["title"], other["result"]["summary"]))
        return context.build(task["title"], spec, project, reports, self.config["codex.context"], isolated)

    def approve(self, tid: str, remember: bool = False) -> None:
        if tid in self.asks:
            return self._answer(tid, True)
        task = self.db.task(tid)
        if task["status"] != "approval":
            raise ValueError(tr("codex.not_waiting"))
        if remember and task["spec"]["cwd"]:
            self.granted.add((task["spec"]["cwd"], task["spec"]["operation"]))
        self.db.update_task(tid, status="queued")
        self._changed(tid)
        self.kick()

    def reject(self, tid: str) -> None:
        if tid in self.asks:
            return self._answer(tid, False)
        if self.db.task(tid)["status"] != "approval":
            raise ValueError(tr("codex.not_waiting"))
        self._finish(tid, "cancelled", {"kind": "rejected", "message": tr("codex.rejected")})

    def _answer(self, tid: str, allowed: bool) -> None:
        def resolve() -> None:
            entry = self.asks.get(tid)
            if entry and not entry[1].done():
                entry[1].set_result(allowed)
        self.loop.call_soon_threadsafe(resolve)

    def cancel(self, tid: str) -> None:
        task = self.db.task(tid)
        if running := self.running.get(tid):
            self.loop.call_soon_threadsafe(running.cancel)
        elif task["status"] in UNFINISHED:
            self._finish(tid, "cancelled")

    def retry(self, tid: str) -> None:
        task = self.db.task(tid)
        if task["status"] not in ("failed", "cancelled", "blocked", "rate_limited"):
            raise ValueError(tr("codex.not_waiting"))
        self._drop_tree(task)
        self.db.update_task(tid, status="queued", error=None, result=None, stage="", resume_at=None, finished_at=None, delivered=0, integration="")
        self._changed(tid)
        self.kick()

    def pause(self, on: bool) -> None:
        self.paused = bool(on)
        self.service.emit_tasks()
        self.kick()

    # ---- planowanie ---------------------------------------------------------------
    def pump(self) -> None:
        if self.service.closing or not self.service.active_module:
            return
        now, limits = time.time(), self.service.usage_data
        for task in self.db.tasks(("rate_limited",)):
            blocked = self._limit_block(task, limits, now)
            # Rezerwa znika, gdy tylko przybędzie zapasu; po wyczerpaniu czekamy do odnowienia, żeby nie uderzać w limit w kółko.
            if not blocked and (task["stage"] == "reserve" or not task["resume_at"] or task["resume_at"] <= now):
                self.db.update_task(task["id"], status="queued", stage="", error=None, resume_at=None)
                self._changed(task["id"])
        queued = sorted(self.db.tasks(("queued",), MAX_UNFINISHED * 2), key=lambda t: (-t["priority"], t["created_at"]))
        for task in queued:
            tid, spec = task["id"], task["spec"]
            states = [self.db.task(d)["status"] for d in spec.get("depends") or []]
            if any(s in ("failed", "cancelled", "blocked") for s in states):
                self._finish(tid, "blocked", {"kind": "dependency", "message": tr("codex.dependency_failed")})
                continue
            if self.paused or len(self.running) >= int(self.config["codex.workers"]):
                continue
            if any(s != "completed" for s in states):
                self._stage(tid, "dependencies")
                continue
            if blocked := self._limit_block(task, limits, now):
                self.db.update_task(tid, status="rate_limited", stage=blocked, resume_at=usage.resets_at(limits, now) or now + 900)
                self._changed(tid)
                continue
            if self._reserved_by_other(spec):
                self._stage(tid, "files")
                continue
            self.running[tid] = handle = self.loop.create_task(self._run(tid))
            handle.add_done_callback(lambda _, t=tid: self._done(t))

    def _limit_block(self, task: dict, limits: dict, now: float) -> str:
        """Wyczerpany limit zatrzymuje wszystko; rezerwa dla użytkownika tylko zadania zlecone przez Claude."""
        if usage.exhausted(limits, now):
            return "exhausted"
        left = usage.remaining(limits, now)
        if task["source"] != "user" and left is not None and left < self.config["codex.reserve_percent"]:
            return "reserve"
        return ""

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
        self.db.update_task(tid, status="running", stage="prepare", started_at=time.time(), attempts=task["attempts"] + 1, error=None)
        self._changed(tid)
        state = State()
        try:
            cwd, note = await asyncio.to_thread(self._prepare, tid)
            task = self.db.task(tid)
            prompt = self._prompt(task, bool(task["worktree"]))
            model = spec["model"] or self.config["codex.model"]
            effort = spec["effort"] or self.config["codex.effort"]
            chat = self.db.create_chat("task", cwd=cwd, model=model, effort=effort, project_id=spec.get("project"), title=task["title"])
            self.db.add_message(chat["id"], "user", prompt)
            reply = self.db.add_message(chat["id"], "assistant", status="streaming", model=model, effort=effort)
            self.db.update_task(tid, chat_id=chat["id"], sent=prompt, model=model)
            policy = Policy(spec["operation"], cwd, model, effort, schema=context.SCHEMA,
                            approve=lambda kind, detail: self._approve(tid, kind, detail))

            def changed(s: State) -> None:
                stage = s.stage
                if self.stages.get(tid) != stage:
                    self.stages[tid] = stage
                    self.db.update_task(tid, stage=stage)
                    self.db.update_message(reply["id"], thinking=s.thinking, ops=list(s.ops.values()))
                    self._changed(tid)

            async def work() -> None:
                state.thread_id, _ = await self.service.runner.open_thread(None, policy)
                self.db.update_chat(chat["id"], thread_id=state.thread_id)
                await self.service.runner.run(state, [{"type": "text", "text": prompt, "text_elements": []}], policy, changed)

            try:
                await asyncio.wait_for(work(), spec["timeout"])
            except asyncio.TimeoutError:
                state.status, state.error = "error", {"kind": "timeout", "message": tr("codex.task_timeout", seconds=spec["timeout"])}
            finally:
                self.db.update_message(reply["id"], text=self._render(self._parse(state.text)) or state.text, thinking=state.thinking,
                                       ops=list(state.ops.values()), usage=state.usage,
                                       status="stopped" if state.status == "streaming" else state.status, error=state.error)
                if state.tokens:
                    self.db.update_chat(chat["id"], tokens=state.tokens)
            result = await asyncio.to_thread(self._collect, tid, state, note)
            if state.status == "done":
                self._finish(tid, "completed", result=result, usage=state.tokens)
            elif state.error and state.error["kind"] == "rate_limit":
                await self.service.refresh_usage()
                await asyncio.to_thread(self._drop_tree, self.db.task(tid))
                self.db.update_task(tid, status="rate_limited", stage="exhausted", error=state.error,
                                    resume_at=usage.resets_at(self.service.usage_data) or time.time() + 900)
                self._changed(tid)
            else:
                self._finish(tid, "failed", state.error, result=result)
        except asyncio.CancelledError:
            self._keep_or_drop(tid)
            if self.service.closing:
                self._finish(tid, "failed", {"kind": "restart", "message": tr("codex.task_restart")})
            else:
                self._finish(tid, "cancelled")
        except (CodexError, isolation.GitError, ValueError, OSError) as exc:
            self._keep_or_drop(tid)
            if isinstance(exc, CodexError):
                self._finish(tid, "failed", failure(exc))
            else:
                self._finish(tid, "blocked", {"kind": "blocked", "message": str(exc)[:400]})
        except Exception:
            log.exception("Zadanie Codexa")
            self._keep_or_drop(tid)
            self._finish(tid, "failed", {"kind": "internal", "message": tr("common.internal_error")})

    def _prepare(self, tid: str) -> tuple[str, list[str]]:
        """Katalog roboczy zadania. Zwraca (cwd, niezapisane w Git pliki użytkownika, których zadanie nie zobaczy)."""
        task = self.db.task(tid)
        spec = task["spec"]
        folder = spec["cwd"]
        if not folder:
            return str(paths.private_dir(paths.cache_dir() / "codex-empty")), []
        repo = isolation.repo_of(folder) if self.config["codex.git"] else None
        if spec["operation"] == "read" or self.config["codex.isolation"] == "shared":
            self.db.update_task(tid, repo=repo or "")
            return folder, []
        if not repo:
            raise ValueError(tr("codex.needs_git"))
        tree, branch, base = isolation.create(repo, tid, self.service.worktrees_dir())
        self.db.update_task(tid, repo=repo, worktree=tree, branch=branch, base=base)
        inside = Path(tree) / Path(folder).resolve().relative_to(Path(repo).resolve())
        inside.mkdir(parents=True, exist_ok=True)
        return str(inside), sorted(isolation.dirty(repo))[:30]

    def _collect(self, tid: str, state: State, hidden: list[str]) -> dict:
        task = self.db.task(tid)
        data = self._parse(state.text)
        ops = list(state.ops.values())
        result = {**data, "commands": [{"command": o["label"][:400], "exit_code": o.get("exit"), "status": o.get("status")}
                                       for o in ops if o["type"] == "command"][:60],
                  "files_changed": [], "diff_stat": "", "not_visible_to_codex": hidden}
        if not task["worktree"]:
            result["files_changed"] = [o["label"] for o in ops if o["type"] == "file"]
            return result
        found = isolation.changes(task["worktree"], task["base"])
        if task["spec"]["operation"] == "write" and found["files"]:
            result.update(files_changed=[f["path"] for f in found["files"]], diff_stat=found["stat"])
            self.db.update_task(tid, integration="pending")
        else:  # testy zostawiają artefakty: nie są wynikiem i nie trafiają do projektu
            self._drop_tree(task)
        return result

    @staticmethod
    def _parse(text: str) -> dict:
        try:  # ostatnia wiadomość tury ma postać ze schematu; wcześniejsze to komentarze w trakcie
            start = text.rindex('{"summary"') if '{"summary"' in text else text.index("{")
            data = json.JSONDecoder().raw_decode(text[start:])[0]
            if isinstance(data, dict) and "summary" in data:
                return {k: data.get(k) or ([] if k not in ("summary", "report") else "") for k in context.SCHEMA["required"]}
        except ValueError:
            pass
        summary = text.strip().split("\n\n")[-1][:700] if text.strip() else ""
        return {"summary": summary, "report": text.strip(), "findings": [], "tests": [], "errors": [], "next_steps": []}

    @staticmethod
    def _render(data: dict) -> str:
        """Wynik w postaci czytelnej dla człowieka."""
        parts = [data.get("summary", ""), data.get("report", "")]
        for key in ("findings", "tests", "errors", "next_steps"):
            if data.get(key):
                parts.append(f"**{tr(f'codex.result_{key}')}**\n" + "\n".join(f"- {item}" for item in data[key]))
        return "\n\n".join(p for p in dict.fromkeys(parts) if p)

    async def _approve(self, tid: str, kind: str, detail: str) -> bool:
        task = self.db.task(tid)
        future = self.loop.create_future()
        self.asks[tid] = {"task": tid, "id": uuid.uuid4().hex, "tool": kind, "detail": detail}, future
        self.db.update_task(tid, status="approval")
        self._changed(tid)
        self.service.notify(tr("codex.note_approval", title=task["title"]), tid)
        try:
            return await future
        finally:
            self.asks.pop(tid, None)
            if self.db.task(tid)["status"] == "approval":
                self.db.update_task(tid, status="running")
                self._changed(tid)

    def _keep_or_drop(self, tid: str) -> None:
        """Przerwane zadanie z zapisem: częściowe zmiany zostają do przejrzenia, puste drzewo znika."""
        try:
            task = self.db.task(tid)
            if task["worktree"] and task["spec"]["operation"] == "write" and isolation.changes(task["worktree"], task["base"])["files"]:
                self.db.update_task(tid, integration="pending")
            else:
                self._drop_tree(task)
        except Exception:
            log.warning("Nie posprzątano drzewa roboczego zadania")

    def _drop_tree(self, task: dict) -> None:
        if task["worktree"]:
            isolation.remove(task["repo"], task["worktree"], task["branch"])
            self.db.update_task(task["id"], worktree="", branch="")

    def _finish(self, tid: str, status: str, error: dict | None = None, **changes: Any) -> None:
        self.stages.pop(tid, None)
        self.db.update_task(tid, status=status, stage="", error=error, finished_at=time.time(), **changes)
        self._changed(tid)
        task = self.db.task(tid)
        if status in ("completed", "failed", "blocked") and not self.service.closing:
            self.service.notify(tr(f"codex.note_{status}", title=task["title"]), tid)
        for event in self._waiters.pop(tid, []):
            self.loop.call_soon_threadsafe(event.set)
        self.service.task_finished(task)

    def _done(self, tid: str) -> None:
        self.running.pop(tid, None)
        if self.db.task(tid)["status"] in ("running", "queued") and self.db.task(tid)["started_at"] is None:
            self._finish(tid, "cancelled")  # anulowane, zanim ruszyło
        self.service.emit_tasks()
        self.pump()

    def _changed(self, tid: str) -> None:
        self.service.emit_tasks(tid)

    async def wait(self, tid: str, seconds: float) -> None:
        """Czeka na koniec zadania najwyżej `seconds`; reszta pętli działa dalej."""
        if seconds <= 0 or self.db.task(tid)["status"] in DONE:
            return
        event = asyncio.Event()
        self._waiters.setdefault(tid, []).append(event)
        try:
            await asyncio.wait_for(event.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    # ---- integracja zmian ----------------------------------------------------------
    def _pending(self, tid: str) -> dict:
        task = self.db.task(tid)
        if task["integration"] != "pending" or not task["worktree"] or tid in self.running:
            raise ValueError(tr("codex.no_changes"))
        return task

    def review(self, tid: str) -> dict:
        task = self._pending(tid)
        return isolation.review(task["repo"], task["worktree"], task["base"], task["spec"]["files"])

    def apply(self, tid: str, allow_outside: bool = False) -> list[str]:
        task = self._pending(tid)
        if self.service.claude_writes_in(task["repo"]):
            raise ValueError(tr("codex.claude_busy"))
        files = isolation.apply(task["repo"], task["worktree"], task["base"], task["spec"]["files"], allow_outside)
        self.db.update_task(tid, integration="applied")
        self._drop_tree(self.db.task(tid))
        self._changed(tid)
        return files

    def discard(self, tid: str) -> None:
        task = self._pending(tid)
        self._drop_tree(task)
        self.db.update_task(tid, integration="discarded")
        self._changed(tid)

    async def shutdown(self) -> None:
        if self._watch:
            self._watch.cancel()
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
