"""Ścieżki zgodne z XDG. Wszystko żyje w katalogu domowym użytkownika."""
from __future__ import annotations

import os
from pathlib import Path

from . import APP_ID


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var, "")
    return Path(value) if value.startswith("/") else Path.home() / default


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / APP_ID


def default_data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / APP_ID


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache") / APP_ID


def state_dir() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / APP_ID


def autostart_file() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "autostart" / f"{APP_ID}.desktop"


def private_dir(path: Path) -> Path:
    """Tworzy katalog dostępny tylko dla właściciela."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


WEB_DIR = Path(__file__).parent / "web"
