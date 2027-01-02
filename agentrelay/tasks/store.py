"""Zapis zadań. Tabela `tasks` jest źródłem prawdy o zleceniach wszystkich dostawców."""
from __future__ import annotations

import json
import time
from typing import Any

from ..core.store import new_id
from ..i18n import tr

TASK_FIELDS = {"status", "stage", "sent", "result", "error", "chat_id", "repo", "worktree", "branch", "base", "integration",
               "model", "usage", "attempts", "delivered", "resume_at", "started_at", "finished_at", "priority", "spec", "instructions",
               "source", "provider", "role", "effort", "outcome", "question", "heartbeat", "seen", "pid", "group_id", "parent_id"}
# Praca, która jeszcze się nie skończyła: w kolejce, w toku albo czeka na użytkownika.
UNFINISHED = ("queued", "paused", "starting", "running", "approval", "input", "rate_limited")
ACTIVE = ("starting", "running")
ERRORS = ("failed", "blocked", "disconnected", "interrupted")
RETRYABLE = ("failed", "cancelled", "blocked", "rate_limited", "interrupted", "disconnected")
UNSURE = ("partial", "unknown")  # zakończone, ale bez potwierdzonego sukcesu
STOPPED_BY = ("user", "moved")  # `cancelled_by`: to użytkownik zatrzymał pracę albo przekazał ją dalej


def retryable(task: dict) -> bool:
    return task["status"] in RETRYABLE or task["status"] == "completed" and task["outcome"] in UNSURE


DONE = ("completed", "failed", "cancelled", "blocked", "interrupted", "disconnected")


def _in(column: str, values: tuple) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"  # wyłącznie stałe z tego modułu


# Warunki filtrów Task Center. „Uwaga”: czeka na decyzję albo skończyło się źle, a użytkownik jeszcze nie widział.
PROJECT = "json_extract(spec,'$.project')"
CANCELLED_BY = "json_extract(spec,'$.cancelled_by')"
ATTENTION = f"(status IN ('approval','input') OR seen=0 AND ({_in('status', ERRORS)} OR status='completed' AND {_in('outcome', UNSURE)}))"
FILTERS = {"all": "1", "active": _in("status", ACTIVE), "waiting": _in("status", ("queued", "paused", "rate_limited")),
           "attention": ATTENTION, "completed": "status='completed'", "failed": _in("status", ERRORS)}
# Wiersz listy: bez pełnego zlecenia, raportu i treści wysłanej do wykonawcy.
SUMMARY = ("id,title,status,stage,source,priority,integration,created_at,started_at,finished_at,error,provider,role,model,outcome,question,"
           "heartbeat,seen,conversation_id,group_id,parent_id,resume_at,chat_id,worktree,attempts,"
           f"{PROJECT} AS project,json_extract(spec,'$.operation') AS operation,json_extract(spec,'$.kind') AS kind,"
           "json_extract(spec,'$.cwd') AS cwd,json_extract(spec,'$.session_provider') AS session_provider,"
           "json_extract(spec,'$.by') AS initiator,json_extract(spec,'$.ask_id') AS ask_id,"
           "substr(json_extract(result,'$.summary'),1,400) AS summary")


