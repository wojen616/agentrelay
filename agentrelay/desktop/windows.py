"""Okna aplikacji: pełny interfejs oraz nakładka (z trybem mini)."""
from __future__ import annotations

import json
import logging
import mimetypes
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from PySide6.QtCore import QBuffer, QEvent, QFile, QIODevice, QObject, QPoint, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QContextMenuEvent, QDesktopServices, QGuiApplication
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor, QWebEngineUrlRequestJob,
                                     QWebEngineUrlScheme, QWebEngineUrlSchemeHandler)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMenu, QSplitter, QVBoxLayout, QWidget

from .. import APP_NAME, paths
from ..i18n import catalog, language, tr
from ..services import api

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
SCHEME = b"co"
TITLES = {"overlay": f"{APP_NAME} — {tr('window.overlay')}", "full": f"{APP_NAME} — {tr('window.full')}", "codex": f"{APP_NAME} — Codex"}
SIZES = {"overlay": (460, 640), "mini": (560, 150), "full": (1180, 740), "codex": (940, 680), "codex_compact": (440, 620)}
GEOMETRY = {"full": "window.geometry", "overlay": "overlay.geometry", "mini": "overlay.mini_geometry", "codex": "codex.geometry",
            "codex_compact": "codex.compact_geometry"}


def register_scheme() -> None:
    """Musi zostać wywołane przed utworzeniem QApplication."""
    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    F = QWebEngineUrlScheme.Flag
    scheme.setFlags(F.SecureScheme | F.CorsEnabled | F.FetchApiAllowed)
    QWebEngineUrlScheme.registerScheme(scheme)


class SchemeHandler(QWebEngineUrlSchemeHandler):
    """co://app/… = pliki interfejsu, co://media/… = załączniki. Nic poza tym."""

    def __init__(self, app: App):
        super().__init__()
        self.app = app

    def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:
        url = job.requestUrl()
        try:
            data, mime = self._load(url.host(), unquote(url.path()).lstrip("/"))
        except Exception as exc:
            log.debug("Brak zasobu %s: %s", url.path(), type(exc).__name__)
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
            return
        buffer = QBuffer(job)
        buffer.setData(data)
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        job.reply(mime.encode(), buffer)

    def _load(self, host: str, path: str) -> tuple[bytes, str]:
        if host == "app":
            if path == "vendor/qwebchannel.js":
                f = QFile(":/qtwebchannel/qwebchannel.js")
                f.open(QIODevice.OpenModeFlag.ReadOnly)
                return bytes(f.readAll().data()), "text/javascript"
            if path == "strings.js":  # zwykły skrypt: teksty są gotowe, zanim ruszą moduły
                data = {"lang": language(), "strings": catalog()}
                return f"window.I18N = {json.dumps(data, ensure_ascii=False)};".encode(), "text/javascript"
            file = (paths.WEB_DIR / path).resolve()
            if not file.is_relative_to(paths.WEB_DIR.resolve()):
                raise PermissionError
            mime = "text/javascript" if file.suffix == ".js" else mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            return file.read_bytes(), mime
        if host == "media":
            kind, _, aid = path.partition("/")
            row = self.app.store.attachment(aid)
            if row["kind"] != "image":
                raise PermissionError
            return (self.app.media.thumb(row), "image/png") if kind == "thumb" else (self.app.media.read(row), row["mime"])
        raise FileNotFoundError


class Interceptor(QWebEngineUrlRequestInterceptor):
    """Interfejs nie ma prawa łączyć się z siecią; z API rozmawia wyłącznie backend."""

    def interceptRequest(self, info) -> None:
        if info.requestUrl().scheme() not in ("co", "data", "blob"):
            info.block(True)


class Page(QWebEnginePage):
    def acceptNavigationRequest(self, url: QUrl, _type, _main: bool) -> bool:
        if url.scheme() == "co" and url.host() == "app" and url.path() in ("/index.html", "/codex.html"):
            return True  # tylko własne strony: żaden link z treści nie może zastąpić widoku rozmowy
        if url.scheme() in ("http", "https", "mailto"):
            QDesktopServices.openUrl(url)
        return False

    def createWindow(self, _type):
        return None

    def javaScriptConsoleMessage(self, level, message: str, line: int, source: str) -> None:
        if level != QWebEnginePage.JavaScriptConsoleMessageLevel.InfoMessageLevel:
            log.warning("JS %s:%d %s", source.rsplit("/", 1)[-1], line, message[:300])


