"""Przeniesienie danych Claude Overlay do AgentRelay.

Dawne pliki są wyłącznie czytane, więc powrót do starej aplikacji zawsze jest możliwy. Dane trafiają najpierw do
katalogu przejściowego, są sprawdzane i dopiero wtedy jedną zmianą nazwy stają się katalogiem AgentRelay. Przerwanie
w dowolnym miejscu kończy się ponowieniem od początku, a zakończona migracja zostawia znacznik i się nie powtarza.

Nie kopiujemy: pamięci podręcznej, logów, kluczy (zostają w magazynie haseł, czytamy je stamtąd) ani drzew roboczych
Gita niezastosowanych zadań. Te ostatnie są zapisane w repozytoriach użytkownika pełną ścieżką, więc zostają na miejscu.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import legacy, paths
from .i18n import tr

log = logging.getLogger(__name__)
MARKER = "migration.json"
STAGING = ".agentrelay-migrating-"  # w nazwie każdego katalogu przejściowego, który sami tworzymy
DATABASE = "history.sqlite3"
SKIP_DATA = {DATABASE, f"{DATABASE}-wal", f"{DATABASE}-shm", f"{DATABASE}-journal"}


class MigrationError(RuntimeError):
    pass


def old_dirs() -> dict[str, Path]:
    return {"config": paths.config_dir().with_name(legacy.APP_ID), "data": paths.default_data_dir().with_name(legacy.APP_ID),
            "state": paths.state_dir().with_name(legacy.APP_ID)}


def custom_data_dir(old: dict[str, Path]) -> Path | None:
    """Katalog danych wskazany w dawnych ustawieniach (`data.dir`); to on, a nie domyślny, jest wtedy w użyciu."""
    try:
        value = json.loads((old["config"] / "settings.json").read_text("utf-8")).get("data.dir", "")
    except (OSError, ValueError, AttributeError):
        return None
    return Path(value) if isinstance(value, str) and value.startswith("/") else None


def beside(source: Path) -> Path:
    """Miejsce kopii danych z katalogu użytkownika: obok niego, a gdy tam nie wolno pisać, w domyślnym katalogu XDG."""
    name = "agentrelay" if source.name == legacy.APP_ID else f"{source.name}-agentrelay"
    target = source.with_name(name)
    return target if os.access(source.parent, os.W_OK) else paths.default_data_dir()


def marker_file() -> Path:
    return paths.config_dir() / MARKER


def status() -> dict:
    try:
        return json.loads(marker_file().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def needed() -> bool:
    old = old_dirs()
    return status().get("state") != "done" and any((old[k] / name).is_file() for k, name in (("data", DATABASE), ("config", "settings.json")))


def _mark(report: dict) -> None:
    paths.private_dir(paths.config_dir())
    tmp = marker_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, marker_file())


@contextmanager
def _locked() -> Iterator[None]:
    paths.private_dir(paths.state_dir())
    with open(paths.state_dir() / "migration.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _counts(database: Path) -> dict[str, int]:
    con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise MigrationError(f"quick_check: {database}")
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'messages_fts%' AND name NOT LIKE 'sqlite_%'")]
        return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in sorted(tables)}
    finally:
        con.close()


def _snapshot(source: Path, target: Path) -> None:
    """Spójna kopia bazy, także z niescalonym dziennikiem WAL."""
    con = sqlite3.connect(source)
    copy = sqlite3.connect(target)
    try:
        con.backup(copy)
    finally:
        copy.close()
        con.close()
    target.chmod(0o600)


def _files(root: Path, skip: set[str] = frozenset()) -> dict[str, str]:
    """Ścieżka względna → suma pliku (albo cel dowiązania)."""
    found = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if name in skip:
            continue
        if path.is_symlink():
            found[name] = f"link:{os.readlink(path)}"
        elif path.is_file():
            with open(path, "rb") as handle:
                found[name] = hashlib.file_digest(handle, "sha256").hexdigest()
    return found


def _backup(old: dict[str, Path], target: Path) -> str:
    """Archiwum tego, co najtrudniej odtworzyć (baza i ustawienia), zanim cokolwiek powstanie po nowej stronie."""
    paths.private_dir(target)
    archive = target / f"before-migration-{time.strftime('%Y-%m-%d-%H%M%S')}.zip"
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        partial = Path(tmp) / "backup.zip"
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
            if (old["data"] / DATABASE).is_file():
                _snapshot(old["data"] / DATABASE, Path(tmp) / DATABASE)
                z.write(Path(tmp) / DATABASE, DATABASE)
            if (old["config"] / "settings.json").is_file():
                z.write(old["config"] / "settings.json", "settings.json")
        partial.chmod(0o600)
        os.replace(partial, archive)
    return str(archive)


def _digest(database: Path) -> str:
    """Odcisk zawartości bazy: wszystkie wiersze wszystkich tabel, niezależnie od układu pliku."""
    con = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        total = hashlib.sha256()
        for (table,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'messages_fts%' "
                                    "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            rows = sum(int.from_bytes(hashlib.sha256(repr(tuple(r)).encode("utf-8", "surrogatepass")).digest(), "big")
                       for r in con.execute(f'SELECT * FROM "{table}"'))
            total.update(f"{table}:{rows % 2 ** 256:x};".encode())
        return total.hexdigest()
    finally:
        con.close()


def _fingerprint(folder: Path) -> dict[str, str]:
    files = {k: v for k, v in _files(folder).items() if k not in SKIP_DATA}
    return {"database": _digest(folder / DATABASE), "files": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()}


def _staging(target: Path, report: dict) -> Path:
    """Nowy, prywatny katalog obok celu. Zapisany w znaczniku, więc po przerwaniu wiadomo, że jest nasz."""
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f".{target.name}{STAGING}", dir=target.parent))
    report["staging"].append(str(folder))
    _mark(report)
    return folder


def _clean_staging(previous: list[str]) -> None:
    """Usuwa wyłącznie pozostałości wcześniejszych prób tej migracji, wymienione w znaczniku."""
    for name in previous:
        folder = Path(name)
        if STAGING in folder.name and folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder, ignore_errors=True)


def _copy_tree(source: Path, target: Path, report: dict, what: str) -> None:
    """Kopiuje katalog przez miejsce przejściowe i porównuje sumy; gotowy katalog pojawia się w jednym kroku."""
    staging = _staging(target, report)
    shutil.copytree(source, staging, symlinks=True, dirs_exist_ok=True)
    copied = _files(staging)
    if copied != _files(source):
        raise MigrationError(f"{what}: copy differs")
    report["files"][what] = len(copied)
    staging.chmod(0o700)
    os.replace(staging, target)


def _data(old: dict[str, Path], target: Path, report: dict) -> None:
    source = old["data"]
    if not (source / DATABASE).is_file():
        return
    if (target / DATABASE).exists():
        # Za przeniesione uznajemy tylko to, co sami tu położyliśmy i co nadal zgadza się ze źródłem.
        manifest = report.get("manifest") or {}
        if (manifest.get("source"), manifest.get("target")) == (str(source), str(target)) \
                and _fingerprint(source) == manifest.get("content") == _fingerprint(target):
            report["data"] = "copied"
            return
        raise MigrationError(tr("migration.conflict", old=str(source), new=str(target)))
    if target.exists():
        if any(target.iterdir()):
            raise MigrationError(f"target is not empty: {target}")
        target.rmdir()
    staging = _staging(target, report)
    shutil.copytree(source, staging, symlinks=True, dirs_exist_ok=True,
                    ignore=lambda folder, names: [n for n in names if Path(folder) == source and n in SKIP_DATA])
    _snapshot(source / DATABASE, staging / DATABASE)
    before, after = _counts(source / DATABASE), _counts(staging / DATABASE)
    if before != after:
        raise MigrationError(f"database differs: {before} != {after}")
    original = {k: v for k, v in _files(source).items() if k not in SKIP_DATA}
    copied = {k: v for k, v in _files(staging).items() if k not in SKIP_DATA}  # dziennik kopii powstaje przy jej sprawdzaniu
    if original != copied:
        raise MigrationError("attachments differ")
    report["rows"], report["files"]["data"] = after, len(copied)
    content = _fingerprint(staging)
    if content != _fingerprint(source):
        raise MigrationError("database differs")
    report["manifest"] = {"source": str(source), "target": str(target), "content": content}
    _mark(report)  # przed podmianą: przerwanie zaraz po niej ma być rozpoznane jako ta sama migracja
    staging.chmod(0o700)
    os.replace(staging, target)
    report["data"] = "copied"


def _check_settings(old: dict[str, Path], target: Path) -> None:
    """Istniejących nowych ustawień nie nadpisujemy, więc muszą wskazywać tę samą bazę, którą przenosimy. Inaczej
    aplikacja otworzyłaby inną, a znacznik sukcesu nie pozwoliłby spróbować ponownie."""
    settings = paths.config_dir() / "settings.json"
    if not (old["data"] / DATABASE).is_file() or not settings.is_file():
        return
    try:
        value = json.loads(settings.read_text("utf-8")).get("data.dir", "")
    except (ValueError, AttributeError) as exc:
        raise MigrationError(f"unreadable settings: {settings}") from exc
    used = Path(value) if value else paths.default_data_dir()
    if used.resolve() != target.resolve():
        raise MigrationError(tr("migration.settings_conflict", settings=str(settings), used=str(used), new=str(target), old=str(old["data"])))


def _settings(old: dict[str, Path], data: Path | None, report: dict) -> None:
    """`data`: nowe miejsce kopii, gdy dawne ustawienia wskazywały własny katalog danych."""
    source, target = old["config"] / "settings.json", paths.config_dir() / "settings.json"
    if not source.is_file() or target.exists():
        return
    raw = source.read_bytes()
    if data is not None:  # dopiero po sprawdzonej kopii: odtąd AgentRelay nie dotyka dawnego katalogu
        values = json.loads(raw)
        values["data.dir"] = "" if data == paths.default_data_dir() else str(data)
        raw = json.dumps(values, ensure_ascii=False, indent=2).encode()
    paths.private_dir(target.parent)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(raw)
    tmp.chmod(0o600)
    os.replace(tmp, target)
    report["settings"] = "copied"


def _worktrees(old: dict[str, Path]) -> list[str]:
    folder = old["state"] / "codex-worktrees"
    return sorted(str(p) for p in folder.glob("*") if p.is_dir()) if folder.is_dir() else []


def run() -> dict:
    """Wykonuje migrację, jeśli jest potrzebna. Zwraca raport (ten sam, który zostaje w znaczniku)."""
    with _locked():
        if not needed():
            return status()
        old = old_dirs()
        target = paths.default_data_dir()
        custom = custom_data_dir(old)
        if custom:
            if not (custom / DATABASE).is_file():  # np. odłączony dysk: lepiej nie startować niż pokazać starą historię
                raise MigrationError(f"data folder from settings is not available: {custom}")
            old["data"], target = custom, beside(custom)
        previous = status()
        _clean_staging(previous.get("staging") or [])
        report = {"state": "copying", "from": {k: str(v) for k, v in old.items()}, "files": {}, "started": time.time(),
                  "backup": previous.get("backup", ""), "manifest": previous.get("manifest"), "staging": []}
        if not report["backup"]:
            # Obok znacznika, nie w katalogu danych: ten powstaje dopiero jako gotowa, sprawdzona całość.
            report["backup"] = _backup(old, paths.config_dir() / "backups")
        _mark(report)
        _check_settings(old, target)
        _data(old, target, report)
        _settings(old, target if custom else None, report)
        if custom:
            report["data_dir"] = str(target)
        review = old["state"] / "review"  # migawki plików do review pracy agenta
        if review.is_dir() and not (paths.state_dir() / "review").exists():
            _copy_tree(review, paths.state_dir() / "review", report, "review")
        report["worktrees_left_in_place"] = _worktrees(old)
        report.update(state="done", finished=time.time(), staging=[])
        _mark(report)
        log.info("Przeniesiono dane Claude Overlay (pliki: %s)", report["files"])
        return report


def integrate(bus) -> None:
    """Jednorazowo po przeniesieniu: zwalnia skróty i autostart dawnej aplikacji, żeby nie kolidowały z nowymi."""
    report = status()
    if report.get("state") != "done" or report.get("integrated"):
        return
    try:
        if bus:
            from .desktop.shortcuts import forget
            forget(legacy.SHORTCUT_COMPONENT)
        report["autostart"] = adopt_autostart()
        _mark({**report, "integrated": True})
    except Exception:
        log.warning("Nie przejęto skrótów lub autostartu dawnej aplikacji", exc_info=True)


def adopt_autostart() -> bool:
    """Autostart starej aplikacji zastępujemy nowym; dawny plik zostaje w katalogu ustawień."""
    old = paths.autostart_file().with_name(f"{legacy.APP_ID}.desktop")
    if not old.is_file():
        return False
    from .desktop import integration
    try:
        integration.set_autostart(True)
    except ValueError:  # uruchomienie z repozytorium, bez instalacji
        return False
    os.replace(old, paths.config_dir() / "legacy-autostart.desktop")
    return True


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        report = run()
    except (MigrationError, OSError, sqlite3.Error) as exc:
        print(f"migration failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
