"""Ustawienia aplikacji: walidowany, atomowo zapisywany plik JSON (bez żadnych sekretów)."""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import paths
from .core import roles
from .i18n import tr

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-6"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _choice(*options: Any) -> Callable[[Any], bool]:
    return lambda v: v in options


def _num(low: float, high: float) -> Callable[[Any], bool]:
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and low <= v <= high


def _bool(v: Any) -> bool:
    return isinstance(v, bool)


def _str(limit: int) -> Callable[[Any], bool]:
    return lambda v: isinstance(v, str) and len(v) <= limit


def _geometry(v: Any) -> bool:
    return v is None or (isinstance(v, list) and len(v) == 4 and all(isinstance(n, (int, float)) for n in v) and v[2] >= 200 and v[3] >= 80)


def _pending(v: Any) -> bool:
    return v is None or (isinstance(v, dict) and set(v) == {"project_id"} and isinstance(v["project_id"], (str, type(None))))


def _claude_panel(v: Any) -> bool:
    return isinstance(v, dict) and set(v) == {"open", "mode"} and isinstance(v["open"], bool) and v["mode"] in ("chat", "workshop")


def _history(v: Any) -> bool:
    """Stan panelu z historią: zakładka, otwarty projekt i zwinięte foldery (Codex dodaje zwinięcie edytora)."""
    checks = {"filter": _choice("all", "recent", "favorite", "archived"), "project": lambda x: x is None or _str(64)(x),
              "closed": lambda x: isinstance(x, list) and len(x) <= 500 and all(_str(64)(i) for i in x), "collapsed": _bool,
              "liveClosed": _bool}
    return isinstance(v, dict) and all(k in checks and checks[k](x) for k, x in v.items())


def _path(v: Any) -> bool:
    return v == "" or (isinstance(v, str) and v.startswith("/"))


def valid_base_url(v: Any) -> bool:
    """Klucz API wolno wysłać tylko po HTTPS albo do własnego komputera."""
    if v == "":
        return True
    if not isinstance(v, str):
        return False
    try:
        url = urlparse(v)
    except ValueError:
        return False
    return url.scheme == "https" and bool(url.hostname) or url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")


SHORTCUTS = {
    # id: (domyślny skrót, etykieta, czy domyślnie globalny, czy może być globalny)
    "toggle": ("Ctrl+Space", tr("shortcut.toggle"), True, True),
    "new": ("Ctrl+Shift+Space", tr("shortcut.new"), True, True),
    "screenshot": ("Ctrl+Shift+S", tr("shortcut.screenshot"), True, True),
    "look": ("Ctrl+Alt+S", tr("shortcut.look"), True, True),
    "codex": ("Ctrl+Alt+Space", tr("shortcut.codex"), True, True),
    "clipboard": ("Ctrl+Shift+V", tr("shortcut.clipboard"), False, True),
    "search": ("Ctrl+Shift+F", tr("shortcut.search"), False, True),
    "send": ("Ctrl+Return", tr("shortcut.send"), False, False),
    "hide": ("Escape", tr("shortcut.hide"), False, False),
}

PAD_ACTIONS = ("confirm", "back", "send", "keyboard", "new", "screenshot", "sidebar", "context", "settings", "stop",
               "prev_chat", "next_chat", "page_up", "page_down", "compose", "look", "none")
PAD_DEFAULT = {
    "south": "confirm", "east": "back", "west": "compose", "north": "keyboard",
    "l1": "prev_chat", "r1": "next_chat", "l2": "page_up", "r2": "page_down",
    "start": "send", "select": "sidebar", "l3": "new", "r3": "screenshot",
}

# Dawne nazwy ustawień: zadania przestały być sprawą samego Codexa. Wartości użytkownika zostają.
RENAMED = {"codex.workers": "tasks.workers", "codex.autonomy": "tasks.autonomy", "codex.isolation": "tasks.isolation",
           "codex.context": "tasks.context", "codex.git": "tasks.git", "codex.task_timeout": "tasks.timeout"}