class TaskStore:
    """Mieszanka dla obiektu z `store`, `_load` i `_update` (zob. `codex.store.CodexStore`)."""

    def create_task(self, title: str, spec: dict, status: str, source: str, priority: int = 0, conversation_id: str | None = None,
                    **extra: Any) -> dict:
        tid = new_id()[:12]
        assert set(extra) <= TASK_FIELDS
        with self.store.tx() as con:
            con.execute("INSERT INTO tasks(id,title,spec,status,source,priority,conversation_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (tid, title[:120], json.dumps(spec, ensure_ascii=False), status, source, priority, conversation_id, time.time()))
            self._update("tasks", TASK_FIELDS, tid, extra)
        return self.task(tid)

    def task(self, tid: str) -> dict:
        row = self._load(self.store._one("SELECT * FROM tasks WHERE id=?", tid))
        if not row:
            raise KeyError(tr("codex.no_task"))
        return row

    def tasks(self, statuses: tuple[str, ...] = (), limit: int = 200) -> list[dict]:
        where = f"WHERE status IN ({','.join('?' * len(statuses))})" if statuses else ""
        return [self._load(r) for r in self.store._all(f"SELECT * FROM tasks {where} ORDER BY created_at DESC, rowid DESC LIMIT ?", *statuses, limit)]

    @staticmethod
    def _where(where: tuple[str, ...], project: str | None, provider: str, query: str, since: float,
               conversations: list[str] | None = None) -> tuple[str, list]:
        """`project`: identyfikator, „none” (bez projektu) albo None lub pusty (wszystkie). `conversations`: tylko zadania
        zlecone z tych rozmów lub mające w nich kartę."""
        parts, args = list(where) or ["1"], []
        if project == "none":
            parts.append(f"{PROJECT} IS NULL")
        elif project:
            parts.append(f"{PROJECT}=?")
            args.append(project)
        if provider:
            parts.append("provider=?")
            args.append(provider)
        if query.strip():
            parts.append("id IN (SELECT id FROM task_search WHERE instr(text, fold(?))>0)")
            args.append(query.strip())
        if since:
            parts.append("created_at>=?")
            args.append(since)
        if conversations is not None:
            marks = ",".join("?" * len(conversations))
            parts.append(f"conversation_id IN ({marks}) OR id IN (SELECT ref FROM messages WHERE kind='task' AND conversation_id IN ({marks}))")
            args += [*conversations, *conversations]
        return " AND ".join(f"({p})" for p in parts), args

    def summaries(self, *where: str, project: str | None = None, provider: str = "", query: str = "", since: float = 0,
                  limit: int = 100, offset: int = 0, conversations: list[str] | None = None, urgent: bool = False) -> list[dict]:
        """`urgent`: najpierw czekające na użytkownika, potem trwające i w kolejce, na końcu reszta."""
        sql, args = self._where(where, project, provider, query, since, conversations)
        first = f"CASE WHEN {ATTENTION} THEN 0 WHEN {_in('status', UNFINISHED)} THEN 1 ELSE 2 END," if urgent else ""
        rows = self.store._all(f"SELECT {SUMMARY} FROM tasks WHERE {sql} ORDER BY {first} created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                               *args, limit, offset)
        for row in rows:
            row["error"] = json.loads(row["error"]) if row["error"] else None
        return rows

    def count(self, *where: str, project: str | None = None, provider: str = "", query: str = "", since: float = 0,
              conversations: list[str] | None = None) -> int:
        sql, args = self._where(where, project, provider, query, since, conversations)
        return self.store._one(f"SELECT count(*) AS n FROM tasks WHERE {sql}", *args)["n"]

    def tally(self, sums: dict[str, str], project: str | None = None) -> dict[str, int]:
        """Kilka liczników jednym przebiegiem po tabeli: {nazwa: warunek}."""
        sql, args = self._where((), project, "", "", 0)
        columns = ",".join(f"coalesce(sum({condition}),0) AS {name}" for name, condition in sums.items())
        return self.store._one(f"SELECT {columns} FROM tasks WHERE {sql}", *args)

    # ---- pytania, które muszą widzieć całą historię, nie tylko ostatnie zadania ----
    def owns_tree(self, path: str) -> bool:
        return bool(self.store._one("SELECT 1 AS x FROM tasks WHERE worktree=? LIMIT 1", path))

    def related(self, tid: str, repo: str, chat: str | None, takeover: str | None, project: str | None) -> list[dict]:
        """Wcześniejsze kroki tej samej pracy w tym repozytorium i projekcie: z tej rozmowy i przejmowane zadanie."""
        rows = self.store._all(f"SELECT * FROM tasks WHERE id!=? AND repo=? AND (id=? OR json_extract(spec,'$.chat')=?) AND {PROJECT} IS ? "
                               "ORDER BY created_at DESC", tid, repo, takeover or "", chat or None, project)
        return [self._load(r) for r in rows]

    def stopped_by_user(self, spec: dict) -> bool:
        """Czy identyczne zlecenie zostało już przez użytkownika odrzucone lub anulowane."""
        return bool(self.store._one(
            f"SELECT 1 AS x FROM tasks WHERE (json_extract(spec,'$.refused') OR {_in(CANCELLED_BY, STOPPED_BY)}) "
            "AND json_extract(spec,'$.goal') IS ? AND json_extract(spec,'$.cwd') IS ? AND json_extract(spec,'$.operation') IS ? "
            f"AND {PROJECT} IS ? LIMIT 1", spec.get("goal"), spec.get("cwd"), spec.get("operation"), spec.get("project")))

    def earlier_results(self, task: dict, skip: list[str], limit: int = 3) -> list[tuple[str, str]]:
        """(tytuł, streszczenie) ostatnich udanych zadań z tego samego katalogu i projektu, a bez projektu z tej samej
        rozmowy. Filtr przed limitem: nowsze zadania z innych miejsc niczego nie wypychają."""
        spec = task["spec"]
        if not spec["cwd"] or not spec.get("project") and not task["conversation_id"]:
            return []
        parts = ["status='completed'", "json_extract(result,'$.summary') IS NOT NULL", "json_extract(spec,'$.cwd')=?",
                 f"{PROJECT} IS ?", f"id NOT IN ({','.join('?' * (len(skip) + 1))})"]
        args = [spec["cwd"], spec.get("project"), task["id"], *skip]
        for value, condition in ((not spec.get("project") and task["conversation_id"], "conversation_id=?"),
                                 (task["group_id"], "group_id!=?"), (spec.get("chat"), "json_extract(spec,'$.chat') IS NOT ?")):
            if value:
                parts.append(condition)
                args.append(value)
        rows = self.store._all(f"SELECT title, json_extract(result,'$.summary') AS summary FROM tasks WHERE {' AND '.join(parts)} "
                               "ORDER BY created_at DESC, rowid DESC LIMIT ?", *args, limit)
        return [[r["title"], r["summary"]] for r in rows]

    # ---- historia prób ------------------------------------------------------------
    def record_attempt(self, task: dict, new_only: bool = False) -> None:
        """Zapisuje próbę, która naprawdę ruszyła. Wpisu z raportem nie zastępuje późniejszy bez raportu."""
        if not task["started_at"]:
            return
        dump = lambda value: None if value is None else json.dumps(value, ensure_ascii=False)
        clash = "DO NOTHING" if new_only else ("DO UPDATE SET status=excluded.status, outcome=excluded.outcome, result=excluded.result, "
                                               "error=excluded.error, chat_id=excluded.chat_id, provider=excluded.provider, model=excluded.model, "
                                               "finished_at=excluded.finished_at WHERE excluded.result IS NOT NULL OR task_attempts.result IS NULL")
        with self.store.tx() as con:
            con.execute("INSERT INTO task_attempts(task_id,attempt,status,outcome,result,error,chat_id,provider,model,started_at,finished_at) "
                        f"VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id,attempt) {clash}",
                        (task["id"], task["attempts"], task["status"], task["outcome"], dump(task["result"]), dump(task["error"]),
                         task["chat_id"], task["provider"], task["model"], task["started_at"], task["finished_at"]))

    def attempts(self, tid: str) -> list[dict]:
        rows = self.store._all("SELECT * FROM task_attempts WHERE task_id=? ORDER BY attempt DESC", tid)
        for row in rows:
            for key in ("result", "error"):
                row[key] = json.loads(row[key]) if row[key] else None
        return rows

    def update_task(self, tid: str, **changes: Any) -> dict:
        self._update("tasks", TASK_FIELDS, tid, changes)
        return self.task(tid)
