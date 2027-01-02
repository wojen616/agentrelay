"""Zadania Workera w rozmowie. Rozmowa trwa dalej niż zadanie: każde zlecenie zostawia w niej kartę (wiadomość
`kind='task'`, `ref` = numer zadania), a po zakończeniu karta dostaje raport, który czytają Chat i następne zadania.

Stan zadania (etap, zgody, instrukcje) żyje wyłącznie w `tasks`; tutaj nie jest kopiowany.
"""
from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING

from ..i18n import tr
from . import context
from .store import UNFINISHED

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)
MESSAGE_LIMIT = 4_000  # znaków jednej wiadomości w streszczeniu dla Workera
OLDER_LIMIT = 3_000  # skrót tego, co się nie zmieściło w całości


def _line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def report(task: dict, history: list[dict] = ()) -> str:
    """Treść karty po zakończeniu zadania; dopóki trwa, karta jest pusta. `history`: wcześniejsze próby."""
    if task["status"] in UNFINISHED:
        return ""
    result = task["result"] or {}
    parts = [f"**Worker: {task['title']}** — {tr(f'status.{task['status']}')}"]
    if task["error"]:
        parts.append(task["error"]["message"])
    if task["status"] == "completed" and task["outcome"] in ("partial", "unknown"):
        parts.append(tr(f"task.outcome_{task['outcome']}"))
    parts += [result.get("summary", ""), context.clip(result.get("report", ""), MESSAGE_LIMIT)]
    failed = [f"`{_line(c['command'], 160)}` (exit {c['exit_code']})" for c in result.get("commands") or [] if c.get("exit_code")]
    for key, items in (("files", result.get("files_changed")), ("findings", result.get("findings")), ("tests", result.get("tests")),
                       ("errors", [*(result.get("errors") or []), *failed]), ("next_steps", result.get("next_steps")),
                       ("instructions", [i["text"] for i in task["instructions"] if i["status"] != "dropped"])):
        if items:
            parts.append(f"{tr(f'codex.work_{key}')}\n" + "\n".join(f"- {_line(str(i), 300)}" for i in items[:40]))
    if history:
        lines = []
        for past in history[:5]:
            said = (past["result"] or {}).get("summary") or (past["error"] or {}).get("message") or ""
            lines.append(f"- {tr('result.attempt_n', attempt=past['attempt'])}: {tr(f'status.{past['status']}')}" + (f" — {_line(said, 300)}" if said else ""))
        parts.append(f"{tr('result.history')}\n" + "\n".join(lines))
    return "\n\n".join(p for p in dict.fromkeys(parts) if p)


