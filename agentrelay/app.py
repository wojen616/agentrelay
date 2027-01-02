"""Spina moduły w całość i zarządza cyklem życia aplikacji."""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal, qVersion
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import APP_ID, APP_NAME, __version__, paths
from .config import Config
from .tasks import api as tasks_api  # noqa: F401  (rejestruje metody Task Center)
from .codex import api as codex_api  # noqa: F401  (rejestruje metody modułu dla interfejsu)
from .codex.service import CodexService
from .core import transfer
from .core.roles import Roles
from .core.events import EventLog
from .core.media import Media
from .core.secrets import Vault
from .core.store import Store
from .desktop import integration
from .desktop.dbus import Bus
from .desktop.desktop import Desktop, migrate_directory
from .desktop.kwin import KWin
from .desktop.shortcuts import Shortcuts
from .desktop.windows import TITLES, Windows
from .i18n import in_game_mode, tr
from .providers import claude_code
from .providers.adapters import Adapters
from .providers.claude_adapter import ClaudeAdapter
from .services import api
from .services.engine import Engine

log = logging.getLogger(__name__)
CLAUDE_ONLY = ("consultants", "models", "key", "limits", "eye", "thread_note")
# Zdarzenia rozmów Codexa, które widzi też panel „Ask Codex” w oknie Claude (pod nazwą z przedrostkiem „codex:”).
PANEL_EVENTS = ("delta", "phase", "generation", "ask", "queue", "interject", "conversation", "deleted", "thread", "notice", "lists", "eye")


