"""Zadania Workera w rozmowie. Rozmowa trwa dalej niż zadanie: każde zlecenie zostawia w niej kartę (wiadomość
`kind='task'`, `ref` = numer zadania), a po zakończeniu karta dostaje raport, który czytają Chat i następne zadania.

Stan zadania (etap, zgody, instrukcje) żyje wyłącznie w `codex_tasks`; tutaj nie jest kopiowany.
"""
from __future__ import annotations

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


def report(task: dict) -> str:
    """Treść karty po zakończeniu zadania; dopóki trwa, karta jest pusta."""
    if task["status"] in UNFINISHED:
        return ""
    result = task["result"] or {}
    parts = [f"**Worker: {task['title']}** — {tr(f'status.{task['status']}')}"]
    if task["error"]:
        parts.append(task["error"]["message"])
    parts += [result.get("summary", ""), context.clip(result.get("report", ""), MESSAGE_LIMIT)]
    failed = [f"`{_line(c['command'], 160)}` (exit {c['exit_code']})" for c in result.get("commands") or [] if c.get("exit_code")]
    for key, items in (("files", result.get("files_changed")), ("findings", result.get("findings")), ("tests", result.get("tests")),
                       ("errors", [*(result.get("errors") or []), *failed]), ("next_steps", result.get("next_steps")),
                       ("instructions", [i["text"] for i in task["instructions"] if i["status"] != "dropped"])):
        if items:
            parts.append(f"{tr(f'codex.work_{key}')}\n" + "\n".join(f"- {_line(str(i), 300)}" for i in items[:40]))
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
        return self.store._all("""SELECT m.id,m.conversation_id FROM messages m JOIN conversations c ON c.id=m.conversation_id
                                  WHERE m.kind='task' AND m.ref=? AND c.module='codex'""", tid)

    def link(self, cid: str, tid: str, answer_to: str | None = None) -> None:
        """Dopisuje zlecenie do rozmowy. `answer_to`: wiadomość z Chat, którą zadanie wykonuje (nie powtarzamy jej).
        W trakcie odpowiedzi czeka na jej koniec, żeby nie wejść w środek drzewa."""
        with self._lock:
            self._waiting.setdefault(cid, []).append((tid, answer_to))
        self.flush(cid)

    def flush(self, cid: str) -> None:
        with self._lock:
            if cid in self.service.engine.active():
                return
            items = self._waiting.pop(cid, [])
            if not items or not self.conversation(cid):
                return
            for tid, answer_to in items:
                if any(c["conversation_id"] == cid for c in self.cards(tid)):
                    continue  # to samo zlecenie drugi raz nie dopisuje drugiej karty
                self._add(cid, self.service.db.task(tid), answer_to)
        self.service.emit("thread", {"conversation": cid}, "codex")
        self.service.emit_lists()

    def _add(self, cid: str, task: dict, answer_to: str | None) -> None:
        store, spec = self.store, task["spec"]
        with store.tx():
            chain = store.thread(cid)
            leaf = chain[-1]["id"] if chain else None
            asked = next((m for m in reversed(chain) if m["role"] == "user"), None)
            if not (answer_to and asked and asked["id"] == answer_to and asked["text"].strip() == spec["goal"]):
                leaf = store.add_message(cid, "user", spec["goal"], leaf, spec.get("attachments") or [], kind="work")["id"]
            store.add_message(cid, "assistant", report(task), leaf, kind="task", ref=task["id"])

    def sync(self, tid: str) -> None:
        """Przepisuje raport na karty zadania (koniec, ponowienie, integracja zmian)."""
        task = self.service.db.task(tid)
        text = report(task)
        for card in self.cards(tid):
            if self.store.message(card["id"])["text"] != text:
                self.store.update_message(card["id"], text=text)
                self.service.emit("thread", {"conversation": card["conversation_id"]}, "codex")

    def recover(self) -> None:
        """Po zamknięciu aplikacji zadania w toku są nieudane: ich karty też mają to mówić."""
        rows = self.store._all("""SELECT DISTINCT m.ref FROM messages m JOIN codex_tasks t ON t.id=m.ref
                                  WHERE m.kind='task' AND m.text=''""")
        for row in rows:
            self.sync(row["ref"])

    def adopt(self, tid: str) -> str:
        """Rozmowa, w której można omówić lub poprawić zadanie. Zadanie spoza rozmów (od Claude, z formularza) dostaje nową."""
        task = self.service.db.task(tid)
        if found := self.cards(tid):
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
