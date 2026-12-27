"""Przechwytywanie ekranu i wybór fragmentu.

W Wayland aplikacja nie widzi cudzych okien, więc obraz dostarcza system:
Spectacle (Plasma) albo portal Screenshot (pozostałe środowiska).
"""
from __future__ import annotations

import logging
import os
import secrets
import shutil
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from PySide6.QtCore import QObject, QPoint, QProcess, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QImage, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen, QScreen
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from .dbus import Bus

log = logging.getLogger(__name__)
PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Screenshot")


class Capture(QObject):
    done = Signal(QImage)
    failed = Signal(str)
    _portal_result = Signal(int, str)

    def __init__(self, bus: Bus | None):
        super().__init__()
        self.bus = bus
        self._process: QProcess | None = None
        self._waiting = ""
        self._portal_result.connect(self._portal_done)
        if bus:
            bus.on_signal(self._response, interface="org.freedesktop.portal.Request", member="Response")

    @property
    def backend(self) -> str:
        if shutil.which("spectacle") and "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
            return "spectacle"
        return "portal" if self.bus else "none"

    @property
    def busy(self) -> bool:
        return self._process is not None or bool(self._waiting)

    def start(self) -> None:
        if self.busy:
            return
        if self.backend == "spectacle":
            self._spectacle()
        elif self.backend == "portal":
            self._portal()
        else:
            self.failed.emit("W tej sesji nie ma mechanizmu przechwytywania ekranu")

    def _spectacle(self) -> None:
        # XDG_RUNTIME_DIR to prywatny tmpfs: zrzut nie dotyka dysku i znika po wczytaniu.
        folder = tempfile.TemporaryDirectory(prefix="claude-overlay-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        target = Path(folder.name) / "shot.png"
        process = self._process = QProcess(self)
        settled = False

        def finish(*_) -> None:
            nonlocal settled
            if settled:
                return
            settled = True
            timer.stop()
            self._process = None
            image = QImage(str(target)) if target.exists() else QImage()
            folder.cleanup()
            process.deleteLater()
            if image.isNull():
                log.warning("Spectacle nie zwrócił obrazu, próbuję portalu")
                self._portal() if self.bus else self.failed.emit("Nie udało się przechwycić ekranu")
            else:
                self.done.emit(image)

        timer = QTimer(process, singleShot=True, interval=10_000, timeout=process.kill)
        process.finished.connect(finish)
        process.errorOccurred.connect(finish)
        process.start("spectacle", ["-b", "-n", "-f", "-o", str(target)])
        timer.start()

    def _portal(self) -> None:
        self._waiting = "co" + secrets.token_hex(6)
        try:
            self.bus.call(*PORTAL, "Screenshot", "sa{sv}", "", {"handle_token": ("s", self._waiting), "interactive": ("b", False)})
        except Exception as exc:
            self._waiting = ""
            log.error("Portal Screenshot: %s", exc)
            self.failed.emit("System nie udostępnia przechwytywania ekranu")

    def _response(self, code: int, results: dict) -> None:
        if self._waiting and (code != 0 or "uri" in results):
            self._portal_result.emit(code, results["uri"][1] if code == 0 else "")

    def _portal_done(self, code: int, uri: str) -> None:
        if not self._waiting:
            return
        self._waiting = ""
        if code != 0:
            self.failed.emit("Przechwytywanie ekranu zostało odrzucone")
            return
        path = Path(unquote(urlparse(uri).path))
        image = QImage(str(path))
        if image.isNull():
            self.failed.emit("Portal zwrócił niepoprawny obraz")
        else:
            path.unlink(missing_ok=True)  # portal zapisuje plik w Obrazach; nie zostawiamy śmieci
            self.done.emit(image)


def crop_screen(image: QImage, screen: QScreen) -> QImage:
    """Wycina monitor z obrazu całego pulpitu (współrzędne logiczne → piksele)."""
    desktop, g = screen.virtualGeometry(), screen.geometry()
    sx, sy = image.width() / desktop.width(), image.height() / desktop.height()
    return image.copy(round((g.x() - desktop.x()) * sx), round((g.y() - desktop.y()) * sy), round(g.width() * sx), round(g.height() * sy))


class Selector(QWidget):
    """Zamrożony obraz jednego monitora z wyborem prostokąta (mysz, dotyk, klawiatura, pad)."""
    chosen = Signal(QImage)
    whole = Signal()
    cancelled = Signal()

    def __init__(self, image: QImage, screen: QScreen):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Claude Overlay — wybór fragmentu")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.image = image
        self.start: QPoint | None = None
        self.end: QPoint | None = None
        self.cursor_at = QPoint(screen.geometry().width() // 2, screen.geometry().height() // 2)
        self.show_cursor = False
        bar = self.bar = QWidget(self)
        bar.setCursor(Qt.CursorShape.ArrowCursor)
        bar.setStyleSheet("QWidget{background:#1f1f23;border-radius:12px} QPushButton{color:#eee;background:#2c2c32;border:0;border-radius:8px;"
                          "padding:12px 18px;font-size:15px} QPushButton:hover{background:#3a3a42}")
        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 8, 8, 8)
        for text, signal in (("Cały ekran  ⏎", self.whole), ("Anuluj  Esc", self.cancelled)):
            button = QPushButton(text, bar)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(signal)
            row.addWidget(button)
        bar.adjustSize()

    def resizeEvent(self, _event) -> None:
        self.bar.move((self.width() - self.bar.width()) // 2, 28)

    def rect_selected(self) -> QRect:
        return QRect(self.start, self.end).normalized() if self.start and self.end else QRect()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.drawImage(self.rect(), self.image)
        p.fillRect(self.rect(), QColor(0, 0, 0, 120))
        r = self.rect_selected()
        if not r.isEmpty():
            p.drawImage(QRectF(r), self.image, self._source(r))
            p.setPen(QPen(QColor("#e0a458"), 2))
            p.drawRect(r)
            source = self._source(r).toRect()
            self._label(p, f"{source.width()} × {source.height()}", QPoint(r.x(), r.bottom() + 8 if r.bottom() + 36 < self.height() else r.y() - 34))
        else:
            self._label(p, "Przeciągnij, aby zaznaczyć fragment", QPoint(self.width() // 2 - 140, 28 + self.bar.height() + 12))
        if self.show_cursor:
            p.setPen(QPen(QColor("#e0a458"), 2))
            c = self.cursor_at
            p.drawLine(c.x() - 16, c.y(), c.x() + 16, c.y())
            p.drawLine(c.x(), c.y() - 16, c.x(), c.y() + 16)

    @staticmethod
    def _label(p: QPainter, text: str, at: QPoint) -> None:
        p.setFont(QFont("Noto Sans", 11))
        box = p.fontMetrics().boundingRect(text).adjusted(-10, -5, 10, 5)
        box.moveTopLeft(at)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(20, 20, 22, 220))
        p.drawRoundedRect(box, 6, 6)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QColor("#eee"))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    def _source(self, r: QRect) -> QRectF:
        sx, sy = self.image.width() / max(1, self.width()), self.image.height() / max(1, self.height())
        return QRectF(r.x() * sx, r.y() * sy, r.width() * sx, r.height() * sy)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
        elif event.button() == Qt.MouseButton.LeftButton:
            self.show_cursor = False
            self.start = self.end = event.position().toPoint()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self.start:
            self.end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.start:
            self.end = event.position().toPoint()
            self.finish()

    def finish(self) -> None:
        r = self.rect_selected()
        if r.width() < 6 or r.height() < 6:  # przypadkowe kliknięcie
            self.start = self.end = None
            self.update()
            return
        self.chosen.emit(self.image.copy(self._source(r).toAlignedRect().intersected(self.image.rect())))

    def nudge(self, dx: int, dy: int) -> None:
        self.show_cursor = True
        self.cursor_at = QPoint(min(max(self.cursor_at.x() + dx, 0), self.width() - 1), min(max(self.cursor_at.y() + dy, 0), self.height() - 1))
        if self.start:
            self.end = self.cursor_at
        self.update()

    def mark(self) -> None:
        """Pad / spacja: pierwszy raz stawia róg, drugi kończy zaznaczenie."""
        self.show_cursor = True
        if self.start:
            self.end = self.cursor_at
            self.finish()
        else:
            self.start = self.end = self.cursor_at
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        step = 40 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 10
        moves = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0), Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.cancelled.emit()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.mark() if self.start else self.whole.emit()
        elif key == Qt.Key.Key_Space:
            self.mark()
        elif key in moves:
            self.nudge(*moves[key])


class Screenshooter(QObject):
    """Cały przebieg: ukryj nakładkę → przechwyć → wybierz fragment → oddaj obraz."""
    captured = Signal(QImage)
    ended = Signal(str)  # "" = sukces lub anulowanie, inaczej komunikat błędu

    def __init__(self, bus: Bus | None):
        super().__init__()
        self.capture = Capture(bus)
        self.capture.done.connect(self._captured)
        self.capture.failed.connect(self.ended)
        self.selectors: list[Selector] = []
        self.mode = "region"
        self.screen = None

    @property
    def busy(self) -> bool:
        return self.capture.busy or bool(self.selectors)

    def take(self, mode: str, delay: int, screen=None) -> bool:
        if self.busy:
            return False
        self.mode, self.screen = mode, screen
        QTimer.singleShot(delay, self.capture.start)
        return True

    def _captured(self, image: QImage) -> None:
        if self.mode == "all":
            self._finish(image)
        elif self.mode == "screen":
            self._finish(crop_screen(image, self.screen or QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()))
        else:
            for screen in QGuiApplication.screens():
                part = crop_screen(image, screen)
                selector = Selector(part, screen)
                selector.chosen.connect(self._finish)
                selector.whole.connect(lambda p=part: self._finish(p))
                selector.cancelled.connect(lambda: self._finish(None))
                self.selectors.append(selector)
                selector.showFullScreen()
            self.selectors[0].activateWindow()

    def _finish(self, image: QImage | None) -> None:
        selectors, self.selectors = self.selectors, []
        for s in selectors:
            s.close()
        if image is not None:
            self.captured.emit(image)
        self.ended.emit("")

    def pad(self, button: str) -> None:
        if not self.selectors:
            return
        s = next((s for s in self.selectors if s.isActiveWindow()), self.selectors[0])
        step = {"up": (0, -24), "down": (0, 24), "left": (-24, 0), "right": (24, 0)}.get(button)
        if step:
            s.nudge(*step)
        elif button == "south":
            s.mark()
        elif button in ("start", "north"):
            s.whole.emit()
        elif button == "east":
            s.cancelled.emit()
