"""Repozytorium danych: rozmowy, wiadomości (drzewo), projekty, foldery, szkice."""
from __future__ import annotations

import copy
import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..i18n import tr
from . import db

MAX_TITLE = 200


def new_id() -> str:
    return uuid.uuid4().hex


def auto_title(text: str) -> str:
    line = next((s for s in (re.sub(r"^[#>*\-\s`]+", "", raw).strip() for raw in text.splitlines()) if s), "")
    return line if len(line) <= 60 else line[:59].rsplit(" ", 1)[0] + "…"


class Store:
    module = "claude"  # czyje rozmowy i foldery widzi ten obiekt; projekty i załączniki są wspólne

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o700)
        self.path = directory / "history.sqlite3"
        self._lock = threading.RLock()
        self.con = db.connect(self.path)
        self.recover()

    def view(self, module: str) -> Store:
        """Ta sama baza i połączenie, ale rozmowy innego modułu."""
        other = copy.copy(self)
        other.module = module
        return other

    def close(self) -> None:
        with self._lock:
            self.con.close()

    @contextmanager
    def tx(self) -> Iterator[Any]:
        with self._lock:
            if self.con.in_transaction:
                yield self.con
                return
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield self.con
            except BaseException:
                self.con.execute("ROLLBACK")
                raise
            self.con.execute("COMMIT")

    def _all(self, sql: str, *args: Any) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.con.execute(sql, args)]

    def _one(self, sql: str, *args: Any) -> dict | None:
        with self._lock:
            row = self.con.execute(sql, args).fetchone()
        return dict(row) if row else None

    def recover(self) -> int:
        """Po awarii odpowiedzi w toku stają się przerwanymi; zapisany fragment zostaje."""
        with self.tx() as con:
            con.execute("""UPDATE conversations SET attention='interrupted' WHERE thread_of IS NOT NULL
                           AND id IN (SELECT conversation_id FROM messages WHERE status='streaming')""")
            return con.execute("UPDATE messages SET status='interrupted' WHERE status='streaming'").rowcount

    # ---- rozmowy -------------------------------------------------------------
    def create_conversation(self, project_id: str | None = None, model: str | None = None, folder_id: str | None = None,
                            params: dict | None = None, thread_of: str | None = None, anchor_id: str | None = None, task: int = 0,
                            mode: str = "chat", cwd: str = "") -> dict:
        """task: 0 wątek użytkownika, 1 zadanie zlecone z głównego czatu, 2 zadanie zlecone z innego wątku."""
        cid, now = new_id(), time.time()
        with self.tx() as con:
            default_effort = None
            if thread_of:
                parent = self.conversation(thread_of)
                if parent["module"] != self.module:
                    raise ValueError(tr("common.bad_message"))
                if parent["thread_of"]:
                    raise ValueError(tr("store.no_nested_threads"))
                model = model or parent["model"]
                if model == parent["model"]:
                    default_effort = parent["default_effort"]
                project_id = parent["project_id"]  # wątek nie ma własnego projektu
                if self.message(anchor_id)["conversation_id"] != thread_of:
                    raise ValueError(tr("common.bad_message"))
            con.execute("""INSERT INTO conversations(id,project_id,folder_id,model,params,created_at,updated_at,opened_at,thread_of,anchor_id,task,module,mode,cwd,default_effort)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (cid, project_id, folder_id, model, json.dumps(params or {}), now, now, now, thread_of, anchor_id, int(task), self.module, mode, cwd, default_effort))
        return self.conversation(cid)

    def conversation(self, cid: str) -> dict:
        row = self._one("SELECT * FROM conversations WHERE id=?", cid)
        if not row:
            raise KeyError(tr("store.no_chat"))
        row["params"] = json.loads(row["params"])
        row["tokens"] = json.loads(row["tokens"]) if row["tokens"] else None
        return row

    def conversations(self, archived: bool = False) -> list[dict]:
        return self._all("""SELECT c.id,c.title,c.project_id,c.folder_id,c.model,c.pinned,c.favorite,c.archived,c.created_at,c.updated_at,c.opened_at,c.mode
            FROM conversations c WHERE c.module=? AND c.thread_of IS NULL AND c.archived=?
            AND (c.prompt!='' OR EXISTS(SELECT 1 FROM messages m WHERE m.conversation_id=c.id))
            ORDER BY c.updated_at DESC""", self.module, int(archived))

    def last_conversation(self) -> str | None:
        row = self._one("""SELECT id FROM conversations c WHERE module=? AND thread_of IS NULL AND archived=0
                           AND EXISTS(SELECT 1 FROM messages m WHERE m.conversation_id=c.id) ORDER BY opened_at DESC LIMIT 1""", self.module)
        return row["id"] if row else None

    _EDITABLE = {"title": str, "project_id": (str, type(None)), "folder_id": (str, type(None)), "model": (str, type(None)),
                 "pinned": bool, "favorite": bool, "archived": bool, "params": dict, "mode": str, "prompt": str}

    def update_conversation(self, cid: str, changes: dict) -> dict:
        self.conversation(cid)
        fields = []
        for key, value in changes.items():
            if key not in self._EDITABLE or not isinstance(value, self._EDITABLE[key]):
                raise ValueError(tr("store.field", key=key))
            if key == "title":
                value = value.strip()[:MAX_TITLE]
                if not value:
                    raise ValueError(tr("store.empty_name"))
                fields.append(("title_auto", 0))
            fields.append((key, json.dumps(value) if key == "params" else int(value) if isinstance(value, bool) else value))
        if fields:
            with self.tx() as con:
                con.execute(f"UPDATE conversations SET {','.join(k + '=?' for k, _ in fields)} WHERE id=?", [v for _, v in fields] + [cid])
                if "project_id" in changes:  # rozmowa i jej wątki mają wspólny kontekst, więc przenoszą się razem
                    root = self.conversation(cid)["thread_of"] or cid
                    con.execute("UPDATE conversations SET project_id=? WHERE id=? OR thread_of=?", (changes["project_id"], root, root))
        return self.conversation(cid)

    def set_fields(self, cid: str, **changes: Any) -> None:
        """Pola ustawiane przez aplikację (nie przez stronę): katalog, tryb, prompt i zużycie sesji."""
        assert set(changes) <= {"cwd", "mode", "prompt", "tokens", "default_effort"}
        values = [_dump(v) if k == "tokens" else v for k, v in changes.items()]
        with self.tx() as con:
            con.execute(f"UPDATE conversations SET {','.join(k + '=?' for k in changes)} WHERE id=?", values + [cid])

    def session_moved_on(self, session: str, mid: str) -> bool:
        """Czy w tej sesji Codexa powstała już jakaś tura po wiadomości `mid`."""
        return self._one("SELECT 1 AS found FROM messages WHERE session=? AND rowid>(SELECT rowid FROM messages WHERE id=?)", session, mid) is not None

    def conversation_by_session(self, session: str) -> str | None:
        row = self._one("""SELECT c.id FROM messages m JOIN conversations c ON c.id=m.conversation_id
                           WHERE m.session=? AND c.module=? AND c.thread_of IS NULL ORDER BY c.created_at LIMIT 1""", session, self.module)
        return row["id"] if row else None

    def threads(self, cid: str) -> list[dict]:
        """Wątki rozmowy od najstarszego; puste (bez wiadomości) się nie liczą."""
        return self._all("""SELECT c.id,c.title,c.anchor_id,c.updated_at,c.done,c.attention,count(m.id) AS count,
            EXISTS(SELECT 1 FROM waits w WHERE w.conversation_id=c.id AND w.resume_at IS NOT NULL) AS waiting FROM conversations c
            JOIN messages m ON m.conversation_id=c.id AND m.kind!='continue' WHERE c.thread_of=? GROUP BY c.id ORDER BY c.created_at""", cid)

    def all_threads(self) -> list[dict]:
        """Wątki wszystkich rozmów modułu, od ostatnio aktywnych. Projekt bierzemy z czatu, z którego wątek wyrasta:
        czat można przenieść po otwarciu wątku. Bez pustych wątków i bez czatów z archiwum."""
        return self._all("""SELECT c.id,c.title,c.anchor_id,c.updated_at,c.done,c.attention,count(m.id) AS count,
            EXISTS(SELECT 1 FROM waits w WHERE w.conversation_id=c.id AND w.resume_at IS NOT NULL) AS waiting,
            p.id AS chat,p.title AS chat_title,p.project_id,j.name AS project FROM conversations c
            JOIN conversations p ON p.id=c.thread_of LEFT JOIN projects j ON j.id=p.project_id
            JOIN messages m ON m.conversation_id=c.id AND m.kind!='continue'
            WHERE c.module=? AND p.archived=0 GROUP BY c.id ORDER BY c.updated_at DESC, c.created_at DESC""", self.module)

    def set_done(self, cid: str, done: bool) -> None:
        """Oznacza wątek jako zakończony lub przywraca go; daty rozmowy się nie zmieniają."""
        if not self.conversation(cid)["thread_of"]:
            raise ValueError(tr("store.only_threads_done"))
        with self.tx() as con:
            con.execute("UPDATE conversations SET done=?, attention='' WHERE id=?", (int(done), cid))

    def set_attention(self, cid: str, reason: str) -> None:
        """Dlaczego wątek czeka na użytkownika; pusty napis zdejmuje oznaczenie."""
        with self.tx() as con:
            con.execute("UPDATE conversations SET attention=? WHERE id=? AND thread_of IS NOT NULL", (reason, cid))

    def mark_error(self, cid: str) -> None:
        """Praca w rozmowie się nie udała; w odróżnieniu od `set_attention` dotyczy też głównego czatu."""
        with self.tx() as con:
            con.execute("UPDATE conversations SET attention='error' WHERE id=?", (cid,))

    def mark_unread(self, cid: str) -> None:
        """Gotowa odpowiedź w głównym czacie, której użytkownik nie widział. Błędu nie przykrywa."""
        with self.tx() as con:
            con.execute("UPDATE conversations SET attention='unread' WHERE id=? AND thread_of IS NULL AND attention=''", (cid,))

    def clear_seen(self, cid: str) -> bool:
        """Użytkownik zajrzał do głównego czatu z błędem lub nową odpowiedzią. Błąd wątku zostaje, aż coś z nim zrobi."""
        with self.tx() as con:
            return con.execute("UPDATE conversations SET attention='' WHERE id=? AND thread_of IS NULL AND attention IN ('error','unread')", (cid,)).rowcount > 0

    def marked(self) -> list[dict]:
        """Rozmowy i wątki, które stoją: czekają na użytkownika, mają błąd albo czekają na odnowienie limitu."""
        return self._all("""SELECT c.id,c.thread_of,c.attention,w.resume_at IS NOT NULL AS waiting FROM conversations c
            LEFT JOIN waits w ON w.conversation_id=c.id
            WHERE c.module=? AND c.archived=0 AND c.done=0 AND (c.attention!='' OR w.resume_at IS NOT NULL)""", self.module)

    def last_activity(self, chats: list[str]) -> dict[str, float]:
        """Czas ostatniej wiadomości w czacie lub którymś z jego wątków. Fragmenty odpowiedzi go nie zmieniają."""
        rows = self._all(f"""SELECT COALESCE(thread_of,id) AS chat, max(updated_at) AS at FROM conversations
            WHERE COALESCE(thread_of,id) IN ({','.join('?' * len(chats))}) GROUP BY chat""", *chats) if chats else []
        return {r["chat"]: r["at"] for r in rows}

    def chat_tasks(self) -> list[dict]:
        """Niezakończone zadania Workera zlecone z rozmów tego modułu."""
        return self._all("""SELECT t.status,c.id,c.thread_of FROM tasks t JOIN conversations c ON c.id=t.conversation_id
            WHERE c.module=? AND t.status IN ('queued','paused','starting','running','approval','input','rate_limited')""", self.module)

    def user_turns(self, cid: str) -> int:
        return self._one("SELECT count(*) AS n FROM messages WHERE conversation_id=? AND role='user' AND kind='normal'", cid)["n"]

    def reported(self, thread: str) -> bool:
        return self._one("SELECT 1 AS found FROM messages WHERE ref=? AND kind='report'", thread) is not None

    def mark_opened(self, cid: str) -> None:
        with self.tx() as con:
            con.execute("UPDATE conversations SET opened_at=? WHERE id=?", (time.time(), cid))

    def delete_conversation(self, cid: str) -> None:
        with self.tx() as con:
            con.execute("DELETE FROM drafts WHERE key IN (SELECT id FROM conversations WHERE thread_of=?) OR key IN (?,?,?)", (cid, cid, f"side:{cid}", f"codex:side:{cid}"))
            con.execute("DELETE FROM drafts WHERE key=?", (f"panel:{cid}",))
            con.execute("UPDATE conversations SET consult_of=NULL WHERE consult_of=?", (cid,))
            con.execute("DELETE FROM conversations WHERE id=?", (cid,))  # wątki znikają kaskadowo

    def delete_empty_conversations(self) -> None:
        with self.tx() as con:
            con.execute("""DELETE FROM conversations WHERE updated_at<? AND prompt='' AND NOT EXISTS(SELECT 1 FROM messages WHERE conversation_id=conversations.id)
                           AND NOT EXISTS(SELECT 1 FROM drafts WHERE key=conversations.id)""", (time.time() - 3600,))

    def duplicate_conversation(self, cid: str, upto: str | None = None) -> dict:
        """Kopiuje widoczną gałąź (opcjonalnie tylko do wskazanej wiadomości) do nowego wątku."""
        src = self.conversation(cid)
        path = self.thread(cid)
        if upto:
            ids = [m["id"] for m in path]
            if upto not in ids:
                raise KeyError(tr("store.wrong_branch"))
            path = path[:ids.index(upto) + 1]
        with self.tx():
            conv = self.create_conversation(src["project_id"], src["model"], src["folder_id"], src["params"], mode=src["mode"], cwd=src["cwd"])
            self.set_fields(conv["id"], default_effort=src["default_effort"])
            if src["prompt"] or src["tokens"]:
                self.set_fields(conv["id"], prompt=src["prompt"], tokens=src["tokens"])
            parent = None
            for m in path:
                # „=” przy sesji Codexa: kopia dzieli ją z oryginałem, więc dalszy ciąg musi ją rozgałęzić, a nie wznowić.
                shared = m["session"] and "=" + m["session"].lstrip("=")
                parent = self.add_message(conv["id"], m["role"], m["text"], parent, [a["id"] for a in m["attachments"]], touch=False, session=shared, **{
                    k: m[k] for k in ("kind", "thinking", "blocks", "stop_reason", "error", "model", "usage", "prefix_hash", "ref", "turn_id")},
                    status="interrupted" if m["status"] == "streaming" else m["status"])["id"]
            title = tr("store.copy_title", title=src["title"] or tr("store.chat"))[:MAX_TITLE]
            self.con.execute("UPDATE conversations SET title=?, title_auto=0 WHERE id=?", (title, conv["id"]))
        return self.conversation(conv["id"])

    # ---- konsultacje i przekazywanie promptów ----------------------------------
    def consultation(self, chat: str) -> str | None:
        """Rozmowa z Codexem przypisana do czatu Claude (`chat`: identyfikator albo 'new')."""
        row = self._one("SELECT id FROM conversations WHERE consult_of=? AND module='codex' AND archived=0 ORDER BY updated_at DESC LIMIT 1", chat)
        return row["id"] if row else None

    def bind_consultation(self, chat: str, cid: str | None) -> None:
        with self.tx() as con:
            con.execute("UPDATE conversations SET consult_of=NULL WHERE consult_of=?", (chat,))
            if cid:
                con.execute("UPDATE conversations SET consult_of=? WHERE id=? AND module='codex'", (chat, cid))
                self._remember_in(con, cid, chat)

    def adopt_consultation(self, chat: str) -> None:
        """Nowy czat Claude właśnie powstał: przejmuje konsultację i szkic panelu zaczęte przed pierwszą wiadomością."""
        with self.tx() as con:
            for row in con.execute("SELECT id FROM conversations WHERE consult_of='new'").fetchall():
                self._remember_in(con, row["id"], chat)
            con.execute("UPDATE conversations SET consult_of=? WHERE consult_of='new'", (chat,))
            con.execute("UPDATE OR REPLACE drafts SET key=? WHERE key='panel:new'", (f"panel:{chat}",))

    @staticmethod
    def _remember_in(con: Any, cid: str, chat: str) -> None:
        """Rozmowa z Codexem zaczyna należeć do pamięci czatu Claude; pierwsze przypisanie zostaje na stałe."""
        if chat != "new":
            con.execute("UPDATE conversations SET memory_of=? WHERE id=? AND module='codex' AND memory_of IS NULL", (chat, cid))

    def handoffs(self, cid: str) -> dict[tuple[str, int], dict]:
        rows = self._all("SELECT h.* FROM handoffs h JOIN messages m ON m.id=h.message_id WHERE m.conversation_id=?", cid)
        return {(r["message_id"], r["block"]): {**r, "state": json.loads(r["state"])} for r in rows}

    def save_handoff(self, mid: str, block: int, state: dict | None = None, sent_to: str | None = None, sent_text: str = "") -> None:
        with self.tx() as con:
            con.execute("INSERT OR IGNORE INTO handoffs(message_id,block) VALUES(?,?)", (mid, block))
            if state is not None:
                con.execute("UPDATE handoffs SET state=? WHERE message_id=? AND block=?", (_dump(state), mid, block))
            if sent_to is not None:
                con.execute("UPDATE handoffs SET sent_at=?, sent_to=?, sent_text=? WHERE message_id=? AND block=?",
                            (time.time(), sent_to, sent_text, mid, block))
                row = con.execute("SELECT conversation_id FROM messages WHERE id=?", (mid,)).fetchone()
                if row:
                    self._remember_in(con, row[0], sent_to)

    # ---- wiadomości ----------------------------------------------------------
    def add_message(self, cid: str, role: str, text: str = "", parent_id: str | None = None, attachments: list[str] | None = None,
                    *, kind: str = "normal", status: str = "done", thinking: str = "", blocks: list | None = None, stop_reason: str | None = None,
                    error: dict | None = None, model: str | None = None, usage: dict | None = None, prefix_hash: str | None = None,
                    created_at: float | None = None, touch: bool = True, ref: str | None = None, session: str | None = None, turn_id: str | None = None) -> dict:
        mid, now = new_id(), created_at or time.time()
        with self.tx() as con:
            con.execute("""INSERT INTO messages(id,conversation_id,parent_id,role,kind,text,thinking,blocks,status,stop_reason,error,model,usage,prefix_hash,created_at,ref,session,turn_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (mid, cid, parent_id, role, kind, text, thinking, _dump(blocks), status, stop_reason,
                                                               _dump(error), model, _dump(usage), prefix_hash, now, ref, session, turn_id))
            con.executemany("INSERT INTO message_attachments VALUES(?,?,?)", [(mid, a, i) for i, a in enumerate(attachments or [])])
            con.execute("UPDATE conversations SET leaf_id=? WHERE id=?", (mid, cid))
            if role == "user" or status == "streaming":  # nowa praca: wątek wraca do aktywnych
                con.execute("UPDATE conversations SET done=0, attention='' WHERE id=?", (cid,))
            if touch:
                con.execute("UPDATE conversations SET updated_at=?, opened_at=? WHERE id=?", (now, now, cid))
            if role == "user" and kind in ("normal", "work"):
                title = auto_title(text)
                if not title and attachments:
                    row = con.execute("SELECT name FROM attachments WHERE id=?", (attachments[0],)).fetchone()
                    title = row["name"] if row else ""
                con.execute("UPDATE conversations SET title=? WHERE id=? AND title_auto=1 AND title=''", (title or tr("common.new_chat"), cid))
        return self.message(mid)

    def update_message(self, mid: str, **changes: Any) -> None:
        allowed = {"text", "thinking", "blocks", "status", "stop_reason", "error", "model", "usage", "prefix_hash", "session", "turn_id", "memory"}
        assert set(changes) <= allowed
        values = [_dump(v) if k in ("blocks", "error", "usage", "memory") else v for k, v in changes.items()]
        with self.tx() as con:
            con.execute(f"UPDATE messages SET {','.join(k + '=?' for k in changes)} WHERE id=?", values + [mid])
            if changes.get("status") == "streaming":  # wznowiona odpowiedź też przywraca wątek
                con.execute("UPDATE conversations SET done=0, attention='' WHERE id=(SELECT conversation_id FROM messages WHERE id=?)", (mid,))

    def delete_message(self, mid: str) -> None:
        """Usuwa odpowiedź bez potomków (przerwaną i zastępowaną nową); koniec gałęzi wraca do rodzica."""
        with self.tx() as con:
            con.execute("UPDATE conversations SET leaf_id=(SELECT parent_id FROM messages WHERE id=?) WHERE leaf_id=?", (mid, mid))
            con.execute("DELETE FROM messages WHERE id=?", (mid,))

    def attach(self, mid: str, attachment: str) -> None:
        with self.tx() as con:
            con.execute("INSERT INTO message_attachments SELECT ?,?,COALESCE(MAX(position)+1,0) FROM message_attachments WHERE message_id=?", (mid, attachment, mid))

    def message(self, mid: str) -> dict:
        row = self._one("SELECT * FROM messages WHERE id=?", mid)
        if not row:
            raise KeyError(tr("store.no_message"))
        return self._hydrate([row])[0]

    def _hydrate(self, rows: list[dict]) -> list[dict]:
        for row in rows:
            for key in ("blocks", "error", "usage", "memory"):
                row[key] = json.loads(row[key]) if row[key] else None
            row["attachments"] = self._all("""SELECT a.* FROM message_attachments ma JOIN attachments a ON a.id=ma.attachment_id
                                              WHERE ma.message_id=? ORDER BY ma.position""", row["id"])
        return rows

    def thread(self, cid: str, leaf: str | None = None) -> list[dict]:
        """Aktywna gałąź od korzenia do liścia, z informacją o wariantach (rodzeństwie)."""
        leaf = leaf or self.conversation(cid)["leaf_id"]
        rows = self._all("""WITH RECURSIVE up(id,depth) AS (SELECT ?,0 UNION ALL
              SELECT m.parent_id,depth+1 FROM messages m JOIN up ON m.id=up.id WHERE m.parent_id IS NOT NULL)
              SELECT m.* FROM messages m JOIN up ON m.id=up.id WHERE m.conversation_id=? ORDER BY up.depth DESC""", leaf, cid)
        siblings: dict[str | None, list[str]] = {}
        for r in self._all("SELECT id,parent_id FROM messages WHERE conversation_id=? ORDER BY created_at,rowid", cid):
            siblings.setdefault(r["parent_id"], []).append(r["id"])
        for row in self._hydrate(rows):
            row["variants"] = siblings[row["parent_id"]]
        return rows

    def select_variant(self, cid: str, mid: str) -> None:
        """Przełącza na wskazany wariant i schodzi do najnowszego potomka."""
        if self.message(mid)["conversation_id"] != cid:
            raise KeyError(tr("store.wrong_chat"))
        leaf = mid
        while child := self._one("SELECT id FROM messages WHERE parent_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1", leaf):
            leaf = child["id"]
        with self.tx() as con:
            con.execute("UPDATE conversations SET leaf_id=? WHERE id=?", (leaf, cid))

    # ---- czekanie na limit ---------------------------------------------------
    def waits(self) -> list[dict]:
        rows = self._all("SELECT w.* FROM waits w JOIN conversations c ON c.id=w.conversation_id WHERE c.module=? ORDER BY w.resume_at", self.module)
        for row in rows:
            row.update(tasks=json.loads(row["tasks"]), queue=json.loads(row["queue"]))
        return rows

    def wait(self, cid: str) -> dict | None:
        row = self._one("SELECT * FROM waits WHERE conversation_id=?", cid)
        if row:
            row.update(tasks=json.loads(row["tasks"]), queue=json.loads(row["queue"]))
        return row

    def save_wait(self, cid: str, mid: str, resume_at: float | None, reason: str, attempts: int, tasks: list, queue: list) -> None:
        with self.tx() as con:
            con.execute("INSERT OR REPLACE INTO waits VALUES(?,?,?,?,?,?,?)", (cid, mid, resume_at, reason, attempts, _dump(tasks), _dump(queue)))

    def update_wait(self, cid: str, **changes: Any) -> None:
        assert set(changes) <= {"resume_at", "attempts", "queue"}
        values = [_dump(v) if k == "queue" else v for k, v in changes.items()]
        with self.tx() as con:
            con.execute(f"UPDATE waits SET {','.join(k + '=?' for k in changes)} WHERE conversation_id=?", values + [cid])

    def drop_wait(self, cid: str | None = None) -> None:
        """Bez `cid` usuwa wszystkie."""
        with self.tx() as con:
            con.execute("DELETE FROM waits" + (" WHERE conversation_id=?" if cid else ""), (cid,) if cid else ())

    # ---- wyszukiwanie --------------------------------------------------------
    def search(self, query: str, limit: int = 60) -> list[dict]:
        words = re.findall(r"\w+", db.fold(query))
        if not words:
            return []
        match = " ".join(f'"{w}"*' for w in words)
        out: dict[str, dict] = {}
        for r in self._all("SELECT id,title,updated_at,archived,thread_of FROM conversations WHERE module=? AND instr(fold(title),fold(?))>0 ORDER BY updated_at DESC LIMIT ?",
                           self.module, query.strip(), limit):
            out[r["id"]] = {**r, "snippet": "", "message_id": None}
        for r in self._all("""SELECT c.id,c.title,c.updated_at,c.archived,c.thread_of,m.id AS message_id,
                snippet(messages_fts,0,char(2),char(3),'…',14) AS snippet
                FROM messages_fts JOIN messages m ON m.rowid=messages_fts.rowid JOIN conversations c ON c.id=m.conversation_id
                WHERE messages_fts MATCH ? AND c.module=? ORDER BY rank LIMIT ?""", match, self.module, limit * 4):
            hit = out.get(r["id"])
            if hit is None:
                out[r["id"]] = r
            elif not hit["snippet"]:
                hit.update(snippet=r["snippet"], message_id=r["message_id"])
        return list(out.values())[:limit]

    # ---- foldery i projekty --------------------------------------------------
    def folders(self) -> list[dict]:
        return self._all("SELECT id,name,created_at FROM folders WHERE module=? ORDER BY fold(name)", self.module)

    def save_folder(self, name: str, fid: str | None = None) -> dict:
        name = name.strip()[:MAX_TITLE]
        if not name:
            raise ValueError(tr("store.empty_folder"))
        with self.tx() as con:
            if fid:
                con.execute("UPDATE folders SET name=? WHERE id=?", (name, fid))
            else:
                fid = new_id()
                con.execute("INSERT INTO folders(id,name,created_at,module) VALUES(?,?,?,?)", (fid, name, time.time(), self.module))
        return self._one("SELECT * FROM folders WHERE id=?", fid) or {}

    def delete_folder(self, fid: str) -> None:
        with self.tx() as con:
            con.execute("DELETE FROM folders WHERE id=?", (fid,))

    def projects(self) -> list[dict]:
        # used_at: ostatnie użycie projektu, czyli jego zmiana albo otwarcie którejś z jego rozmów (w obu modułach).
        return self._all("""SELECT p.*, max(p.updated_at, COALESCE((SELECT max(c.opened_at) FROM conversations c WHERE c.project_id=p.id), 0)) AS used_at,
                            (SELECT count(*) FROM conversations c WHERE c.project_id=p.id AND c.module=? AND c.thread_of IS NULL) AS chats,
                            (SELECT count(*) FROM project_files f WHERE f.project_id=p.id) AS files FROM projects p ORDER BY updated_at DESC""", self.module)

    def project_roles(self, pid: str) -> dict:
        row = self._one("SELECT roles FROM projects WHERE id=?", pid)
        return json.loads(row["roles"]) if row else {}

    def save_project_roles(self, pid: str, roles: dict) -> None:
        with self.tx() as con:
            con.execute("UPDATE projects SET roles=?, updated_at=? WHERE id=?", (json.dumps({k: v for k, v in roles.items() if v}, ensure_ascii=False), time.time(), pid))

    def project(self, pid: str) -> dict:
        row = self._one("SELECT * FROM projects WHERE id=?", pid)
        if not row:
            raise KeyError(tr("store.no_project"))
        row["files"] = self._all("SELECT a.* FROM project_files f JOIN attachments a ON a.id=f.attachment_id WHERE f.project_id=? ORDER BY f.position", pid)
        return row

    def save_project(self, values: dict, pid: str | None = None) -> dict:
        clean = {k: str(values[k]) for k in ("name", "description", "instructions", "context", "folder") if k in values}
        if "name" in clean or not pid:
            clean["name"] = clean.get("name", "").strip()[:MAX_TITLE]
            if not clean["name"]:
                raise ValueError(tr("store.project_name"))
        now = time.time()
        with self.tx() as con:
            if not pid:
                pid = new_id()
                con.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,?,?)", (pid, clean["name"], now, now))
            for key, value in clean.items():
                con.execute(f"UPDATE projects SET {key}=?, updated_at=? WHERE id=?", (value, now, pid))
        return self.project(pid)

    def delete_project(self, pid: str) -> None:
        with self.tx() as con:  # rozmowy zostają, tracą tylko przypisanie
            con.execute("DELETE FROM drafts WHERE key IN (?,?)", (f"new:{pid}", f"codex:new:{pid}"))
            con.execute("DELETE FROM projects WHERE id=?", (pid,))

    def set_project_files(self, pid: str, ids: list[str]) -> dict:
        with self.tx() as con:
            con.execute("DELETE FROM project_files WHERE project_id=?", (pid,))
            con.executemany("INSERT INTO project_files VALUES(?,?,?)", [(pid, a, i) for i, a in enumerate(dict.fromkeys(ids))])
            con.execute("UPDATE projects SET updated_at=? WHERE id=?", (time.time(), pid))
        return self.project(pid)

    # ---- załączniki i szkice -------------------------------------------------
    def add_attachment(self, row: dict) -> dict:
        row = {"id": new_id(), "created_at": time.time(), "width": None, "height": None, **row}
        cols = ("id", "sha", "ext", "name", "kind", "mime", "size", "width", "height", "created_at")
        with self.tx() as con:
            con.execute(f"INSERT INTO attachments({','.join(cols)}) VALUES({','.join('?' * len(cols))})", [row[c] for c in cols])
        return self.attachment(row["id"])

    def attachment(self, aid: str) -> dict:
        row = self._one("SELECT * FROM attachments WHERE id=?", aid)
        if not row:
            raise KeyError(tr("store.no_attachment"))
        return row

    def orphan_attachments(self, older_than: float) -> list[dict]:
        used = {a for d in self._all("SELECT attachments FROM drafts") for a in json.loads(d["attachments"])}
        used |= {a for w in self.waits() for item in w["queue"] for a in item["attachments"]}
        # Załączniki rozmów z Codexem: w wiadomościach i w szkicach.
        used |= {a for m in self._all("SELECT attachments FROM codex_messages") for a in json.loads(m["attachments"])}
        used |= {a for c in self._all("SELECT draft FROM codex_chats") for a in json.loads(c["draft"]).get("attachments", [])}
        used |= {a for t in self._all("SELECT spec FROM tasks") for a in json.loads(t["spec"]).get("attachments", [])}
        rows = self._all("""SELECT * FROM attachments a WHERE created_at<? AND NOT EXISTS(SELECT 1 FROM message_attachments WHERE attachment_id=a.id)
                            AND NOT EXISTS(SELECT 1 FROM project_files WHERE attachment_id=a.id)""", older_than)
        return [r for r in rows if r["id"] not in used]

    def drop_attachments(self, ids: list[str]) -> set[str]:
        """Usuwa wpisy i zwraca skróty plików, do których nikt już się nie odwołuje."""
        with self.tx() as con:
            shas = {r["sha"] for i in ids if (r := con.execute("SELECT sha FROM attachments WHERE id=?", (i,)).fetchone())}
            con.executemany("DELETE FROM attachments WHERE id=?", [(i,) for i in ids])
            return {s for s in shas if not con.execute("SELECT 1 FROM attachments WHERE sha=?", (s,)).fetchone()}

    def save_draft(self, key: str, text: str, attachments: list[str]) -> None:
        with self.tx() as con:
            if text or attachments:
                con.execute("INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)", (key, text, json.dumps(attachments), time.time()))
            else:
                con.execute("DELETE FROM drafts WHERE key=?", (key,))

    def draft(self, key: str) -> dict:
        row = self._one("SELECT * FROM drafts WHERE key=?", key)
        if not row:
            return {"text": "", "attachments": []}
        marks = json.loads(row["attachments"])
        found = [a for i in marks if (a := self._one("SELECT * FROM attachments WHERE id=?", i))]
        return {"text": row["text"], "attachments": found}

    def usage_total(self, cid: str) -> dict:
        total = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        for r in self._all("SELECT usage FROM messages WHERE conversation_id=? AND usage IS NOT NULL", cid):
            u = json.loads(r["usage"])
            total["input"] += u.get("input_tokens") or 0
            total["output"] += u.get("output_tokens") or 0
            total["cache_read"] += u.get("cache_read_input_tokens") or 0
            total["cache_write"] += u.get("cache_creation_input_tokens") or 0
        return total


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)
