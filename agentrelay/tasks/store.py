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


def retryable(task: dict) -> bool:
    return task["status"] in RETRYABLE or task["status"] == "completed" and task["outcome"] in UNSURE


DONE = ("completed", "failed", "cancelled", "blocked", "interrupted", "disconnected")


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

    def update_task(self, tid: str, **changes: Any) -> dict:
        self._update("tasks", TASK_FIELDS, tid, changes)
        return self.task(tid)
