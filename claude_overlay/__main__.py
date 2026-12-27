from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from . import APP_ID, APP_NAME, __version__

COMMANDS = {"toggle": "pokaż lub ukryj nakładkę", "show": "pokaż nakładkę", "mini": "pokaż tryb mini", "full": "otwórz pełne okno",
            "new": "nowa rozmowa", "screenshot": "zrób screenshot", "look": "pokaż Claude cały ekran", "clipboard": "dodaj zawartość schowka", "search": "szukaj w historii",
            "hidden": "uruchom w tle", "quit": "zakończ działającą aplikację"}


def main() -> int:
    parser = argparse.ArgumentParser(prog=APP_ID, description=f"{APP_NAME} — klient Claude API z globalną nakładką")
    group = parser.add_mutually_exclusive_group()
    for name, text in COMMANDS.items():
        group.add_argument(f"--{name}", action="store_const", const=name, dest="command", help=text)
    parser.add_argument("--verbose", action="store_true", help="dokładniejsze logi")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    command = args.command or "full"

    from . import logs
    logs.setup(args.verbose)
    log = logging.getLogger(__name__)

    from .desktop.dbus import PATH, SERVICE, Bus
    try:
        bus = Bus()
        if not bus.own(SERVICE):  # działa inna instancja: przekazujemy jej polecenie i kończymy
            if command != "hidden":
                bus.call(SERVICE, PATH, SERVICE, "Command", "s", command)
            return 0
    except Exception as exc:
        log.error("Brak sesyjnego D-Bus (%s): skróty globalne i zrzuty ekranu będą niedostępne", type(exc).__name__)
        bus = None
    if command == "quit":
        return 0

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from .desktop.windows import register_scheme
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    # Oba okna to ta sama zaufana strona, więc jeden proces renderujący wystarcza.
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} --renderer-process-limit=1 --disable-background-networking".strip()
    register_scheme()
    QApplication.setApplicationName(APP_ID)
    QApplication.setApplicationDisplayName("")
    QApplication.setDesktopFileName(APP_ID)
    qt = QApplication(sys.argv[:1])
    qt.setQuitOnLastWindowClosed(False)

    from .app import App
    app = App(qt, bus)
    app.start(command)
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: qt.quit())
    wake = QTimer(interval=500, timeout=lambda: None)  # pozwala Pythonowi obsłużyć sygnały
    wake.start()
    return qt.exec()


if __name__ == "__main__":
    sys.exit(main())
