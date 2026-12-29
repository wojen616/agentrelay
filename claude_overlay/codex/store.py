"""Dane modułu Codex w tej samej bazie co reszta (kopie zapasowe i przenoszenie danych obejmują je same)."""
from __future__ import annotations

import json
import time
from typing import Any

from ..core import db
from ..core.store import Store, auto_title, new_id
from ..i18n import tr

JSON_FIELDS = {"ops": list, "error": None, "usage": None, "attachments": list, "draft": dict, "tokens": None, "spec": dict, "result": None}
CHAT_FIELDS = {"title", "thread_id", "project_id", "cwd", "model", "effort", "pinned", "draft", "prompt", "tokens", "kind"}
MESSAGE_FIELDS = {"turn_id", "text", "thinking", "ops", "status", "error", "model", "effort", "usage"}
TASK_FIELDS = {"status", "stage", "sent", "result", "error", "chat_id", "repo", "worktree", "branch", "base", "integration",
               "model", "usage", "attempts", "delivered", "resume_at", "started_at", "finished_at", "priority", "spec"}
UNFINISHED = ("queued", "running", "approval", "rate_limited")


class CodexStore:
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
        """Po zamknięciu lub awarii: odpowiedzi w toku są przerwane, a zadania w toku nieudane (można je ponowić)."""
        with self.store.tx() as con:
            con.execute("""DELETE FROM codex_chats WHERE updated_at<? AND kind!='task' AND thread_id IS NULL AND prompt='' AND draft IN ('{}','')
                           AND NOT EXISTS(SELECT 1 FROM codex_messages m WHERE m.chat_id=codex_chats.id)""", (time.time() - 3600,))
            con.execute("UPDATE codex_messages SET status='interrupted' WHERE status='streaming'")
            con.execute("UPDATE codex_tasks SET status='failed', stage='', error=?, finished_at=? WHERE status='running'",
                        (json.dumps({"kind": "restart", "message": tr("codex.task_restart")}, ensure_ascii=False), time.time()))

    # ---- rozmowy ---------------------------------------------------------------
    def create_chat(self, kind: str = "chat", **values: Any) -> dict:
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

    def chats(self, query: str = "") -> list[dict]:
        """Zwykłe rozmowy i warsztat; sesje robocze zadań są osobno. Puste bez szkicu się nie liczą."""
        where, args = "c.kind!='task' AND (EXISTS(SELECT 1 FROM codex_messages m WHERE m.chat_id=c.id) OR c.prompt!='' OR c.thread_id IS NOT NULL)", []
        if query.strip():
            where += " AND (instr(fold(c.title),?)>0 OR EXISTS(SELECT 1 FROM codex_messages m WHERE m.chat_id=c.id AND instr(fold(m.text),?)>0))"
            args = [db.fold(query.strip())] * 2
        return self.store._all(f"SELECT id,kind,title,pinned,project_id,updated_at FROM codex_chats c WHERE {where} ORDER BY pinned DESC, updated_at DESC LIMIT 300", *args)

    def update_chat(self, cid: str, **changes: Any) -> dict:
        self._update("codex_chats", CHAT_FIELDS, cid, changes)
        return self.chat(cid)

    def delete_chat(self, cid: str) -> None:
        with self.store.tx() as con:
            con.execute("DELETE FROM codex_chats WHERE id=?", (cid,))

    def chat_by_thread(self, thread: str) -> str | None:
        row = self.store._one("SELECT id FROM codex_chats WHERE thread_id=?", thread)
        return row["id"] if row else None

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

    def truncate(self, cid: str, mid: str) -> None:
        """Usuwa wskazaną wiadomość i wszystko po niej (edycja)."""
        with self.store.tx() as con:
            row = con.execute("SELECT created_at, rowid FROM codex_messages WHERE id=? AND chat_id=?", (mid, cid)).fetchone()
            if not row:
                raise KeyError(tr("store.no_message"))
            con.execute("DELETE FROM codex_messages WHERE chat_id=? AND (created_at>? OR (created_at=? AND rowid>=?))", (cid, row[0], row[0], row[1]))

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

    # ---- zadania ---------------------------------------------------------------
    def create_task(self, title: str, spec: dict, status: str, source: str, priority: int = 0, conversation_id: str | None = None) -> dict:
        tid = new_id()[:12]
        with self.store.tx() as con:
            con.execute("INSERT INTO codex_tasks(id,title,spec,status,source,priority,conversation_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (tid, title[:120], json.dumps(spec, ensure_ascii=False), status, source, priority, conversation_id, time.time()))
        return self.task(tid)

    def task(self, tid: str) -> dict:
        row = self._load(self.store._one("SELECT * FROM codex_tasks WHERE id=?", tid))
        if not row:
            raise KeyError(tr("codex.no_task"))
        return row

    def tasks(self, statuses: tuple[str, ...] = (), limit: int = 200) -> list[dict]:
        where = f"WHERE status IN ({','.join('?' * len(statuses))})" if statuses else ""
        return [self._load(r) for r in self.store._all(f"SELECT * FROM codex_tasks {where} ORDER BY created_at DESC, rowid DESC LIMIT ?", *statuses, limit)]

    def update_task(self, tid: str, **changes: Any) -> dict:
        self._update("codex_tasks", TASK_FIELDS, tid, changes)
        return self.task(tid)
