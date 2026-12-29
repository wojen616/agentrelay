"""Mini i pełne okno wzajemnie się wykluczają (bez prawdziwych okien)."""
from types import SimpleNamespace

import pytest

from claude_overlay.app import App
from claude_overlay.desktop.windows import Windows


class FakeWindow:
    def __init__(self, role):
        self.role, self.shown, self.view = role, False, SimpleNamespace(setFocus=lambda: None)

    def isVisible(self):
        return self.shown

    def isActiveWindow(self):
        return False  # najgorszy przypadek: mini otwarte, ale fokus ma inna aplikacja

    def isFullScreen(self):
        return False

    def show(self):
        self.shown = True

    def hide(self):
        self.shown = False

    def resize(self, *_):
        pass

    move = raise_ = activateWindow = resize

    def send(self, *_):
        pass


def make(mode="mini", game_mode=False):
    config = {"overlay.mode": mode, "overlay.geometry": None, "overlay.mini_geometry": None, "window.geometry": None,
              "window.fullscreen": False, "overlay.open_with": "last"}
    app = SimpleNamespace(config=config, game_mode=game_mode, kwin=SimpleNamespace(refresh=lambda: True, available=True), emit=lambda *_: None)
    windows = Windows.__new__(Windows)
    windows.app, windows._activate, windows._quiet, windows._captured = app, "", False, set()
    windows.items = {role: FakeWindow(role) for role in ("full", "overlay")}
    app.windows = windows
    app.trigger = lambda action: App.trigger(app, action)
    app._target = lambda prefer="overlay": App._target(app, prefer)
    app._send = lambda window, name, payload: None
    return app, windows


def visible(windows):
    return {role for role in windows.items if windows.visible(role)}


@pytest.mark.parametrize("game_mode", [False, True])
@pytest.mark.parametrize("action", ["toggle", "show", "launch", "search", "new"])
def test_events_stay_in_mini(action, game_mode):
    app, windows = make(game_mode=game_mode)
    windows.show("overlay")
    app.trigger(action)
    assert "full" not in visible(windows)
    if action != "toggle":  # skrót pokaż/ukryj przywołuje mini bez fokusu
        assert visible(windows) == {"overlay"}


def test_switching_closes_the_other_window():
    app, windows = make()
    windows.show("overlay")
    app.trigger("full")
    assert visible(windows) == {"full"}
    app.trigger("toggle")
    assert visible(windows) == {"overlay"}


def test_normal_overlay_is_unaffected():
    app, windows = make(mode="overlay")
    windows.show("full")
    app.trigger("toggle")
    assert visible(windows) == {"full", "overlay"}


def test_capture_keeps_mini_and_respects_a_switch():
    app, windows = make()
    windows.show("overlay")
    roles = windows.hide_for_capture()
    app.trigger("launch")
    assert visible(windows) == {"overlay"}
    roles = windows.hide_for_capture()
    app.trigger("full")
    windows.restore_after_capture(roles)
    assert visible(windows) == {"full"}
