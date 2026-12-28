"""Autostart, wpis w menu, Steam i klawiatura ekranowa. Wyłącznie katalog domowy użytkownika."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

from .. import APP_ID, paths
from ..i18n import tr

log = logging.getLogger(__name__)


def desktop_file() -> Path:
    return paths._xdg("XDG_DATA_HOME", ".local/share") / "applications" / f"{APP_ID}.desktop"


def launcher() -> Path:
    return Path.home() / ".local" / "bin" / APP_ID


def autostart_enabled() -> bool:
    return paths.autostart_file().exists()


def set_autostart(enabled: bool) -> None:
    target = paths.autostart_file()
    if not enabled:
        target.unlink(missing_ok=True)
        return
    if not launcher().exists():
        raise ValueError(tr("system.autostart_needs_install"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"""[Desktop Entry]
Type=Application
Name=Claude Overlay
Comment={tr("system.autostart_comment")}
Exec="{launcher()}" --hidden
Icon={APP_ID}
X-KDE-autostart-after=panel
""", "utf-8")


def steam_available() -> bool:
    return bool(shutil.which("steam"))


def steam_running() -> bool:
    try:
        pid = int((Path.home() / ".steam" / "steam.pid").read_text())
        return "steam" in Path(f"/proc/{pid}/comm").read_text()
    except (OSError, ValueError):
        return False


def _spawn(*args: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("LD_PRELOAD", "LD_LIBRARY_PATH")}
    subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def add_to_steam() -> None:
    if not desktop_file().exists():
        raise ValueError(tr("system.install_first"))
    if not steam_running():
        raise ValueError(tr("system.start_steam"))
    tool = shutil.which("steamos-add-to-steam")
    if not tool:
        raise ValueError(tr("system.add_manually"))
    _spawn(tool, str(desktop_file()))


def show_keyboard() -> bool:
    """Klawiatura ekranowa Steam; działa w Desktop Mode i w trybie gry, gdy Steam jest uruchomiony."""
    if not steam_available() or not steam_running():
        return False
    _spawn("steam", "-ifrunning", "steam://open/keyboard")
    return True
