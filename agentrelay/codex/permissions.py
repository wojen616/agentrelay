"""Czy zadanie delegowane przez Claude może ruszyć samo, czy czeka na zgodę użytkownika.

To bramka przed startem. W trakcie pracy granic pilnuje sandbox Codexa, a każda jego prośba o wyjście poza nie
trafia do użytkownika niezależnie od poziomu autonomii. Pełnego dostępu (danger-full-access) nie ma w ogóle.
"""
from __future__ import annotations

from pathlib import Path

OPERATIONS = ("read", "test", "write")
LEVELS = ("manual", "semi", "autonomous")
REACH = ("chat", *OPERATIONS)  # od najmniejszych uprawnień; tryb rozmowy to jeden z nich


def reach(provider: str, access: str | None, tools_mode: str) -> str:
    """Co naprawdę może rozmowa u tego dostawcy (`codex`, `plan`, API). Bez wybranego trybu Codex i API rozmawiają
    bez plików, a Claude przez plan działa według ustawienia swoich narzędzi."""
    if provider == "codex":
        return access if access in OPERATIONS else "chat"
    if provider != "plan":
        return "chat"
    if access in REACH:
        return access
    return "write" if tools_mode != "off" else "chat"


def lower(a: str, b: str) -> str:
    return min(a, b, key=REACH.index)


def exceeds(operation: str, level: str | None) -> bool:
    """Czy praca wymaga więcej, niż ma rozmowa, która ją zleca. `level` None: zlecający nie jest rozmową."""
    return level is not None and REACH.index(operation) > REACH.index(level)


def inside(folder: str, roots: list[str]) -> bool:
    try:
        path = Path(folder).resolve()
        return any(path.is_relative_to(Path(r).resolve()) for r in roots if r)
    except OSError:
        return False


def decide(operation: str, folder: str, level: str, roots: list[str], granted: set[tuple[str, str]]) -> str:
    """„auto” albo „ask”. `folder` pusty: sama konsultacja bez plików. `roots`: foldery wskazane przez użytkownika."""
    if level == "manual" or operation not in OPERATIONS:
        return "ask"
    if not folder:
        return "auto" if operation == "read" else "ask"
    approved = inside(folder, roots)
    if level == "autonomous":
        return "auto" if approved else "ask"
    if operation == "read" and approved:
        return "auto"
    return "auto" if (str(Path(folder).resolve()), operation) in granted else "ask"


def sandbox(operation: str) -> str:
    """Testy i zapis dostają zapis wyłącznie w katalogu zadania; sieć jest wyłączona w obu."""
    return "read-only" if operation == "read" else "workspace-write"
