"""Dwa monitory: okno Codexa przeciągnięte na drugi w trakcie odpowiedzi, z pamięcią położenia; preferowany monitor."""
import os
import shutil
from pathlib import Path

tmp = Path(os.environ["XDG_DATA_HOME"]).parent
(tmp / "bin-codex").mkdir()
program = tmp / "bin-codex" / "codex"
shutil.copy(Path(__file__).with_name("fake_codex.py"), program)
program.chmod(0o755)
os.environ["CLAUDE_OVERLAY_CODEX"] = str(program)
from harness import Harness  # noqa: E402

h = Harness("hidden", settings={"codex.docked": False})


HELPERS = ("frame", "second")


def frame():
    return (h.window("Codex") or {}).get("g")


def second():
    return h.qt.screens()[1].geometry().x()


def setup():
    h.until(lambda: h.app.codex.active_module, "wykrycie Codexa", 15)
    assert len(h.qt.screens()) == 2, h.qt.screens()
    h.app.show_codex()
    h.ready("codex")
    h.until(frame, "okno")


def drag_to_second_monitor_while_streaming():
    h.js("(document.querySelector('.composer textarea').focus(), document.execCommand('insertText', false, 'WOLNO'))", "codex")
    h.spin(.2)
    h.js("document.querySelector('.composer .send').click()", "codex")
    h.until(lambda: h.app.codex.engine.active(), "generowanie")
    x, y, w, _ = frame()
    h.input.drag(x + w // 2, y + 12, second() + 640, y + 12)
    h.until(lambda: frame() and frame()[0] >= second(), f"okno na drugim ekranie: {frame()}")
    assert h.app.codex.engine.active(), "przeniesienie przerwało odpowiedź"
    h.until(lambda: not h.app.codex.engine.active(), "koniec odpowiedzi", 40)
    chats = h.app.store.view("codex")
    assert chats.thread(chats.conversations()[0]["id"])[-1]["status"] == "done"


def position_is_remembered():
    before = frame()
    h.spin(.8)
    h.app.windows.hide("codex")
    h.until(lambda: not frame(), "ukrycie")
    h.app.show_codex()
    h.until(lambda: frame() and frame()[0] >= second(), f"powrót na drugi ekran: {frame()} było {before}")


def preferred_monitor_without_saved_position():
    h.app.windows.hide("codex")
    h.until(lambda: not frame(), "ukrycie")
    h.app.config.update({"codex.geometry": None, "codex.monitor": h.qt.screens()[1].name()})
    h.app.windows.items.pop("codex").deleteLater()
    h.spin(.3)
    h.app.show_codex()
    h.ready("codex")
    h.until(lambda: frame() and frame()[0] >= second(), f"preferowany monitor: {frame()}")


h.run(globals())