SPEC: dict[str, tuple[Any, Callable[[Any], bool]]] = {
    "appearance.theme": ("dark", _choice("dark", "midnight", "light", "system")),
    "appearance.font_size": (15, _num(11, 26)),
    "appearance.sidebar_width": (272, _num(200, 480)),
    "appearance.context_width": (300, _num(220, 520)),
    "appearance.density": ("comfortable", _choice("compact", "comfortable", "touch")),
    "appearance.animations": (True, _bool),
    "appearance.sidebar_open": (True, _bool),
    "appearance.context_open": (False, _bool),
    "appearance.threads_open": (False, _bool),
    "appearance.threads_scope": ("project", _choice("project", "all")),
    "appearance.history": ({"filter": "all", "project": None, "closed": []}, _history),
    "session.pending": (None, _pending),  # aktywna, niezapisana nowa rozmowa: jej projekt; ustawia aplikacja
    "overlay.opacity": (0.96, _num(0.3, 1.0)),
    "overlay.always_on_top": (True, _bool),
    "overlay.frameless": (True, _bool),
    "overlay.mode": ("overlay", _choice("overlay", "mini")),
    "overlay.on_blur": ("stay", _choice("stay", "hide")),
    "overlay.open_with": ("last", _choice("last", "new")),
    "overlay.geometry": (None, _geometry),
    "overlay.mini_geometry": (None, _geometry),
    "window.geometry": (None, _geometry),
    "window.fullscreen": (False, _bool),
    "window.close_to_tray": (True, _bool),
    "shortcuts.keys": ({k: v[0] for k, v in SHORTCUTS.items()},
                       lambda v: isinstance(v, dict) and all(k in SHORTCUTS and isinstance(s, str) and len(s) < 60 for k, s in v.items())),
    "shortcuts.global": ({k: v[2] for k, v in SHORTCUTS.items() if v[3]},
                         lambda v: isinstance(v, dict) and all(k in SHORTCUTS and SHORTCUTS[k][3] and _bool(b) for k, b in v.items())),
    "composer.enter_sends": (True, _bool),
    "claude.model": (DEFAULT_MODEL, lambda v: isinstance(v, str) and 0 < len(v) < 120),
    "claude.effort": ("medium", _choice(*EFFORTS)),
    "claude.max_tokens": (64000, _num(256, 128000)),
    "claude.system": ("", _str(100_000)),
    "claude.show_thinking": (True, _bool),
    "claude.fallback": (True, _bool),
    "claude.can_look": (True, _bool),
    "claude.timeout": (600, _num(15, 3600)),
    "claude.retries": (2, _num(0, 8)),
    "claude.base_url": ("", valid_base_url),
    "tools.mode": ("off", _choice("off", "ask", "full")),
    "tools.folder": ("", lambda v: v == "" or (isinstance(v, str) and v.startswith("/"))),
    "limits.file_mb": (32, _num(1, 32)),
    "limits.text_kb": (2048, _num(16, 8192)),
    "limits.image_edge": (2576, _num(512, 8000)),
    "data.dir": ("", lambda v: v == "" or (isinstance(v, str) and v.startswith("/"))),
    "data.auto_backup": (True, _bool),
    "data.backup_keep": (7, _num(1, 60)),
    "gamepad.enabled": (True, _bool),
    "gamepad.map": (PAD_DEFAULT, lambda v: isinstance(v, dict) and all(k in PAD_DEFAULT and a in PAD_ACTIONS for k, a in v.items())),
    "gamepad.deadzone": (0.35, _num(0.1, 0.9)),
    "gamepad.repeat_ms": (140, _num(60, 500)),
    "gamepad.scroll_speed": (1.0, _num(0.2, 4.0)),
    "gamepad.auto_keyboard": (True, _bool),
    "roles": ({}, roles.valid_roles),
    "roles.custom": ([], roles.valid_custom),
    "roles.profile": ("", _str(60)),
    "profiles": ({}, roles.valid_profiles),
    "context.budget": (60_000, _num(4000, 600_000)),  # przybliżone tokeny historii wysyłanej z wiadomością
    "tasks.fallback": ("", _str(30)),  # dostawca przejmujący zadanie po wyczerpaniu limitu; pusty: wyłączone
    "codex.enabled": (True, _bool),
    "codex.autodetect": (True, _bool),
    "codex.path": ("", _path),  # ścieżki ustawia tylko natywny dialog, nigdy strona
    "codex.workdir": ("", _path),
    "codex.model": ("", _str(120)),  # pusty: domyślny model Codexa
    "codex.effort": ("", _str(30)),
    "codex.mode": ("chat", _choice("chat", "workshop", "worker")),
    "codex.monitor": ("", _str(100)),
    "codex.always_on_top": (False, _bool),
    "codex.docked": (False, _bool),
    "codex.compact": (False, _bool),
    "codex.sidebar": (True, _bool),
    "codex.panel": (False, _bool),  # prawy panel kontekstu (nazwa `tasks.context` to polityka wysyłanego kontekstu)
    "codex.threads_open": (False, _bool),
    "codex.threads_scope": ("project", _choice("project", "all")),
    "codex.history": ({"filter": "all", "project": None, "closed": [], "collapsed": False}, _history),
    "codex.claude_panel": ({"open": False, "mode": "chat"}, _claude_panel),  # panel „Ask Codex” nad edytorem Claude
    "codex.can_look": (False, _bool),  # model sam prosi o zrzut ekranu; domyślnie nie, bo to nowe dane dla OpenAI
    "codex.geometry": (None, _geometry),
    "codex.compact_geometry": (None, _geometry),
    "codex.refresh": (True, _bool),
    "codex.refresh_seconds": (60, _num(20, 3600)),
    "codex.notify": (True, _bool),
    "codex.warn_percent": (80, _num(10, 99)),
    "codex.reserve_percent": (20, _num(0, 90)),
    "tasks.workers": (2, _num(1, 8)),
    "tasks.autonomy": ("semi", _choice("manual", "semi", "autonomous")),
    "codex.delegation": (True, _bool),  # czy Claude w ogóle dostaje narzędzia Codexa
    "tasks.context": ("project", _choice("minimal", "project")),
    "tasks.isolation": ("worktree", _choice("worktree", "shared")),
    "tasks.git": (True, _bool),
    "tasks.timeout": (1200, _num(60, 14400)),
}


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path or paths.config_dir() / "settings.json"
        self._lock = threading.RLock()
        self._values: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("oczekiwano obiektu")
        except FileNotFoundError:
            return
        except (ValueError, OSError) as exc:
            log.error("Uszkodzone ustawienia (%s) — zachowuję kopię .bad i wracam do domyślnych", exc)
            try:
                os.replace(self.path, self.path.with_suffix(".bad"))
            except OSError:
                pass
            return
        for old, new in RENAMED.items():
            if old in raw:
                raw.setdefault(new, raw.pop(old))
        for key, value in raw.items():
            if key in SPEC and SPEC[key][1](value):
                self._values[key] = value
            else:
                log.warning("Pomijam niepoprawne ustawienie %s", key)

    def __getitem__(self, key: str) -> Any:
        default = SPEC[key][0]
        with self._lock:
            value = self._values.get(key, default)
        if key in ("roles", "profiles"):  # zwykłe słowniki, bez dokładania domyślnych kluczy
            return json.loads(json.dumps(value))
        if isinstance(default, dict):  # nowe klucze słowników dostają wartości domyślne
            return {**default, **value}
        return value

    def all(self) -> dict[str, Any]:
        return {key: self[key] for key in SPEC}

    def set(self, key: str, value: Any) -> None:
        self.update({key: value})

    def update(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            if key not in SPEC:
                raise ValueError(tr("config.unknown_setting", key=key))
            if not SPEC[key][1](value):
                raise ValueError(tr("config.bad_value", key=key))
        with self._lock:
            self._values.update(values)
            paths.private_dir(self.path.parent)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._values, ensure_ascii=False, indent=2), "utf-8")
            tmp.chmod(0o600)
            os.replace(tmp, self.path)

    def data_dir(self) -> Path:
        return Path(self["data.dir"]) if self["data.dir"] else paths.default_data_dir()
