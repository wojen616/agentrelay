"""Dane Workera (zadania i ich sesje robocze) oraz prompty z warsztatu. Rozmowy są w `core.store` (`module='codex'`)."""
from __future__ import annotations

import json
import time
from typing import Any

from ..core.store import Store, auto_title, new_id
from ..i18n import tr
from ..tasks.store import TASK_FIELDS, UNFINISHED, TaskStore

JSON_FIELDS = {"ops": list, "error": None, "usage": None, "attachments": list, "draft": dict, "tokens": None, "spec": dict, "result": None, "instructions": list}
CHAT_FIELDS = {"title", "thread_id", "project_id", "cwd", "model", "effort", "pinned", "draft", "prompt", "tokens", "kind"}
MESSAGE_FIELDS = {"turn_id", "text", "thinking", "ops", "status", "error", "model", "effort", "usage"}


class CodexStore(TaskStore):
    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def _load(row: dict | None) -> dict | None:
        if row:
            for key, empty in JSON_FIELDS.items():
                if key in row:
                    row[key] = json.loads(row[key]) if row[key] else empty and empty()
        return row

    @staticmethod
    def _dump(changes: dict) -> list:
        return [json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and v is not None else v for k, v in changes.items()]

    def _update(self, table: str, allowed: set[str], rid: str, changes: dict[str, Any], extra: str = "") -> None:
        assert set(changes) <= allowed
        if not changes:
            return
        with self.store.tx() as con:
            con.execute(f"UPDATE {table} SET {','.join(k + '=?' for k in changes)}{extra} WHERE id=?", [*self._dump(changes), rid])

    def recover(self) -> None:
        """Po zamknięciu lub awarii: odpowiedzi i zadania w toku są przerwane (zadanie można ponowić).
        Zadanie czekające na zgodę przed startem czeka dalej; to, które pytało w trakcie, też zostało przerwane."""
        with self.store.tx() as con:
            con.execute("UPDATE codex_messages SET status='interrupted' WHERE status='streaming'")
            # Zgoda na ponowienie też jest zgodą przed startem, choć zadanie kiedyś już biegło.
            lost = "status IN ('starting','running') OR status='approval' AND started_at IS NOT NULL AND json_extract(spec,'$.rerun') IS NULL"
            for row in con.execute(f"SELECT id, instructions FROM tasks WHERE ({lost}) AND instructions IS NOT NULL").fetchall():
                items = [{**i, "status": "dropped" if i["status"] == "waiting" else i["status"]} for i in json.loads(row["instructions"])]
                con.execute("UPDATE tasks SET instructions=? WHERE id=?", (json.dumps(items, ensure_ascii=False), row["id"]))
            con.execute(f"UPDATE tasks SET status='interrupted', error=?, finished_at=? WHERE {lost}",
                        (json.dumps({"kind": "restart", "message": tr("codex.task_restart")}, ensure_ascii=False), time.time()))

    # ---- sesje robocze zadań -----------------------------------------------------
    def create_chat(self, kind: str = "task", **values: Any) -> dict:
        cid, now = new_id(), time.time()
        with self.store.tx() as con:
            con.execute("INSERT INTO codex_chats(id,kind,created_at,updated_at) VALUES(?,?,?,?)", (cid, kind, now, now))
            self._update("codex_chats", CHAT_FIELDS, cid, values)
        return self.chat(cid)

    def chat(self, cid: str) -> dict:
        row = self._load(self.store._one("SELECT * FROM codex_chats WHERE id=?", cid))
        if not row:
            raise KeyError(tr("store.no_chat"))
        return row

    def update_chat(self, cid: str, **changes: Any) -> dict:
        self._update("codex_chats", CHAT_FIELDS, cid, changes)
        return self.chat(cid)

    # ---- wiadomości ------------------------------------------------------------
    def add_message(self, cid: str, role: str, text: str = "", *, attachments: list[str] | None = None, status: str = "done",
                    model: str = "", effort: str = "", turn_id: str | None = None, created_at: float | None = None) -> dict:
        mid, now = new_id(), created_at or time.time()
        with self.store.tx() as con:
            con.execute("INSERT INTO codex_messages(id,chat_id,turn_id,role,text,status,model,effort,attachments,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (mid, cid, turn_id, role, text, status, model, effort, json.dumps(attachments or []), now))
            con.execute("UPDATE codex_chats SET updated_at=? WHERE id=?", (now, cid))
            if role == "user":
                con.execute("UPDATE codex_chats SET title=? WHERE id=? AND title=''", (auto_title(text) or tr("common.new_chat"), cid))
        return self.message(mid)

    def message(self, mid: str) -> dict:
        row = self._load(self.store._one("SELECT * FROM codex_messages WHERE id=?", mid))
        if not row:
            raise KeyError(tr("store.no_message"))
        return self._files(row)

    def messages(self, cid: str) -> list[dict]:
        return [self._files(self._load(r)) for r in self.store._all("SELECT * FROM codex_messages WHERE chat_id=? ORDER BY created_at,rowid", cid)]

    def _files(self, row: dict) -> dict:
        row["attachments"] = [a for i in row["attachments"] if (a := self.store._one("SELECT * FROM attachments WHERE id=?", i))]
        return row

    def update_message(self, mid: str, **changes: Any) -> None:
        self._update("codex_messages", MESSAGE_FIELDS, mid, changes)

    # ---- prompty ---------------------------------------------------------------
    def save_prompt(self, text: str, chat_id: str | None = None, title: str = "", template: bool = False) -> None:
        if not text.strip():
            return
        if not template and chat_id:
            last = self.store._one("SELECT text FROM codex_prompts WHERE chat_id=? AND template=0 ORDER BY created_at DESC, rowid DESC LIMIT 1", chat_id)
            if last and last["text"] == text:
                return
        with self.store.tx() as con:
            con.execute("INSERT INTO codex_prompts VALUES(?,?,?,?,?,?)", (new_id(), None if template else chat_id, title[:200], text, int(template), time.time()))

    def prompts(self, chat_id: str | None = None, template: bool = False) -> list[dict]:
        if template:
            return self.store._all("SELECT * FROM codex_prompts WHERE template=1 ORDER BY fold(title)")
        return self.store._all("SELECT * FROM codex_prompts WHERE chat_id=? AND template=0 ORDER BY created_at DESC, rowid DESC", chat_id)

    def delete_prompt(self, pid: str) -> None:
        with self.store.tx() as con:
            con.execute("DELETE FROM codex_prompts WHERE id=?", (pid,))
