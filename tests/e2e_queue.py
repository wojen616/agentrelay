"""Kolejka i wtrącenia w prawdziwym oknie, z atrapą Claude Code."""
import os
import shutil
import sys
from pathlib import Path

fake = Path(os.environ["XDG_DATA_HOME"]).parent / "claude"
shutil.copy(Path(__file__).with_name("fake_claude.py"), fake)
fake.chmod(0o755)
os.environ["CLAUDE_OVERLAY_CLAUDE"] = str(fake)
from harness import Harness  # noqa: E402

h = Harness("show", settings={"claude.model": "plan:claude-sonnet-5-6"})
ROLE = "overlay"


def js(code):
    return h.js(code, ROLE)


def wait(code, what, timeout=20):
    return h.wait_js(code, what, ROLE, timeout)


def write(text):
    js("document.querySelector('.composer textarea').focus()")
    js(f"document.execCommand('insertText', false, {text!r})")


def click(label):
    wait(f"[...document.querySelectorAll('.composer button')].some(b => !b.hidden && b.textContent === {label!r})", f"przycisk {label}")
    js(f"[...document.querySelectorAll('.composer button')].find(b => !b.hidden && b.textContent === {label!r}).click()")


def setup():
    h.ready("overlay")
    h.until(lambda: h.window("nakładka"), "nakładka")


def interject_and_queue():
    write("WTRAC WOLNO")
    h.spin(.1)
    js("document.querySelector('.send').click()")
    h.until(lambda: h.app.current in h.app.engine.inboxes, "trwa odpowiedź")
    write("zmien kierunek")
    click("Wtrąć")
    wait("document.querySelector('.message.assistant blockquote')?.textContent.includes('zmien kierunek')", "wtrącenie w odpowiedzi")
    write("potem to")
    click("Do kolejki")
    wait("document.querySelector('.queued:not(.interjection)')?.textContent.includes('potem to')", "pozycja w kolejce")
    h.picture("kolejka")
    wait("document.querySelectorAll('.message.user').length === 2 && !document.querySelector('.queued')", "kolejka wysłana", 30)
    h.until(lambda: not h.app.engine.active(), "koniec", 20)


def stop_keeps_and_edit_returns():
    write("WOLNO dalej")
    h.spin(.1)
    js("document.querySelector('.send').click()")
    h.until(lambda: h.app.engine.active(), "trwa odpowiedź")
    write("czekam")
    click("Do kolejki")
    wait("document.querySelector('.queued')", "w kolejce")
    js("document.querySelector('.send').click()")
    h.until(lambda: not h.app.engine.active(), "zatrzymane")
    wait("[...document.querySelectorAll('.queued button')].some(b => b.textContent === 'Wyślij')", "kolejka czeka")
    click("Edytuj")
    wait("document.querySelector('.composer textarea').value === 'czekam' && !document.querySelector('.queued')", "tekst wraca do pola")


h.run(globals())
