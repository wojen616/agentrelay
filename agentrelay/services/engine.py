"""Silnik generowania: pętla asyncio we własnym wątku, więc interfejs nigdy nie czeka na sieć."""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import uuid
from contextlib import aclosing
from dataclasses import asdict, replace
from typing import Any, Callable

from ..codex import permissions
from ..config import Config
from ..core import context
from ..core.media import Media
from ..core.secrets import Vault
from ..core.store import Store
from ..i18n import tr
from ..providers.adapter import MODES, same_model
from ..providers.base import Provider, ProviderError, Request, Turn
from ..providers.claude_code import describe
from ..providers.registry import PROVIDERS, provider_for
from . import dispatch, look

log = logging.getLogger(__name__)
CONTINUE_PROMPT = "Kontynuuj swoją poprzednią odpowiedź dokładnie od miejsca, w którym się urwała. Nie powtarzaj wcześniejszej treści i nie dodawaj wstępu."
THREAD_NOTE = ("[To wątek poboczny otwarty z głównego czatu. Wcześniejsze tury to główny czat (tylko kontekst), a odpowiedzi "
               "w tym wątku do niego nie trafiają. Główny czat może w tym czasie pracować dalej, więc nie przejmuj jego zadań bez prośby. "
               f"{dispatch.WAIT_NOTE}]")
RESUME_PROMPT = ("[Aplikacja wznawia pracę przerwaną przez wyczerpany limit albo zamknięcie aplikacji. To, co zdążyłeś napisać, jest powyżej "
                 "i użytkownik to widzi, więc nie powtarzaj tego; dokończ zadanie.]")
RESUME_ACTIONS = ("Działania rozpoczęte przed przerwą (bez wyników; ostatnie mogło się nie dokończyć, a część mogła zostać odrzucona). Zanim "
                  "którekolwiek powtórzysz, sprawdź obecny stan plików, repozytorium i procesów:")
RESUME_TASKS = "Te wątki są już zapisane i powstaną same po tej odpowiedzi, nie zlecaj ich ponownie:"
ACTION = re.compile(r"^⚙ `(.*)`$", re.MULTILINE)  # wpisy dziennika działań w toku rozumowania
WAIT_POLL = 5.0  # krótkie drzemki i porównanie z zegarem: minutnik asyncio stoi, gdy urządzenie śpi
RESET_MARGIN = 15  # sekundy po zapowiedzianej godzinie odnowienia
UNKNOWN_RESET = 15 * 60
RETRIES = 8  # po wznowieniu: brak sieci po wybudzeniu i podobne
API_LIMIT_RETRIES = 5  # zapytanie większe niż limit na minutę nie przejdzie nigdy
CUT_OFF = ("max_tokens", "model_context_window_exceeded")  # odpowiedź urwana: wątek nie jest skończony
UI_INTERVAL = 0.04
SAVE_INTERVAL = 1.0


class Busy(RuntimeError):
    pass


async def to_the_end(fn: Callable, *args: Any) -> bool:
    """Wykonuje `fn` w wątku do końca także wtedy, gdy w tym czasie przyjdzie zatrzymanie. True: przyszło."""
    job = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    cancelled = False
    while not job.done():
        try:
            await asyncio.wait([job])
        except asyncio.CancelledError:
            cancelled = True
    job.result()
    return cancelled


def resume_prompt(thinking: str, tasks: list[tuple[str, str]]) -> str:
    parts = [RESUME_PROMPT]
    if actions := ACTION.findall(thinking):
        parts.append("\n".join([RESUME_ACTIONS, *(f"- {a}" for a in actions)]))
    if tasks:
        parts.append("\n".join([RESUME_TASKS, *(f"- {title}" for title, _ in tasks)]))
    return "\n\n".join(parts)


