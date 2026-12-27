"""Magazyn załączników: walidacja, normalizacja obrazów, pliki adresowane skrótem SHA-256."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PySide6.QtGui import QImage, QImageReader

from .. import paths
from .store import Store

IMAGE_MIMES = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
# Limit API to 10 MB po zakodowaniu base64; 7 MB surowych danych zostawia zapas.
MAX_IMAGE_BYTES = 7_000_000
QImageReader.setAllocationLimit(512)


class BadFile(ValueError):
    """Plik odrzucony; treść wyjątku jest komunikatem dla użytkownika."""


def sniff(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff") or data[:6] in (b"GIF87a", b"GIF89a") \
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP") or data[:2] == b"BM":
        return "image"
    if data[:1024].lstrip().startswith(b"%PDF-"):
        return "pdf"
    return "text"


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\0" in data:
        raise BadFile("Nieobsługiwany format pliku (dane binarne)")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1250", "replace")
        control = sum(1 for c in text if ord(c) < 32 and c not in "\t\n\r\f")
        if "\ufffd" in text or control > len(text) / 100:
            raise BadFile("Nieobsługiwany format pliku (to nie jest tekst)") from None
        return text


def encode(image: QImage, fmt: str, quality: int = -1) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, fmt, quality):
        raise BadFile("Nie udało się zapisać obrazu")
    return bytes(data.data())


def _fit_image(data: bytes, edge: int) -> tuple[bytes, str, int, int]:
    raw = QByteArray(data)
    buffer = QBuffer(raw)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    size, fmt = reader.size(), bytes(reader.format().data()).decode()
    if size.isValid() and size.width() * size.height() > 120_000_000:
        raise BadFile("Obraz ma zbyt dużą rozdzielczość")
    image = reader.read()
    if image.isNull():
        raise BadFile(f"Uszkodzony lub nieobsługiwany obraz ({reader.errorString()})")
    width, height = image.width(), image.height()
    mime = IMAGE_MIMES.get("jpeg" if fmt == "jpg" else fmt)
    rotated = reader.transformation() != reader.transformation().TransformationNone
    if mime and not rotated and max(width, height) <= edge and len(data) <= MAX_IMAGE_BYTES:
        return data, mime, width, height
    return fit_qimage(image, edge, lossy=mime == "image/jpeg")


def fit_qimage(image: QImage, edge: int, lossy: bool = False) -> tuple[bytes, str, int, int]:
    if max(image.width(), image.height()) > edge:
        image = image.scaled(QSize(edge, edge), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    out, mime = (encode(image, "JPEG", 92), "image/jpeg") if lossy else (encode(image, "PNG"), "image/png")
    quality = 90
    while len(out) > MAX_IMAGE_BYTES and quality >= 50:
        out, mime = encode(image.convertToFormat(QImage.Format.Format_RGB32), "JPEG", quality), "image/jpeg"
        quality -= 15
    if len(out) > MAX_IMAGE_BYTES:
        raise BadFile("Obraz jest zbyt duży nawet po kompresji")
    return out, mime, image.width(), image.height()


class Media:
    def __init__(self, store: Store, setting: Callable[[str], object]):
        self.store, self.setting = store, setting
        self.root = paths.private_dir(store.directory / "attachments")
        self.thumbs = paths.private_dir(paths.cache_dir() / "thumbs")
        self._lock = threading.Lock()  # dodawanie i sprzątanie nie mogą się przeplatać

    def path(self, row: dict) -> Path:
        return self.root / row["sha"][:2] / f"{row['sha']}.{row['ext']}"

    def add_file(self, path: str | Path) -> dict:
        path = Path(path)
        try:
            if not path.is_file():
                raise BadFile(f"{path.name}: to nie jest zwykły plik")
            limit = int(self.setting("limits.file_mb")) * 1024 * 1024
            if path.stat().st_size > limit:
                raise BadFile(f"{path.name}: plik przekracza limit {self.setting('limits.file_mb')} MB")
            with path.open("rb") as f:
                data = f.read(limit + 1)
        except OSError as exc:
            raise BadFile(f"{path.name}: nie można odczytać pliku ({exc.strerror})") from exc
        return self.add_bytes(data, path.name)

    def add_bytes(self, data: bytes, name: str) -> dict:
        name = re.sub(r"[\x00-\x1f/\\]", "_", name).strip()[:180] or "plik"
        if not data:
            raise BadFile(f"{name}: plik jest pusty")
        if len(data) > int(self.setting("limits.file_mb")) * 1024 * 1024:
            raise BadFile(f"{name}: plik przekracza limit {self.setting('limits.file_mb')} MB")
        width = height = None
        kind = sniff(data)
        try:
            if kind == "image":
                data, mime, width, height = _fit_image(data, int(self.setting("limits.image_edge")))
                ext = EXT[mime]
            elif kind == "pdf":
                mime, ext = "application/pdf", "pdf"
                if b"%%EOF" not in data[-4096:]:
                    raise BadFile("PDF jest niekompletny lub uszkodzony")
            else:
                if len(data) > int(self.setting("limits.text_kb")) * 1024:
                    raise BadFile(f"plik tekstowy przekracza limit {self.setting('limits.text_kb')} KB")
                data, mime, ext = decode_text(data).encode("utf-8"), "text/plain", "txt"
        except BadFile as exc:
            raise BadFile(f"{name}: {exc}") from exc
        return self._store(data, name, kind, mime, ext, width, height)

    def add_image(self, image: QImage, name: str) -> dict:
        if image.isNull():
            raise BadFile("Schowek nie zawiera poprawnego obrazu")
        data, mime, width, height = fit_qimage(image, int(self.setting("limits.image_edge")))
        return self._store(data, f"{name}.{EXT[mime]}", "image", mime, EXT[mime], width, height)

    def _store(self, data: bytes, name: str, kind: str, mime: str, ext: str, width: int | None, height: int | None) -> dict:
        sha = hashlib.sha256(data).hexdigest()
        row = {"sha": sha, "ext": ext, "name": name, "kind": kind, "mime": mime, "size": len(data), "width": width, "height": height}
        with self._lock:
            target = self.path(row)
            if not target.exists():
                target.parent.mkdir(mode=0o700, exist_ok=True)
                tmp = target.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                with tmp.open("wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                tmp.chmod(0o600)
                os.replace(tmp, target)
            return self.store.add_attachment(row)

    def read(self, row: dict) -> bytes:
        return self.path(row).read_bytes()

    def b64(self, row: dict) -> str:
        return base64.b64encode(self.read(row)).decode("ascii")

    def thumb(self, row: dict, edge: int = 320) -> bytes:
        cached = self.thumbs / f"{row['sha']}-{edge}.png"
        if cached.exists():
            return cached.read_bytes()
        image = QImage(str(self.path(row)))
        if image.isNull():
            raise BadFile("Brak podglądu")
        if max(image.width(), image.height()) > edge:
            image = image.scaled(QSize(edge, edge), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        data = encode(image, "PNG")
        cached.write_bytes(data)
        return data

    def clear_cache(self) -> int:
        size = 0
        for f in self.thumbs.glob("*.png"):
            size += f.stat().st_size
            f.unlink(missing_ok=True)
        return size

    def collect_garbage(self, age: float = 24 * 3600) -> int:
        """Kasuje załączniki, do których nie odwołuje się żadna rozmowa, projekt ani szkic."""
        with self._lock:
            rows = self.store.orphan_attachments(time.time() - age)
            free = self.store.drop_attachments([r["id"] for r in rows])
            for row in rows:
                if row["sha"] in free:
                    self.path(row).unlink(missing_ok=True)
        return len(rows)
