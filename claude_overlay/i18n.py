"""Język interfejsu (polski lub angielski) i katalog tekstów z `strings.json`.

Tylko biblioteka standardowa: skrypty instalacyjne uruchamiają ten plik systemowym Pythonem,
zanim powstanie środowisko aplikacji (`python3 i18n.py klucz nazwa=wartość`).
"""
from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Mapping

LANGUAGES = ("pl", "en")  # kolejność odpowiada parom w strings.json
STRINGS: dict[str, list[str]] = json.loads(Path(__file__).with_name("strings.json").read_text("utf-8"))


def in_game_mode(env: Mapping[str, str] = os.environ) -> bool:
    return "gamescope" in env.get("XDG_CURRENT_DESKTOP", "").lower() or bool(env.get("GAMESCOPE_WAYLAND_DISPLAY"))


def is_polish(value: str) -> bool:
    """„pl”, „pl_PL.UTF-8”, „polish” itp."""
    return re.split(r"[_\-.@]", value.strip().lower(), maxsplit=1)[0] in ("pl", "polish")


def _meaningful(value: str) -> str:
    """Pierwszy język z listy; „C” i „POSIX” oznaczają brak wyboru."""
    first = next((p for p in value.split(":") if p.strip()), "").strip()
    return "" if first.split(".")[0].upper() in ("C", "POSIX") else first


def session_language(env: Mapping[str, str]) -> str:
    """Kolejność jak w gettext."""
    return next((v for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG") if (v := _meaningful(env.get(name, "")))), "")


def steam_language(home: Path) -> str:
    """Język klienta Steam: w trybie gry to jest „język SteamOS” wybrany przez użytkownika."""
    try:
        text = (home / ".steam" / "registry.vdf").read_text("utf-8", "replace")
    except OSError:
        return ""
    path: list[str] = []
    found: dict[str, str] = {}
    key = None
    for quoted, brace in re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', text):
        if brace == "{":
            path.append((key or "").lower())
            key = None
        elif brace == "}":
            del path[-1:]
            key = None
        elif key is None:
            key = quoted
        else:
            if key.lower() == "language":
                found["/".join(path)] = quoted
            key = None
    base = "registry/hkcu/software/valve/steam"
    return found.get(base) or found.get(f"{base}/steamglobal") or ""


def plasma_language(config: Path) -> str:
    """Ustawienia regionalne KDE, gdy proces nie dostał ich w środowisku."""
    try:
        lines = (config / "plasma-localerc").read_text("utf-8", "replace").splitlines()
    except OSError:
        return ""
    values: dict[tuple[str, str], str] = {}
    section = ""
    for line in map(str.strip, lines):
        if line.startswith("["):
            section = line.strip("[]")
        else:
            key, sep, value = line.partition("=")
            if sep:
                values[section, key] = value
    return next((v for k in (("Translations", "LANGUAGE"), ("Formats", "LC_MESSAGES"), ("Formats", "LANG")) if (v := _meaningful(values.get(k, "")))), "")


def detect(env: Mapping[str, str] = os.environ, home: Path | None = None) -> str:
    """Pierwsze źródło, które cokolwiek mówi, rozstrzyga. Polski → „pl”, wszystko inne i brak → „en”.

    Na pulpicie język ustawia sesja KDE. W trybie gry sesja ma domyślny z systemu (en_US),
    a wybór użytkownika zna tylko Steam, więc tam pytamy najpierw jego.
    """
    home = home or Path.home()
    config = env.get("XDG_CONFIG_HOME", "")
    sources = [lambda: session_language(env),
               lambda: plasma_language(Path(config) if config.startswith("/") else home / ".config"),
               lambda: steam_language(home)]
    if in_game_mode(env):
        sources.insert(0, sources.pop())
    sources.insert(0, lambda: env.get("CLAUDE_OVERLAY_LANG", ""))  # wymuszenie: testy i diagnostyka
    value = next((v for source in sources if (v := source())), "")
    return "pl" if is_polish(value) else "en"


@lru_cache(maxsize=None)
def language() -> str:
    """Ustalany raz na uruchomienie."""
    return detect()


def tr(key: str, /, **params: object) -> str:
    text = STRINGS[key][LANGUAGES.index(language())]
    return text.format(**params) if params else text


def catalog() -> dict[str, str]:
    """Teksty w bieżącym języku dla strony."""
    return {key: tr(key) for key in STRINGS}


if __name__ == "__main__":
    print(tr(sys.argv[1], **dict(a.split("=", 1) for a in sys.argv[2:])))