class Engine:
    def __init__(self, config: Config, vault: Vault, emit: Callable[[str, dict], None], grab: Callable[[], dict] | None = None,
                 loop: asyncio.AbstractEventLoop | None = None):
        """`loop`: pętla innego silnika; bez niej silnik ma własną we własnym wątku."""
        self.config, self.vault, self.emit, self.grab = config, vault, emit, grab
        self.store: Store
        self.media: Media
        self.providers: dict[str, Provider] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self._reserved: set[str] = set()
        self._lock = threading.Lock()
        self._syncing = threading.RLock()
        self.live: dict[str, dict[str, str]] = {}  # treść już wysłana do okien; baza bywa o sekundę starsza
        self.asks: dict[str, tuple[dict, asyncio.Future]] = {}  # rozmowy czekające na zgodę użytkownika
        # „Zezwalaj w tej rozmowie” dotyczy dostawcy i trybu, przy których zapadło; celowo nie przeżywa zamknięcia aplikacji.
        self.trusted: dict[str, tuple[str, str]] = {}  # rozmowa → (dostawca, tryb)
        self.scopes: dict[str, tuple[str, str]] = {}  # rozmowa → dostawca i tryb bieżącej odpowiedzi
        self.grants: dict[str, Callable[[], None]] = {}  # pytania, przy których „zawsze” znaczy coś węższego niż cała rozmowa
        self.limits: dict[str, str] = {}
        self.queue: dict[str, list[dict]] = {}  # wiadomości czekające na koniec odpowiedzi; żyją do zamknięcia aplikacji
        self.inboxes: dict[str, asyncio.Queue] = {}  # rozmowy, do których można się teraz wtrącić
        self.undelivered: dict[str, dict[str, str]] = {}  # wtrącenia jeszcze nieprzyjęte przez model
        # Wtrącenia, których model jeszcze nie uwzględnił: dopóki tu są, przycisk wtrącenia jest przyciskiem FORCE.
        self.interjected: dict[str, dict[str, dict]] = {}  # rozmowa → numer → {text, stage: sent|accepted|queued, forced}
        self.rushed: set[str] = set()  # zatrzymane przyciskiem FORCE: kolejka rusza od razu po zwolnieniu rozmowy
        self.delegations: dict[str, list[tuple[str, str]]] = {}  # zadania z odpowiedzi, jeszcze bez wątków
        self.asked: set[str] = set()  # odpowiedzi w wątkach, w których model sam powiedział, że czeka na użytkownika
        self.reports: dict[str, list[tuple[str, str, str]]] = {}  # (wątek, treść, rodzaj) czekające, aż główny czat skończy
        self._posting = threading.RLock()  # wynik wątku nie może wejść w środek rozpoczynanej tury
        self.levels: dict[str, str] = {}  # rozmowa → uprawnienia trwającej odpowiedzi, ustalone na jej starcie
        self.places: dict[str, tuple] = {}  # rozmowa → (projekt, jego folder) z początku trwającej odpowiedzi
        self.on_report_failed: Callable[[], None] | None = None  # raport został w kolejce: ktoś musi spróbować ponownie
        self.closing = False  # przerwanie przy zamykaniu to nie decyzja użytkownika
        self._watch: Any = None  # pilnowanie godzin wznowienia
        self.stages: dict[str, str] = {}  # co teraz robi każda odpowiedź (panel agentów)
        self.started: dict[str, float] = {}
        self.roles: Any = None  # `core.roles.Roles`: model i instrukcje konsultanta dla głównych rozmów
        self.external: Callable[[str], Provider] | None = None  # dostawcy spoza rejestru (Codex), z adaptera
        self.app_tools: Callable[[str, Callable], Any] | None = None  # (rozmowa, pytanie o zgodę) → serwer narzędzi aplikacji
        self.on_report: Callable[[str, str], None] | None = None  # wynik dopisano do rozmowy (w tej samej transakcji)
        self.on_idle: Callable[[str], None] | None = None  # rozmowa skończyła odpowiadać
        # (czat, rozmowa zlecająca, tytuł, treść) → True, gdy zlecenie przejął menedżer zadań
        self.task_dispatch: Callable[[str, dict, str, str, str | None], bool] | None = None
        self.worker_note: Callable[[str | None], str] | None = None  # projekt → dopisek o tym, kto przejmuje zlecenia
        self.app_state: Callable[[str], str] | None = None  # rozmowa → stan zadań dla dostawców bez narzędzi aplikacji
        self.reserved_by: Callable[[str], str] | None = None  # plik → tytuł zadania, które go zarezerwowało
        self.work: Any = None  # migawki plików wokół odpowiedzi z dostępem do nich: before(rozmowa, odpowiedź, folder), after(odpowiedź)
        self.loop = loop or asyncio.new_event_loop()
        self.thread = None if loop else threading.Thread(target=self._run, name="engine", daemon=True)
        if self.thread:
            self.thread.start()

    def bind(self, store: Store, media: Media) -> None:
        self.store, self.media = store, media
        # Wiadomości z kolejki rozmów czekających na limit przeżywają zamknięcie. Bazę czytamy przed wzięciem blokady.
        queued = {w["conversation_id"]: w["queue"] for w in store.waits() if w["queue"]}
        with self._lock:
            self.queue.update(queued)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def provider(self, pid: str) -> Provider:
        if pid not in self.providers and pid not in PROVIDERS and self.external:
            if not (found := self.external(pid)):
                raise ProviderError("unavailable", tr("provider.no_chat", provider=pid))
            self.providers[pid] = found
        if pid not in self.providers:
            self.providers[pid] = PROVIDERS[pid](self.config.__getitem__, lambda: self.vault.get(pid),
                                                 lambda a: self.media.b64(a), lambda a: self.media.read(a).decode("utf-8"))
        return self.providers[pid]

    # ---- to, czym różnią się silniki modułów ----------------------------------
    def default_model(self, project_id: str | None = None) -> str:
        return self.roles.consultant_model(project_id) if self.roles else self.config["claude.model"]

    def kept_access(self, previous: str, model: str, access: str) -> str:
        """Tryb rozmowy po zmianie modelu: gdy nowy dostawca mógłby przy nim więcej niż poprzedni, zostaje dawny poziom."""
        try:
            old, new = self.provider_id(previous), self.provider_id(model)
        except ValueError:
            return access
        if old == new:
            return access
        had = permissions.reach(old, access, self.config["tools.mode"])
        gets = permissions.reach(new, access, self.config["tools.mode"])
        return had if permissions.lower(had, gets) != gets else access

    def _hold_access(self, cid: str, model: str) -> None:
        """Model mógł się zmienić bez udziału rozmowy (role, domyślny): porównujemy z ostatnią odpowiedzią."""
        conv = self.store.conversation(cid)
        params = conv["params"]
        previous = self.last_model(cid)
        try:
            if not previous or params.get("access_for") == self.provider_id(model):
                return
        except ValueError:
            return
        access = self.kept_access(previous, model, params.get("access", ""))
        if access != params.get("access", ""):
            self.store.update_conversation(cid, {"params": {**params, "access": access}})
            self.emit("conversation", self.store.conversation(cid))

    def defaults(self) -> dict[str | None, str]:
        """Domyślny model konsultanta poza projektami i w każdym projekcie; "": nie ma kim rozmawiać."""
        found: dict[str | None, str] = {}
        for pid in (None, *(p["id"] for p in self.store.projects())):
            try:
                found[pid] = self.default_model(pid)
            except ValueError:
                found[pid] = ""
        return found

    def last_model(self, cid: str) -> str:
        # Także podczas migracji długich wątków nie wczytujemy treści i załączników.
        row = self.store._one("""WITH RECURSIVE branch(id, depth) AS (
            SELECT leaf_id, 0 FROM conversations WHERE id=?
            UNION ALL SELECT m.parent_id, depth+1 FROM messages m JOIN branch b ON b.id=m.id
            WHERE m.parent_id IS NOT NULL AND m.conversation_id=?)
            SELECT m.model FROM messages m JOIN branch b ON b.id=m.id WHERE m.conversation_id=?
            AND m.role='assistant' AND m.kind='normal' AND coalesce(m.model,'')!='' AND m.status!='streaming'
            ORDER BY b.depth LIMIT 1""", cid, cid, cid)
        return row["model"] if row else ""

    def sync_defaults(self, current: str | None = None) -> None:
        """Domyślny model zmienia się też bez udziału użytkownika (wykrycie dostawcy, logowanie, nowy plan). Porównujemy go
        z ostatnio widzianym i zachowujemy dostęp tak jak przy zmianie roli. Przed wykryciem stanu niczego nie zapisujemy."""
        if not self.roles or self.store.module != "claude":
            return
        own = self.roles.adapters["claude"] if "claude" in self.roles.adapters else None
        if own and not getattr(own, "checked", lambda: True)():
            return

        def usable(model: str) -> bool:  # „nie ma kim rozmawiać” nie zastępuje ostatniego działającego
            adapter = self.roles.adapters.for_model(model) if model else None
            return bool(adapter and adapter.status().ready)
        with self._syncing:
            seen = dict(self.config["session.defaults"])
            after = self.defaults()
            now = {pid or "": model for pid, model in after.items() if usable(model)}
            held = self.hold_defaults({pid or None: model for pid, model in seen.items()}, current,
                                      {pid: model for pid, model in after.items() if (pid or "") in seen and (pid or "") in now})
            if {**seen, **now} != seen:
                self.config.set("session.defaults", {**seen, **now})
            if held:
                self.config.set("session.held", {**self.config["session.held"], **held})
                self.emit("defaults", held)

    def hold_defaults(self, before: dict, current: str | None = None, after: dict | None = None) -> dict[str, str]:
        """Po zmianie ról lub modelu domyślnego: rozmowy bez własnego modelu nie dostają przy tym szerszego dostępu.
        Dotyczy jeszcze pustych i otwartej (`current`); pozostałe pilnuje `_hold_access` przy wysyłaniu. Zwraca tryb
        dla rozmów jeszcze niezapisanych: {projekt albo "": tryb}."""
        changed = {pid: model for pid, model in (self.defaults() if after is None else after).items()
                   if model and model != before.get(pid)}
        if not changed:
            return {}
        rows = self.store._all("SELECT id, project_id FROM conversations c WHERE module=? AND coalesce(model,'')='' AND (id=? OR "
                               "NOT EXISTS(SELECT 1 FROM messages m WHERE m.conversation_id=c.id AND m.role='assistant'))",
                               self.store.module, current or "")
        for row in rows:
            if model := changed.get(row["project_id"]):
                params = self.store.conversation(row["id"])["params"]
                previous = self.last_model(row["id"]) or before.get(row["project_id"]) or ""
                access = self.kept_access(previous, model, params.get("access", ""))
                if access != params.get("access", ""):
                    self.store.update_conversation(row["id"], {"params": {**params, "access": access}})
                    self.emit("conversation", self.store.conversation(row["id"]))
        held = {pid or "": self.kept_access(before.get(pid) or "", model, "") for pid, model in changed.items()}
        return {pid: access for pid, access in held.items() if access}

    def effort_for(self, conv: dict, model: str) -> str:
        """Rozmowa, potem rola w projekcie, rola ogólna, na końcu ustawienie dostawcy."""
        if "effort" in conv["params"]:
            return conv["params"]["effort"]
        if conv.get("default_effort") is not None:
            return conv["default_effort"]
        return self.default_effort(conv["project_id"], model)

    def default_effort(self, project_id: str | None, model: str) -> str:
        if self.roles:
            adapter = self.roles.adapters.for_model(model) if model else None
            entry = self.roles.entry("consultant", project_id, adapter.id if adapter else "")
            if entry["effort"] and (adapter or not entry["provider"]):
                return entry["effort"]
        return self.config["codex.effort" if self.store.module == "codex" or model.startswith("codex:") else "claude.effort"]

    def pin_conversation(self, conv: dict, fallback: str = "") -> dict:
        """Utrwala parametry rozmowy niezależnie od późniejszych zmian ról i listy modeli."""
        if conv["model"] and conv["default_effort"] is not None:
            return conv
        model = conv["model"] or self.last_model(conv["id"]) or fallback or self.default_model(conv["project_id"])
        if not model:
            return conv
        effort = self.default_effort(conv["project_id"], model)
        with self.store.tx() as con:
            con.execute("""UPDATE conversations SET model=coalesce(nullif(model,''),?),
                        default_effort=coalesce(default_effort,?) WHERE id=?""", (model, effort, conv["id"]))
        return self.store.conversation(conv["id"])

    def pin_history(self) -> None:
        """Migracja przy otwarciu bazy. Nie nadpisuje modelu rozmowy ani danych sesji."""
        defaults = self.config["session.defaults"] if self.store.module == "claude" else {}
        with self.store.tx():
            for row in self.store._all("SELECT id FROM conversations WHERE module=? AND default_effort IS NULL", self.store.module):
                conv = self.store.conversation(row["id"])
                previous = defaults.get(conv["project_id"] or "", "")
                if not (conv["model"] or previous or self.last_model(conv["id"])):
                    continue  # brak historii i wykrytych dostawców, ustalimy przy pierwszym wysłaniu
                self.pin_conversation(conv, previous)

    def role_instructions(self, conv: dict) -> str:
        if not self.roles or conv["thread_of"]:
            return ""
        return self.roles.entry("consultant", conv["project_id"])["instructions"]

    def place(self, cid: str) -> tuple[str | None, str]:
        """Gdzie pracuje ta rozmowa: projekt i jego folder."""
        project_id = self.store.conversation(cid)["project_id"]
        return project_id, self.store.project(project_id)["folder"] if project_id else ""

    def provider_id(self, model: str) -> str:
        return provider_for(model)

    def may_look(self, model: str) -> bool:
        """Czy model sam może poprosić o zrzut ekranu: zgoda jest osobna dla każdego dostawcy, a bez ustawienia jej nie ma."""
        if not self.grab:
            return False
        key = {"anthropic": "claude.can_look", "plan": "claude.can_look", "codex": "codex.can_look"}.get(self.provider_id(model))
        return bool(key and self.config[key])

    def delegation_prompt(self) -> str:
        return dispatch.prompt()

    def prepare_request(self, request: Request, cid: str, mid: str) -> None:
        """Ostatnie uzupełnienie zapytania, gdy znana jest już odpowiedź, którą ono tworzy."""

    def stale(self, mid: str) -> bool:
        """Czy tę odpowiedź zastępuje już nowa generacja; jej spóźnione zdarzenia są wtedy pomijane."""
        return False

    def text_filter(self, mid: str) -> Any:
        """Obiekt z `feed` i `rest`, który wyjmuje z treści odpowiedzi to, czego użytkownik nie ma widzieć."""
        return None

    def wrote(self, cid: str, mid: str, part: str) -> None:
        """Porcja treści napisana przez model (bez dopisków aplikacji)."""

    def _replace(self, cid: str, mid: str) -> bool:
        """Koniec przerwanej odpowiedzi, po której od razu rusza nowa; rozmowa zostaje zajęta."""
        return False

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _on_loop(self, fn):
        """Wykonuje `fn` w pętli silnika i zwraca wynik; tam zmienia się stan trwających odpowiedzi."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            return fn()

        async def call():
            return fn()
        return self.submit(call()).result(30)

    def active(self) -> list[str]:
        with self._lock:
            return list(self._reserved)

    # ---- operacje ------------------------------------------------------------
    def _reserve(self, cid: str) -> None:
        with self._lock:
            if cid in self._reserved:
                raise Busy(tr("engine.busy"))
            self._reserved.add(cid)

    def _launch(self, cid: str, parent: str, mid: str, model: str, held: dict | None = None, auto: bool = False) -> None:
        conv = self.store.conversation(cid)
        effort, instructions = self.effort_for(conv, model), self.role_instructions(conv)
        log.info("Start odpowiedzi %s: model=%s effort=%s", mid, model, effort)

        def launch() -> None:
            # Skrzynka powstaje razem z odpowiedzią: wtrącenie wysłane, zanim zapytanie jest gotowe, poczeka w niej, a nie w kolejce.
            if self.provider_id(model) in ("plan", "codex"):
                self.inboxes[cid] = asyncio.Queue()
            task = self.tasks[cid] = self.loop.create_task(self._generate(cid, parent, mid, model, effort, instructions, held, auto))
            task.add_done_callback(lambda _: self._release(cid, mid))
        self.loop.call_soon_threadsafe(launch)

    def _start(self, cid: str, prepare: Callable[[], str]) -> dict:
        """Rezerwuje rozmowę, zapisuje dane wejściowe i dopiero potem rusza z siecią."""
        self._reserve(cid)
        try:
            self.sync_defaults(cid)
            with self._posting:
                conv = self.pin_conversation(self.store.conversation(cid))
                model = conv["model"] or self.default_model(conv["project_id"])
                self.provider_id(model)  # nieznany lub niedostępny dostawca: błąd, zanim cokolwiek zapiszemy
                parent = prepare()
                self.store.drop_wait(cid)  # nowe polecenie użytkownika zastępuje czekającą pracę
                reply = self.store.add_message(cid, "assistant", parent_id=parent, status="streaming", model=model)
        except BaseException:
            with self._lock:
                self._reserved.discard(cid)
            raise
        self._launch(cid, parent, reply["id"], model)
        return reply

    def send(self, cid: str, text: str, attachments: list[str]) -> dict:
        if not text.strip() and not attachments:
            raise ValueError(tr("common.empty_message"))
        return self._start(cid, lambda: self.store.add_message(cid, "user", text, self.store.conversation(cid)["leaf_id"], attachments)["id"])

    def edit(self, cid: str, mid: str, text: str, attachments: list[str]) -> dict:
        original = self._own(cid, mid, "user")
        if not text.strip() and not attachments:
            raise ValueError(tr("common.empty_message"))
        return self._start(cid, lambda: self.store.add_message(cid, "user", text, original["parent_id"], attachments)["id"])

    def retry(self, cid: str, mid: str) -> dict:
        original = self._own(cid, mid, "assistant")
        if original["kind"] in ("report", "relay", "codex", "task"):
            raise ValueError(tr("engine.no_retry_report"))
        return self._start(cid, lambda: original["parent_id"])

    def resume(self, cid: str) -> dict:
        leaf = self.store.message(self.store.conversation(cid)["leaf_id"])
        if leaf["role"] != "assistant" or not leaf["text"].strip():
            raise ValueError(tr("engine.nothing_to_continue"))
        return self._start(cid, lambda: self.store.add_message(cid, "user", CONTINUE_PROMPT, leaf["id"], kind="continue")["id"])

    # ---- czekanie na odnowienie limitu ------------------------------------------
    def start_waiting(self) -> None:
        """Pilnuje godzin wznowienia, także tych sprzed ponownego uruchomienia."""
        async def watch() -> None:
            while True:
                try:
                    self.wake()
                except Exception:  # np. chwilowo zamknięta baza przy przywracaniu kopii
                    log.exception("Nie sprawdzono czekających zadań")
                await asyncio.sleep(WAIT_POLL)
        self._watch = self.submit(watch())

    def wake(self) -> None:
        if self.closing:
            return
        now = time.time()
        for w in self.store.waits():
            if w["resume_at"] is not None and w["resume_at"] <= now and w["conversation_id"] not in self.active():
                try:
                    self._resume_held(w["conversation_id"], auto=True)
                except Busy:
                    pass
                except Exception:
                    log.exception("Nie wznowiono czekającej pracy")
                    self.store.update_wait(w["conversation_id"], resume_at=None)
                    self.store.mark_error(w["conversation_id"])
                    self._wait_changed(w["conversation_id"])

    def waiting(self, cid: str) -> dict | None:
        """Stan czekania dla interfejsu; w trakcie wznowionej odpowiedzi go nie ma."""
        w = self.store.wait(cid)
        if not w or cid in self.active():
            return None
        return {"message": w["message_id"], "resume_at": w["resume_at"], "reason": w["reason"]}

    def resume_now(self, cid: str) -> None:
        if not self.store.wait(cid):
            raise ValueError(tr("engine.nothing_waiting"))
        self._resume_held(cid, auto=False)

    def cancel_wait(self, cid: str) -> None:
        """Koniec automatu; ręczne wznowienie zostaje."""
        self.store.update_wait(cid, resume_at=None)
        self.store.set_attention(cid, "")  # użytkownik zareagował
        self._wait_changed(cid)

    def drop_wait(self, cid: str) -> None:
        self.store.drop_wait(cid)
        self._wait_changed(cid)

    def _wait_changed(self, cid: str) -> None:
        self.emit("thread", {"conversation": cid})
        if parent := self.store.conversation(cid)["thread_of"]:
            self.emit("thread", {"conversation": parent})

    def _resume_held(self, cid: str, auto: bool) -> None:
        """Dopisuje ciąg dalszy do tej samej odpowiedzi, której zabrakło limitu."""
        self._reserve(cid)
        try:
            with self._posting:
                held = self.store.wait(cid)
                if not held:
                    raise ValueError(tr("engine.nothing_waiting"))
                reply = self.store.message(held["message_id"])
                # Model z przerwanej odpowiedzi: zmiana domyślnego nie może bez wiedzy użytkownika uruchomić płatnego API.
                model = reply["model"] or self.default_model(self.store.conversation(cid)["project_id"])
                held["attempts"] += 1  # przed startem: liczy się także próba przerwana awarią
                with self.store.tx():
                    self.store.update_wait(cid, attempts=held["attempts"])
                    self.store.update_message(reply["id"], status="streaming", error=None, stop_reason=None)
        except BaseException:
            with self._lock:
                self._reserved.discard(cid)
            raise
        self._launch(cid, reply["parent_id"], reply["id"], model, held, auto)

    def _hold(self, cid: str, mid: str, pid: str, result: dict, held: dict | None, tasks: list) -> None:
        """Po każdej odpowiedzi: czekać, spróbować później czy zapomnieć."""
        error = result.get("error") or {}
        attempts = held["attempts"] if held else 0
        now = time.time()
        resume_at = reason = None
        if result.get("status") == "error" and error.get("kind") == "rate_limit":
            if pid in ("plan", "codex"):
                if error.get("resets"):
                    reason, resume_at = "limit", max(error["resets"] + RESET_MARGIN, now + 60 * min(attempts, 30))
                else:
                    reason, resume_at = "unknown", now + UNKNOWN_RESET
            elif error.get("retry_after") and attempts < API_LIMIT_RETRIES:
                reason, resume_at = "limit", now + max(error["retry_after"], 5)
        elif held and result.get("status") == "error" and error.get("retryable") and attempts < RETRIES:
            reason, resume_at = "retry", now + min(30 * 2 ** attempts, 1800)
        if resume_at is not None:
            with self._lock:
                queue = list(self.queue.get(cid, []))
            self.store.save_wait(cid, mid, resume_at, reason, attempts, tasks, queue)
        elif held and not (self.closing and result.get("status") != "done"):
            self.store.drop_wait(cid)

    # ---- kolejka i wtrącenia ---------------------------------------------------
    def queued(self, cid: str) -> list[dict]:
        with self._lock:
            return [dict(i) for i in self.queue.get(cid, [])]

    def _queue_changed(self, cid: str) -> None:
        self.store.update_wait(cid, queue=self.queued(cid))  # bez czekania na limit nie ma czego zapisać
        self.emit("queue", {"conversation": cid, "items": self.queued(cid)})

    def enqueue(self, cid: str, text: str, attachments: list[str]) -> None:
        if not text.strip() and not attachments:
            raise ValueError(tr("common.empty_message"))
        with self._lock:
            self.queue.setdefault(cid, []).append({"id": uuid.uuid4().hex, "text": text, "attachments": attachments})
            idle = cid not in self._reserved
        self._queue_changed(cid)
        if idle:  # odpowiedź skończyła się, zanim wiadomość dotarła
            self.dispatch(cid)

    def dispatch(self, cid: str) -> None:
        """Wysyła pierwszą wiadomość z kolejki, jeśli rozmowa jest wolna."""
        with self._lock:
            if cid in self._reserved or not self.queue.get(cid):
                return
            item = self.queue[cid].pop(0)
        try:
            self.send(cid, item["text"], item["attachments"])
        except Exception:
            with self._lock:
                self.queue.setdefault(cid, []).insert(0, item)
            log.warning("Nie wysłano wiadomości z kolejki")
        self._queue_changed(cid)

    def unqueue(self, cid: str, item: str) -> dict | None:
        with self._lock:
            items = self.queue.get(cid, [])
            found = next((i for i in items if i["id"] == item), None)
            if found:
                items.remove(found)
        if found and self.interjected.get(cid, {}).pop(item, None):
            self._interjections_changed(cid)
        self._queue_changed(cid)
        return found

    # ---- wtrącenia i FORCE -------------------------------------------------------
    def interjections(self, cid: str) -> list[dict]:
        return [{"id": uid, **item} for uid, item in list(self.interjected.get(cid, {}).items())]

    def _interjections_changed(self, cid: str) -> None:
        self.emit("interject", {"conversation": cid, "items": self.interjections(cid)})

    def _remember(self, cid: str, uid: str, text: str, stage: str) -> None:
        self.interjected.setdefault(cid, {})[uid] = {"text": text, "stage": stage, "forced": False}
        self._interjections_changed(cid)

    def interject(self, cid: str, text: str) -> bool:
        """Podaje tekst modelowi w trakcie odpowiedzi. False: ta rozmowa niczego teraz nie generuje."""
        def put() -> bool:
            if not text.strip():
                return False
            uid = str(uuid.uuid4())
            if (inbox := self.inboxes.get(cid)) is not None:
                self.undelivered.setdefault(cid, {})[uid] = text
                inbox.put_nowait((uid, text))
                self._remember(cid, uid, text, "sent")
                return True
            if cid not in self._reserved:
                return False
            # Ta droga (płatne API) nie przyjmie niczego w trakcie: wiadomość czeka na koniec odpowiedzi albo na FORCE.
            with self._lock:
                self.queue.setdefault(cid, []).append({"id": uid, "text": text, "attachments": []})
            self._remember(cid, uid, text, "queued")
            self._queue_changed(cid)
            return True
        return self._on_loop(put)

    def force(self, cid: str) -> bool:
        """Przerywa bieżącą pracę, żeby model zajął się wtrąceniami od razu. Treści nie wysyła drugi raz."""
        def put() -> bool:
            waiting = self.interjected.get(cid, {})
            fresh = [uid for uid, item in waiting.items() if not item["forced"]]
            if not fresh or cid not in self._reserved:
                return False
            for uid in fresh:
                waiting[uid]["forced"] = True
            if (inbox := self.inboxes.get(cid)) is not None:
                inbox.put_nowait((None, None))  # po wtrąceniach, więc dostawca zobaczy je najpierw
            else:
                with self._lock:
                    queue = self.queue.get(cid, [])
                    queue.sort(key=lambda item: item["id"] not in waiting)
                self.rushed.add(cid)
                self._queue_changed(cid)
                if task := self.tasks.get(cid):
                    task.cancel()
            self._interjections_changed(cid)
            return True
        return self._on_loop(put)

    def _own(self, cid: str, mid: str, role: str) -> dict:
        m = self.store.message(mid)
        if m["conversation_id"] != cid or m["role"] != role or role == "assistant" and not m["parent_id"]:
            raise ValueError(tr("common.bad_message"))
        return m

    def stop(self, cid: str) -> None:
        def cancel() -> None:
            self.rushed.discard(cid)
            if task := self.tasks.get(cid):
                task.cancel()
        self.loop.call_soon_threadsafe(cancel)

    async def _approve(self, cid: str, mid: str, tool: str, args: dict, access: str = "") -> bool | str:
        if self.reserved_by and tool in ("Edit", "Write", "NotebookEdit"):
            if owner := self.reserved_by(str(args.get("file_path") or args.get("notebook_path") or "")):
                return f"Ten plik jest zarezerwowany przez działające zadanie Codexa „{owner}”. Poczekaj na jego wynik albo je anuluj."
        guarded = access == "test" and tool not in ("Read", "Glob", "Grep")
        scope = self.scopes.get(cid)
        # `tools.mode` to ustawienie narzędzi Claude; innemu dostawcy niczego nie zatwierdza.
        full = self.config["tools.mode"] == "full" and scope is not None and scope[0] == "plan"
        if not guarded and (full or scope is not None and self.trusted.get(cid) == scope):
            return True
        return await self._ask(cid, mid, tool, describe(tool, args))

    async def _ask(self, cid: str, mid: str, tool: str, detail: str, always: Callable[[], None] | None = None) -> bool:
        """Pytanie do użytkownika w rozmowie; nie podlega trybowi „bez pytania”.
        `always`: co zrobić po „zezwalaj zawsze” zamiast ufać całej rozmowie."""
        ask = {"conversation": cid, "message": mid, "id": uuid.uuid4().hex, "tool": tool, "detail": detail}
        future = self.loop.create_future()
        self.asks[cid] = ask, future
        if always:
            self.grants[ask["id"]] = always
        self.emit("ask", ask)
        try:
            return await future
        finally:
            self.asks.pop(cid, None)
            self.grants.pop(ask["id"], None)
            self.emit("ask", {"conversation": cid, "message": mid, "id": None})

    def pending(self, cid: str) -> dict | None:
        entry = self.asks.get(cid)
        return entry[0] if entry else None

    def answer(self, cid: str, ask: str, decision: str) -> None:
        """Odpowiedź dotyczy konkretnego pytania, więc spóźnione kliknięcie nie zatwierdzi następnego."""
        if decision not in ("allow", "always", "deny"):
            raise ValueError(tr("engine.unknown_decision"))

        def resolve() -> None:
            entry = self.asks.get(cid)
            if entry and entry[0]["id"] == ask and not entry[1].done():
                if decision == "always":
                    if grant := self.grants.get(ask):
                        grant()
                    elif scope := self.scopes.get(cid):
                        self.trusted[cid] = scope
                entry[1].set_result(decision != "deny")
        self.loop.call_soon_threadsafe(resolve)

    def stop_all(self, timeout: float = 5) -> None:
        async def wait() -> None:
            tasks = list(self.tasks.values())
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        try:
            self.submit(wait()).result(timeout)
        except Exception:
            log.warning("Nie wszystkie zadania zakończyły się na czas")

    def shutdown(self) -> None:
        if not self.thread:  # pożyczona pętla: zatrzymujemy tylko własną pracę
            if not self.closing:
                self.closing = True
                if self._watch:
                    self._watch.cancel()
                self.stop_all()
            return
        if not self.thread.is_alive():
            return
        self.closing = True
        if self._watch:
            self._watch.cancel()
        self.stop_all()
        for p in self.providers.values():
            try:
                self.submit(p.close()).result(2)
            except Exception:
                pass
        try:
            self.submit(self.loop.shutdown_asyncgens()).result(2)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)

    def _release(self, cid: str, mid: str) -> None:
        """Biegnie zawsze, także gdy zadanie anulowano, zanim zdążyło wystartować."""
        self.tasks.pop(cid, None)
        self.levels.pop(cid, None)
        self.live.pop(mid, None)
        self.stages.pop(cid, None)
        self.started.pop(cid, None)
        left = self.undelivered.pop(cid, {})
        if self.store.message(mid)["status"] == "streaming":  # zadanie nie zdążyło ruszyć
            self.store.update_message(mid, status="interrupted" if self.closing else "stopped")
            if not self.closing:
                self.store.drop_wait(cid)
        if self.interjected.pop(cid, None):
            self._interjections_changed(cid)
        rushed = cid in self.rushed
        self.rushed.discard(cid)
        if self._replace(cid, mid):
            return
        reply = self.store.message(mid)
        with self._lock:
            self.inboxes.pop(cid, None)
            # Nieprzyjęte wtrącenia wracają na początek kolejki, żeby nic nie przepadło.
            if left:
                self.queue[cid] = [{"id": uid, "text": t, "attachments": []} for uid, t in left.items()] + self.queue.get(cid, [])
        tasks = self.delegations.pop(mid, [])
        asked = mid in self.asked
        self.asked.discard(mid)
        try:  # jeszcze przy zajętej rozmowie, więc nowa wiadomość nie wejdzie między ocenę a zamknięcie wątku
            tasks = self._settle(cid, reply, tasks, asked)
        except Exception:
            log.exception("Nie oceniono stanu wątku")
        with self._lock:
            self._reserved.discard(cid)
        self.emit("generation", {"conversation": cid, "message": mid, "state": "finished"})
        if self.on_idle:
            try:
                self.on_idle(cid)  # karty zadań zleconych w trakcie tej odpowiedzi
            except Exception:
                log.exception("Nie dopisano kart zadań")
        if left:
            self._queue_changed(cid)
        if reply["status"] == "done" and not reply["error"]:  # po zatrzymaniu lub błędzie kolejka czeka na użytkownika
            self._delegate(cid, mid, tasks)
            self._report(cid, reply)
        self.places.pop(cid, None)
        self._post_reports(cid)
        if reply["status"] == "done" and not reply["error"] or rushed and not self.closing:
            self.dispatch(cid)

    # ---- zadania w wątkach -----------------------------------------------------
    def _settle(self, cid: str, reply: dict, tasks: list, asked: bool) -> list:
        """Po odpowiedzi w wątku: zamknąć go albo oznaczyć, że czeka na użytkownika. Zwraca zlecenia do wykonania."""
        conv = self.store.conversation(cid)
        if not conv["thread_of"]:
            if reply["status"] == "error" and (self.store.wait(cid) or {}).get("resume_at") is None:
                self.store.mark_error(cid)
            return tasks
        status, ok = reply["status"], reply["status"] == "done" and not reply["error"]
        # Ochrona przed pętlą: wątek zlecony z innego wątku nie zleci sam następnych, dopóki użytkownik czegoś w nim nie napisze.
        if ok and tasks and conv["task"] == 2 and self.store.user_turns(cid) <= 1:
            self.store.update_message(reply["id"], text=f"{reply['text']}\n\n> {tr('engine.relay_blocked')}".strip())
            tasks, asked = [], True
        mark = ""
        if ok:
            if reply["stop_reason"] in CUT_OFF:
                mark = "unfinished"
            elif asked or dispatch.asks(reply["text"]):
                mark = "question"
        elif status == "error":
            wait = self.store.wait(cid)
            mark = "limit" if wait and wait["resume_at"] is not None else "error"
        elif status == "interrupted":
            mark = "interrupted"
        elif status == "done":  # odmowa modelu
            mark = "error"
        if mark:
            self.store.set_attention(cid, mark)
        elif ok and not self.queued(cid):  # zatrzymanej przez użytkownika nie zamykamy
            self.store.set_done(cid, True)
        return tasks

    def _delegate(self, cid: str, mid: str, tasks: list[tuple[str, str]]) -> None:
        """Otwiera wątki w głównym czacie, także na zlecenie z wątku, i tam odnotowuje, skąd przyszły."""
        if not tasks:
            return
        conv = self.store.conversation(cid)
        chat = conv["thread_of"] or cid
        for title, body, *level in tasks[:dispatch.LIMIT]:
            try:
                title = title or tr("engine.task_title")
                limit = level[0] if level else None
                if self.task_dispatch and self.task_dispatch(chat, conv, title, body, limit):
                    continue
                anchor = self.store.conversation(chat)["leaf_id"] if conv["thread_of"] else mid
                thread = self.store.create_conversation(conv["project_id"], conv["model"], params=self._thread_params(conv, limit), thread_of=chat,
                                                        anchor_id=anchor, task=2 if conv["thread_of"] else 1)
                self.store.update_conversation(thread["id"], {"title": title})
                self.send(thread["id"], body, [])
                if conv["thread_of"]:
                    with self._posting:
                        note = tr("engine.relay", source=conv["title"] or tr("common.thread"), title=title)
                        self.reports.setdefault(chat, []).append((thread["id"], note, "relay"))
            except Exception:
                log.exception("Nie otwarto wątku z zadaniem")
        self._post_reports(chat)
        self.emit("thread", {"conversation": chat})

    def _thread_params(self, conv: dict, limit: str | None) -> dict:
        """Wątek otwarty przez konsultanta nie może więcej niż on na początku swojej odpowiedzi ani niż teraz."""
        params = conv["params"]
        if limit is None:
            return params
        try:
            provider = self.provider_id(conv["model"] or self.default_model(conv["project_id"]))
        except ValueError:
            return {**params, "access": "chat"}
        if not permissions.exceeds(permissions.reach(provider, params.get("access"), self.config["tools.mode"]), limit):
            return params
        return {**params, "access": limit, "access_for": provider}

    def _report(self, cid: str, reply: dict) -> None:
        """Pierwsza udana odpowiedź w zleconym wątku trafia skrótem do głównego czatu."""
        conv = self.store.conversation(cid)
        if not conv["task"] or self.store.reported(cid):
            return
        parent = conv["thread_of"]
        text = f"{tr('engine.report', title=conv['title'])}\n\n{dispatch.summary(reply['text'])}".strip()
        with self._posting:
            if all(r[0] != cid or r[2] != "report" for r in self.reports.get(parent, [])):
                self.reports.setdefault(parent, []).append((cid, text, "report"))
        self._post_reports(parent)

    def retry_reports(self) -> None:
        for cid in list(self.reports):
            self._post_reports(cid)

    def _post_reports(self, cid: str) -> None:
        with self._posting:
            if cid in self._reserved or not self.reports.get(cid):
                return
            try:
                self.store.conversation(cid)
            except KeyError:  # rozmowę usunięto
                self.reports.pop(cid)
                return
            posted = False
            for report in list(self.reports[cid]):
                thread, body, kind, *key = report  # `key`: ten sam raport nie powstanie drugi raz
                try:
                    with self.store.tx() as con:
                        new = not key or con.execute("INSERT OR IGNORE INTO deliveries(key,at) VALUES(?,?)", (key[0], time.time())).rowcount
                        if new:
                            self.store.add_message(cid, "assistant", body, self.store.conversation(cid)["leaf_id"], kind=kind, ref=thread)
                        if key:
                            con.execute("DELETE FROM outbox WHERE key=?", (key[0],))
                        if self.on_report:
                            self.on_report(thread, kind)
                except Exception:  # raport zostaje w kolejce; usuwamy go dopiero po zatwierdzonym zapisie
                    log.exception("Nie dopisano raportu do rozmowy")
                    if self.on_report_failed:
                        self.on_report_failed()
                    continue
                self.reports[cid].remove(report)
                posted = True
            if not self.reports[cid]:
                del self.reports[cid]
        if not posted:
            return
        self.emit("thread", {"conversation": cid})
        self.emit("lists", {})

    # ---- generowanie ---------------------------------------------------------
    def build_request(self, cid: str, leaf: str, model: str, effort: str | None = None, instructions: str | None = None) -> Request:
        conv = self.store.conversation(cid)
        params = conv["params"]
        system, files, folder = [self.config["claude.system"]], [], ""
        if conv["project_id"]:
            project = self.store.project(conv["project_id"])
            system += [project["instructions"], project["context"] and f"Kontekst projektu „{project['name']}”:\n{project['context']}"]
            files, folder = project["files"], project["folder"]
        system.append(params.get("system", ""))
        system.append(self.role_instructions(conv) if instructions is None else instructions)
        if conv["project_id"]:  # także w wątkach: ten sam początek zapytania trafia w pamięć podręczną
            system.append(self.delegation_prompt())
            system.append(self.worker_note(conv["project_id"]) if self.worker_note else "")
        if self.may_look(model):
            system.append(look.PROMPT)
        # Karta trwającego zadania nie ma jeszcze raportu, a pustej odpowiedzi modele nie przyjmują.
        turn = lambda m: Turn(m["role"], m["text"] or ("(zadanie w tle w toku)" if m["kind"] == "task" else ""), m["attachments"],
                              m["blocks"], m["prefix_hash"], m["model"])
        turns = [turn(m) for m in self.store.thread(cid, leaf)]
        if conv["thread_of"] and turns:
            base = []
            for m in self.store.thread(conv["thread_of"], conv["anchor_id"]):
                if m["status"] == "streaming":  # główny czat jeszcze pisze: bierzemy to, co już jest
                    m = {**m, "blocks": None, "text": self.live.get(m["id"], m)["text"] or "(odpowiedź w toku)"}
                base.append(turn(m))
            # Dopisek w treści, nie w instrukcji systemowej: początek zapytania zostaje ten sam co w głównym czacie i trafia w pamięć podręczną.
            turns[0].text = f"{dispatch.task_note() if conv['task'] else THREAD_NOTE}\n\n{turns[0].text}"
            turns = base + turns
        turns, _ = context.fit(turns, int(self.config["context.budget"]))
        return Request(model=model.partition(":")[2] if ":" in model else model, turns=turns, system="\n\n".join(s.strip() for s in system if s and s.strip()),
                       context_files=files, folder=folder, max_tokens=int(params.get("max_tokens") or self.config["claude.max_tokens"]),
                       effort=self.effort_for(conv, model) if effort is None else effort, show_thinking=self.config["claude.show_thinking"],
                       fallback=self.config["claude.fallback"], access=params.get("access") if params.get("access") in MODES else "")

    async def _snapshot(self, request: Request, pid: str, cid: str, mid: str) -> None:
        """Stan plików sprzed pracy; bez dostępu do plików nie ma czego porównywać."""
        provider = self.provider(pid)
        if not provider.tools(request):
            return
        try:  # przerwana migawka zostałaby niedomknięta, więc najpierw ją kończymy
            if await to_the_end(self.work.before, cid, mid, str(provider.folder(True, request.folder))):
                raise asyncio.CancelledError
        except ProviderError:
            pass  # brak folderu zgłosi sama odpowiedź
        except Exception:
            log.exception("Nie zrobiono migawki przed pracą")

    async def _generate(self, cid: str, parent: str, mid: str, model: str, effort: str, instructions: str,
                        held: dict | None = None, auto: bool = False) -> None:
        prior = self.store.message(mid) if held else {"text": "", "thinking": ""}
        text: list[str] = [prior["text"]] if prior["text"] else []
        thinking: list[str] = [prior["thinking"]] if prior["thinking"] else []
        gap = {"text": bool(text), "thinking": bool(thinking)}  # ciąg dalszy zaczyna nowy akapit
        pending = {"text": "", "thinking": ""}
        length = lambda part: len(part.encode("utf-16-le", "surrogatepass")) // 2
        sent = {"text": length(prior["text"]), "thinking": length(prior["thinking"])}  # pozycje w jednostkach UTF-16, jak długość napisu w JavaScript
        tasks = [tuple(t) for t in held["tasks"]] if held else []  # zlecenia sprzed przerwy
        pid, delegator = "", None
        level = next((t[2] for t in held["tasks"] if len(t) > 2), "") if held else ""
        tasks = [t[:2] for t in tasks]
        last_ui = last_save = time.monotonic()
        self.started[cid], self.stages[cid] = time.time(), "wait"
        self.emit("generation", {"conversation": cid, "message": mid, "state": "started"})

        def add(kind: str, part: str) -> None:
            if part:
                if gap[kind]:
                    gap[kind], part = False, "\n\n" + part.lstrip("\n")
                (text if kind == "text" else thinking).append(part)
                pending[kind] += part

        def flush() -> None:
            if pending["text"] or pending["thinking"]:
                self.live[mid] = {"text": "".join(text), "thinking": "".join(thinking)}
                self.emit("delta", {"conversation": cid, "message": mid, **pending, "at": dict(sent)})
                for k, part in pending.items():
                    sent[k] += length(part)
                pending.update(text="", thinking="")

        async def ticker() -> None:  # końcówka porcji nie może czekać na następny token
            while True:
                await asyncio.sleep(UI_INTERVAL * 2)
                flush()

        result: dict[str, Any] = {}
        tick = asyncio.create_task(ticker())
        try:
            pid = self.provider_id(model)
            if not self.store.conversation(cid)["params"].get("access"):
                self._hold_access(cid, model)
            if pid == "anthropic":
                await asyncio.to_thread(self.vault.get, pid)  # ewentualne okno odblokowania nie może wstrzymać pętli
            for attempt in range(2):
                # Gdy przed przerwą coś powstało, model dostaje to razem z listą działań; inaczej zwykłe ponowienie.
                resumed = bool(held) and bool(prior["text"] or ACTION.search(prior["thinking"]) or tasks)
                request = await asyncio.to_thread(self.build_request, cid, mid if resumed else parent, model, effort, instructions)
                if resumed:
                    request.turns.append(Turn("user", resume_prompt(prior["thinking"], tasks)))
                if auto:  # pod nieobecność użytkownika nie robimy zrzutów jego ekranu
                    request.system = request.system.replace(look.PROMPT, "").strip()
                scope = self.scopes[cid] = (pid, request.access or f"auto:{self.config['tools.mode']}")
                if self.trusted.get(cid, scope) != scope:  # inny wykonawca albo tryb: dawna zgoda przepada
                    del self.trusted[cid]
                reached = permissions.reach(pid, request.access, self.config["tools.mode"])
                level = permissions.lower(level, reached) if level else reached  # ponowienie i wznowienie niczego nie poszerzają
                self.levels[cid] = level
                self.places.setdefault(cid, self.place(cid))
                request.approve = lambda tool, args, access=request.access: self._approve(cid, mid, tool, args, access)
                if pid == "plan" and self.app_tools:
                    request.mcp = self.app_tools(cid, lambda tool, detail, always=None: self._ask(cid, mid, tool, detail, always))
                if not request.mcp and self.app_state and request.turns and (state := self.app_state(cid)):
                    last = request.turns[-1]  # w bieżącej wiadomości, nie w instrukcjach: początek zapytania zostaje w pamięci podręcznej
                    if state not in last.text:
                        request.turns[-1] = replace(last, text=f"{state}\n\n{last.text}", blocks=None, prefix_hash=None)
                if pid in ("plan", "codex"):  # tym drogom można się wtrącić w trakcie odpowiedzi
                    if attempt or cid not in self.inboxes:  # po ponowieniu z powodu zrzutu ekranu: nowy program nie zna wtrąceń
                        self.inboxes[cid] = asyncio.Queue()
                        for uid, item in self.interjected.get(cid, {}).items():
                            self.inboxes[cid].put_nowait((uid, item["text"]))
                    request.inbox = self.inboxes[cid]
                # Znacznik wyłapujemy także za drugim razem, żeby nigdy nie trafił do rozmowy.
                watcher = look.Watcher() if look.PROMPT in request.system else None
                delegating, in_thread = self.delegation_prompt() in request.system, bool(self.store.conversation(cid)["thread_of"])
                delegator = dispatch.Watcher(delegating, waiting=in_thread) if delegating or in_thread else None
                first = delegator.feed if delegator else lambda part: part
                sieve = self.text_filter(mid)
                shown = (lambda part: sieve.feed(first(part))) if sieve else first
                self.prepare_request(request, cid, mid)
                if pid in ("plan", "codex") and self.work:
                    await self._snapshot(request, pid, cid, mid)
                async with aclosing(self.provider(pid).stream(request)) as events:
                    async for event in events:
                        if self.stale(mid):  # także zdarzenia końcowe: nic ze starej generacji nie może się już zapisać
                            continue
                        if event.type in ("text", "thinking"):
                            if event.type == "text":
                                part = shown(watcher.feed(event.text) if watcher else event.text)
                                add("text", part)
                                self.wrote(cid, mid, part)
                            else:
                                add("thinking", event.text)
                            if watcher and watcher.found:
                                break
                            now = time.monotonic()
                            if now - last_ui >= UI_INTERVAL:
                                flush()
                                last_ui = now
                            if now - last_save >= SAVE_INTERVAL:  # przywracanie po awarii
                                self.store.update_message(mid, text="".join(text), thinking="".join(thinking))
                                last_save = now
                        elif event.type == "injected":
                            if said := self.undelivered.get(cid, {}).pop(event.text, None):
                                quoted = said.strip().replace("\n", "\n> ")
                                add("text", f"\n\n> {tr('engine.interjection')} {quoted}\n\n")
                                flush()
                            if item := self.interjected.get(cid, {}).get(event.text):
                                item["stage"] = "accepted"
                                self._interjections_changed(cid)
                        elif event.type == "considered":  # model odpowiada już z tym wtrąceniem w kontekście
                            if self.interjected.get(cid, {}).pop(event.text, None):
                                self._interjections_changed(cid)
                        elif event.type == "start":
                            result["prefix_hash"] = event.data["prefix_hash"]
                            if event.data["limits"]:
                                self.limits = {**self.limits, **event.data["limits"]}
                                self.emit("limits", self.limits)
                        elif event.type == "limits":
                            self.limits = {**self.limits, **event.data}
                            self.emit("limits", self.limits)
                        elif event.type == "tool":  # dziennik działań trafia do toku rozumowania, nie do treści odpowiedzi
                            add("thinking", f"\n\n⚙ `{event.text}`\n\n")
                            flush()
                            # Od razu na dysk: po nagłym wyłączeniu wznowienie musi wiedzieć, co już ruszyło.
                            self.store.update_message(mid, text="".join(text), thinking="".join(thinking))
                            self.stages[cid] = f"tool:{event.text}"
                            self.emit("phase", {"conversation": cid, "message": mid, "text": f"tool:{event.text}"})
                        elif event.type in ("phase", "notice"):
                            if event.type == "phase":
                                self.stages[cid] = event.text
                            self.emit(event.type, {"conversation": cid, "message": mid, "text": event.text})
                        elif event.type == "final":
                            d = event.data
                            if d["model"] and not same_model(model, d["model"]):
                                log.info("Odpowiedź %s: żądany model=%s, zgłoszony=%s", mid, model, d["model"])
                                self.emit("notice", {"conversation": cid, "message": mid,
                                                     "text": tr("roles.actual", requested=model or tr("roles.model_default"), actual=d["model"])})
                            result.update(status="done", blocks=d["blocks"], stop_reason=d["stop_reason"], model=d["model"], usage=d["usage"])
                            if d["stop_reason"] == "refusal":
                                result["error"] = {"kind": "refusal", "retryable": False, "message": tr("engine.refusal")}
                if watcher:
                    add("text", shown(watcher.rest()))
                if delegator:
                    add("text", sieve.feed(delegator.rest()) if sieve else delegator.rest())
                if sieve:
                    add("text", sieve.rest())
                if not watcher or not watcher.found:
                    if delegator and delegator.waiting:
                        self.asked.add(mid)
                    if found := tasks + (delegator.tasks if delegator else []):
                        self.delegations[mid] = [(*t[:2], level) for t in found]
                        if not "".join(text).strip():
                            add("text", tr("engine.delegating"))
                    break
                if attempt or self.store.message(parent)["kind"] != "normal":
                    raise ProviderError("request", tr("engine.shot_unread"), retryable=True)
                flush()
                self.emit("phase", {"conversation": cid, "message": mid, "text": "look"})
                if not self.may_look(model):  # zgodę można było cofnąć w trakcie odpowiedzi
                    raise ProviderError("screen", tr("engine.shot_denied"))
                try:
                    shot = await asyncio.to_thread(self.grab)
                except Exception as exc:
                    log.warning("Zrzut dla modelu nieudany: %s", type(exc).__name__)
                    raise ProviderError("screen", tr("engine.shot_failed"), retryable=True) from None
                self.store.attach(parent, shot["id"])
                self.emit("thread", {"conversation": cid})
                self.emit("phase", {"conversation": cid, "message": mid, "text": "wait"})
                for part, key in ((text, "text"), (thinking, "thinking")):
                    if part:
                        add(key, "\n\n")
        except asyncio.CancelledError:
            result = {"status": "stopped"}
        except ProviderError as exc:
            log.warning("Generowanie nieudane: %s (request-id %s)", exc.info["kind"], exc.info["request_id"])
            result = {"status": "error", "error": exc.info}
        except Exception as exc:
            log.exception("Błąd silnika") if not isinstance(exc, (KeyError, OSError)) else log.error("Błąd danych: %s", type(exc).__name__)
            message = tr("engine.attachment_unreadable") if isinstance(exc, OSError) else tr("common.internal_error")
            result = {"status": "error", "error": {"kind": "internal", "message": message, "retryable": True}}
        finally:
            tick.cancel()
            flush()
            if pid in ("plan", "codex") and self.work and not self.closing:  # przed zapisaniem stanu: przycisk review pojawia się przy gotowej migawce
                try:
                    await to_the_end(self.work.after, mid)
                except Exception:
                    log.exception("Nie zrobiono migawki po pracy")
            if "status" not in result or self.closing and result["status"] == "stopped":
                result["status"] = "interrupted"
            if held and prior["text"] and result["status"] == "done":
                result.update(blocks=None, prefix_hash=None)  # bloki mają tylko ciąg dalszy; historia bierze pełny tekst
            try:
                with self.store.tx():  # stan odpowiedzi i czekanie zapisują się razem
                    self.store.update_message(mid, text="".join(text), thinking="".join(thinking), **result)
                    self._hold(cid, mid, pid, result, held, [(*t, level) for t in tasks + (delegator.tasks if delegator else [])])
            except Exception:
                log.exception("Nie zapisano końcowego stanu odpowiedzi")

    def fetch_models(self) -> list[dict]:
        return [asdict(m) for m in self.submit(self.provider("anthropic").models()).result(60)]
