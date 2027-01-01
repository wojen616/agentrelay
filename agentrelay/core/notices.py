"""Które powiadomienia pokazać. Typy można wyciszać osobno; o tym samym nie przypominamy dwa razy."""
from __future__ import annotations

TYPES = ("completed", "failed", "approval", "input", "limit", "crash", "artifact")


def valid_muted(value: object) -> bool:
    return isinstance(value, list) and all(v in TYPES for v in value)


def allowed(kind: str, muted: list[str], files: int = 0) -> bool:
    """Wyciszone „ukończenie” nie zabiera wiadomości o nowych plikach, jeśli te nie są wyciszone."""
    if kind == "completed" and files and "artifact" not in muted:
        return True
    return kind not in muted
