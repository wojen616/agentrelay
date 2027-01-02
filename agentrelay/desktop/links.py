"""Rozpoznawanie i otwieranie linków z treści rozmów. Jedyne miejsce, które przekazuje je systemowi.

Treść pochodzi od modeli, z narzędzi i z plików, więc nic z niej nie trafia do powłoki: programy dostają listę argumentów,
a pliku, który system mógłby uruchomić, nie oddajemy domyślnej aplikacji (tekst idzie do edytora, reszta tylko pokazuje folder).
"""
from __future__ import annotations

import configparser
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QMimeDatabase, QUrl
from PySide6.QtGui import QDesktopServices

from ..i18n import tr

WEB = re.compile(r"^(https?|mailto):", re.IGNORECASE)
# ścieżka, ścieżka:linia[:kolumna][-koniec], ścieżka(linia,kolumna), ścieżka#L12-L20
LOCATION = re.compile(r"^(?P<path>.*?)(?::(?P<line>\d+)(?::(?P<col>\d+))?(?:-\d+)?|\((?P<pline>\d+)(?:,\s*(?P<pcol>\d+))?\)|#L(?P<hline>\d+)(?:-L?\d+)?)?$", re.DOTALL)
ENDS = " \t\n)]}>\"'`»”’,;:!?.<|(#"
MAX_ENDS = 60
# Tekst, który ma swój program, a nie edytor.
DOCUMENTS = {".csv", ".tsv", ".svg", ".ics", ".vcf", ".eml"}
# Źródła, których typ MIME bywa inny niż tekstowy albo ma domyślnie interpreter lub przeglądarkę.
SOURCE = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".json", ".jsonl", ".html", ".htm", ".css", ".scss", ".md", ".txt", ".log", ".sh",
          ".bash", ".zsh", ".fish", ".lua", ".c", ".h", ".cpp", ".hpp", ".cs", ".java", ".kt", ".go", ".rs", ".rb", ".php", ".pl", ".swift",
          ".sql", ".toml", ".yaml", ".yml", ".xml", ".ini", ".cfg", ".conf", ".toc", ".desktop", ".service", ".qml", ".vue", ".svelte",
          ".patch", ".diff", ".ps1", ".bat", ".cmd", ".env", ".lock"}
RUNNABLE_SUFFIXES = {".exe", ".msi", ".com", ".scr", ".lnk", ".url", ".appimage", ".jar", ".run", ".bin", ".deb", ".rpm", ".flatpak", ".flatpakref", ".apk"}
RUNNABLE_TYPES = {"application/x-executable", "application/x-pie-executable", "application/x-sharedlib", "application/x-ms-dos-executable",
                  "application/x-msdownload", "application/x-msdos-program", "application/vnd.appimage", "application/x-iso9660-appimage",
                  "application/x-java-archive", "application/vnd.flatpak.ref"}


def local(text: str) -> str:
    if text.startswith("file://"):
        text = unquote(text[7:])
        if text.startswith("localhost/"):
            text = text[9:]
    return text


def _existing(text: str, bases: list[Path]) -> Path | None:
    text = local(text)
    if len(text) < 2 or not text.strip("./~ "):
        return None
    try:
        path = Path(os.path.expanduser(text))
        for candidate in [path] if path.is_absolute() else [base / path for base in bases]:
            if candidate.exists():
                return candidate
    except (OSError, ValueError, RuntimeError):  # za długa nazwa, znak NUL, nieznany użytkownik po „~”
        pass
    return None


def split(candidate: str, bases: list[Path]) -> dict | None:
    """Cały `candidate` jako plik lub katalog, z opcjonalnym numerem linii i kolumny."""
    found = LOCATION.match(candidate)
    for text, line, col in ((candidate, None, None), (found["path"], found["line"] or found["pline"] or found["hline"], found["col"] or found["pcol"])):
        if path := _existing(text, bases):
            return {"path": str(path), "line": int(line or 0), "col": int(col or 0), "kind": "dir" if path.is_dir() else "file"}
    return None


def resolve(run: str, bases: list[Path]) -> dict | None:
    """Najdłuższy początek `run`, który jest istniejącą ścieżką; ścieżki ze spacjami mają więc pierwszeństwo."""
    run = run.split("\n", 1)[0][:400]
    ends = [len(run)] + [i for i in range(len(run) - 1, 0, -1) if run[i] in ENDS]
    for end in ends[:MAX_ENDS]:
        candidate = run[:end].rstrip()
        if found := split(candidate, bases):
            return {**found, "length": len(candidate)}
    return None


