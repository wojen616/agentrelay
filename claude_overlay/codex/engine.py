"""Rozmowy z Codexem na tym samym silniku co Claude: warianty, wątki, kolejka, wtrącenia, czekanie na limit.

Różnice są tylko tam, gdzie wynikają z Codexa: sesje po jego stronie, sandbox bez poleceń w rozmowach i Prompt Workshop.
Historia jest osobna (`conversations.module='codex'`), a silnik widzi ją przez `Store.view`.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from .. import paths
from ..i18n import language, tr
from ..providers.base import Request, Turn
from ..services import dispatch, look
from ..services.engine import THREAD_NOTE, Engine
from . import context
from .provider import CodexProvider, CodexRequest
from .runner import Policy

if TYPE_CHECKING:
    from .service import CodexService

log = logging.getLogger(__name__)
CHAT_NOTE = ("Jesteś rozmówcą i konsultantem w nakładce na pulpicie. W tej rozmowie nie masz narzędzi: nie modyfikujesz plików, nie uruchamiasz "
             "poleceń i nie zaczynasz implementacji. Jeśli użytkownik chce pracy na plikach, zaproponuj tryb Worker albo przekazanie zadania Claude.")
WORKSHOP_NOTE = (f"{CHAT_NOTE} Pracujesz w Prompt Workshop: razem z użytkownikiem dopracowujesz zlecenie dla Claude (asystenta, który wykona pracę). "
                 "Wykrywaj sprzeczności i brakujące informacje, oceniaj wykonalność, proponuj etapy i kryteria ukończenia, pilnuj, żeby kontekst był "
                 "zwięzły. Gdy przedstawiasz gotową lub poprawioną wersję zlecenia, umieść ją w całości w bloku ```prompt … ``` (dokładnie jednym). "
                 "Pytania i komentarze pisz poza blokiem.")
REFINE = {"improve": "Popraw poniższy prompt: doprecyzuj cele, usuń sprzeczności, dodaj brakujące kryteria ukończenia.",
          "shorten": "Skróć poniższy prompt bez utraty wymagań.",
          "expand": "Rozbuduj poniższy prompt: etapy, przypadki brzegowe, kryteria ukończenia."}
PROMPT_BLOCK = re.compile(r"^(`{3,})prompt[^\n]*\n(.*)\n\1[ \t]*$", re.MULTILINE | re.DOTALL)
# Wątki Codexa to rozmowy, więc nie mają narzędzi: zlecanie im pracy na plikach byłoby atrapą.
DELEGATION_PROMPT = dispatch.PROMPT.replace(
    "Każde zadanie (praca na plikach, polecenia, szukanie, dłuższe opracowanie)", "Każde większe zadanie (dłuższe opracowanie, analiza, osobne zagadnienie)"
) + " Ani Ty, ani wątki nie macie tu dostępu do plików i poleceń: pracę na plikach zaproponuj w trybie Worker, zamiast zlecać ją wątkowi."


def extract_prompt(text: str) -> str:
    """Ostatni blok ```prompt z odpowiedzi; czterema apostrofami model może objąć prompt z kodem w środku."""
    found = list(PROMPT_BLOCK.finditer(text))
    return found[-1][2].strip() if found else ""


class CodexEngine(Engine):
    def __init__(self, service: CodexService):
        self.service = service
        app = service.app
        super().__init__(service.config, None, lambda name, payload: app.emit(name, payload, "codex"),
                         getattr(app, "grab_screen", None), loop=app.engine.loop)
        self.providers["codex"] = CodexProvider(self)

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

    def default_model(self) -> str:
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

    def enqueue(self, cid: str, text: str, attachments: list[str]) -> None:
        self._check(attachments)
        super().enqueue(cid, text, attachments)

    def resume_now(self, cid: str) -> None:
        self.service.require_active()
        super().resume_now(cid)

    def wake(self) -> None:
        if self.service.active_module:  # wyłączony moduł czeka, niczego nie uruchamia
            super().wake()

    # ---- zapytanie ---------------------------------------------------------------
    def build_request(self, cid: str, leaf: str, model: str) -> CodexRequest:
        store = self.store
        conv = store.conversation(cid)
        own = store.thread(cid, leaf)
        chain = own
        if conv["thread_of"]:
            chain = store.thread(conv["thread_of"], conv["anchor_id"]) + own
        chain = [{**m, "text": self.live.get(m["id"], m)["text"]} if m["status"] == "streaming" else m for m in chain]
        current = chain[-1] if chain and chain[-1]["role"] == "user" else None
        before = chain[:-1] if current else chain
        # Tura w toku w innej rozmowie (główny czat pod wątkiem) nie może być punktem rozgałęzienia.
        at = next((i for i in reversed(range(len(before))) if before[i]["role"] == "assistant" and before[i]["session"] and before[i]["turn_id"]
                   and (before[i]["status"] != "streaming" or before[i]["conversation_id"] == cid)), None)
        turns = []
        if current:
            text = current["text"]
            if conv["thread_of"] and sum(m["role"] == "user" for m in own) == 1:
                text = f"{dispatch.task_note() if conv['task'] else THREAD_NOTE}\n\n{text}"
            turns.append(Turn("user", text, current["attachments"]))

        developer = [WORKSHOP_NOTE if conv["mode"] == "workshop" else CHAT_NOTE]
        files, folder = [], ""
        if conv["project_id"]:
            project = store.project(conv["project_id"])
            folder = project["folder"]
            if self.config["codex.context"] == "project":
                developer += [context.clip(project["instructions"]),
                              project["context"] and f"Kontekst projektu „{project['name']}”:\n{context.clip(project['context'])}"]
                files = project["files"]
        developer.append(conv["params"].get("system", ""))
        if conv["project_id"]:
            developer.append(self.delegation_prompt())
        if self.grab and self.config["codex.can_look"]:
            developer.append(look.PROMPT)
        system = "\n\n".join(s.strip() for s in developer if s and s.strip())
        effort = conv["params"].get("effort") or self.config["codex.effort"]
        folder = next((f for f in (conv["cwd"], folder, self.config["codex.workdir"]) if f and Path(f).is_dir()), "")
        cwd = folder or str(paths.private_dir(paths.cache_dir() / "codex-chat"))
        return CodexRequest(model=model, turns=turns, system=system, context_files=files, effort=effort, cid=cid,
                            policy=Policy("none", cwd, model, effort, system), prior=before[at] if at is not None else None,
                            history=before[at + 1:] if at is not None else before, earlier=before)

    def prepare_request(self, request: Request, cid: str, mid: str) -> None:
        request.mid = mid
        request.policy.developer = request.system  # silnik mógł wyjąć prośbę o zrzut (wznowienie bez użytkownika)

    # ---- po odpowiedzi ---------------------------------------------------------
    def _release(self, cid: str, mid: str) -> None:
        try:
            store = self.store
            reply, conv = store.message(mid), store.conversation(cid)
            if reply["status"] == "done" and conv["mode"] == "workshop" and (prompt := extract_prompt(reply["text"])):
                self.service.db.save_prompt(conv["prompt"], cid)
                store.set_fields(cid, prompt=prompt)
                self.service.db.save_prompt(prompt, cid)
                self.emit("conversation", store.conversation(cid))
        except Exception:
            log.exception("Nie zapisano promptu z warsztatu")
        super()._release(cid, mid)
        self.emit("lists", {})