class Bridge(QObject):
    reply = Signal(int, str)
    event = Signal(str, str)
    _result = Signal(int, str)

    def __init__(self, app: App):
        super().__init__()
        self.app = app
        self._result.connect(self._finish)  # wyniki z puli wątków wracają przez wątek główny

    @Slot(int, str)
    def _finish(self, number: int, raw: str) -> None:
        self.reply.emit(number, raw)

    @Slot(int, str, str)
    def call(self, number: int, method: str, args: str) -> None:
        entry = api.METHODS.get(method)
        if entry is None:
            self.reply.emit(number, json.dumps({"ok": False, "error": tr("api.unknown_method")}))
        elif entry[1]:
            self.reply.emit(number, api.dispatch(self.app, method, args))
        else:
            self.app.pool.submit(lambda: self._result.emit(number, api.dispatch(self.app, method, args)))


class View(QWebEngineView):
    """Przeciąganie plików obsługujemy natywnie, żeby dostać ścieżki, a nie kopie w pamięci strony."""
    dropped = Signal(object)
    hovering = Signal(bool)

    def __init__(self, profile: QWebEngineProfile, parent: QWidget):
        super().__init__(parent)
        page = Page(profile, self)
        page.setBackgroundColor(Qt.GlobalColor.transparent)
        S = QWebEngineSettings.WebAttribute
        for attribute, value in {S.LocalContentCanAccessFileUrls: False, S.LocalContentCanAccessRemoteUrls: False, S.PluginsEnabled: False,
                                 S.JavascriptCanOpenWindows: False, S.LocalStorageEnabled: False, S.FocusOnNavigationEnabled: True,
                                 S.JavascriptCanAccessClipboard: False, S.WebGLEnabled: False}.items():
            page.settings().setAttribute(attribute, value)
        self.setPage(page)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        m = event.mimeData()
        if m.hasUrls() or m.hasImage() or m.hasText():
            event.acceptProposedAction()
            self.hovering.emit(True)

    def dragMoveEvent(self, event) -> None:
        event.acceptProposedAction()

    def dragLeaveEvent(self, _event) -> None:
        self.hovering.emit(False)

    def dropEvent(self, event) -> None:
        event.acceptProposedAction()
        self.hovering.emit(False)
        self.dropped.emit(event.mimeData())

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        request = self.lastContextMenuRequest()
        if request is None:
            return
        A, menu = QWebEnginePage.WebAction, QMenu(self)
        flags = request.editFlags()
        items = [(tr("menu.cut"), A.Cut, flags.CanCut), (tr("common.copy"), A.Copy, flags.CanCopy), (tr("menu.paste"), A.Paste, flags.CanPaste)] if request.isContentEditable() \
            else [(tr("common.copy"), A.Copy, flags.CanCopy)] if request.selectedText() else []
        for text, action, flag in items:
            entry = QAction(text, menu, enabled=bool(request.editFlags() & flag) or action is A.Paste)
            entry.triggered.connect(lambda _=False, a=action: self.page().triggerAction(a))
            menu.addAction(entry)
        if request.linkUrl().isValid() and request.linkUrl().scheme() in ("http", "https"):
            url = request.linkUrl().toString()
            menu.addAction(tr("menu.copy_link"), lambda: QGuiApplication.clipboard().setText(url))
        if menu.actions():
            menu.popup(event.globalPos())