# ---- otwieranie ---------------------------------------------------------------
def _env() -> dict[str, str]:
    """Bez zmiennych, którymi startuje sama nakładka: popsułyby uruchamiany program."""
    drop = ("PYTHONPATH", "PYTHONHOME", "PYTHONDONTWRITEBYTECODE", "QTWEBENGINE_CHROMIUM_FLAGS", "LD_LIBRARY_PATH", "LD_PRELOAD", "QT_PLUGIN_PATH")
    return {k: v for k, v in os.environ.items() if k not in drop}


def _spawn(argv: list[str]) -> None:
    subprocess.Popen(argv, env=_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _hand(url: QUrl) -> None:
    if not QDesktopServices.openUrl(url):
        raise ValueError(tr("links.failed"))


def default_editor() -> tuple[str, list[str]]:
    """(nazwa wpisu .desktop, polecenie) domyślnego edytora tekstu; pusta lista, gdy nie da się go uruchomić z plikiem."""
    try:
        name = subprocess.run(["xdg-mime", "query", "default", "text/plain"], capture_output=True, text=True, timeout=5, env=_env()).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    data = [os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share"),
            *(os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"), "/var/lib/flatpak/exports/share",
            str(Path.home() / ".local/share/flatpak/exports/share")]
    for directory in data:
        entry = Path(directory) / "applications" / name
        if name and entry.is_file():
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(entry, "utf-8")
                section = parser["Desktop Entry"]
                if section.get("Terminal", "false").lower() == "true":
                    break
                argv = [a for a in shlex.split(section["Exec"]) if not re.fullmatch(r"%[a-zA-Z]|@@[a-zA-Z]?", a)]
                return name, argv
            except (OSError, KeyError, ValueError, configparser.Error):
                break
    found = next((p for p in ("kate", "kwrite", "gnome-text-editor", "gedit") if shutil.which(p)), "")
    return found, [found] if found else []


def editor_args(name: str, path: str, line: int, col: int) -> list[str]:
    """Argumenty otwierające plik w danej linii; edytor, którego nie znamy, dostaje sam plik."""
    name = name.lower()
    if not line:
        return [path]
    if "kate" in name or "kwrite" in name:
        return ["--line", str(line), "--column", str(col or 1), path]
    if "codium" in name or re.search(r"(^|[._-])(code|cursor)([._-]|$)", name):
        return ["--goto", f"{path}:{line}:{col or 1}"]
    if "sublime" in name or "zed" in name:
        return [f"{path}:{line}:{col or 1}"]
    if "gedit" in name or "texteditor" in name or "text-editor" in name:
        return [f"+{line}:{col or 1}", path]
    return [path]


def kind_of(path: Path, line: int = 0) -> str:
    """directory | editor | runnable | default"""
    if path.is_dir():
        return "directory"
    suffix = path.suffix.lower()
    mime = QMimeDatabase().mimeTypeForFile(str(path))
    if suffix in SOURCE or line or mime.inherits("text/plain") and suffix not in DOCUMENTS:
        return "editor"
    binary = mime.name() == "application/octet-stream"
    if suffix in RUNNABLE_SUFFIXES or mime.name() in RUNNABLE_TYPES or binary and os.access(path, os.X_OK):
        return "runnable"
    return "default"


def open_target(target: str, bases: list[Path], reveal: bool = False) -> None:
    target = target.strip()
    if WEB.match(target):
        if reveal or any(c in target for c in "\n\r\0"):
            raise ValueError(tr("links.failed"))
        return _hand(QUrl(target))
    found = split(target, bases)
    if not found:
        raise ValueError(tr("links.missing", path=local(target)[:300]))
    path = Path(found["path"]).resolve()
    if reveal:
        return _hand(QUrl.fromLocalFile(str(path.parent)))
    kind = kind_of(path, found["line"])
    if kind == "editor":
        name, argv = default_editor()
        if not argv:
            _hand(QUrl.fromLocalFile(str(path.parent)))
            raise ValueError(tr("links.no_editor"))
        try:
            return _spawn(argv + editor_args(name, str(path), found["line"], found["col"]))
        except OSError:
            raise ValueError(tr("links.failed")) from None
    if kind == "runnable":
        _hand(QUrl.fromLocalFile(str(path.parent)))
        raise ValueError(tr("links.runnable", name=path.name))
    _hand(QUrl.fromLocalFile(str(path)))


def open_artifact(path: Path, folder: bool = False) -> None:
    """Rezultat zadania: strona HTML idzie do przeglądarki (to jej podgląd), reszta według zasad dla linków."""
    if folder:
        return _hand(QUrl.fromLocalFile(str(path.parent)))
    if path.suffix.lower() in (".html", ".htm"):
        return _hand(QUrl.fromLocalFile(str(path)))
    open_target(str(path), [])