class Work:
    def __init__(self, service: CodexService):
        self.service = service
        self._waiting: dict[str, list[tuple[str, str | None]]] = {}  # rozmowa → karty czekające na koniec odpowiedzi
        self._lock = threading.RLock()

    @property
    def store(self):
        return self.service.engine.store

    # ---- karty w rozmowie --------------------------------------------------------
    def conversation(self, cid: str | None) -> dict | None:
        """Rozmowa z Codexem o tym numerze; None dla czatu Claude, usuniętej lub pustego numeru."""
        if not cid:
            return None
        row = self.store._one("SELECT id FROM conversations WHERE id=? AND module='codex'", cid)
        return self.store.conversation(cid) if row else None

    def cards(self, tid: str) -> list[dict]:
        return self.store._all("SELECT id,conversation_id FROM messages WHERE kind='task' AND ref=?", tid)

    def foreign(self, cid: str, task: dict) -> bool:
        """Czy rozmowa należy do innego projektu niż zadanie; wtedy jego treść do niej nie trafia."""
        project = task["spec"].get("project")
        row = project and self.store._one("SELECT project_id FROM conversations WHERE id=?", cid)
        return bool(row) and row["project_id"] != project

    def has_card(self, cid: str, tid: str) -> bool:
        with self._lock:
            if any(t == tid for t, _, _ in self._waiting.get(cid, [])):
                return True
        return any(c["conversation_id"] == cid for c in self.cards(tid))

    def link(self, cid: str, tid: str, answer_to: str | None = None, ask: bool = True) -> None:
        """Dopisuje zlecenie do rozmowy. `answer_to`: wiadomość z Chat, którą zadanie wykonuje (nie powtarzamy jej).
        `ask=False`: sama karta, bo treść zlecenia jest już w odpowiedzi. W trakcie odpowiedzi czeka na jej koniec,
        żeby nie wejść w środek drzewa."""
        # Zamiar zapisany przy zadaniu: karta czekająca na koniec odpowiedzi nie ginie po zamknięciu aplikacji.
        task = self.service.db.task(tid)
        self.service.db.update_task(tid, spec={**task["spec"], "pending_card": {"conversation": cid, "answer_to": answer_to, "ask": ask}})
        with self._lock:
            self._waiting.setdefault(cid, []).append((tid, answer_to, ask))
        self.flush(cid)

    def flush(self, cid: str) -> None:
        with self._lock:
            if cid in self.service.engine.active() or cid in self.service.app.engine.active():
                return
            items = self._waiting.pop(cid, [])
            if not items or not self.store._one("SELECT 1 AS x FROM conversations WHERE id=?", cid):
                return
            for tid, answer_to, ask in items:
                if not any(c["conversation_id"] == cid for c in self.cards(tid)):  # to samo zlecenie to jedna karta
                    self._add(cid, self.service.db.task(tid), answer_to, ask)
                self._placed(tid)
        role = "codex" if self.conversation(cid) else ""
        self.service.emit("thread", {"conversation": cid}, role)
        self.service.emit("lists", {}, role)

    def _add(self, cid: str, task: dict, answer_to: str | None, ask: bool) -> None:
        store, spec = self.store, task["spec"]
        with store.tx():
            chain = store.thread(cid)
            leaf = chain[-1]["id"] if chain else None
            asked = next((m for m in reversed(chain) if m["role"] == "user"), None)
            if ask and not (answer_to and asked and asked["id"] == answer_to and asked["text"].strip() == spec["goal"]):
                leaf = store.add_message(cid, "user", spec["goal"], leaf, spec.get("attachments") or [], kind="work")["id"]
            text = report(task, self.service.tasks.history(task))
            if text and self.foreign(cid, task):
                text = tr("task.report_elsewhere", title=task["title"], id=task["id"])
            store.add_message(cid, "assistant", text, leaf, kind="task", ref=task["id"])
            if cid == task["conversation_id"]:
                self._delivered(task)

    def _placed(self, tid: str) -> None:
        spec = self.service.db.task(tid)["spec"]
        if "pending_card" in spec:
            self.service.db.update_task(tid, spec={k: v for k, v in spec.items() if k != "pending_card"})

    def sync(self, tid: str) -> None:
        """Przepisuje raport na karty zadania (koniec, ponowienie, integracja zmian)."""
        task = self.service.db.task(tid)
        text, cards = report(task, self.service.tasks.history(task)), self.cards(tid)
        changed = []
        with self.store.tx():
            for card in cards:
                old, new = self.store.message(card["id"])["text"], text
                if new and self.foreign(card["conversation_id"], task):  # to, co już tu było, zostaje
                    new = old or tr("task.report_elsewhere", title=task["title"], id=tid)
                if old != new:
                    self.store.update_message(card["id"], text=new)
                    changed.append(card["conversation_id"])
            # Dostarczone dopiero, gdy kartę ma rozmowa, z której zlecono zadanie: karta gdzie indziej tego nie załatwia.
            if any(c["conversation_id"] == task["conversation_id"] for c in cards):
                self._delivered(task)
        for cid in changed:
            self.service.emit("thread", {"conversation": cid}, "codex" if self.conversation(cid) else "")

    def _delivered(self, task: dict) -> None:
        """Karta z raportem w rozmowie to dostarczony wynik."""
        if task["status"] not in UNFINISHED:
            self.service.db.update_task(task["id"], delivered=1)

    def recover(self) -> None:
        """Po zamknięciu aplikacji zadania w toku są nieudane: ich karty też mają to mówić."""
        rows = self.store._all("""SELECT DISTINCT m.ref FROM messages m JOIN tasks t ON t.id=m.ref
                                  WHERE m.kind='task' AND m.text=''""")
        for row in rows:
            self.sync(row["ref"])
        # Karta dopisywana po odpowiedzi nie zdążyła powstać: odtwarzamy ją w rozmowie, z której zlecono zadanie.
        for row in self.store._all("SELECT id, json_extract(spec,'$.pending_card') AS card FROM tasks "
                                   "WHERE json_extract(spec,'$.pending_card') IS NOT NULL ORDER BY created_at"):
            card = json.loads(row["card"])
            self.link(card["conversation"], row["id"], card["answer_to"], card["ask"])
        # To samo dla zadań z rozmów z Codexem, które nie mają nawet zapisanego zamiaru.
        for row in self.store._all("""SELECT t.id, t.conversation_id FROM tasks t JOIN conversations c ON c.id=t.conversation_id
                WHERE c.module='codex' AND t.delivered=0 AND NOT EXISTS(
                  SELECT 1 FROM messages m WHERE m.kind='task' AND m.ref=t.id AND m.conversation_id=t.conversation_id)"""):
            self.link(row["conversation_id"], row["id"])

    def adopt(self, tid: str) -> str:
        """Rozmowa z Codexem, w której można omówić lub poprawić zadanie. Zadanie bez karty w tym oknie (od Claude,
        z głównego czatu, z formularza) dostaje osobną: historia głównej rozmowy nigdy tu nie przechodzi."""
        task = self.service.db.task(tid)
        if found := [c for c in self.cards(tid) if self.conversation(c["conversation_id"])]:
            return found[-1]["conversation_id"]
        spec = task["spec"]
        cid = self.store.create_conversation(spec.get("project"), cwd=spec.get("cwd") or "")["id"]
        self.service.db.update_task(tid, spec={**spec, "chat": cid})
        self.link(cid, tid)
        return cid

    # ---- kontekst dla Workera ------------------------------------------------------
    def brief(self, cid: str, before: str | None = None) -> str:
        """Rozmowa (ustalenia z Chat i wyniki wcześniejszych zadań) dla nowej sesji Workera. `before`: tylko to, co było
        przed tą wiadomością. Najnowsze idzie w całości; starsze, które się nie mieści, po jednym zdaniu."""
        store = self.store
        conv = store.conversation(cid)
        chain = store.thread(cid)
        if before:
            ids = [m["id"] for m in chain]
            chain = store.thread(cid, before)[:-1] if before not in ids else chain[:ids.index(before)]
        if conv["thread_of"]:
            chain = store.thread(conv["thread_of"], conv["anchor_id"]) + chain
        entries = []
        for m in chain:
            text = context.WORKER_MARK.sub("", m["text"]).strip()
            if m["kind"] == "task" and not text:
                task = self.service.db.task(m["ref"])
                text = f"Worker: {task['title']} — {tr(f'status.{task['status']}')}"
            if m["attachments"]:
                text += f" [załączniki: {', '.join(a['name'] for a in m['attachments'])}]"
            if text:
                speaker = "Użytkownik (zlecenie dla Workera)" if m["kind"] == "work" else "Użytkownik" if m["role"] == "user" else \
                    "Wynik Workera" if m["kind"] == "task" else "Codex"
                entries.append((speaker, text.strip()))
        full, used, room = [], 0, context.LIMIT - OLDER_LIMIT
        while entries:
            speaker, text = entries[-1]
            line = f"{speaker}: {context.clip(text, MESSAGE_LIMIT)}"
            if used + len(line) > (room if len(entries) > 1 else context.LIMIT):
                break
            entries.pop()
            full.insert(0, line)
            used += len(line) + 2
        older = [f"- {speaker}: {_line(text, 200)}" for speaker, text in entries]
        if older:
            full.insert(0, "Wcześniej w rozmowie (w skrócie):\n" + context.tail("\n".join(older), OLDER_LIMIT))
        return "\n\n".join(full)
