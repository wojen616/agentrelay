"""Most do KWin: pozycja, warstwa „zawsze na wierzchu” i aktywacja okien."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .. import APP_ID, paths
from .dbus import PATH, SERVICE, Bus, DBusError

log = logging.getLogger(__name__)
PLUGIN = f"{APP_ID}-bridge"


class KWin:
    def __init__(self, bus: Bus | None, titles: dict[str, str]):
        self.bus, self.titles = bus, titles
        self.available = bool(bus and bus.has("org.kde.KWin"))
        self.loaded = False

    def refresh(self) -> bool:
        """(Prze)ładowuje skrypt. Przy starcie skrypt stosuje bieżący stan do istniejących okien."""
        if not self.available:
            return False
        source = Path(__file__).with_name("kwin.js").read_text("utf-8")
        for key, value in {"@SERVICE@": SERVICE, "@PATH@": PATH, "@PID@": str(os.getpid()), "@TITLES@": json.dumps(self.titles, ensure_ascii=False)}.items():
            source = source.replace(key, value)
        script = paths.private_dir(paths.cache_dir()) / "kwin-bridge.js"
        script.write_text(source, "utf-8")
        try:
            self.unload()
            number, = self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "loadScript", "ss", str(script), PLUGIN)
            if number < 0:
                raise DBusError("KWin odrzucił skrypt")
            # Nie używamy ścieżki /Scripting/Script{number}: KWin nadaje numery według liczby skryptów, więc po
            # wyładowaniu numer bywa zajęty przez cudzy skrypt. start() uruchamia wszystkie, które jeszcze nie działają.
            self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "start")
            self.loaded = True
            return True
        except (DBusError, OSError, TimeoutError) as exc:
            log.error("Skrypt KWin nie działa: %s", exc)
            self.loaded = False
            return False

    def unload(self) -> None:
        self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", PLUGIN)

    def close(self) -> None:
        if self.loaded:
            try:
                self.unload()
            except Exception:
                pass