class App(QObject):
    _event = Signal(str, object, str)
    _done = Signal(object, object)
    command = Signal(str)

    def __init__(self, qt: QApplication, bus: Bus | None):
        super().__init__()
        self.qt, self.bus = qt, bus
        self.icon = QIcon.fromTheme(APP_ID, QIcon(str(paths.WEB_DIR / "icon.svg")))
        self.config = Config()
        self.game_mode = in_game_mode()
        self.pool = ThreadPoolExecutor(6, "rpc")
        self.vault = Vault()
        self.key_loaded = False
        self._event.connect(self._deliver)
        self._done.connect(lambda fn, result: fn(result))
        self.engine = Engine(self.config, self.vault, self.emit, self.grab_screen)
        self.eye = False  # celowo nie przeżywa zamknięcia aplikacji
        self.plan = {"installed": False, "ready": False, "type": ""}
        self.usage_cache: dict | None = None  # limity planu z ostatniego pytania
        self.viewing: dict[str, str | None] = {}  # który wątek pokazuje dane okno
        self.unread: set[str] = set()  # wątki z odpowiedzią, której użytkownik jeszcze nie widział
        self._notified: str | None = None  # wątek z ostatniego powiadomienia systemowego
        self._review: dict | None = None  # review z ostatniego powiadomienia systemowego
        self._task = ""  # zadanie z ostatniego powiadomienia systemowego
        self._models_generation = 0
        self.api_models = [asdict(m) for m in self.engine.provider("anthropic").default_models()]
        self.open_store()
        self.events = EventLog(lambda: self.store)
        self.events.listeners.append(lambda event: self.emit("task_event", event))
        # Gdy aktywna była niezapisana nowa rozmowa („session.pending”), nie wracamy do poprzedniej.
        self.current: str | None = None if self.config["session.pending"] else self.store.last_conversation()

        self.kwin = KWin(bus, TITLES)
        self.windows = Windows(self)
        self.desktop = Desktop(self, bus)
        self.shortcuts = Shortcuts(self.config, bus)
        self.shortcuts.triggered.connect(self.trigger)
        self.command.connect(self.trigger)
        self.codex = CodexService(self)
        self.shortcuts.disabled = {"codex"}  # skrót Codexa rejestrujemy dopiero, gdy moduł działa
        self.adapters = Adapters()
        self.adapters.register(ClaudeAdapter(self.config.__getitem__, self.engine, lambda: self.plan,
                                             lambda: bool(self.vault.peek("anthropic") or os.environ.get("ANTHROPIC_API_KEY")),
                                             lambda: self.api_models))
        self.adapters["claude"].checked = lambda: self.key_loaded
        self.adapters.register(self.codex.adapter)
        self.engine.external = lambda pid: self.adapters[pid].provider()
        self.roles = Roles(self.config, self.adapters, lambda pid: self.store.project_roles(pid))
        self.engine.roles = self.roles
        self.engine.pin_history()
        self.codex.engine.pin_history()
        self.engine.app_tools = self.codex.claude_tools
        self.engine.app_state = self.codex.task_state
        self.engine.reserved_by = self.codex.tasks.reserved
        self.engine.work = self.codex.reviews
        self.shot_target = ""  # okno, które poprosiło o zrzut, jeśli to nie Claude
        self.tray: QSystemTrayIcon | None = None
        self.tray_available = False
        qt.aboutToQuit.connect(self.shutdown)

    def open_store(self) -> None:
        self.store = Store(self.config.data_dir())
        self.media = Media(self.store, self.config.__getitem__)
        self.engine.bind(self.store, self.media)

    def start(self, command: str) -> None:
        if self.bus:
            self.bus.expose("Command", self.command.emit)
            self.bus.expose("WindowState", self.windows.kwin_state)
            self.bus.expose("WindowGeometry", self._geometry)
            self.bus.start()
        self.kwin.refresh()
        self.shortcuts.apply()
        self._build_tray()
        self.trigger("full" if self.game_mode and command == "hidden" else command)
        if command == "hidden":
            QTimer.singleShot(1500, lambda: self.windows.get("overlay"))  # pierwsze Ctrl+Space ma być natychmiastowe
        self.engine.start_waiting()
        self.codex.start()
        QTimer.singleShot(8000, lambda: self.background(self._housekeeping))
        self.background(self._refresh_models)

    def _geometry(self, role: str, raw: str) -> None:
        self.windows.remember(role, json.loads(raw))

    def _build_tray(self) -> None:
        if self.game_mode or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        menu = QMenu()
        for text, action in ((tr("tray.show"), "show"), (tr("tray.full"), "full"), (tr("common.new_chat"), "new"), (tr("common.look"), "look"), (tr("common.shot_to_claude"), "screenshot")):
            menu.addAction(text, lambda a=action: self.trigger(a))
        menu.addAction("Codex", lambda: self.trigger("codex"))
        menu.addSeparator()
        menu.addAction(tr("common.quit"), self.quit)
        self.tray = QSystemTrayIcon(self.icon, self)
        self.tray.setToolTip(APP_NAME)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.trigger("toggle") if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.messageClicked.connect(self._open_notified)
        self.tray.show()
        self._menu = menu
        self.tray_available = True

    # ---- polecenia (skróty, wiersz poleceń, zasobnik) --------------------------
    def trigger(self, action: str) -> None:
        w = self.windows
        full_first = self.game_mode and not w.mini_open()
        if action == "toggle":
            w.show("full") if full_first else w.toggle()
        elif action == "show":
            w.show("full" if full_first else "overlay")
        elif action == "launch":  # ponowne uruchomienie bez parametrów nie przełącza z mini
            w.show("overlay") if w.mini_open() else self.trigger("full")
        elif action == "mini":
            w.set_mode("mini")
        elif action == "full":
            w.hide("overlay")
            w.show("full")
        elif action == "new":
            self._send(self._target(), "new_chat", {})
        elif action == "screenshot":
            self.desktop.take_screenshot("region")
        elif action == "look":
            self.background(self.grab_screen, self._looked)
        elif action == "look_codex":
            self.background(self.grab_screen, lambda result: self._looked(result, "codex"))
        elif action == "clipboard":
            target = self._target()
            # W Wayland schowek widzi tylko okno z fokusem, więc czekamy, aż KWin go nada.
            self._when_active(target, lambda: self._send(target, "harvest", self.desktop.read_clipboard()))
        elif action == "codex":
            w.toggle_codex()
        elif action == "search":
            self._send(self._target(prefer="full"), "search", {})
        elif action == "quit":
            self.quit()
        elif action != "hidden":
            log.warning("Nieznane polecenie %s", action)

    def _target(self, prefer: str = "overlay"):
        focused = self.windows.focused()
        if focused and focused.isActiveWindow():
            return focused
        if self.windows.mini_open():  # skróty i powiadomienia trafiają do mini, nie otwierają pełnego okna
            return self.windows.show("overlay")
        return self.windows.show("full" if self.game_mode else prefer)

    def _send(self, window, name: str, payload: dict) -> None:
        self.emit(name, payload, window.role)

    def _when_active(self, window, fn: Callable[[], None], tries: int = 25) -> None:
        if window.isActiveWindow() or tries == 0:
            fn()
        else:
            QTimer.singleShot(40, lambda: self._when_active(window, fn, tries - 1))

    def show_shot(self, attachment: dict) -> None:
        target, self.shot_target = self.shot_target, ""
        if target == "codex":
            self.show_codex()
            self._send(self.windows.get("codex"), "shot", attachment)
            return
        if target.startswith("panel:"):  # zrzut z panelu „Ask Codex” wraca do okna, które o niego poprosiło
            window = self.windows.show(target[6:])
            self._send(window, "panel_shot", attachment)
            return
        window = self.windows.ensure_visible()
        self._send(window, "shot", attachment)

    # ---- Codex ---------------------------------------------------------------
    def show_codex(self, prefill: dict | None = None) -> None:
        window = self.windows.show_codex()
        if prefill:
            window.send("codex_prefill", prefill)

    def send_to_claude(self, payload: dict) -> None:
        current = self.windows.focused()  # otwarte już okno Claude ma pierwszeństwo przed nową nakładką
        window = self.windows.show(current.role) if current and current.isVisible() else self._target()
        self._send(window, "claude_prefill", payload)

    def codex_note(self, text: str, task: str | None) -> None:
        self.emit("codex_note", {"text": text, "task": task})

    def review_note(self, text: str, target: dict) -> None:
        """Powiadomienie o końcu review; kliknięcie prowadzi do raportu."""
        self.emit("codex_note", {"text": text, "task": None, "review": target})

    def codex_changed(self) -> None:
        """Skrót Codexa istnieje tylko przy działającym module. Bezpieczne z każdego wątku."""
        def apply(_) -> None:
            disabled = set() if self.codex.active_module else {"codex"}
            if disabled != self.shortcuts.disabled:
                self.shortcuts.disabled = disabled
                self.shortcuts.apply()
        self._done.emit(apply, None)

    def grab_screen(self) -> dict:
        """Zrzut ekranu jako gotowy załącznik. Czeka na wynik, więc nie wolno wołać z wątku głównego."""
        result: Future = Future()
        self._done.emit(self.desktop.grab, result)
        return result.result(40)

    def _looked(self, result, role: str = "") -> None:
        window = self.windows.show_codex() if role == "codex" else self.windows.ensure_visible()
        if isinstance(result, Exception):
            self._send(window, "toast", {"text": str(result) or tr("common.screen_capture_failed"), "kind": "error"})
        else:
            self._send(window, "look", result)

    # ---- zdarzenia i zadania w tle -------------------------------------------
    def emit(self, name: str, payload: Any, role: str = "") -> None:
        """Bezpieczne z każdego wątku."""
        self._event.emit(name, payload, role)
        if name in ("models", "roles", "settings") and hasattr(self, "roles"):  # od nich zależy wybór konsultanta
            try:
                self.engine.sync_defaults(getattr(self, "current", None))
            except Exception:  # zdarzenie dla interfejsu musi dojść; przed wysłaniem silnik sprawdzi jeszcze raz
                log.exception("Nie sprawdzono domyślnego modelu")
            self._event.emit("consultants", self.consultants(), "")

    def _deliver(self, name: str, payload: Any, role: str) -> None:
        noticed = False
        if name == "ask" and payload["id"]:
            noticed = self._notify_thread(payload["conversation"], tr("note.ask", tool=payload["tool"]))
            if not noticed and self.tray and not self.windows.any_active():
                self._notified = self._review = None
                self._task = ""
                self.tray.showMessage(APP_NAME, tr("note.ask_tray", tool=payload["tool"]), self.icon)
        elif name == "codex_note" and self.tray and not self.windows.any_active() and self.config["notify.system"]:
            self._notified, self._review, self._task = None, payload.get("review"), payload.get("task") or ""
            self.tray.showMessage(APP_NAME, payload["text"], self.icon)  # powiadomienie systemowe nie zabiera fokusu
        elif name == "generation" and payload["state"] == "finished":
            self._thread_finished(payload["conversation"], payload["message"])
        for w in self.windows.items.values():
            # Rzeczy tylko o Claude (modele, klucz, limity, „oko”, jego wątki) nie mogą trafić do okna Codexa.
            if w.role == role if role else not (w.role == "codex" and name in CLAUDE_ONLY):
                w.send(name, payload)
            elif role == "codex" and name in PANEL_EVENTS:
                w.send(f"codex:{name}", payload)

    # ---- powiadomienia z wątków ------------------------------------------------
    def watched(self, cid: str) -> bool:
        """Czy użytkownik ma ten wątek przed oczami: w aktywnym oknie."""
        return any(w.isActiveWindow() and self.viewing.get(w.role) == cid for w in self.windows.items.values())

    def watched_chat(self, cid: str) -> bool:
        """Czy główny czat jest właśnie otwarty w aktywnym oknie swojego modułu."""
        try:
            codex = self.store.conversation(cid)["module"] == "codex"
        except KeyError:
            return False
        current = self.codex.current if codex else self.current
        return current == cid and any(w.isActiveWindow() and (w.role == "codex") == codex for w in self.windows.items.values())

    def _thread_finished(self, cid: str, mid: str) -> None:
        try:
            status = self.store.message(mid)["status"]
            engine = self.codex.engine if self.store.conversation(cid)["module"] == "codex" else self.engine
        except KeyError:  # wątek usunięty w międzyczasie
            return
        if status == "done" and not self.watched_chat(cid):
            self.store.mark_unread(cid)  # dotyczy tylko głównych czatów; wątki liczy `unread` niżej
        what = {"done": tr("note.done"), "error": tr("note.error")}.get(status)  # zatrzymanie to decyzja użytkownika
        if status == "done" and self.store.conversation(cid).get("attention") == "question":
            what = tr("note.question")
        if status == "error" and (engine.waiting(cid) or {}).get("resume_at"):
            what = tr("note.waiting")
        if what and self._notify_thread(cid, what):
            self.unread.add(cid)

    def _notify_thread(self, cid: str, what: str) -> bool:
        """Powiadomienie o wątku, którego nie widać. False: to nie wątek albo właśnie na niego patrzymy."""
        try:
            conv = self.store.conversation(cid)
        except KeyError:
            return False
        if not conv["thread_of"] or self.watched(cid):
            return False
        text = tr("note.thread", title=conv["title"] or tr("common.thread"), what=what)
        self.emit("thread_note", {"thread": cid, "parent": conv["thread_of"], "text": text}, "codex" if conv["module"] == "codex" else "")
        if self.tray and not self.windows.any_active():
            self._notified, self._task = cid, ""
            self.tray.showMessage(APP_NAME, text, self.icon)
        return True

    def _open_notified(self) -> None:
        review, self._review = self._review, None
        if review and not self._notified:
            return self._send(self._target(), "open_review", review)
        if not self._notified and self._task:  # kliknięcie prowadzi do zadania i jego wyniku
            return self._send(self._target(), "open_task", {"task": self._task})
        if not self._notified:
            return self.trigger("show")
        try:
            conv = self.store.conversation(self._notified)
        except KeyError:
            return
        parent = conv["thread_of"]
        window = self.windows.show_codex() if conv["module"] == "codex" else self._target()
        self._send(window, "goto_thread", {"thread": self._notified, "parent": parent})

    def background(self, work: Callable[[], Any], then: Callable[[Any], None] | None = None) -> None:
        def run() -> None:
            try:
                result = work()
            except Exception as exc:
                if then is None:
                    log.exception("Zadanie w tle nie powiodło się")
                result = exc
            if then:
                self._done.emit(then, result)
        self.pool.submit(run)

    def _housekeeping(self) -> None:
        self.store.delete_empty_conversations()
        self.media.collect_garbage()
        if self.config["data.auto_backup"]:
            transfer.auto_backup(self.store, self.media, self.config["data.backup_keep"])

    @property
    def models(self) -> list[dict]:
        """Modele wszystkich dostawców, z którymi można teraz rozmawiać w głównym oknie."""
        return [{**m, "provider": a.id} for a in self.adapters for m in a.models()]

    def consultants(self) -> dict:
        """Kim i jakim modelem pójdzie nowa wiadomość: ogólnie („”) i w projektach z własnym konsultantem."""
        found = {}
        for pid in ["", *(p["id"] for p in self.store.projects() if self.store.project_roles(p["id"]).get("consultant"))]:
            entry = self.roles.entry("consultant", pid or None)
            try:
                model, problem = self.engine.default_model(pid or None), ""
                adapter = self.adapters.for_model(model)
                ready = bool(adapter and adapter.status().ready)
            except ValueError as exc:
                model, problem, ready = entry["model"], str(exc), False
            found[pid] = {"model": model, "problem": problem, "ready": ready,
                          "effort": self.engine.effort_for({"params": {}, "project_id": pid or None}, model)}
        # Kto sprawdzi, zależy od autora pracy: klucz bez końcówki to praca Claude, „/codex” to praca Codexa.
        own = [p["id"] for p in self.store.projects() if self.store.project_roles(p["id"]).get("reviewer")]
        for author in dict.fromkeys(("claude", *(a.id for a in self.adapters))):
            suffix = "" if author == "claude" else f"/{author}"
            found[f"@reviewer{suffix}"] = self.codex.reviews.describe(author=author)
            for pid in own:
                found[f"@reviewer{suffix}:{pid}"] = self.codex.reviews.describe(pid, author)
        return found

    def refresh_plan(self) -> None:
        self.plan = claude_code.status()
        self.usage_cache = None  # mogło się zmienić konto

    def _refresh_models(self) -> None:
        self.refresh_plan()
        key = self.vault.get("anthropic")  # może czekać na odblokowanie magazynu haseł
        self.key_loaded = True
        self.adopt_plan()
        self.emit("models", self.models)
        self.emit("key", api.key_state(self))
        if not key and not os.environ.get("ANTHROPIC_API_KEY"):
            return
        try:
            self.fetch_api_models()
        except Exception as exc:
            log.info("Lista modeli niedostępna (%s), używam wbudowanej", type(exc).__name__)

    def fetch_api_models(self) -> None:
        with self.engine._syncing:
            self._models_generation += 1
            generation = self._models_generation
        models = self.engine.fetch_models()
        with self.engine._syncing:
            if models and generation == self._models_generation:
                self.api_models = models
                self.emit("models", self.models)

    def adopt_plan(self) -> None:
        """Bez klucza API jedyną działającą drogą jest plan, więc ustawiamy jego model jako domyślny."""
        has_key = self.vault.peek("anthropic") or os.environ.get("ANTHROPIC_API_KEY")
        if self.plan["ready"] and not has_key and not self.config.is_set("claude.model"):
            self.config.set("claude.model", self.adapters["claude"].models()[0]["id"])
            self.emit("settings", self.config.all())

    # ---- ustawienia i dane ---------------------------------------------------
    def settings_changed(self, changed: set[str]) -> None:
        if changed & {"shortcuts.keys", "shortcuts.global"}:
            self.shortcuts.apply()
        self.windows.apply_settings(changed)
        self.emit("settings", self.config.all())
        self.codex.settings_changed(changed)

    def _require_idle(self) -> None:
        if self.engine.active() or self.codex.busy():
            raise ValueError(tr("app.stop_first"))

    def restore_backup(self, source: Path) -> None:
        self._require_idle()
        current = self.store.directory
        with tempfile.TemporaryDirectory(dir=current) as tmp:
            staged = Path(tmp)
            transfer.unpack_backup(source, staged)
            transfer.backup(self.store, self.media, current / "backups" / tr("backup.before_restore"))
            self.store.close()
            try:
                for name in ("history.sqlite3", "history.sqlite3-wal", "history.sqlite3-shm"):
                    (current / name).unlink(missing_ok=True)
                shutil.move(staged / "history.sqlite3", current / "history.sqlite3")
                shutil.copytree(staged / "attachments", current / "attachments", dirs_exist_ok=True) if (staged / "attachments").exists() else None
            finally:
                self.open_store()
        self.engine.queue.clear()
        self._reloaded()

    def move_data(self, parent: Path) -> str:
        self._require_idle()
        target = parent / APP_ID
        source = self.store.directory
        if target.exists():
            raise ValueError(tr("app.folder_exists", path=target))
        if target.is_relative_to(source):
            raise ValueError(tr("app.move_into_self"))
        self.store.close()
        try:
            migrate_directory(source, target)
            self.config.set("data.dir", str(target))
        finally:
            self.open_store()
        self._reloaded()
        return str(source)

    def _reloaded(self) -> None:
        self.engine.pin_history()
        self.codex.engine.pin_history()
        self.current = self.store.last_conversation()
        self.config.set("session.pending", None)  # przywrócone dane mogą mieć inne projekty
        self.codex.current = self.store.view("codex").last_conversation()
        self.codex.db.recover()
        self.codex.reviews.recover()
        self.codex.engine.attach_store()
        for w in self.windows.items.values():
            w.load()

    def diagnostics(self) -> dict:
        platform = QGuiApplication.platformName()
        return {
            tr("diag.version"): __version__, "Qt": qVersion(), tr("diag.session"): f"{os.environ.get('XDG_CURRENT_DESKTOP', '?')} / {platform}",
            tr("diag.language"): tr("diag.language_value"),
            tr("diag.game_mode"): tr("diag.yes" if self.game_mode else "diag.no"),
            tr("diag.windows"): tr("diag.windows_kwin" if self.kwin.loaded else "diag.windows_x11" if platform == "xcb" else "diag.windows_limited"),
            tr("diag.shortcuts"): {"kglobalaccel": "KGlobalAccel", "portal": tr("diag.portal"), "none": tr("diag.shortcuts_none")}[self.shortcuts.backend],
            tr("diag.shots"): self.desktop.shooter.capture.backend, tr("diag.tray"): tr("diag.yes" if self.tray_available else "diag.no"),
            "Claude Code": tr("diag.claude_ready", plan=self.plan["type"] or "?") if self.plan["ready"] else tr("diag.claude_logged_out" if self.plan["installed"] else "diag.not_found"),
            "Codex": f"{self.codex.info['version'] or tr('diag.not_found')} · {self.codex.info['path']}" if self.codex.info["installed"] else tr("diag.not_found"),
            tr("diag.vault"): tr("diag.vault_ok" if self.vault.persistent else "diag.vault_missing"),
            tr("diag.monitors"): ", ".join(f"{s.name()} {s.geometry().width()}×{s.geometry().height()} @{s.devicePixelRatio():g}x" for s in QGuiApplication.screens()),
        }

    def quit(self) -> None:
        self.qt.quit()

    def shutdown(self) -> None:
        log.info("Zamykanie")
        self.shortcuts.close()
        self.kwin.close()
        self.codex.shutdown()  # przed silnikiem: korzysta z jego pętli
        self.engine.shutdown()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.store.close()
        if self.bus:
            self.bus.close()
