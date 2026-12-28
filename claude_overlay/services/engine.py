"""Silnik generowania: pętla asyncio we własnym wątku, więc interfejs nigdy nie czeka na sieć."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from contextlib import aclosing
from dataclasses import asdict
from typing import Any, Callable

from ..config import Config
from ..core.media import Media
from ..core.secrets import Vault
from ..core.store import Store
from ..providers.base import Provider, ProviderError, Request, Turn
from ..providers.claude_code import describe
from ..providers.registry import PROVIDERS, provider_for
from . import dispatch, look

log = logging.getLogger(__name__)
CONTINUE_PROMPT = "Kontynuuj swoją poprzednią odpowiedź dokładnie od miejsca, w którym się urwała. Nie powtarzaj wcześniejszej treści i nie dodawaj wstępu."
THREAD_NOTE = ("[To wątek poboczny otwarty z głównego czatu. Wcześniejsze tury to główny czat (tylko kontekst), a odpowiedzi "
               "w tym wątku do niego nie trafiają. Główny czat może w tym czasie pracować dalej, więc nie przejmuj jego zadań bez prośby.]")
UI_INTERVAL = 0.04
SAVE_INTERVAL = 1.0


class Busy(RuntimeError):
    pass


class Engine:
    def __init__(self, config: Config, vault: Vault, emit: Callable[[str, dict], None], grab: Callable[[], dict] | None = None):
        self.config, self.vault, self.emit, self.grab = config, vault, emit, grab
        self.store: Store
        self.media: Media
        self.providers: dict[str, Provider] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self._reserved: set[str] = set()
        self._lock = threading.Lock()
        self.live: dict[str, dict[str, str]] = {}  # treść już wysłana do okien; baza bywa o sekundę starsza
        self.asks: dict[str, tuple[dict, asyncio.Future]] = {}  # rozmowy czekające na zgodę użytkownika
        self.trusted: set[str] = set()  # „zezwalaj w tej rozmowie”; celowo nie przeżywa zamknięcia aplikacji
        self.limits: dict[str, str] = {}
        self.queue: dict[str, list[dict]] = {}  # wiadomości czekające na koniec odpowiedzi; żyją do zamknięcia aplikacji
        self.inboxes: dict[str, asyncio.Queue] = {}  # rozmowy, do których można się teraz wtrącić
        self.undelivered: dict[str, dict[str, str]] = {}  # wtrącenia jeszcze nieprzyjęte przez model
        self.delegations: dict[str, list[tuple[str, str]]] = {}  # zadania z odpowiedzi, jeszcze bez wątków
        self.reports: dict[str, list[tuple[str, str]]] = {}  # wyniki wątków czekające, aż główny czat skończy
        self._posting = threading.RLock()  # wynik wątku nie może wejść w środek rozpoczynanej tury
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="engine", daemon=True)
        self.thread.start()

    def bind(self, store: Store, media: Media) -> None:
        self.store, self.media = store, media

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def provider(self, pid: str) -> Provider:
        if pid not in self.providers:
            self.providers[pid] = PROVIDERS[pid](self.config.__getitem__, lambda: self.vault.get(pid),
                                                 lambda a: self.media.b64(a), lambda a: self.media.read(a).decode("utf-8"))
        return self.providers[pid]

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def active(self) -> list[str]:
        with self._lock:
            return list(self._reserved)

    # ---- operacje ------------------------------------------------------------
    def _reserve(self, cid: str) -> None:
        with self._lock:
            if cid in self._reserved:
                raise Busy("W tej rozmowie trwa już generowanie odpowiedzi")
            self._reserved.add(cid)

    def _start(self, cid: str, prepare: Callable[[], str]) -> dict:
        """Rezerwuje rozmowę, zapisuje dane wejściowe i dopiero potem rusza z siecią."""
        self._reserve(cid)
        try:
            with self._posting:
                parent = prepare()
                conv = self.store.conversation(cid)
                model = conv["model"] or self.config["claude.model"]
                reply = self.store.add_message(cid, "assistant", parent_id=parent, status="streaming", model=model)
        except BaseException:
            with self._lock:
                self._reserved.discard(cid)
            raise

        def launch() -> None:
            task = self.tasks[cid] = self.loop.create_task(self._generate(cid, parent, reply["id"], model))
            task.add_done_callback(lambda _: self._release(cid, reply["id"]))
        self.loop.call_soon_threadsafe(launch)
        return reply

    def send(self, cid: str, text: str, attachments: list[str]) -> dict:
        if not text.strip() and not attachments:
            raise ValueError("Wiadomość jest pusta")
        return self._start(cid, lambda: self.store.add_message(cid, "user", text, self.store.conversation(cid)["leaf_id"], attachments)["id"])

    def edit(self, cid: str, mid: str, text: str, attachments: list[str]) -> dict:
        original = self._own(cid, mid, "user")
        if not text.strip() and not attachments:
            raise ValueError("Wiadomość jest pusta")
        return self._start(cid, lambda: self.store.add_message(cid, "user", text, original["parent_id"], attachments)["id"])

    def retry(self, cid: str, mid: str) -> dict:
        original = self._own(cid, mid, "assistant")
        if original["kind"] == "report":
            raise ValueError("Wyniku wątku nie da się ponowić; ponów odpowiedź w wątku")
        return self._start(cid, lambda: original["parent_id"])

    def resume(self, cid: str) -> dict:
        leaf = self.store.message(self.store.conversation(cid)["leaf_id"])
        if leaf["role"] != "assistant" or not leaf["text"].strip():
            raise ValueError("Nie ma odpowiedzi do kontynuowania")
        return self._start(cid, lambda: self.store.add_message(cid, "user", CONTINUE_PROMPT, leaf["id"], kind="continue")["id"])

    # ---- kolejka i wtrącenia ---------------------------------------------------
    def queued(self, cid: str) -> list[dict]:
        with self._lock:
            return [dict(i) for i in self.queue.get(cid, [])]

    def _queue_changed(self, cid: str) -> None:
        self.emit("queue", {"conversation": cid, "items": self.queued(cid)})

    def enqueue(self, cid: str, text: str, attachments: list[str]) -> None:
        if not text.strip() and not attachments:
            raise ValueError("Wiadomość jest pusta")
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
        self._queue_changed(cid)
        return found

    def interject(self, cid: str, text: str) -> bool:
        """Podaje tekst modelowi w trakcie odpowiedzi. False: ta rozmowa teraz tego nie przyjmie."""
        with self._lock:
            inbox = self.inboxes.get(cid)
        if inbox is None or not text.strip():
            return False

        def put() -> None:
            if self.inboxes.get(cid) is inbox:
                uid = str(uuid.uuid4())
                self.undelivered.setdefault(cid, {})[uid] = text
                inbox.put_nowait((uid, text))
            else:  # odpowiedź skończyła się w międzyczasie
                self.enqueue(cid, text, [])
        self.loop.call_soon_threadsafe(put)
        return True

    def _own(self, cid: str, mid: str, role: str) -> dict:
        m = self.store.message(mid)
        if m["conversation_id"] != cid or m["role"] != role or role == "assistant" and not m["parent_id"]:
            raise ValueError("Niepoprawna wiadomość")
        return m

    def stop(self, cid: str) -> None:
        def cancel() -> None:
            if task := self.tasks.get(cid):
                task.cancel()
        self.loop.call_soon_threadsafe(cancel)

    async def _approve(self, cid: str, mid: str, tool: str, args: dict) -> bool:
        if self.config["tools.mode"] == "full" or cid in self.trusted:
            return True
        ask = {"conversation": cid, "message": mid, "id": uuid.uuid4().hex, "tool": tool, "detail": describe(tool, args)}
        future = self.loop.create_future()
        self.asks[cid] = ask, future
        self.emit("ask", ask)
        try:
            return await future
        finally:
            self.asks.pop(cid, None)
            self.emit("ask", {"conversation": cid, "message": mid, "id": None})

    def pending(self, cid: str) -> dict | None:
        entry = self.asks.get(cid)
        return entry[0] if entry else None

    def answer(self, cid: str, ask: str, decision: str) -> None:
        """Odpowiedź dotyczy konkretnego pytania, więc spóźnione kliknięcie nie zatwierdzi następnego."""
        if decision not in ("allow", "always", "deny"):
            raise ValueError("Nieznana decyzja")

        def resolve() -> None:
            entry = self.asks.get(cid)
            if entry and entry[0]["id"] == ask and not entry[1].done():
                if decision == "always":
                    self.trusted.add(cid)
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
        self.live.pop(mid, None)
        left = self.undelivered.pop(cid, {})
        if self.store.message(mid)["status"] == "streaming":
            self.store.update_message(mid, status="stopped")
        reply = self.store.message(mid)
        with self._lock:
            self.inboxes.pop(cid, None)
            # Nieprzyjęte wtrącenia wracają na początek kolejki, żeby nic nie przepadło.
            if left:
                self.queue[cid] = [{"id": uuid.uuid4().hex, "text": t, "attachments": []} for t in left.values()] + self.queue.get(cid, [])
            self._reserved.discard(cid)
        self.emit("generation", {"conversation": cid, "message": mid, "state": "finished"})
        if left:
            self._queue_changed(cid)
        tasks = self.delegations.pop(mid, [])
        if reply["status"] == "done" and not reply["error"]:  # po zatrzymaniu lub błędzie kolejka czeka na użytkownika
            self._delegate(cid, mid, tasks)
            self._report(cid, reply)
        self._post_reports(cid)
        if reply["status"] == "done" and not reply["error"]:
            self.dispatch(cid)

    # ---- zadania w wątkach -----------------------------------------------------
    def _delegate(self, cid: str, mid: str, tasks: list[tuple[str, str]]) -> None:
        if not tasks:
            return
        conv = self.store.conversation(cid)
        for title, body in tasks[:dispatch.LIMIT]:
            try:
                thread = self.store.create_conversation(conv["project_id"], conv["model"], params=conv["params"], thread_of=cid, anchor_id=mid, task=True)
                self.store.update_conversation(thread["id"], {"title": title or "Zadanie"})
                self.send(thread["id"], body, [])
            except Exception:
                log.exception("Nie otwarto wątku z zadaniem")
        self.emit("thread", {"conversation": cid})

    def _report(self, cid: str, reply: dict) -> None:
        """Pierwsza udana odpowiedź w zleconym wątku trafia skrótem do głównego czatu."""
        conv = self.store.conversation(cid)
        if not conv["task"] or self.store.reported(cid):
            return
        parent = conv["thread_of"]
        text = f"**Wątek „{conv['title']}” skończył.**\n\n{dispatch.summary(reply['text'])}".strip()
        with self._posting:
            if all(t != cid for t, _ in self.reports.get(parent, [])):
                self.reports.setdefault(parent, []).append((cid, text))
        self._post_reports(parent)

    def _post_reports(self, cid: str) -> None:
        with self._posting:
            if cid in self._reserved or not self.reports.get(cid):
                return
            for thread, text in self.reports.pop(cid):
                self.store.add_message(cid, "assistant", text, self.store.conversation(cid)["leaf_id"], kind="report", ref=thread)
        self.emit("thread", {"conversation": cid})
        self.emit("lists", {})

    # ---- generowanie ---------------------------------------------------------
    def build_request(self, cid: str, leaf: str, model: str) -> Request:
        conv = self.store.conversation(cid)
        params = conv["params"]
        system, files, folder = [self.config["claude.system"]], [], ""
        if conv["project_id"]:
            project = self.store.project(conv["project_id"])
            system += [project["instructions"], project["context"] and f"Kontekst projektu „{project['name']}”:\n{project['context']}"]
            files, folder = project["files"], project["folder"]
        system.append(params.get("system", ""))
        if conv["project_id"]:  # także w wątkach: ten sam początek zapytania trafia w pamięć podręczną
            system.append(dispatch.PROMPT)
        if self.grab and self.config["claude.can_look"]:
            system.append(look.PROMPT)
        turn = lambda m: Turn(m["role"], m["text"], m["attachments"], m["blocks"], m["prefix_hash"], m["model"])
        turns = [turn(m) for m in self.store.thread(cid, leaf)]
        if conv["thread_of"] and turns:
            base = []
            for m in self.store.thread(conv["thread_of"], conv["anchor_id"]):
                if m["status"] == "streaming":  # główny czat jeszcze pisze: bierzemy to, co już jest
                    m = {**m, "blocks": None, "text": self.live.get(m["id"], m)["text"] or "(odpowiedź w toku)"}
                base.append(turn(m))
            # Dopisek w treści, nie w instrukcji systemowej: początek zapytania zostaje ten sam co w głównym czacie i trafia w pamięć podręczną.
            turns[0].text = f"{dispatch.TASK_NOTE if conv['task'] else THREAD_NOTE}\n\n{turns[0].text}"
            turns = base + turns
        return Request(model=model.partition(":")[2] if ":" in model else model, turns=turns, system="\n\n".join(s.strip() for s in system if s and s.strip()),
                       context_files=files, folder=folder, max_tokens=int(params.get("max_tokens") or self.config["claude.max_tokens"]),
                       effort=params.get("effort") or self.config["claude.effort"], show_thinking=self.config["claude.show_thinking"],
                       fallback=self.config["claude.fallback"])

    async def _generate(self, cid: str, parent: str, mid: str, model: str) -> None:
        text: list[str] = []
        thinking: list[str] = []
        pending = {"text": "", "thinking": ""}
        sent = {"text": 0, "thinking": 0}  # pozycje w jednostkach UTF-16, jak długość napisu w JavaScript
        last_ui = last_save = time.monotonic()
        self.emit("generation", {"conversation": cid, "message": mid, "state": "started"})

        def add(kind: str, part: str) -> None:
            if part:
                (text if kind == "text" else thinking).append(part)
                pending[kind] += part

        def flush() -> None:
            if pending["text"] or pending["thinking"]:
                self.live[mid] = {"text": "".join(text), "thinking": "".join(thinking)}
                self.emit("delta", {"conversation": cid, "message": mid, **pending, "at": dict(sent)})
                for k, part in pending.items():
                    sent[k] += len(part.encode("utf-16-le", "surrogatepass")) // 2
                pending.update(text="", thinking="")

        async def ticker() -> None:  # końcówka porcji nie może czekać na następny token
            while True:
                await asyncio.sleep(UI_INTERVAL * 2)
                flush()

        result: dict[str, Any] = {}
        tick = asyncio.create_task(ticker())
        try:
            pid = provider_for(model)
            if pid == "anthropic":
                await asyncio.to_thread(self.vault.get, pid)  # ewentualne okno odblokowania nie może wstrzymać pętli
            for attempt in range(2):
                request = await asyncio.to_thread(self.build_request, cid, parent, model)
                request.approve = lambda tool, args: self._approve(cid, mid, tool, args)
                if pid == "plan":
                    request.inbox = asyncio.Queue()
                    for item in self.undelivered.get(cid, {}).items():  # po ponowieniu z powodu zrzutu ekranu
                        request.inbox.put_nowait(item)
                    with self._lock:
                        self.inboxes[cid] = request.inbox
                # Znacznik wyłapujemy także za drugim razem, żeby nigdy nie trafił do rozmowy.
                watcher = look.Watcher() if look.PROMPT in request.system else None
                delegator = dispatch.Watcher() if dispatch.PROMPT in request.system and not self.store.conversation(cid)["thread_of"] else None
                shown = delegator.feed if delegator else lambda part: part
                async with aclosing(self.provider(pid).stream(request)) as events:
                    async for event in events:
                        if event.type in ("text", "thinking"):
                            if event.type == "text":
                                add("text", shown(watcher.feed(event.text) if watcher else event.text))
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
                                add("text", f"\n\n> ✎ **Wtrącenie:** {quoted}\n\n")
                                flush()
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
                            self.emit("phase", {"conversation": cid, "message": mid, "text": f"tool:{event.text}"})
                        elif event.type in ("phase", "notice"):
                            self.emit(event.type, {"conversation": cid, "message": mid, "text": event.text})
                        elif event.type == "final":
                            d = event.data
                            result.update(status="done", blocks=d["blocks"], stop_reason=d["stop_reason"], model=d["model"], usage=d["usage"])
                            if d["stop_reason"] == "refusal":
                                result["error"] = {"kind": "refusal", "retryable": False, "message": "Model odmówił odpowiedzi na to zapytanie."}
                if watcher:
                    add("text", shown(watcher.rest()))
                if delegator:
                    add("text", delegator.rest())
                if not watcher or not watcher.found:
                    if delegator and delegator.tasks:
                        self.delegations[mid] = delegator.tasks
                        if not "".join(text).strip():
                            add("text", "Zlecam to w wątku.")
                    break
                if attempt or self.store.message(parent)["kind"] != "normal":
                    raise ProviderError("request", "Claude nie odczytał zrzutu ekranu. Spróbuj ponownie.", retryable=True)
                flush()
                self.emit("phase", {"conversation": cid, "message": mid, "text": "look"})
                try:
                    shot = await asyncio.to_thread(self.grab)
                except Exception as exc:
                    log.warning("Zrzut dla modelu nieudany: %s", type(exc).__name__)
                    raise ProviderError("screen", "Claude chciał zobaczyć ekran, ale nie udało się zrobić zrzutu.", retryable=True) from None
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
            message = "Nie można odczytać załącznika z dysku." if isinstance(exc, OSError) else "Wewnętrzny błąd aplikacji. Szczegóły są w logu."
            result = {"status": "error", "error": {"kind": "internal", "message": message, "retryable": True}}
        finally:
            tick.cancel()
            flush()
            try:
                self.store.update_message(mid, text="".join(text), thinking="".join(thinking), **(result if "status" in result else {"status": "interrupted"}))
            except Exception:
                log.exception("Nie zapisano końcowego stanu odpowiedzi")

    def fetch_models(self) -> list[dict]:
        return [asdict(m) for m in self.submit(self.provider("anthropic").models()).result(60)]
