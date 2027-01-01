"""Migawki plików projektu przed turą Claude i po niej: z nich wiadomo, co zmieniło zadanie, a co było tam wcześniej.

Migawka to drzewo Git w osobnym repozytorium w katalogu stanu aplikacji, z folderem projektu jako drzewem roboczym.
Repozytorium użytkownika służy tylko do odczytu (lista plików), więc nic w nim nie powstaje, a projekt bez Gita
działa tak samo.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
import subprocess
import threading
from pathlib import Path

from .detect import environment
from .isolation import SAFE, git

MAX_FILES = 8000
MAX_BYTES = 300 * 1024 * 1024
MAX_FILE = 5 * 1024 * 1024
# Foldery, które bez Gita (a więc i bez .gitignore) tylko zapchałyby migawkę.
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".dev"}
# Treści tych plików nie wklejamy do zlecenia; na liście zmian zostają.
SECRETS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "id_rsa*", "id_ed25519*", "credentials.json", ".netrc")


class Unavailable(Exception):
    """`str()` to klucz powodu: home, too_big, missing, no_git, error."""


def is_secret(path: str) -> bool:
    return any(fnmatch.fnmatch(Path(path).name, pattern) for pattern in SECRETS)


def root_of(folder: str) -> str:
    """Katalog główny repozytorium, a bez Gita sam folder."""
    if not folder or not Path(folder).is_dir():
        raise Unavailable("missing")
    if not shutil.which("git"):
        raise Unavailable("no_git")
    top = git(folder, "rev-parse", "--show-toplevel", check=False)
    root = Path(top.stdout.decode("utf-8", "surrogateescape").rstrip("\n") if not top.returncode else folder).resolve()
    if root == Path(root.anchor) or Path.home().resolve().is_relative_to(root):
        raise Unavailable("home")
    return str(root)


def listing(root: str) -> list[str]:
    """Pliki projektu względem `root`. W repozytoriach (także zagnieżdżonych) obowiązuje .gitignore."""
    found: list[str] = []
    total = 0

    def add(path: str, relative: str) -> None:
        nonlocal total
        try:
            info = os.lstat(path)
        except OSError:
            return
        if not os.path.islink(path) and (info.st_size > MAX_FILE or not os.access(path, os.R_OK)):
            return
        total += info.st_size
        found.append(relative)
        if len(found) > MAX_FILES or total > MAX_BYTES:
            raise Unavailable("too_big")

    def visit(folder: str, prefix: str) -> None:
        if os.path.exists(os.path.join(folder, ".git")):
            done = git(folder, "--no-optional-locks", "ls-files", "-co", "--exclude-standard", "-z", check=False)
            if done.returncode:
                raise Unavailable("error")
            for name in dict.fromkeys(done.stdout.decode("utf-8", "surrogateescape").split("\0")):
                path = os.path.join(folder, name.rstrip("/"))
                if not name:
                    continue
                if os.path.isdir(path) and not os.path.islink(path):  # submoduł albo zagnieżdżone repozytorium
                    if os.path.exists(os.path.join(path, ".git")):
                        visit(path, f"{prefix}{name.rstrip('/')}/")
                elif os.path.isfile(path) or os.path.islink(path):
                    add(path, prefix + name)
            return
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in SKIP_DIRS and os.access(entry.path, os.R_OK | os.X_OK):
                        visit(entry.path, f"{prefix}{entry.name}/")
                elif entry.is_file(follow_symlinks=False) or entry.is_symlink():
                    add(entry.path, prefix + entry.name)

    visit(root, "")
    return found


class Shadow:
    """Osobne repozytorium migawek jednego folderu."""
    _lock = threading.Lock()  # indeks jest wspólny dla rozmów pracujących w tym samym folderze

    def __init__(self, base: Path, root: str):
        self.root = root
        self.dir = base / hashlib.sha1(root.encode("utf-8", "surrogateescape")).hexdigest()[:16]

    def _env(self) -> dict[str, str]:
        # Bez konfiguracji użytkownika: żadnych filtrów, hooków ani zamiany końców wierszy.
        return {**environment(), "GIT_DIR": str(self.dir), "GIT_WORK_TREE": self.root, "GIT_INDEX_FILE": str(self.dir / "snapshot.index"),
                "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}

    def command(self, *args: str) -> list[str]:
        return ["git", "--git-dir", str(self.dir), *args]

    def _git(self, *args: str, data: bytes | None = None) -> bytes:
        done = subprocess.run(["git", "--literal-pathspecs", *SAFE, *args], cwd=self.root, env=self._env(), input=data, capture_output=True,
                              timeout=120, stdin=subprocess.DEVNULL if data is None else None)
        if done.returncode:
            raise Unavailable("error")
        return done.stdout

    def _names(self, *args: str) -> list[str]:
        return [n for n in self._git(*args).decode("utf-8", "surrogateescape").split("\0") if n]

    def take(self) -> str:
        """Identyfikator drzewa z obecną treścią plików."""
        files = listing(self.root)
        with self._lock:
            if not (self.dir / "HEAD").exists():
                self.dir.mkdir(parents=True, exist_ok=True)
                self.dir.chmod(0o700)
                subprocess.run(["git", "init", "-q", "--bare", str(self.dir)], env=environment(), capture_output=True, check=True, timeout=60)
                subprocess.run(["git", "--git-dir", str(self.dir), "config", "core.bare", "false"], env=environment(), check=True, timeout=60)
            stale = set(self._names("ls-files", "-z")) - set(files)
            pack = lambda names: "".join(f"{n}\0" for n in names).encode("utf-8", "surrogateescape")
            if stale:
                self._git("update-index", "--force-remove", "-z", "--stdin", data=pack(sorted(stale)))
            if files:
                self._git("update-index", "--add", "--remove", "--replace", "-z", "--stdin", data=pack(files))
            return self._git("write-tree").decode().strip()

    def exists(self, tree: str) -> bool:
        try:
            self._git("cat-file", "-e", f"{tree}^{{tree}}")
        except (Unavailable, OSError):
            return False
        return True

    def changed(self, before: str, after: str) -> dict[str, str]:
        """{ścieżka: A|M|D|T}"""
        if before == after:
            return {}
        parts = self._names("diff-tree", "-r", "--no-renames", "--name-status", "-z", before, after)
        return dict(zip(parts[1::2], parts[::2]))

    def patch(self, before: str, after: str, paths: list[str]) -> str:
        paths = [p for p in paths if not is_secret(p)]
        out: list[bytes] = []
        for start in range(0, len(paths), 200):  # długa lista nie zmieściłaby się w wierszu poleceń
            out.append(self._git("diff-tree", "-r", "-p", "--no-renames", "--no-ext-diff", "--no-textconv", before, after, "--", *paths[start:start + 200]))
        return b"".join(out).decode("utf-8", "replace")
