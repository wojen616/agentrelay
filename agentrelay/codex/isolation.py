"""Zadania z zapisem dostają osobne drzewo robocze Git; do plików użytkownika trafiają dopiero po przejrzeniu.

Zmiany są nakładane jako łatka na katalog roboczy (bez commita). Plik z niezapisanymi w Git zmianami użytkownika
nigdy nie jest nadpisywany: wtedy integracja odmawia i niczego nie rusza.
"""
from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from pathlib import Path

from ..i18n import tr
from .detect import environment

# Bez hooków, zewnętrznych narzędzi diff i obserwatora plików: te polecenia mają tylko czytać i przenosić zmiany.
SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false")


class GitError(ValueError):
    pass


def git(folder: str | Path, *args: str, data: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", "-C", str(folder), *SAFE, *args], input=data, capture_output=True, env=environment(), timeout=120,
                          stdin=subprocess.DEVNULL if data is None else None)
    if check and done.returncode:
        raise GitError(tr("codex.git_failed", detail=done.stderr.decode("utf-8", "replace").strip()[:300]))
    return done


def repo_of(folder: str) -> str | None:
    """Katalog główny repozytorium z co najmniej jednym commitem albo None."""
    if not folder or not shutil.which("git") or not Path(folder).is_dir():
        return None
    top = git(folder, "rev-parse", "--show-toplevel", check=False)
    if top.returncode or git(folder, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode:
        return None
    return top.stdout.decode().strip()


def dirty(repo: str) -> set[str]:
    """Pliki zmienione, dodane lub nieśledzone, których commit nie zawiera."""
    raw = git(repo, "status", "--porcelain", "-z", "--untracked-files=all").stdout.decode("utf-8", "surrogateescape").split("\0")
    out, items = set(), iter(raw)
    for item in items:
        if len(item) > 3:
            out.add(item[3:])
            if item[0] in "RC":
                out.add(next(items, ""))
    return out - {""}


def create(repo: str, task: str, base_dir: Path, start: str = "", private: bool = False) -> tuple[str, str, str]:
    """Zwraca (drzewo robocze, gałąź, commit bazowy). `private`: jednorazowa kopia do testów jest osobnym klonem,
    więc to, co w niej powstanie (także z niezatwierdzonych plików), nie trafia do magazynu obiektów użytkownika."""
    base_dir.mkdir(parents=True, exist_ok=True)
    base_dir.chmod(0o700)
    tree, branch = base_dir / task, f"codex/task-{task}"
    if tree.exists():  # może w nim leżeć niezastosowana praca: tego nie kasuje nikt poza jawnym odrzuceniem
        raise GitError(tr("codex.tree_taken", folder=tree))
    base = start or git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    if private:
        git(repo, "clone", "-q", "--shared", "--no-checkout", repo, str(tree))
        git(tree, "remote", "remove", "origin")
        git(tree, "checkout", "-q", "-b", branch, base)
    else:
        git(repo, "worktree", "add", "-q", "-b", branch, str(tree), base)
    return str(tree), branch, base


def has_branch(repo: str, task: str) -> bool:
    return git(repo, "rev-parse", "--verify", "-q", f"refs/heads/codex/task-{task}", check=False).returncode == 0


def changes(tree: str, base: str) -> dict:
    """Wszystkie zmiany zadania względem commita bazowego, także nowe pliki."""
    git(tree, "add", "-A")
    args = ("diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv")
    names = git(tree, *args, "--name-status", "-z", base).stdout.decode("utf-8", "surrogateescape").split("\0")
    files = [{"path": path, "status": status} for status, path in zip(names[::2], names[1::2])]
    return {"files": files, "patch": git(tree, *args, "--binary", base).stdout, "stat": git(tree, *args, "--shortstat", base).stdout.decode().strip()}


def copy_changes(source: str, base: str, target: str) -> None:
    """Przenosi niezintegrowane zmiany jednego drzewa na drugie z tym samym commitem bazowym."""
    if patch := changes(source, base)["patch"]:
        git(target, "apply", "--whitespace=nowarn", data=patch)


def _through_link(repo: str, path: str) -> bool:
    """Czy po stronie użytkownika któryś katalog na drodze do pliku jest dowiązaniem."""
    return any((Path(repo) / parent).is_symlink() for parent in Path(path).parents if parent.parts)


def _target(repo: str, tree: str, path: str, make: bool) -> Path | None:
    """Miejsce pliku w drzewie roboczym, do którego nie prowadzi żadne dowiązanie. Dowiązanie albo plik, który
    u użytkownika stał się zwykłym katalogiem, znika z drzewa; inne dowiązanie to odmowa. None: nie ma czego ruszać."""
    parts = Path(path).parts
    if Path(path).is_absolute() or ".." in parts:
        raise GitError(tr("codex.outside_tree", path=path))
    at = Path(tree)
    for depth, part in enumerate(parts[:-1], 1):
        at = at / part
        source = Path(repo, *parts[:depth])
        if at.is_symlink() or at.exists() and not at.is_dir():
            if source.is_dir() and not source.is_symlink():
                at.unlink()
            elif make:
                raise GitError(tr("codex.outside_tree", path=path))
            else:
                return None
        if not at.exists():
            if not make:
                return None
            at.mkdir()
    return at / parts[-1]


def folder_in(tree: str, repo: str, folder: str) -> Path:
    """Odpowiednik katalogu użytkownika w drzewie roboczym; dowiązanie nie może wyprowadzić pracy poza drzewo."""
    inside = Path(tree) / Path(folder).resolve().relative_to(Path(repo).resolve())
    if not inside.resolve().is_relative_to(Path(tree).resolve()):
        raise GitError(tr("codex.outside_tree", path=folder))
    inside.mkdir(parents=True, exist_ok=True)
    return inside


def seed(repo: str, tree: str, paths: set[str]) -> str:
    """Pliki nałożone wcześniej na projekt, a jeszcze niezacommitowane, stają się punktem startu drzewa zadania.
    Commit zostaje na gałęzi zadania. Zwraca nowy commit bazowy."""
    present = lambda path: (Path(repo) / path).is_symlink() or (Path(repo) / path).exists()
    # Najpierw usunięcia (od najgłębszych): plik zastępujący katalog trafia wtedy w wolne miejsce.
    for path in sorted(paths, key=lambda p: (present(p), -p.count("/") if not present(p) else p.count("/"))):
        source = Path(repo) / path
        if not present(path):
            if target := _target(repo, tree, path, make=False):
                target.unlink(missing_ok=True)
        elif source.is_file() and not source.is_symlink() and not _through_link(repo, path):
            target = _target(repo, tree, path, make=True)
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            target.unlink(missing_ok=True)  # dawne dowiązanie: kopia nie może pójść tam, gdzie ono prowadzi
            shutil.copy2(source, target, follow_symlinks=False)
    git(tree, "add", "-A")
    git(tree, "-c", "user.name=AgentRelay", "-c", "user.email=worker@localhost", "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "--no-verify", "-m", "Worker: stan z poprzednich zadań")
    return git(tree, "rev-parse", "HEAD").stdout.decode().strip()


def unchanged_since(repo: str, tree: str, base: str, path: str) -> bool:
    """Czy plik użytkownika jest dokładnie taki jak w punkcie startu zadania (wtedy łatka niczego mu nie nadpisze)."""
    file = Path(repo) / path
    old = git(tree, "show", f"{base}:{path}", check=False)
    if old.returncode:
        return not file.exists()
    return file.is_file() and file.read_bytes() == old.stdout


def within(path: str, scope: list[str]) -> bool:
    return any(path == s or path.startswith(s.rstrip("/") + "/") or fnmatch.fnmatch(path, s) for s in (x.removeprefix("./") for x in scope))


GLOB = re.compile(r"[*?\[\]]")


def _meet(a: str, b: str) -> bool:
    """Czy dwa wpisy zakresu mogą dotyczyć tego samego pliku. Przy wzorcach ostrożnie: rozłączne są tylko te, których
    stałe początki albo stałe końce się wykluczają."""
    globs = [x for x in (a, b) if GLOB.search(x)]
    if not globs:
        return within(a, [b]) or within(b, [a])
    head = lambda x: GLOB.split(x)[0]
    if len(globs) == 2:
        tail = lambda x: GLOB.split(x)[-1]
        return ((head(a).startswith(head(b)) or head(b).startswith(head(a)))
                and (tail(a).endswith(tail(b)) or tail(b).endswith(tail(a))))
    pattern, plain = (a, b) if globs[0] == a else (b, a)
    # Zwykła ścieżka obejmuje siebie i wszystko pod sobą.
    return fnmatch.fnmatch(plain, pattern) or head(pattern).startswith(plain + "/") or (plain + "/").startswith(head(pattern))


def overlaps(a: list[str], b: list[str]) -> bool:
    """Czy dwa zakresy plików mogą się nakładać. Pusty zakres oznacza całe repozytorium."""
    clean = lambda scope: [x.removeprefix("./").rstrip("/") for x in scope]
    return not a or not b or any(_meet(x, y) for x in clean(a) for y in clean(b))


def review(repo: str, tree: str, base: str, scope: list[str]) -> dict:
    """Diff i przeszkody w integracji: konflikty z niezapisanymi zmianami i pliki spoza zakresu."""
    found = changes(tree, base)
    paths = [f["path"] for f in found["files"]]
    conflicts = sorted(p for p in dirty(repo) & set(paths) if not unchanged_since(repo, tree, base, p))
    applies = not found["patch"] or git(repo, "apply", "--check", "--whitespace=nowarn", data=found["patch"], check=False).returncode == 0
    return {"files": found["files"], "stat": found["stat"], "diff": found["patch"].decode("utf-8", "replace"), "conflicts": conflicts,
            "applies": applies, "outside": [p for p in paths if scope and not within(p, scope)]}


def apply(repo: str, tree: str, base: str, scope: list[str], allow_outside: bool = False) -> list[str]:
    state = review(repo, tree, base, scope)
    if state["conflicts"]:
        raise GitError(tr("codex.conflict_dirty", files=", ".join(state["conflicts"][:8])))
    if state["outside"] and not allow_outside:
        raise GitError(tr("codex.conflict_scope", files=", ".join(state["outside"][:8])))
    if not state["files"]:
        raise GitError(tr("codex.no_changes"))
    if not state["applies"]:
        raise GitError(tr("codex.conflict_apply"))
    git(repo, "apply", "--whitespace=nowarn", data=changes(tree, base)["patch"])
    return [f["path"] for f in state["files"]]


def remove(repo: str, tree: str, branch: str) -> None:
    if tree:
        git(repo, "worktree", "remove", "--force", tree, check=False)
        shutil.rmtree(tree, ignore_errors=True)
        git(repo, "worktree", "prune", check=False)
    if branch.startswith("codex/task-"):
        git(repo, "branch", "-D", branch, check=False)
