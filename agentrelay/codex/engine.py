"""Rozmowy z Codexem na tym samym silniku co Claude: warianty, wątki, kolejka, wtrącenia, czekanie na limit.

Różnice są tylko tam, gdzie wynikają z Codexa: sesje po jego stronie, sandbox bez poleceń w rozmowach i Prompt Workshop.
Historia jest osobna (`conversations.module='codex'`), a silnik widzi ją przez `Store.view`.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from .. import paths
from ..i18n import language, tr
from ..providers.base import Request, Turn
from ..services import dispatch, look
from ..services.engine import THREAD_NOTE, Engine
from . import context, memory, prompts
from .provider import CodexProvider, CodexRequest
from .runner import Policy

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)
CHAT_NOTE = ("Jesteś rozmówcą i konsultantem w nakładce na pulpicie. W tej rozmowie nie masz narzędzi: nie modyfikujesz plików, nie uruchamiasz "
             "poleceń i nie zaczynasz implementacji. "
             "Gotowe zlecenie dla Claude umieszczaj w bloku ```prompt … ```; jeśli samo zawiera bloki kodu, otwórz i zamknij je czterema apostrofami (````prompt).")
# Rozpoznanie intencji należy do modelu; aplikacja pokazuje tylko pytanie z przyciskami. Tylko tryb Chat.
WORKER_NOTE = ("Gdy ostatnia wiadomość użytkownika zleca wykonanie pracy, która wymaga plików, terminala, Gita, instalacji albo implementacji, "
               "odpowiedz najwyżej dwoma zdaniami, co zrobi Worker, i zakończ odpowiedź osobną, ostatnią linią <tryb_worker operacja=\"write\"/> "
               "(operacja: read, gdy wystarczy czytać pliki; test, gdy trzeba uruchamiać polecenia bez zmian w kodzie; write, gdy trzeba coś zmienić). "
               "Aplikacja sama zapyta wtedy użytkownika o przełączenie i przeniesie jego wiadomość, więc nie przepisuj jej i nie pytaj o to. "
               "Oceniaj zamiar, a nie słowa: pytania, wyjaśnienia, porady, omawianie kodu z rozmowy, pisanie promptu i wzmianki o takich operacjach "
               "nie są zleceniem i nie dostają znacznika.")
# Worker to tryb tej samej rozmowy: Chat widzi jego karty i sam może zaproponować następne zlecenie.
HISTORY_NOTE = ("Wiadomości zaczynające się od „**Worker:” to raporty z zadań wykonanych w tej rozmowie: korzystaj z nich, omawiając wyniki, "
                "i nie udawaj, że sam wykonałeś tę pracę. Poprawki, testy i dalsza praca po takim zadaniu to nowe zlecenie dla Workera.")
WORKSHOP_NOTE = (f"{CHAT_NOTE} Pracujesz w Prompt Workshop: razem z użytkownikiem dopracowujesz zlecenie dla Claude (asystenta, który wykona pracę). "
                 "Wykrywaj sprzeczności i brakujące informacje, oceniaj wykonalność, proponuj etapy i kryteria ukończenia, pilnuj, żeby kontekst był "
                 "zwięzły. Gdy przedstawiasz gotową lub poprawioną wersję zlecenia, umieść ją w całości w jednym bloku prompt. "
                 "Pytania i komentarze pisz poza blokiem.")
# Tryby, w których rozmowa odpowiada sama, i ich instrukcje. Worker nie odpowiada w rozmowie: zostawia w niej karty (work.py).
MODE_NOTES = {"chat": (CHAT_NOTE, WORKER_NOTE, HISTORY_NOTE), "workshop": (WORKSHOP_NOTE,)}
REFINE = {"improve": "Popraw poniższy prompt: doprecyzuj cele, usuń sprzeczności, dodaj brakujące kryteria ukończenia.",
          "shorten": "Skróć poniższy prompt bez utraty wymagań.",
          "expand": "Rozbuduj poniższy prompt: etapy, przypadki brzegowe, kryteria ukończenia."}
# Wątki Codexa to rozmowy, więc nie mają narzędzi: zlecanie im pracy na plikach byłoby atrapą.
DELEGATION_PROMPT = dispatch.PROMPT.replace(
    "Każde zadanie (praca na plikach, polecenia, szukanie, dłuższe opracowanie)", "Każde większe zadanie (dłuższe opracowanie, analiza, osobne zagadnienie)"
) + " Ani Ty, ani wątki nie macie tu dostępu do plików i poleceń: pracę na plikach zaproponuj w trybie Worker, zamiast zlecać ją wątkowi."


# Dopisek tylko w zapytaniu (nie w historii), gdy odpowiedź przerwano kolejną wiadomością.
FOLLOWUP_NOTE = ("[Użytkownik dopisał wiadomość, zanim poprzednia odpowiedź była gotowa, więc ją przerwano. Odpowiedz od nowa i w całości, "
                 "uwzględniając wszystkie jego wiadomości. Jeśli powstaje prompt, napisz go od początku jako jeden kompletny blok prompt: "
                 "uwagi wpleć w jego treść, nie doklejaj ich dosłownie i nie kontynuuj przerwanej wersji.]")
SUPERSEDED = "superseded"  # stop_reason odpowiedzi, z której zostały tylko gotowe wersje promptu
extract_prompt = prompts.last  # ostatni prompt z odpowiedzi trafia do edytora warsztatu


class CodexEngine(Engine):
    def __init__(self, service: CodexService):
        self.service = service
        app = service.app
        super().__init__(service.config, None, lambda name, payload: app.emit(name, payload, "codex"),
                         getattr(app, "grab_screen", None), loop=app.engine.loop)
        self.providers["codex"] = CodexProvider(self)
        # Wszystko poniżej zmienia tylko wątek pętli silnika.
        self.generating: dict[str, str] = {}  # rozmowa → odpowiedź, która właśnie powstaje
        self.written: dict[str, str] = {}  # odpowiedź → treść od modelu
        self.heard: dict[str, list[dict]] = {}  # odpowiedź → wiadomości wysłane w jej trakcie
        self.replacing: dict[str, list[dict]] = {}  # przerywana odpowiedź → wiadomości dla nowej generacji
        self.notes: dict[str, memory.Watcher] = {}  # odpowiedź → notatki pamięci wyjęte z jej treści

    @property
    def store(self):
        return self.service.app.store.view("codex")  # baza bywa otwierana na nowo (kopia, przeniesienie danych)

    @property
    def media(self):
        return self.service.app.media

    def attach_store(self) -> None:
        """Po otwarciu bazy: kolejki rozmów czekających na limit przeżywają zamknięcie."""
        queued = {w["conversation_id"]: w["queue"] for w in self.store.waits() if w["queue"]}
        with self._lock:
            self.queue.clear()
            self.queue.update(queued)

    def role_instructions(self, conv: dict) -> str:
        return ""

    def default_model(self, project_id: str | None = None) -> str:
        return self.config["codex.model"]

    def provider_id(self, model: str) -> str:
        return "codex"

    def delegation_prompt(self) -> str:
        return DELEGATION_PROMPT if language() == "pl" else DELEGATION_PROMPT.replace("„Wątek … skończył”", "„Thread … finished”")

    # ---- wysyłanie -------------------------------------------------------------
    def _check(self, attachments: list[str]) -> None:
        if any(self.store.attachment(a)["kind"] == "pdf" for a in attachments):
            raise ValueError(tr("codex.no_pdf"))

    def _start(self, cid: str, prepare):
        self.service.require_active()
        return super()._start(cid, prepare)

    def send(self, cid: str, text: str, attachments: list[str]) -> dict:
        self._check(attachments)
        reply = super().send(cid, text, attachments)
        self.emit("lists", {})
        return reply

    def edit(self, cid: str, mid: str, text: str, attachments: list[str]) -> dict:
        self._check(attachments)
        return super().edit(cid, mid, text, attachments)

    def enqueue(self, cid: str, text: str, attachments: list[str]) -> bool:
        """True: wiadomość przerwała generowanie promptu zamiast czekać w kolejce."""
        self._check(attachments)

        def put() -> bool:
            if (text.strip() or attachments) and self._redo(cid, text, attachments):
                return True
            Engine.enqueue(self, cid, text, attachments)
            if (mid := self.generating.get(cid)) and (queued := self.queued(cid)):
                self.heard.setdefault(mid, []).append({"queued": queued[-1]["id"], "text": text, "attachments": attachments})
            return False
        return self._on_loop(put)

    def interject(self, cid: str, text: str) -> bool:
        def put() -> bool:
            if text.strip() and self._redo(cid, text, []):
                return True
            if not Engine.interject(self, cid, text):
                return False
            if mid := self.generating.get(cid):
                self.heard.setdefault(mid, []).append({"text": text, "attachments": []})
            return True
        return self._on_loop(put)

    def stop(self, cid: str) -> None:
        def halt() -> None:
            self.rushed.discard(cid)
            said = self.replacing.pop(self.generating.get(cid, ""), None)
            if said is None:
                if task := self.tasks.get(cid):
                    task.cancel()
                return
            # Zatrzymanie w trakcie przerywania: nowej generacji nie będzie, a wiadomości czekają w kolejce.
            with self._lock:
                self.queue[cid] = [{"id": uuid.uuid4().hex, "text": i["text"], "attachments": i["attachments"]} for i in said] + self.queue.get(cid, [])
            self._queue_changed(cid)
        self.loop.call_soon_threadsafe(halt)

    # ---- wiadomość w trakcie generowania promptu -----------------------------------
    def _launch(self, cid: str, parent: str, mid: str, model: str, held: dict | None = None, auto: bool = False) -> None:
        self.written[mid] = self.store.message(mid)["text"] if held else ""
        self.generating[cid] = mid
        super()._launch(cid, parent, mid, model, held, auto)

    def stale(self, mid: str) -> bool:
        return mid in self.replacing

    # ---- pamięć wątku ------------------------------------------------------------
    def text_filter(self, mid: str) -> memory.Watcher:
        watcher = self.notes[mid] = memory.Watcher()
        return watcher

    def _save_notes(self, mid: str) -> None:
        watcher = self.notes.pop(mid, None)
        if not watcher or not watcher.ops:
            return
        reply = self.store.message(mid)
        if reply["status"] == "done" and not reply["error"]:  # urwana odpowiedź niczego nie ustala
            self.store.update_message(mid, memory={**(reply["memory"] or {}), "ops": watcher.ops})

    def forget_sent(self, mid: str) -> None:
        """Następna tura dostanie pełną pamięć."""
        reply = self.store.message(mid)
        self.store.update_message(mid, memory={**(reply["memory"] or {}), "sent": {}, "age": memory.FULL_EVERY})

    def wrote(self, cid: str, mid: str, part: str) -> None:
        self.written[mid] = self.written.get(mid, "") + part
        # Wiadomość sprzed bloku, który właśnie się zaczął, też go dotyczy.
        if self.heard.get(mid) and prompts.opened(self.written[mid]):
            self._restart(cid, mid, self._take_heard(cid, mid))

    def _redo(self, cid: str, text: str, attachments: list[str]) -> bool:
        """Przerywa generowanie promptu dla nowej wiadomości. False: to nie prompt, obowiązują zwykłe zasady."""
        mid = self.generating.get(cid)
        if mid is None:
            return False
        item = {"text": text, "attachments": attachments}
        if mid in self.replacing:
            self.replacing[mid].append(item)
            return True
        if self.store.conversation(cid)["mode"] != "workshop" and not prompts.opened(self.written.get(mid, "")):
            return False
        self._restart(cid, mid, [*self._take_heard(cid, mid), item])
        return True

    def _take_heard(self, cid: str, mid: str) -> list[dict]:
        """Wcześniejsze wiadomości z tej generacji; te z kolejki z niej znikają (cofniętych przez użytkownika nie bierzemy)."""
        taken, removed = [], False
        for item in self.heard.pop(mid, []):
            if "queued" in item:
                with self._lock:
                    queue = self.queue.get(cid, [])
                    found = next((q for q in queue if q["id"] == item["queued"]), None)
                    if not found:
                        continue
                    queue.remove(found)
                removed = True
            taken.append({"text": item["text"], "attachments": item["attachments"]})
        if removed:
            self._queue_changed(cid)
        return taken

    def _restart(self, cid: str, mid: str, said: list[dict]) -> None:
        if not said:
            return
        self.replacing[mid] = said

        def cancel() -> None:  # po kolejce pętli: świeżo zlecone zadanie mogło jeszcze nie powstać
            if self.generating.get(cid) == mid and (task := self.tasks.get(cid)):
                task.cancel()
        self.loop.call_soon(cancel)

    def _replace(self, cid: str, mid: str) -> bool:
        self.written.pop(mid, None)
        self.heard.pop(mid, None)
        said = self.replacing.pop(mid, None)
        if self.generating.get(cid) == mid:
            del self.generating[cid]
        if not said:
            return False
        store = self.store
        reply = store.message(mid)
        tasks = self.delegations.pop(mid, [])
        self.asked.discard(mid)
        complete = reply["status"] == "done" and not reply["error"]  # zdążyła się skończyć: zostaje w całości
        with self._posting:
            store.drop_wait(cid)
            parent = mid if complete else self._discard(cid, reply)
            for item in said:
                parent = store.add_message(cid, "user", item["text"], parent, item["attachments"])["id"]
            model = store.conversation(cid)["model"] or self.default_model()
            fresh = None if self.closing else store.add_message(cid, "assistant", parent_id=parent, status="streaming", model=model)
        with self._lock:
            self.inboxes.pop(cid, None)
            if not fresh:
                self._reserved.discard(cid)
        if fresh:  # bez zdarzenia „finished”: dla okien rozmowa jest cały czas zajęta
            self._launch(cid, parent, fresh["id"], model)
        if complete:
            self._delegate(cid, mid, tasks)
        self.emit("thread", {"conversation": cid})
        return True

    def _discard(self, cid: str, reply: dict) -> str:
        """Usuwa przerwaną odpowiedź, zostawiając z niej najwyżej gotowe bloki. Zwraca rodzica dla dalszych wiadomości."""
        store = self.store
        # Sesja Codexa pamięta przerwaną turę, więc następna musi ją rozgałęzić sprzed niej („=”), a nie wznowić.
        prior = next((m for m in reversed(store.thread(cid, reply["parent_id"])) if m["role"] == "assistant" and m["session"] and m["turn_id"]), None)
        if prior and not prior["session"].startswith("="):
            store.update_message(prior["id"], session="=" + prior["session"])
        if not (found := prompts.blocks(reply["text"])):
            store.delete_message(reply["id"])
            return reply["parent_id"]
        store.update_message(reply["id"], text="\n".join(reply["text"].split("\n")[:found[-1]["to"] + 1]), status="stopped",
                             stop_reason=SUPERSEDED, error=None, session=None, turn_id=None)
        if store.conversation(cid)["mode"] == "workshop":
            self._keep_prompt(cid, found[-1]["text"].strip())
        return reply["id"]

    def _keep_prompt(self, cid: str, prompt: str) -> None:
        """Gotowa wersja trafia do edytora warsztatu; poprzednia zawartość edytora zostaje w wersjach."""
        self.service.db.save_prompt(self.store.conversation(cid)["prompt"], cid)
        self.store.set_fields(cid, prompt=prompt)
        self.service.db.save_prompt(prompt, cid)
        self.emit("conversation", self.store.conversation(cid))

    def resume_now(self, cid: str) -> None:
        self.service.require_active()
        super().resume_now(cid)

    def wake(self) -> None:
        if self.service.active_module:  # wyłączony moduł czeka, niczego nie uruchamia
            super().wake()

    # ---- zapytanie ---------------------------------------------------------------
    def build_request(self, cid: str, leaf: str, model: str, effort: str | None = None, instructions: str | None = None) -> CodexRequest:
        store = self.store
        conv = store.conversation(cid)
        own = store.thread(cid, leaf)
        chain = own
        if conv["thread_of"]:
            chain = store.thread(conv["thread_of"], conv["anchor_id"]) + own
        chain = [{**m, "text": self.live.get(m["id"], m)["text"]} if m["status"] == "streaming" else m for m in chain]
        full_store = self.service.app.store
        scope = memory.scope_of(full_store, cid)
        # Po wyczyszczeniu pamięci nic sprzed niego nie wraca: ani sesja Codexa, ani zapis rozmowy.
        if cleared := memory.cleared_at(full_store, scope):
            last_user = next((m["created_at"] for m in reversed(chain) if m["role"] == "user"), 0)
            chain = [m for m in chain if m["created_at"] > min(cleared, last_user - 1e-6)]
        # Po przerwanej generacji bez odpowiedzi może zostać kilka wiadomości z rzędu: wszystkie są bieżącą turą.
        count = next((i for i, m in enumerate(reversed(chain)) if m["role"] != "user"), len(chain))
        current, before = chain[len(chain) - count:], chain[:len(chain) - count]
        # Tura w toku w innej rozmowie (główny czat pod wątkiem) nie może być punktem rozgałęzienia.
        at = next((i for i in reversed(range(len(before))) if before[i]["role"] == "assistant" and before[i]["session"] and before[i]["turn_id"]
                   and (before[i]["status"] != "streaming" or before[i]["conversation_id"] == cid)), None)
        turns = [Turn("user", m["text"], m["attachments"]) for m in current]
        if turns:
            if conv["thread_of"] and not any(m["role"] == "assistant" and m["stop_reason"] != SUPERSEDED for m in own):
                turns[0].text = f"{dispatch.task_note() if conv['task'] else THREAD_NOTE}\n\n{turns[0].text}"
            # Załączniki wiadomości, na które zostały tylko urwane odpowiedzi, sesja po rozgałęzieniu by zgubiła.
            lost = [a for i, m in enumerate(before[:-1]) if i > (-1 if at is None else at) and m["role"] == "user"
                    and before[i + 1]["stop_reason"] == SUPERSEDED for a in m["attachments"]]
            turns[0].attachments = lost + list(turns[0].attachments)
            if len(current) > 1 or (before and before[-1]["stop_reason"] == SUPERSEDED):
                turns[-1].text = f"{turns[-1].text}\n\n{FOLLOWUP_NOTE}"

        developer = list(MODE_NOTES.get(conv["mode"], MODE_NOTES["chat"]))
        developer.append(memory.RULES)
        files, folder = [], ""
        if conv["project_id"]:
            project = store.project(conv["project_id"])
            folder = project["folder"]
            if self.config["tasks.context"] == "project":
                developer += [context.clip(project["instructions"]),
                              project["context"] and f"Kontekst projektu „{project['name']}”:\n{context.clip(project['context'])}"]
                files = project["files"]
        developer.append(conv["params"].get("system", ""))
        if conv["project_id"]:
            developer.append(self.delegation_prompt())
        if self.may_look(model):
            developer.append(look.PROMPT)
        system = "\n\n".join(s.strip() for s in developer if s and s.strip())
        if effort is None:
            effort = self.effort_for(conv, model)
        folder = next((f for f in (conv["cwd"], folder, self.config["codex.workdir"]) if f and Path(f).is_dir()), "")
        cwd = folder or str(paths.private_dir(paths.cache_dir() / "codex-chat"))
        return CodexRequest(model=model, turns=turns, system=system, context_files=files, effort=effort, cid=cid,
                            policy=Policy("none", cwd, model, effort, system), prior=before[at] if at is not None else None,
                            history=before[at + 1:] if at is not None else before, earlier=before,
                            entries=memory.entries(full_store, scope, self.service.app.engine.active()))

    def prepare_request(self, request: Request, cid: str, mid: str) -> None:
        request.mid = mid
        request.policy.developer = request.system  # silnik mógł wyjąć prośbę o zrzut (wznowienie bez użytkownika)

    # ---- po odpowiedzi ---------------------------------------------------------
    def _release(self, cid: str, mid: str) -> None:
        try:
            self._save_notes(mid)
        except Exception:
            log.exception("Nie zapisano notatek pamięci")
        try:
            store = self.store
            reply, conv = store.message(mid), store.conversation(cid)
            if reply["status"] == "done" and conv["mode"] == "workshop" and (prompt := prompts.last(reply["text"])):
                self._keep_prompt(cid, prompt)
        except Exception:
            log.exception("Nie zapisano promptu z warsztatu")
        super()._release(cid, mid)
        try:
            self.service.work.flush(cid)  # zlecenia dane Workerowi w trakcie tej odpowiedzi
        except Exception:
            log.exception("Nie dopisano karty zadania")
        self.emit("lists", {})
