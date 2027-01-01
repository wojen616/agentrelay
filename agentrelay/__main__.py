from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from . import APP_ID, APP_NAME, __version__
from .i18n import tr

COMMANDS = ("toggle", "show", "mini", "full", "new", "screenshot", "look", "clipboard", "search", "codex", "hidden", "quit")


def main() -> int:
    parser = argparse.ArgumentParser(prog=APP_ID, description=tr("app.cli_description", app=APP_NAME))
    group = parser.add_mutually_exclusive_group()
    for name in COMMANDS:
        group.add_argument(f"--{name}", action="store_const", const=name, dest="command", help=tr(f"cli.{name}"))
    parser.add_argument("--verbose", action="store_true", help=tr("cli.verbose"))
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    command = args.command or "launch"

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

    # Migracja przed pierwszym otwarciem ustawień i bazy. Działająca stara aplikacja mogłaby jeszcze pisać, więc czekamy.
    from . import legacy, migration
    if migration.needed() and bus and bus.has(legacy.SERVICE):
        log.error(tr("migration.close_old"))
        from PySide6.QtWidgets import QApplication, QMessageBox
        qt = QApplication(sys.argv[:1])
        QMessageBox.information(None, APP_NAME, tr("migration.close_old"))
        return 1
    try:
        migration.run()
    except Exception as exc:  # dawne dane są nietknięte; nie startujemy z pustą historią, żeby nikt jej nie uznał za utraconą
        log.exception("Migracja nieudana")
        from PySide6.QtWidgets import QApplication, QMessageBox
        qt = QApplication(sys.argv[:1])
        QMessageBox.critical(None, APP_NAME, tr("migration.failed", detail=str(exc)[:300]))
        return 1
    migration.integrate(bus)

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
