"""Dziennik zdarzeń zadań i dostawców oraz ich rozsyłanie.

Źródłem prawdy o stanie jest tabela `tasks`; zdarzenia to jej historia i sygnał dla interfejsu i powiadomień.
Dlatego spóźnione lub powtórzone zdarzenie niczego nie psuje: powtórkę odrzuca klucz, a kolejność nadaje zapis.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

log = logging.getLogger(__name__)
KINDS = ("task.created", "task.started", "task.progress", "task.message", "task.artifact_created", "task.approval_required",
         "task.input_required", "task.completed", "task.failed", "task.cancelled", "task.interrupted", "task.blocked",
         "task.disconnected", "provider.disconnected", "provider.limit_reached")
PER_TASK = 300  # starsze wpisy „postępu” jednego zadania są usuwane, reszta zostaje


class EventLog:
    def __init__(self, store: Callable[[], Any]):
        self._store = store  # funkcja: baza bywa otwierana na nowo
        self.listeners: list[Callable[[dict], None]] = []

    def publish(self, kind: str, task_id: str = "", data: dict | None = None, key: str = "") -> dict | None:
        """Zapisuje i rozsyła. `key`: to samo zdarzenie drugi raz nie powstanie (wtedy None)."""
        assert kind in KINDS, kind
        store, at = self._store(), time.time()
        with store.tx() as con:
            cur = con.execute("INSERT OR IGNORE INTO events(kind,task_id,data,key,at) VALUES(?,?,?,?,?)",
                              (kind, task_id, json.dumps(data or {}, ensure_ascii=False), key or None, at))
            if not cur.rowcount:
                return None
            seq = cur.lastrowid
            if kind == "task.progress":
                con.execute("""DELETE FROM events WHERE task_id=? AND kind='task.progress' AND seq NOT IN
                               (SELECT seq FROM events WHERE task_id=? AND kind='task.progress' ORDER BY seq DESC LIMIT ?)""",
                            (task_id, task_id, PER_TASK))
        event = {"seq": seq, "kind": kind, "task": task_id, "data": data or {}, "at": at}
        for listener in self.listeners:
            try:
                listener(event)
            except Exception:
                log.exception("Obsługa zdarzenia %s", kind)
        return event

    def list(self, task_id: str = "", after: int = 0, limit: int = 200) -> list[dict]:
        where, args = ("AND task_id=?", [task_id]) if task_id else ("", [])
        rows = self._store()._all(f"SELECT * FROM events WHERE seq>? {where} ORDER BY seq DESC LIMIT ?", after, *args, limit)
        return [{"seq": r["seq"], "kind": r["kind"], "task": r["task_id"], "data": json.loads(r["data"]), "at": r["at"]} for r in rows][::-1]
