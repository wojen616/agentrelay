"""Czy Codex jest w systemie, w jakiej wersji, czy jest zalogowany i co potrafi. Nie wysyła zapytań do modelu."""
from __future__ import annotations

import glob
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Zmienne, których Codex nie dostaje: poświadczenia i ustawienia drugiego dostawcy, klucze naliczające opłaty
# poza subskrypcją oraz to, co w środowisku nakładki i Steam psuje obce programy.
HIDDEN = ("ANTHROPIC_", "CLAUDE", "OPENAI_API_KEY", "CODEX_API_KEY", "LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHON")
# Instalacje w przestrzeni użytkownika. Z menu i ze Steam PATH bywa ubogi.
PLACES = (
    ".local/bin/codex", ".codex/packages/standalone/current/bin/codex", ".npm-global/bin/codex", ".npm/bin/codex",
    ".local/share/npm/bin/codex", ".volta/bin/codex", ".bun/bin/codex", ".local/share/pnpm/codex", ".yarn/bin/codex", "bin/codex",
    ".nvm/versions/node/*/bin/codex", ".local/share/fnm/node-versions/*/installation/bin/codex", ".fnm/node-versions/*/installation/bin/codex",
    ".asdf/installs/nodejs/*/bin/codex", ".local/share/mise/installs/node/*/bin/codex", ".local/share/mise/installs/codex/*/codex",
)


def environment(program: str = "") -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(HIDDEN)}
    if program:  # pakiet npm uruchamia `node` z PATH; menedżer wersji trzyma go obok
        env["PATH"] = os.pathsep.join([str(Path(program).parent), env.get("PATH", "")])
    return env


def _version_key(path: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", path)]


def candidates(custom: str = "", search: bool = True) -> list[str]:
    """Kolejność: wskazany plik, zmienna testowa, PATH, typowe miejsca (z najnowszej wersji Node)."""
    if forced := os.environ.get("CLAUDE_OVERLAY_CODEX"):
        return [forced]
    out = [custom] if custom else []
    if search:
        if found := shutil.which("codex"):
            out.append(found)
        home = str(Path.home())
        for place in PLACES:
            out += sorted(glob.glob(os.path.join(glob.escape(home), place)), key=_version_key, reverse=True)
    return list(dict.fromkeys(out))


def executable(custom: str = "", search: bool = True) -> str | None:
    return next((p for p in candidates(custom, search) if os.path.isfile(p) and os.access(p, os.X_OK)), None)


def _run(program: str, *args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run([program, *args], env=environment(program), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def needs_node(program: str) -> bool:
    try:
        with open(program, "rb") as f:
            head = f.read(128)
    except OSError:
        return False
    return head.startswith(b"#!") and b"node" in head.split(b"\n", 1)[0]


def detect(custom: str = "", search: bool = True) -> dict[str, Any]:
    """Stan instalacji. `auth`: ready | logged_out | unknown; nazwy konta ani tokenów nie czytamy."""
    program = executable(custom, search)
    result: dict[str, Any] = {"installed": bool(program), "path": program or "", "version": "", "auth": "unknown", "method": "",
                              "app_server": False, "resume": False, "missing": [], "problem": "",
                              "bad_path": bool(custom) and not (os.path.isfile(custom) and os.access(custom, os.X_OK))}
    if not program:
        return result
    if needs_node(program) and not shutil.which("node", path=environment(program)["PATH"]):
        result["missing"].append("node")
    if not shutil.which("git"):
        result["missing"].append("git")  # bez Git nie ma izolowanych zadań z zapisem
    try:
        version = _run(program, "--version")
        found = re.search(r"\d+\.\d+\.\d+\S*", version.stdout)
        if version.returncode or not found:
            result["problem"] = "version"
            return result
        result["version"] = found[0]
        status = _run(program, "login", "status")
        said = f"{status.stdout}\n{status.stderr}"
        result["auth"] = "ready" if status.returncode == 0 else "logged_out"
        if status.returncode == 0:
            result["method"] = "chatgpt" if "ChatGPT" in said else "api_key" if re.search(r"API key", said, re.I) else "other"
        help_text = _run(program, "app-server", "--help")
        result["app_server"] = help_text.returncode == 0 and "stdio" in help_text.stdout
        result["resume"] = result["app_server"]  # thread/resume jest częścią protokołu App Server
    except (OSError, subprocess.TimeoutExpired) as exc:
        result["problem"] = type(exc).__name__
        log.warning("Nie sprawdzono Codexa: %s", type(exc).__name__)
    return result
