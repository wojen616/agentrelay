"""Usługi pulpitu dla frontendu: schowek, dialogi plików, screenshoty, klawiatura."""
from __future__ import annotations

import logging
import secrets
import shutil
import tempfile
from concurrent.futures import Future
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QMimeData, QObject, QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QImage
from PySide6.QtWidgets import QFileDialog

from ..core.media import BadFile
from ..i18n import tr
from . import integration
from .dbus import Bus
from .screenshot import Screenshooter

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)


class Desktop(QObject):
    def __init__(self, app: App, bus: Bus | None):
        super().__init__()
        self.app = app
        self.shooter = Screenshooter(bus)
        self.shooter.captured.connect(self._shot)
        self.shooter.ended.connect(self._shot_ended)
        self._tokens: dict[str, list] = {}
        self._restore: list[str] = []
        self._grab: Future | None = None

    # Strona nigdy nie podaje ścieżek: dostaje token do tego, co wskazał użytkownik.
    def _token(self, value: list) -> str:
        token = secrets.token_urlsafe(16)
        self._tokens[token] = value
        return token

    def peek_path(self, token: str) -> str:
        """Ścieżka wybrana przez użytkownika, bez zużywania tokenu (podgląd przed zleceniem)."""
        if token not in self._tokens:
            raise ValueError(tr("files.expired"))
        return self._tokens[token][0]

    def take_paths(self, token: str) -> list[str]:
        if token not in self._tokens:
            raise ValueError(tr("files.expired"))
        return self._tokens.pop(token)

    # ---- pliki ---------------------------------------------------------------
    def _parent(self):
        return self.app.windows.focused()

    def pick_files(self) -> dict:
        paths, _ = QFileDialog.getOpenFileNames(self._parent(), tr("files.pick"), self._home(),
                                                tr("files.supported") + " (*.png *.jpg *.jpeg *.webp *.gif *.bmp *.pdf *.txt *.md *.csv *.json *.xml *.yaml *.yml *.toml *.ini *.log "
                                                "*.py *.js *.ts *.tsx *.jsx *.html *.css *.scss *.lua *.c *.h *.cpp *.hpp *.cs *.java *.kt *.go *.rs *.rb *.php *.swift *.sh *.sql *.toc)"
                                                f";;{tr('files.all')} (*)")
        return {"token": self._token(paths), "count": len(paths)}

    def pick_open(self, pattern: str, directory: Path | None = None) -> str | None:
        path, _ = QFileDialog.getOpenFileName(self._parent(), tr("files.open"), str(directory) if directory and directory.exists() else self._home(), pattern)
        return self._token([path]) if path else None

    def pick_save(self, name: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self._parent(), tr("files.save_as"), str(Path(self._home()) / name))
        return self._token([path]) if path else None

    def pick_directory(self, title: str = "", start: str = "") -> dict | None:
        path = QFileDialog.getExistingDirectory(self._parent(), title or tr("files.data_folder"), start or self._home())
        return {"token": self._token([path]), "path": path} if path else None

    @staticmethod
    def _home() -> str:
        docs = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        return docs if docs and Path(docs).exists() else str(Path.home())

    def open_file(self, path: Path) -> None:
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ---- schowek i przeciąganie ----------------------------------------------
    def harvest(self, mime: QMimeData) -> dict:
        """Szybka część w wątku głównym: tylko odczyt danych, bez kodowania obrazów."""
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        items: list = list(paths)
        text = ""
        if not paths:
            if mime.hasImage():
                image = mime.imageData()
                if isinstance(image, QImage) and not image.isNull():
                    items.append(image.copy())
            if mime.hasText():
                text = mime.text()
        return {"text": text, "token": self._token(items) if items else None, "count": len(items)}

    def read_clipboard(self) -> dict:
        return self.harvest(QGuiApplication.clipboard().mimeData())

    def take_clipboard(self, token: str) -> dict:
        added, errors = [], []
        for item in self.take_paths(token):
            try:
                added.append(self.app.media.add_file(item) if isinstance(item, str) else self.app.media.add_image(item, tr("media.clipboard_name")))
            except BadFile as exc:
                errors.append(str(exc))
        return {"attachments": added, "errors": errors}

    def write_clipboard(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text)

    # ---- screenshoty ---------------------------------------------------------
    def take_screenshot(self, mode: str, target: str = "") -> None:
        if self.shooter.busy:
            return
        self.app.shot_target = target  # które okno dostanie załącznik; pusty: okno Claude
        self._restore = self.app.windows.hide_for_capture()
        # Czas na zamknięcie okien i animację KWin, żeby nakładka nie trafiła na zrzut.
        self.shooter.take(mode, 350 if self._restore else 0)

    def grab(self, result: Future) -> None:
        """Zrzut bez pytania o fragment: trafia do `result`, a nie do okna podglądu."""
        if self.shooter.busy or self._grab:
            result.set_exception(RuntimeError(tr("shot.busy")))
            return
        self._grab = result
        overlay = self.app.windows.items.get("overlay")
        screen = overlay.screen() if overlay and overlay.isVisible() else None
        self._restore = self.app.windows.hide_for_capture()
        # Wayland nie zdradza położenia kursora poza naszym oknem. Bez nakładki nie wiadomo, o który monitor chodzi, więc bierzemy wszystkie.
        self.shooter.take("screen" if screen else "all", 350 if self._restore else 0, screen)

    def _shot(self, image: QImage) -> None:
        grab, self._grab = self._grab, None
        def store() -> dict:
            return self.app.media.add_image(image, "screenshot")

        def ready(result) -> None:
            if grab:
                grab.set_exception(result) if isinstance(result, Exception) else grab.set_result(result)
            elif isinstance(result, Exception):
                self.app.emit("toast", {"text": str(result), "kind": "error"})
            else:
                self.app.show_shot(result)
        self.app.background(store, ready)

    def _shot_ended(self, error: str) -> None:
        self.app.windows.restore_after_capture(self._restore)
        grab, self._grab = self._grab, None
        if grab:
            grab.set_exception(RuntimeError(error or tr("common.screen_capture_failed")))
        elif error:
            self.app.windows.ensure_visible()
            self.app.emit("toast", {"text": error, "kind": "error"})

    # ---- klawiatura ----------------------------------------------------------
    def show_keyboard(self) -> bool:
        return integration.show_keyboard()


def migrate_directory(source: Path, target: Path) -> None:
    """Kopiuje dane do nowego katalogu; źródło zostaje nietknięte, dopóki użytkownik go nie usunie."""
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / "data"
        shutil.copytree(source, staged)
        staged.replace(target)
