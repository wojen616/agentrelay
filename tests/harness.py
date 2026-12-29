"""Uruchamia prawdziwą aplikację w sesji testowej i pozwala nią sterować krok po kroku."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]
assert os.environ.get("WAYLAND_DISPLAY", "").startswith("wl-co-"), "Uruchamiaj przez tests/nested.sh"
os.environ.setdefault("CLAUDE_OVERLAY_CLAUDE", "/brak")  # testy nie zużywają prawdziwego planu
os.environ.setdefault("CLAUDE_OVERLAY_CODEX", "/brak")  # ani prawdziwego Codexa
os.environ.setdefault("CLAUDE_OVERLAY_LANG", "pl")  # scenariusze sprawdzają polskie napisy; e2e_lang ustawia własny
os.environ["ANTHROPIC_API_KEY"] = "sk-ant-good-test-key"  # atrapa dla lokalnego serwera

from mock_api import serve  # noqa: E402

from claude_overlay import logs  # noqa: E402
from claude_overlay.config import Config  # noqa: E402
from claude_overlay.desktop import windows  # noqa: E402
from claude_overlay.desktop.dbus import SERVICE, Bus  # noqa: E402

OUT = Path(os.environ["XDG_DATA_HOME"]).parent


class Harness:
    def __init__(self, command="hidden", settings=None, vault=False):
        from PySide6.QtWidgets import QApplication
        logs.setup(True)
        self.server = serve()
        config = Config()
        config.update({"claude.base_url": f"http://127.0.0.1:{self.server.server_port}", "claude.retries": 0, **(settings or {})})
        if not vault:  # magazyn haseł sesji testowej pokazałby kreator; testujemy go osobno
            from claude_overlay.core import secrets
            secrets.Vault.get = lambda self, p: self._memory.setdefault(p, "sk-ant-good-test-key-0000000000")
        self.bus = Bus()
        assert self.bus.own(SERVICE)
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--renderer-process-limit=1"
        windows.register_scheme()
        QApplication.setDesktopFileName("claude-overlay")
        self.qt = QApplication(["claude-overlay"])
        self.qt.setQuitOnLastWindowClosed(False)
        from claude_overlay.app import App
        self.app = App(self.qt, self.bus)
        self.app.start(command)
        from fakeinput import FakeInput
        self.input = FakeInput()
        self.failed = 0

    def spin(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(.004)

    def until(self, check, what, timeout=6):
        end = time.time() + timeout
        while time.time() < end:
            value = check()
            if value:
                return value
            self.spin(.03)
        raise AssertionError(f"nie doczekano: {what}")

    def js(self, code, role=None):
        w = self.app.windows.items[role] if role else self.until(self.app.windows.focused, "widoczne okno")
        box = []
        w.view.page().runJavaScript(f"JSON.stringify((() => {{ return {code} }})() ?? null)", box.append)
        self.until(lambda: box, f"JS {code[:60]}")
        return json.loads(box[0]) if box[0] else None

    def wait_js(self, code, what=None, role=None, timeout=6):
        return self.until(lambda: self.js(f"!!({code})", role), what or code, timeout)

    def ready(self, role):
        self.until(lambda: role in self.app.windows.items and self.app.windows.items[role].ready, f"okno {role}", 12)

    def kwin(self):
        """Stan okien według kompozytora, nie według Qt."""
        marker, script = f"M{time.time_ns()}", OUT / "query.js"
        got = []
        self.bus.expose("TestReport", got.append)
        script.write_text(f"""callDBus("{SERVICE}", "/org/claudeoverlay/App", "{SERVICE}", "TestReport", JSON.stringify(workspace.stackingOrder.filter(w => w.normalWindow).map(w => (
            {{c: String(w.caption), g: [w.frameGeometry.x, w.frameGeometry.y, w.frameGeometry.width, w.frameGeometry.height], above: w.keepAbove, active: w.active, full: w.fullScreen, skip: w.skipTaskbar}}))));""")
        self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "loadScript", "ss", str(script), marker)
        self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "start")
        self.until(lambda: got, "raport KWin")
        self.bus.call("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript", "s", marker)
        return json.loads(got[0])

    def window(self, title):
        return next((w for w in self.kwin() if title in w["c"]), None)

    def picture(self, name):
        self.spin(.25)
        target = OUT / f"{name}.png"
        p = subprocess.Popen(["spectacle", "-b", "-n", "-f", "-o", str(target)], stderr=subprocess.DEVNULL, env={**os.environ, "QT_QPA_PLATFORM": "wayland"})
        self.until(lambda: p.poll() is not None, "zrzut kontrolny", 10)
        return target

    def step(self, name, fn):
        started = time.time()
        try:
            fn()
            print(f"OK    {name} ({time.time() - started:.1f}s)", flush=True)
        except Exception as exc:
            self.failed += 1
            where = traceback.extract_tb(exc.__traceback__)
            line = next((f.lineno for f in where if "test_" in f.filename or "e2e" in f.filename), 0)
            print(f"BŁĄD  {name}: {type(exc).__name__}: {str(exc)[:300]} [linia {line}]", flush=True)
            self.picture(f"blad-{self.failed}")

    def run(self, scope):
        """Wykonuje scenariusze z modułu; argumenty wiersza poleceń zawężają listę (reszta może biec równolegle)."""
        wanted = sys.argv[1:]
        for name, fn in list(scope.items()):
            if callable(fn) and getattr(fn, "__code__", None) and (fn.__code__.co_argcount or name in scope.get("HELPERS", ())):
                continue
            if getattr(fn, "__module__", "") == "__main__" and callable(fn) and not isinstance(fn, type) and (not wanted or name in wanted or name == "setup"):
                self.step(name, fn)
        self.finish()

    def finish(self):
        self.app.shutdown()
        print(f"--- błędów: {self.failed}", flush=True)
        sys.stdout.flush()
        os._exit(1 if self.failed else 0)