class Window(QWidget):
    def __init__(self, app: App, role: str, profile: QWebEngineProfile):
        super().__init__()
        self.app, self.role = app, role
        self.setWindowTitle(TITLES[role])
        self.setWindowIcon(app.icon)
        if role == "overlay":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.set_frameless(app.config["overlay.frameless"])
            self.setMinimumSize(320, 90)
        elif role == "codex":
            self.setMinimumSize(360, 420)
            self.set_on_top(app.config["codex.always_on_top"])
        else:
            self.setMinimumSize(640, 480)
        self.view = View(profile, self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.holder = QSplitter(self)  # pełne okno może przyjąć obok siebie widok Codexa
        self.holder.setChildrenCollapsible(False)
        self.holder.addWidget(self.view)
        layout.addWidget(self.holder)
        self.bridge = Bridge(app)
        self.channel = QWebChannel(self)
        self.channel.registerObject("backend", self.bridge)
        self.view.page().setWebChannel(self.channel)
        self.view.dropped.connect(self._dropped)
        self.view.hovering.connect(lambda on: self.send("drag", {"on": on}))
        self.view.page().renderProcessTerminated.connect(self._crashed)
        self._crashes = 0
        self.load()

    def set_on_top(self, on: bool) -> None:
        """Bez KWin warstwę ustawia flaga okna; pod KWin robi to skrypt."""
        if not self.app.kwin.available:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)

    def load(self) -> None:
        self.ready = False
        self.backlog: list[tuple[str, Any]] = []
        page = "codex.html" if self.role == "codex" else "index.html"
        self.view.setUrl(QUrl(f"co://app/{page}?view={self.role}"))

    def set_frameless(self, on: bool) -> None:
        flags = Qt.WindowType.Window
        if on:
            flags |= Qt.WindowType.FramelessWindowHint
        if not self.app.kwin.available and self.app.config["overlay.always_on_top"]:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def set_ready(self) -> None:
        self.ready = True
        backlog, self.backlog = self.backlog, []
        for name, payload in backlog:
            self.send(name, payload)

    def send(self, name: str, payload: Any) -> None:
        if not self.ready:  # strona się ładuje: polecenia czekają, stan i tak pobierze sama
            if name in ("new_chat", "harvest", "shot", "look", "search", "toast", "codex_prefill", "claude_prefill", "panel_shot", "codex_activity", "goto_thread", "open_task", "open_review"):
                self.backlog.append((name, payload))
            return
        self.bridge.event.emit(name, json.dumps(payload, ensure_ascii=False))

    def _dropped(self, mime) -> None:
        self.send("harvest", self.app.desktop.harvest(mime))

    def _crashed(self, status, code: int) -> None:
        log.error("Proces interfejsu zakończył się (%s, %d)", status.name, code)
        self._crashes += 1
        if self._crashes <= 5:
            self.load()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.ActivationChange:
            self.app.windows.activation_changed(self)
        elif event.type() == QEvent.Type.WindowStateChange:
            self.send("window", {"fullscreen": self.isFullScreen()})
        super().changeEvent(event)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if not self.app.kwin.available and self.isVisible() and QGuiApplication.platformName() == "xcb":
            g = self.frameGeometry()
            self.app.windows.remember(self.role, [g.x(), g.y(), g.width(), g.height()])

    def closeEvent(self, event) -> None:
        event.ignore()
        self.app.windows.closed(self.role)


