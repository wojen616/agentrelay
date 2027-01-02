"""Artefakty zadań: tylko pliki, które istnieją i powstały w trakcie pracy.

Zadanie w drzewie roboczym pracuje na kopii, która znika po integracji lub teście, więc rezultaty są od razu kopiowane
do katalogu danych. Pliki wskazane przez wykonawcę muszą leżeć w katalogu zadania (dowiązania na zewnątrz odpadają).
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage

from ..core.store import new_id

log = logging.getLogger(__name__)
KINDS = {"image": (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"), "page": (".html", ".htm"),
         "document": (".pdf", ".md", ".txt", ".csv", ".docx", ".odt", ".xlsx"),
         "build": (".appimage", ".deb", ".rpm", ".flatpak", ".zip", ".tar", ".gz", ".xz", ".zst", ".7z", ".exe", ".msi", ".apk", ".jar", ".whl")}
COPY_LIMIT = 50 * 1024 * 1024
MAX_FILES = 40
PREVIEW_TEXT = 200_000


def kind_of(name: str) -> str:
    suffix = Path(name).suffix.lower()
    return next((kind for kind, suffixes in KINDS.items() if suffix in suffixes), "file")


def _inside(path: str, roots: list[Path]) -> Path | None:
    for root in roots:
        try:
            full = (root / path).resolve()
            if full.is_relative_to(root.resolve()) and full.is_file():
                return full
        except (OSError, ValueError):
            pass
    return None


def find(roots: list[str], declared: list[str], changed: list[str], since: float) -> list[Path]:
    """Wskazane przez wykonawcę (każdy rodzaj) i zmienione pliki, które da się podejrzeć (kod widać w diffie)."""
    folders = [Path(r) for r in roots if r and Path(r).is_dir()]
    found: dict[str, Path] = {}
    for name, named in [*((str(n), True) for n in declared), *((str(n), False) for n in changed)]:
        path = _inside(name, folders)
        if not path or (not named and kind_of(path.name) == "file"):
            continue
        try:
            if path.stat().st_mtime < since - 2:  # stary plik nie jest rezultatem tego zadania
                continue
        except OSError:
            continue
        found.setdefault(str(path), path)
    return list(found.values())[:MAX_FILES]


def preview(path: Path, kind: str, large: bool = False) -> dict:
    """Dane do podglądu w interfejsie; rodzaje bez podglądu zwracają pusty słownik."""
    if kind == "image":
        image = QImage(str(path))
        if image.isNull():
            return {}
        side = 1600 if large else 360
        if max(image.width(), image.height()) > side:
            image = image.scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        return {"image": "data:image/png;base64," + bytes(data.toBase64()).decode()}
    if kind in ("document", "diff", "page", "file"):
        with path.open("rb") as f:
            raw = f.read(PREVIEW_TEXT + 1)
        if b"\0" in raw:
            return {}
        return {"text": raw[:PREVIEW_TEXT].decode("utf-8", "replace"), "truncated": len(raw) > PREVIEW_TEXT}
    return {}


def _keep_big(source: Path, copy: Path) -> None:
    """Dowiązanie twarde nie zajmuje miejsca i przeżywa usunięcie oryginału; na innym dysku zostaje zwykła kopia."""
    try:
        os.link(source, copy, follow_symlinks=True)
    except OSError:
        shutil.copyfile(source, copy)


class Artifacts:
    def __init__(self, store):
        self._store = store  # funkcja zwracająca bazę
        self._made: set[Path] = set()  # katalogi utworzone przez tę instancję; tylko te wolno jej usuwać

    @property
    def folder(self) -> Path:
        return self._store().directory / "artifacts"

    def replace(self, task_id: str, attempt: int, files: list[Path], diff: str = "", transient: str = "") -> list[dict]:
        """Komplet artefaktów jednej próby; wyniki wcześniejszych prób zostają. `transient`: katalog, który zniknie po zadaniu;
        pliki z niego trafiają do danych aplikacji niezależnie od rozmiaru. Duży plik z folderu użytkownika zostaje
        na miejscu, bez trwałej kopii."""
        with self._store().tx() as con:
            old = con.execute("SELECT path FROM artifacts WHERE task_id=? AND attempt=?", (task_id, attempt)).fetchall()
            con.execute("DELETE FROM artifacts WHERE task_id=? AND attempt=?", (task_id, attempt))
        for folder in {self.path(dict(row)).parent for row in old} & self._made:  # poprzedni zapis tej samej próby
            shutil.rmtree(folder, ignore_errors=True)
        # Nazwa niepowtarzalna: po przywróceniu kopii bazy numery prób wracają, a pliki na dysku zostają.
        target, rows = self.folder / task_id / f"{attempt}-{new_id()[:8]}", []
        target.mkdir(parents=True, mode=0o700)
        self._made.add(target)
        root = Path(transient).resolve() if transient else None
        for number, source in enumerate(files):
            try:
                size, stored = source.stat().st_size, str(source)
                temporary = bool(root) and source.resolve().is_relative_to(root)
                if size <= COPY_LIMIT or temporary:
                    copy = target / f"{number:02d}-{source.name}"
                    try:
                        if size <= COPY_LIMIT:
                            shutil.copyfile(source, copy)
                        else:
                            _keep_big(source, copy)
                        stored = copy.relative_to(self._store().directory).as_posix()
                    except OSError as exc:  # np. brak miejsca: drzewo zostanie, bo tylko tam jest ten plik
                        copy.unlink(missing_ok=True)
                        log.warning("Nie zachowano kopii artefaktu %s (%s)", source.name, type(exc).__name__)
                rows.append((kind_of(source.name), source.name, stored, str(source), size))
            except OSError as exc:
                log.warning("Nie zachowano artefaktu %s (%s)", source.name, type(exc).__name__)
        if diff.strip():
            data = diff.encode("utf-8", "replace")
            (target / "zmiany.patch").write_bytes(data)
            rows.append(("diff", "zmiany.patch", (target / "zmiany.patch").relative_to(self._store().directory).as_posix(), "", len(data)))
        with self._store().tx() as con:
            con.executemany("INSERT INTO artifacts(id,task_id,attempt,kind,name,path,source,size,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            [(new_id()[:12], task_id, attempt, *row, time.time()) for row in rows])
        return self.list(task_id, attempt)

    def holds(self, task_id: str, folder: str) -> bool:
        """Czy w tym katalogu leży jedyny egzemplarz któregoś artefaktu."""
        root = Path(folder).resolve()
        return any(Path(r["path"]).is_absolute() and Path(r["path"]).resolve().is_relative_to(root) and Path(r["path"]).is_file()
                   for r in self._store()._all("SELECT path FROM artifacts WHERE task_id=?", task_id))

    def path(self, row: dict) -> Path:
        stored = Path(row["path"])
        return stored if stored.is_absolute() else self._store().directory / stored

    def list(self, task_id: str, attempt: int | None = None) -> list[dict]:
        """Bez `attempt`: wszystkie próby, od najnowszej."""
        rows = self._store()._all("SELECT * FROM artifacts WHERE task_id=? AND (? IS NULL OR attempt=?) ORDER BY attempt DESC, rowid",
                                  task_id, attempt, attempt)
        return [{**r, "file": str(self.path(r)), "durable": not Path(r["path"]).is_absolute()} for r in rows if self.path(r).is_file()]

    def get(self, aid: str) -> dict:
        row = self._store()._one("SELECT * FROM artifacts WHERE id=?", aid)
        if not row or not self.path(row).is_file():
            raise KeyError(aid)
        return {**row, "file": str(self.path(row))}
