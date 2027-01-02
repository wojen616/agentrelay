"""Fasada modułu Codex: wykrycie, proces App Server, rozmowy, zadania, limity i powiadomienia."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import paths
from ..core import consult, notices
from ..i18n import tr
from . import detect, isolation, permissions, usage
from .adapter import CodexAdapter
from .bridge import Bridge
from .client import AppServer, CodexError
from .engine import CodexEngine
from .review import Reviews
from .runner import Runner, failure
from ..tasks.collab import Collaboration
from ..tasks.manager import Tasks
from ..tasks.store import ERRORS, UNFINISHED
from .store import CodexStore
from .work import Work

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
ACTIVE_SETTINGS = {"codex.enabled", "codex.path", "codex.autodetect"}
UI_SETTINGS = {"codex.history", "codex.sidebar", "codex.panel", "codex.threads_open", "codex.geometry", "codex.compact_geometry", "codex.claude_panel"}  # sam wygląd


class CodexService:
    now = staticmethod(time.time)

    def __init__(self, app: App):
        self.app, self.config = app, app.config
        self.info: dict[str, Any] = {"installed": False, "path": "", "version": "", "auth": "unknown", "method": "", "app_server": False,
                                     "resume": False, "missing": [], "problem": "", "bad_path": False, "checked": False}
        self.models: list[dict] = []
        self._models_generation = 0
        self._detection = 0
        self.usage_data = usage.empty()
        self.account: dict = {}
        self.warnings = usage.Warnings()
        self.client = AppServer(lambda: self.info["path"] or None, self._notification)
        self.runner = Runner(self.client)
        self.engine = CodexEngine(self)
        self.current: str | None = app.store.view("codex").last_conversation()
        self.eye = False  # celowo nie przeżywa zamknięcia aplikacji
        self.wide: set[str] = set()  # rozmowy, którym użytkownik pozwolił widzieć zadania spoza ich zakresu
        self.tasks = Tasks(self)
        self.reviews = Reviews(self)
        self.work = Work(self)
        self.collab = Collaboration(self)
        self.adapter = CodexAdapter(self)
        self.closing = False
        app.engine.on_idle = self.work.flush
        for engine in (app.engine, self.engine):
            engine.task_dispatch, engine.worker_note = self.dispatch_delegated, self.worker_note
        self._lock = threading.Lock()
        self._poll: Any = None

    @property
    def db(self) -> CodexStore:
        return CodexStore(self.app.store)  # baza bywa otwierana na nowo (kopia, przeniesienie danych)

    @property
    def active_module(self) -> bool:
        """Włączony, znaleziony, zalogowany i z App Serverem."""
        i = self.info
        return bool(self.config["codex.enabled"] and i["installed"] and i["auth"] == "ready" and i["app_server"])

    def require_active(self) -> None:
        if self.active_module:
            return
        key = "disabled" if not self.config["codex.enabled"] else "err_missing" if not self.info["installed"] else \
            "err_auth" if self.info["auth"] != "ready" else "err_no_server"
        raise ValueError(tr(f"codex.{key}"))

    # ---- dostawcy i role dla menedżera zadań ---------------------------------------
    def adapter_for(self, pid: str):
        adapters = getattr(self.app, "adapters", None)
        if adapters is not None:
            return adapters[pid]
        if pid != "codex":
            raise KeyError(pid)
        return self.adapter

    def assignment(self, role: str, project_id: str | None, provider: str) -> tuple:
        """Jedna migawka roli dla zadania, także przy jednorazowym wyborze dostawcy."""
        roles = getattr(self.app, "roles", None)
        if roles is None:
            return self.adapter, "", "", ""
        if provider:
            entry = roles.entry(role, project_id, provider)
            return self.adapter_for(provider), entry["model"], entry["effort"], entry["instructions"]
        found = roles.resolve(role, project_id, capability="tasks")
        return found.adapter, found.model, found.effort, found.instructions

    def role_entry(self, role: str, project_id: str | None) -> dict:
        roles = getattr(self.app, "roles", None)
        return roles.entry(role, project_id) if roles is not None else {}

    def explain_unavailable(self, adapter) -> None:
        if adapter.id == "codex":
            self.require_active()
        raise ValueError(tr("role.not_ready", role=tr("role.worker"), provider=adapter.name, detail=adapter.status().detail))

    def event(self, kind: str, tid: str, data: dict | None = None, key: str = "") -> None:
        events = getattr(self.app, "events", None)
        if events is not None:
            events.publish(kind, tid, data, key)

    # ---- cykl życia -----------------------------------------------------------
    def start(self) -> None:
        self.db.recover()
        self.tasks.recover()
        self.reviews.recover()
        self.work.recover()
        self.engine.attach_store()
        self.app.engine.on_report_failed = lambda: setattr(self.tasks, "undelivered", True)
        self.app.engine.on_report = lambda ref, kind: self.report_posted(ref) if kind == "codex" else None
        self.deliver_missed()

        self.tasks.start()

        async def poll() -> None:
            await self.redetect()
            self.tasks.kick()
            while True:
                await asyncio.sleep(float(self.config["codex.refresh_seconds"]))
                wanted = self.app.windows.any_visible() or self.tasks.running or self.db.tasks(UNFINISHED, 1)
                if self.active_module and self.config["codex.refresh"] and wanted:
                    await self.refresh_usage()
        self._poll = self.app.engine.submit(poll())
        self.engine.start_waiting()

    async def redetect(self) -> None:
        """Wyłączony moduł niczego nie uruchamia, nawet `codex --version`."""
        self._models_generation += 1
        self._detection += 1
        ticket = self._detection
        if not self.config["codex.enabled"]:
            await self.client.close()
            if ticket != self._detection:
                return
            self.models, self.usage_data = [], usage.empty()
        else:
            info = await asyncio.to_thread(detect.detect, self.config["codex.path"], self.config["codex.autodetect"])
            if ticket != self._detection:
                return
            if info["path"] != self.info["path"]:
                await self.client.close()
                if ticket != self._detection:
                    return
            self.info = {**info, "checked": True}
            if self.active_module:
                await self.refresh_models()
                await self.refresh_usage()
        self.app.codex_changed()
        self.emit_state()

    def settings_changed(self, changed: set[str]) -> None:
        if changed & ACTIVE_SETTINGS:
            if not self.config["codex.enabled"]:
                for tid in list(self.tasks.running):
                    if self.db.task(tid)["provider"] == "codex":
                        self.tasks.cancel(tid)
                self.reviews.cancel_all("codex")
                for cid in self.engine.active():
                    self.engine.stop(cid)
            self.app.engine.submit(self.redetect())
        elif any(k.startswith("codex.") and k not in UI_SETTINGS for k in changed):
            self.tasks.kick()
            self.emit_state()

    def shutdown(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.engine.shutdown()
        if self._poll:
            self._poll.cancel()

        async def stop() -> None:
            await self.tasks.shutdown()
            await self.reviews.shutdown()
            await self.client.close()
        try:
            self.app.engine.submit(stop()).result(12)
        except Exception:
            log.warning("Codex nie zakończył się na czas")

    # ---- modele i limity ------------------------------------------------------
    async def refresh_models(self) -> None:
        self._models_generation += 1
        generation = self._models_generation
        try:
            data = (await self.client.request("model/list", {}))["data"]
        except (CodexError, KeyError) as exc:
            log.info("Lista modeli Codexa niedostępna (%s)", type(exc).__name__)
            return
        if generation != self._models_generation:
            return
        models = [{"id": m["model"], "name": m.get("displayName") or m["model"], "default": m.get("isDefault", False),
                   "efforts": [e["reasoningEffort"] for e in m.get("supportedReasoningEfforts") or []],
                   "default_effort": m.get("defaultReasoningEffort") or "", "images": "image" in (m.get("inputModalities") or [])}
                  for m in data if not m.get("hidden")]
        if models:
            self.models = models

    async def refresh_usage(self) -> None:
        if not self.active_module:
            return
        try:
            account = (await self.client.request("account/read", {})).get("account") or {}
            self.account = {"type": account.get("type", ""), "plan": account.get("planType", "")}  # bez adresu i identyfikatorów
            if self.account["type"] != "chatgpt":  # klucz API i inni dostawcy nie mają limitów subskrypcji
                self.usage_data = {**usage.empty(), "problem": "no_subscription", "updated": time.time()}
            else:
                self.usage_data = usage.parse(await self.client.request("account/rateLimits/read"))
        except CodexError as exc:
            self.usage_data = {**self.usage_data, "problem": failure(exc)["message"]}
        self._usage_changed()

    def _notification(self, method: str, params: dict) -> None:
        if method == "account/rateLimits/updated":
            self.usage_data = usage.merge(self.usage_data, params)
            self._usage_changed()

    def _usage_changed(self) -> None:
        self.emit("codex_usage", self.usage_data)
        if self.config["codex.notify"]:
            for w in self.warnings.check(self.usage_data, self.config["codex.warn_percent"]):
                self.notify(tr("codex.note_limit", used=round(w["used"])), kind="limit")
        self.tasks.kick()

    # ---- zdarzenia ------------------------------------------------------------
    def emit(self, name: str, payload: Any, role: str = "") -> None:
        self.app.emit(name, payload, role)

    def emit_state(self) -> None:
        self.emit("codex_state", self.state())
        if hasattr(self.app, "adapters"):
            self.emit("models", self.app.models)

    def emit_lists(self) -> None:
        self.emit("lists", {}, "codex")

    # ---- zakres i uprawnienia rozmowy zlecającej -------------------------------
    def root(self, cid: str | None) -> str:
        """Rozmowa razem z jej wątkami to jedno miejsce; zwraca numer czatu głównego („” dla braku rozmowy)."""
        row = cid and self.app.store._one("SELECT coalesce(thread_of, id) AS root FROM conversations WHERE id=?", cid)
        return row["root"] if row else cid or ""

    def family(self, cid: str) -> list[str]:
        root = self.root(cid)
        return [root, *(r["id"] for r in self.app.store._all("SELECT id FROM conversations WHERE thread_of=?", root))]

    def in_scope(self, task: dict, conversation: str) -> bool:
        """Czy zadanie należy do projektu tej rozmowy, a bez projektu: do samej rozmowy."""
        project = self.app.store.conversation(conversation)["project_id"]
        if project or task["spec"].get("project"):
            return task["spec"].get("project") == project
        family = self.family(conversation)
        return task["conversation_id"] in family or any(c["conversation_id"] in family for c in self.work.cards(task["id"]))

    def level(self, cid: str, provider: str = "") -> str:
        """Najwięcej, ile wolno zlecić z tej rozmowy bez osobnej zgody: rzeczywiste uprawnienia tego, kto w niej
        odpowiada, a w trakcie odpowiedzi nie więcej niż na jej starcie. Okno Codexa rozmawia bez narzędzi."""
        conv = self.app.store.conversation(cid)
        if conv["module"] == "codex":
            return "chat"
        engine = self.app.engine
        if not provider:
            try:
                provider = engine.provider_id(conv["model"] or engine.default_model(conv["project_id"]))
            except ValueError:
                return "chat"
        now = permissions.reach(provider, conv["params"].get("access"), self.config["tools.mode"])
        return permissions.lower(now, engine.levels.get(cid, now))

    def _worker_assigned(self, project_id: str | None) -> bool:
        entry = self.role_entry("worker", project_id)
        return bool(entry.get("provider") or entry.get("model"))

    def _routes(self, project_id: str | None) -> bool:
        """Czy zlecenia ze znacznika idą do kolejki zadań. Wątkami zostają, gdy użytkownik tak ustawił, wyłączył
        delegowanie albo nie ma kto wykonać zadania w tle."""
        if not self.config["codex.delegation"] or self.config["tasks.delegated"] != "tasks":
            return False
        if self._worker_assigned(project_id):  # wybrany, ale niedostępny Worker to błąd zlecenia, nie cicha zamiana na wątek
            return True
        try:
            self.assignment("worker", project_id, "")
        except (ValueError, KeyError):
            return False
        return True

    def worker_note(self, project_id: str | None) -> str:
        if not self._routes(project_id):
            return ""
        seen = "tylko skrót rozmowy" if self.config["tasks.context"] == "project" else "tylko treść zlecenia, bez tej rozmowy"
        return (f"Zlecenia ze znacznikiem <watek> przejmuje Worker jako zadanie w tle, nie wątek: dostaje {seen}, "
                "więc opisz zadanie w pełni. Stan i wynik pojawią się na karcie zadania w tej rozmowie.")

    def dispatch_delegated(self, chat: str, conv: dict, title: str, body: str, limit: str | None = None) -> bool:
        """Zlecenie konsultanta z czatu idzie do kolejki zadań: obowiązują go limit równoległych, izolacja zmian,
        zgody i dziennik. Praca ponad tryb rozmowy czeka na zgodę. False: zostaje zwykłym wątkiem."""
        project_id = conv["project_id"]
        target = self.app.store.conversation(chat)
        if target["module"] == "codex":
            return False  # okno Codexa ma własny tryb Worker, a jego wątki to z założenia rozmowy
        start = self.app.engine.places.get(conv["id"])
        # Przed wyborem mechanizmu (zadanie albo wątek): wynik i skrót rozmowy nie mogą przejść między projektami,
        # a praca do innego folderu niż ten, w którym powstała odpowiedź.
        if target["project_id"] != project_id or start and start != self.app.engine.place(conv["id"]):
            self._refuse_dispatch(chat, title, tr("task.other_project"))
            return True
        if not self._routes(project_id):
            return False
        level = limit or self.level(conv["id"])
        project = self.app.store.project(project_id)["folder"] if project_id else ""
        tools = self.config["tools.mode"] != "off"
        folder = project or (self.config["tools.folder"] if tools else "")
        folder = folder if folder and Path(folder).is_dir() else ""
        writable = bool(folder) and bool(self.config["tasks.git"] and isolation.repo_of(folder) or self.config["tasks.isolation"] == "shared")
        if level in ("test", "write") and not (writable if level == "write" else folder and isolation.repo_of(folder)):
            return False  # bez repozytorium Git kolejka nie ma gdzie zrobić kopii, a rozmowa może pracować wprost
        # Rozmowa bez plików: zadanie dostaje to, czego wymaga praca, ale rusza dopiero po zgodzie.
        operation = level if level != "chat" else "write" if writable else "read"
        brief = self.work.brief(chat) if self.config["tasks.context"] == "project" else ""
        spec = {"goal": body, "brief": brief, "cwd": folder, "operation": operation,
                "kind": "implement" if operation == "write" else "analyze"}
        try:
            self.tasks.create(title, spec, "claude", 0, chat, [project, self.config["tools.folder"] if tools else ""], project_id,
                              card=True, ask=False, limit=level)
        except (ValueError, KeyError, isolation.GitError) as exc:
            self._refuse_dispatch(chat, title, str(exc))
        return True

    def _refuse_dispatch(self, chat: str, title: str, error: str) -> None:
        engine = self.app.engine
        with engine._posting:
            engine.reports.setdefault(chat, []).append((None, tr("task.dispatch_failed", title=title, error=error), "codex"))
        engine._post_reports(chat)

    def emit_tasks(self, tid: str | None = None) -> None:
        if not self.closing:
            self.emit("codex_tasks", {"task": tid, **self.counts()})

    def notify(self, text: str, task: str | None = None, kind: str = "completed", files: int = 0) -> None:
        if notices.allowed(kind, self.config["notify.muted"], files):
            self.app.codex_note(text, task)

    def unfinished(self) -> list[dict]:
        return self.db.tasks(UNFINISHED, 50)

    def counts(self) -> dict:
        found = self.db.tally({"running": "status='running'", "queued": "status IN ('queued','rate_limited')", "approval": "status='approval'",
                               "review": "integration='pending'"})
        return {**found, "paused": self.tasks.paused}

    def state(self) -> dict:
        return {"enabled": self.config["codex.enabled"], "active": self.active_module, "info": self.info, "account": self.account,
                "models": self.models, "usage": self.usage_data, **self.counts()}

    # ---- powiązanie z Claude ----------------------------------------------------
    def claude_tools(self, conversation: str, ask) -> Bridge | None:
        adapters = getattr(self.app, "adapters", None) or [self.adapter]
        if not (self.config["codex.delegation"] and any(a.capabilities().tasks and a.status().ready for a in adapters)):
            return None
        return Bridge(self, conversation, ask)

    def project_summary(self, project_id: str | None, conversation: str | None = None) -> dict:
        """Stan projektu po powrocie: co skończone, co trwa, co padło, co czeka na decyzję i czego użytkownik nie widział.
        `conversation` bez projektu (pytanie konsultanta): tylko ta rozmowa i jej wątki."""
        family = self.family(conversation) if conversation and not project_id else None

        def brief(*where: str) -> list[dict]:
            rows = self.db.summaries(*where, project=project_id or "none", conversations=family, limit=8)
            return [{"id": t["id"], "title": t["title"], "status": t["status"], "provider": t["provider"],
                     "summary": (t["summary"] or (t["error"] or {}).get("message") or t["question"])[:300]} for t in rows]
        of = lambda *states: brief(f"status IN ({','.join(map(repr, states))})")
        only = f" AND id IN ({','.join('?' * len(family))})" if family else ""
        threads = self.app.store._all(f"""SELECT id,title,module,updated_at,thread_of FROM conversations
                                        WHERE project_id IS ? AND done=0 AND archived=0 AND thread_of IS NOT NULL{only}
                                        ORDER BY updated_at DESC LIMIT 8""", project_id, *(family or ()))
        chats = self.app.store._all(f"""SELECT id,title,module,updated_at FROM conversations
                                      WHERE project_id IS ? AND archived=0 AND thread_of IS NULL{only} ORDER BY updated_at DESC LIMIT 5""",
                                    project_id, *(family or ()))
        return {"completed": of("completed"), "running": of("queued", "starting", "running", "paused", "rate_limited"),
                "errors": of(*ERRORS), "waiting": of("approval", "input"), "unseen": brief("status='completed' AND seen=0"),
                "threads": threads, "chats": chats}

    def task_state(self, conversation: str) -> str:
        """Dla konsultanta bez narzędzi: zadania projektu tej rozmowy (bez projektu: zlecone z niej).
        Wyłączone delegowanie to także żadnych informacji o zadaniach."""
        if not self.config["codex.delegation"]:
            return ""
        try:
            conv = self.app.store.conversation(conversation)
        except KeyError:
            return ""
        if conv["thread_of"]:
            return ""
        project = conv["project_id"]
        scope = {"project": project} if project else {"project": "none", "conversations": self.family(conversation)}
        # Filtr i kolejność w bazie: czekające na decyzję i trwające nie mogą wypaść przez nowsze zadania z innych miejsc.
        rows = self.db.summaries(**scope, urgent=True, limit=consult.LIMIT)
        total = len(rows) if len(rows) < consult.LIMIT else self.db.count(**scope)
        return consult.snapshot(rows, {a.id: a.name for a in getattr(self.app, "adapters", None) or [self.adapter]}, total)

    def task_finished(self, task: dict) -> None:
        """Wynik zlecenia trafia do rozmowy: na kartę zadania, a gdy rozmowa jej nie ma, jako wiadomość.
        Nie uruchamia to żadnej odpowiedzi."""
        self.work.sync(task["id"])
        cid = task["conversation_id"]
        if self.work.conversation(cid):  # rozmowa z Codexem: wynik jest na karcie
            if not self.closing and task["status"] in ERRORS:
                self.app.store.mark_error(cid)
            elif not self.closing and task["status"] == "completed" and cid != self.current:
                self.app.store.mark_unread(cid)
            if not self.closing and not self.work.has_card(cid, task["id"]):  # karty nie ma (jeszcze): dopisujemy ją
                self.work.link(cid, task["id"])
            self.emit("activity_changed", {}, "codex")
            return
        if cid and task["status"] in ERRORS and not self.closing:
            self.mark_chat(cid, "error")
        elif cid and task["status"] in ("completed", "input") and not self.closing and not getattr(self.app, "watched_chat", lambda _: False)(cid):
            self.mark_chat(cid, "unread")
        if cid and not self.closing and not self.work.has_card(cid, task["id"]):
            self.deliver(task)

    @staticmethod
    def report_key(task: dict) -> str:
        """Jeden raport na zadanie, próbę i rodzaj; kolejne pytanie tej samej próby to nowy raport."""
        extra = hashlib.sha256(task["question"].encode()).hexdigest()[:12] if task["status"] == "input" else ""
        return f"{task['id']}:{task['attempts']}:{task['status']}:{extra}"

    def deliver(self, task: dict) -> None:
        """Dopisuje wynik (albo pytanie) zadania do rozmowy, z której je zlecono. `delivered` stawia ta sama transakcja,
        która zapisuje wiadomość (`report_posted`), więc zamknięcie aplikacji niczego nie gubi ani nie powtarza."""
        cid = task["conversation_id"]
        if not cid or task["delivered"] or task["status"] == "cancelled":
            return
        asks = task["status"] == "input"
        body = task["question"] if asks else (task["result"] or {}).get("summary") or (task["error"] or {}).get("message") or ""
        kind = "input" if asks else "done" if task["status"] == "completed" else "failed"
        who = self.tasks.adapter_for(task["provider"]).name
        parts = [tr(f"task.report_{kind}", title=task["title"], id=task["id"], who=who), body]
        if kind == "done" and task["outcome"] in ("partial", "failed", "unknown"):
            parts.insert(1, tr(f"task.outcome_{task['outcome']}"))
        if files := [a["name"] for a in self.tasks.current_artifacts(task)]:
            parts.append(tr("task.report_files", files=", ".join(files)))
        if task["integration"] == "pending":
            parts.append(tr("codex.report_pending"))
        if self.work.foreign(cid, task):  # rozmowa jest już w innym projekcie: sama informacja, bez treści
            parts = [tr("task.report_elsewhere", title=task["title"], id=task["id"])]
        engine = self.app.engine
        with engine._posting:
            key, text = self.report_key(task), "\n\n".join(p for p in parts if p)
            with self.app.store.tx() as con:  # na dysk od razu: nowa próba nadpisze rekord zadania
                sent = con.execute("SELECT 1 FROM deliveries WHERE key=?", (key,)).fetchone()  # wtedy brakuje tylko znacznika
                if not sent and con.execute("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone():
                    con.execute("INSERT OR REPLACE INTO outbox VALUES(?,?,?,?,?)", (key, cid, task["id"], text, time.time()))
            self._queue_report(cid, task["id"], text, key)
        try:
            engine._post_reports(cid)
        except KeyError:  # rozmowę usunięto
            engine.reports.pop(cid, None)

    def _queue_report(self, cid: str, tid: str, text: str, key: str) -> None:
        """Wywoływane pod blokadą wysyłki. Zastępuje tylko ten sam raport, nie raporty innych prób."""
        reports = self.app.engine.reports
        reports[cid] = [*(r for r in reports.get(cid, []) if r[3:] != (key,)), (tid, text, "codex", key)]

    def report_posted(self, tid: str) -> None:
        try:
            task = self.db.task(tid)
        except KeyError:
            return
        # Pytanie to nie wynik, a zadanie ponowione w międzyczasie ma jeszcze swój raport przed sobą.
        if task["status"] != "input" and self.app.store._one("SELECT 1 AS x FROM deliveries WHERE key=?", self.report_key(task)):
            self.db.update_task(tid, delivered=1)

    def deliver_missed(self) -> None:
        """Po uruchomieniu: wszystko, co nie zdążyło trafić do rozmowy (zamknięcie, restart), porcjami i bez limitu."""
        engine = self.app.engine
        waiting = self.app.store._all("SELECT * FROM outbox ORDER BY at, rowid")
        with engine._posting:
            for row in waiting:
                self._queue_report(row["conversation_id"], row["task_id"], row["body"], row["key"])
        for cid in {r["conversation_id"] for r in waiting}:
            engine._post_reports(cid)
        states = ("completed", "failed", "blocked", "interrupted", "disconnected", "input")
        last = 0
        while rows := self.app.store._all(
                f"SELECT rowid AS n, id FROM tasks WHERE rowid>? AND delivered=0 AND conversation_id IS NOT NULL "
                f"AND status IN ({','.join('?' * len(states))}) ORDER BY rowid LIMIT 200", last, *states):
            last = rows[-1]["n"]
            for row in rows:
                task = self.db.task(row["id"])
                cid = task["conversation_id"]
                if self.work.conversation(cid):
                    if not self.work.has_card(cid, task["id"]):
                        self.work.link(cid, task["id"])
                    self.work.sync(task["id"])
                elif self.work.has_card(cid, task["id"]):
                    self.work.sync(task["id"])
                else:
                    self.deliver(task)

    def mark_chat(self, cid: str, mark: str) -> None:
        """Błąd lub nowy wynik zadania widać na głównym czacie, z którego je zlecono; wątek mógł się już zamknąć.
        Pusty `mark` zdejmuje oznaczenie."""
        store = self.app.store
        try:
            chat = store.conversation(cid)["thread_of"] or cid
        except KeyError:  # rozmowę usunięto
            return
        if mark == "error":
            store.mark_error(chat)
        elif mark == "unread":
            store.mark_unread(chat)
        else:
            store.clear_seen(chat)
        self.emit("activity_changed", {})

    def integrated(self, tid: str) -> None:
        self.db.update_task(tid, integration="applied")
        self.tasks._drop_tree(self.db.task(tid))
        self.emit_tasks(tid)

    def claude_writes_in(self, repo: str) -> bool:
        """Czy któraś trwająca odpowiedź Claude może teraz pisać w tym repozytorium."""
        if self.config["tools.mode"] == "off":
            return False
        store = self.app.store
        for cid in self.app.engine.active():
            project = store.conversation(cid)["project_id"]
            folder = (store.project(project)["folder"] if project else "") or self.config["tools.folder"] or str(Path.home())
            if permissions.inside(folder, [repo]) or permissions.inside(repo, [folder]):
                return True
        return False

    def busy(self) -> bool:
        return bool(self.engine.active() or self.tasks.running or self.reviews.running)

    @staticmethod
    def scratch_dir() -> Path:
        return paths.private_dir(paths.cache_dir() / "codex-chat")

    @staticmethod
    def worktrees_dir() -> Path:
        return paths.private_dir(paths.state_dir()) / "codex-worktrees"