class Windows(QObject):
    def __init__(self, app: App):
        super().__init__()
        self.app = app
        self.profile = QWebEngineProfile()  # bez nazwy = nic nie trafia na dysk
        self.handler, self.interceptor = SchemeHandler(app), Interceptor()
        self.profile.installUrlSchemeHandler(SCHEME, self.handler)
        self.profile.setUrlRequestInterceptor(self.interceptor)
        self.items: dict[str, Window] = {}
        self._activate = ""  # rola, która przy następnym pytaniu KWin ma dostać fokus
        self._quiet = False
        self._captured: set[str] = set()  # okna schowane tylko na czas zrzutu ekranu

    # ---- stan dla KWin (wołane z wątku D-Bus, tylko odczyt) -------------------
    def mode(self) -> str:
        return self.app.config["overlay.mode"]

    def geometry_key(self, role: str) -> str:
        return GEOMETRY[self.shape(role)]

    def shape(self, role: str) -> str:
        if role == "codex":
            return "codex_compact" if self.app.config["codex.compact"] else "codex"
        return self.mode() if role == "overlay" else "full"

    def kwin_state(self, role: str) -> str:
        c = self.app.config
        overlay = role == "overlay"
        activate, self._activate = self._activate == role, "" if self._activate == role else self._activate
        codex = role == "codex"
        return json.dumps({"above": overlay and c["overlay.always_on_top"] or codex and c["codex.always_on_top"], "skip": overlay, "place": True,
                           "dock": overlay, "geometry": c[self.geometry_key(role)], "size": SIZES[self.shape(role)], "activate": activate,
                           "output": c["codex.monitor"] if codex else ""})

    def remember(self, role: str, geometry: list) -> None:
        if role in TITLES:
            try:
                self.app.config.set(self.geometry_key(role), geometry)
            except ValueError:
                log.debug("Pominięto geometrię %s", geometry)

    # ---- okna ----------------------------------------------------------------
    def get(self, role: str) -> Window:
        if role not in self.items:
            self.items[role] = Window(self.app, role, self.profile)
        return self.items[role]

    def visible(self, role: str) -> bool:
        return role in self.items and self.items[role].isVisible()

    def focused(self) -> Window | None:
        """Okno Claude, do którego trafiają polecenia; okno Codexa się nie liczy."""
        claude = [w for role, w in self.items.items() if role != "codex"]
        return next((w for w in claude if w.isActiveWindow()), None) or next((w for w in claude if w.isVisible()), None)

    def any_visible(self) -> bool:
        return any(w.isVisible() for w in self.items.values())

    def any_active(self) -> bool:
        return any(w.isActiveWindow() for w in self.items.values()) or any(s.isActiveWindow() for s in self.app.desktop.shooter.selectors)

    def mini_open(self) -> bool:
        """Czy użytkownik ma otwarte mini (także chwilowo schowane do zrzutu ekranu)."""
        return self.mode() == "mini" and (self.visible("overlay") or "overlay" in self._captured)

    def _exclude(self, role: str) -> None:
        """Mini i pełne okno pokazują tę samą rozmowę, więc pokazanie jednego zamyka drugie."""
        if role == "full" and self.mini_open():
            self.hide("overlay")
        elif role == "overlay" and self.mode() == "mini":
            self.hide("full")

    def show(self, role: str) -> Window:
        self._exclude(role)
        w = self.get(role)
        self._activate = role
        if w.isVisible():
            self.app.kwin.refresh() or (w.raise_(), w.activateWindow())
        else:
            geometry = self.app.config[self.geometry_key(role)]
            size = geometry[2:] if geometry else SIZES[self.shape(role)]
            if not w.isFullScreen():
                w.resize(int(size[0]), int(size[1]))
            if role == "full" and (self.app.game_mode or self.app.config["window.fullscreen"]):
                w.showFullScreen()
            elif role == "codex" and self.app.game_mode:
                w.showFullScreen()
            else:
                if not self.app.kwin.available and geometry:
                    w.move(QPoint(int(geometry[0]), int(geometry[1])))
                elif not geometry and role == "codex":
                    self._place_on_monitor(w)
                w.show()
            w.activateWindow()
        w.view.setFocus()
        w.send("shown", {"mode": self.mode()})
        return w

    def _place_on_monitor(self, w: Window) -> None:
        name = self.app.config["codex.monitor"]
        screen = next((s for s in QGuiApplication.screens() if s.name() == name), None)
        if screen and not self.app.kwin.available:
            w.move(screen.availableGeometry().center() - w.rect().center())

    # ---- okno Codexa: osobne albo przypięte do pełnego -----------------------
    def docked(self) -> bool:
        w = self.items.get("codex")
        return bool(w) and w.view.parent() is not w.holder

    def _dock(self, on: bool) -> None:
        """Przenosi ten sam widok, więc strona, strumień i rozmowa zostają nietknięte."""
        codex = self.get("codex")
        if on == self.docked():
            return
        if on:
            full = self.get("full")
            full.holder.addWidget(codex.view)
            full.holder.setSizes([max(640, full.width() - 460), 460])
            codex.hide()
        else:
            codex.holder.addWidget(codex.view)
        codex.view.show()

    def show_codex(self) -> Window:
        codex = self.get("codex")
        self._dock(self.app.config["codex.docked"] and not self.app.game_mode)
        if self.docked():
            self.show("full")
            codex.view.show()
            codex.view.setFocus()
            codex.send("shown", {})
            return codex
        return self.show("codex")

    def toggle_codex(self) -> None:
        codex = self.items.get("codex")
        if codex and self.docked():
            full = self.items["full"]
            if full.isVisible() and full.isActiveWindow() and not codex.view.isHidden():
                codex.view.hide()
                return
        elif codex and codex.isVisible() and codex.isActiveWindow() and not codex.isMinimized():
            self.hide("codex")
            return
        if codex and codex.isMinimized():
            codex.showNormal()
        self.show_codex()

    def close_codex(self) -> None:
        if self.docked():
            self.items["codex"].view.hide()
        else:
            self.hide("codex")

    def minimize_codex(self) -> None:
        w = self.items["full"] if self.docked() else self.items["codex"]
        w.showMinimized()

    def docked_focus(self) -> Window | None:
        """Przypięty Codex z fokusem: kontroler steruje nim, a nie czatem obok."""
        return self.items["codex"] if self.docked() and self.items["codex"].view.hasFocus() else None

    def hide(self, role: str) -> None:
        self._captured.discard(role)
        if role in self.items:
            self.items[role].hide()

    def toggle(self) -> None:
        w = self.items.get("overlay")
        if w and w.isVisible():
            if w.isActiveWindow():
                self.hide("overlay")
            else:  # widoczna, ale pod innym oknem lub bez fokusu: ten sam skrót ją przywołuje
                self.show("overlay")
        else:
            fresh = self.app.config["overlay.open_with"] == "new"
            self.show("overlay")
            if fresh:
                self.app.emit("new_chat", {}, "overlay")

    def ensure_visible(self) -> Window:
        current = self.focused()
        return current if current and current.isVisible() else self.show("overlay")

    def closed(self, role: str) -> None:
        if role == "full" and (self.app.game_mode or not self.app.config["window.close_to_tray"] or not self.app.tray_available):
            self.app.quit()
        else:
            self.hide(role)

    def activation_changed(self, w: Window) -> None:
        if w.role == "overlay" and w.isVisible() and not w.isActiveWindow() and not self._quiet \
                and self.app.config["overlay.on_blur"] == "hide" and not QGuiApplication.modalWindow() and not self.app.desktop.shooter.busy:
            self.hide("overlay")

    def hide_for_capture(self) -> list[str]:
        self._quiet = True
        roles = [r for r in self.items if self.visible(r)]
        for r in roles:
            self.hide(r)
        self._captured = set(roles)
        return roles

    def restore_after_capture(self, roles: list[str]) -> None:
        self._quiet = False
        for r in roles:
            if r in self._captured:  # w międzyczasie użytkownik mógł przełączyć tryb
                self.show(r)
        self._captured = set()

    def apply_settings(self, changed: set[str]) -> None:
        codex = self.items.get("codex")
        if codex and "codex.docked" in changed:
            shown = codex.isVisible() or self.docked() and not codex.view.isHidden()
            self._dock(self.app.config["codex.docked"] and not self.app.game_mode)
            if shown:
                self.show_codex()
        if codex and "codex.always_on_top" in changed:
            shown = codex.isVisible()
            codex.set_on_top(self.app.config["codex.always_on_top"])
            if shown:
                codex.show()
            self.app.kwin.refresh()
        if codex and "codex.compact" in changed and not self.docked():
            geometry = self.app.config[self.geometry_key("codex")]
            codex.resize(*(int(v) for v in (geometry[2:] if geometry else SIZES[self.shape("codex")])))
            self.app.kwin.refresh()
        w = self.items.get("overlay")
        if "overlay.mode" in changed and self.mini_open() and self.visible("full"):
            self.hide("overlay")  # tryb zmieniony w ustawieniach pełnego okna: zostajemy w nim
        if w and changed & {"overlay.frameless", "overlay.always_on_top"}:
            shown = w.isVisible()
            if "overlay.frameless" in changed or not self.app.kwin.available:
                w.set_frameless(self.app.config["overlay.frameless"])
                if shown:
                    self.show("overlay")
                    return
            self.app.kwin.refresh()

    def set_mode(self, mode: str) -> None:
        if mode not in ("overlay", "mini"):
            raise ValueError(tr("common.unknown_mode"))
        if mode != self.mode():
            self.app.config.set("overlay.mode", mode)
            self.app.emit("settings", self.app.config.all())
        w = self.get("overlay")
        geometry = self.app.config[self.geometry_key("overlay")]
        size = geometry[2:] if geometry else SIZES[mode]
        w.resize(int(size[0]), int(size[1]))
        self.show("overlay")
        self.app.emit("mode", {"mode": mode})

    # ---- akcje ze strony -----------------------------------------------------
    def action(self, view: str, action: str, value: Any) -> Any:
        w = self.items[view]
        handle = w.windowHandle()
        if view == "codex" and self.docked() and action in ("move", "resize", "height", "fullscreen"):
            return None
        if action == "ready":
            w.set_ready()
        elif action == "move":
            handle.startSystemMove()
        elif action == "resize":
            edges = {"n": Qt.Edge.TopEdge, "s": Qt.Edge.BottomEdge, "e": Qt.Edge.RightEdge, "w": Qt.Edge.LeftEdge}
            total = Qt.Edge(0)
            for c in str(value):
                total |= edges[c]
            handle.startSystemResize(total)
        elif action == "height" and view == "overlay" and self.mode() == "mini":
            w.resize(w.width(), max(90, min(int(value), int(w.screen().availableGeometry().height() * 0.7))))
        elif action == "hide":
            self.closed(view)
        elif action == "fullscreen":
            on = not w.isFullScreen() if value is None else bool(value)
            self.app.config.set("window.fullscreen", on)
            w.showFullScreen() if on else w.showNormal()
        elif action == "mode":
            self.set_mode(str(value))
        elif action == "full":
            self.hide("overlay")
            self.show("full")
        elif action == "overlay":
            self.hide("full")
            self.show("overlay")
        else:
            raise ValueError(tr("window.unknown_action"))
        return None


