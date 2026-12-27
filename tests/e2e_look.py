"""Claude widzi ekran: prośba zdaniem, ikona oka, skrót. Argument „live” pyta prawdziwego Claude (zużywa limit planu)."""
import os
import subprocess
import sys
import time
from pathlib import Path

LIVE = "live" in sys.argv
if LIVE:
    sys.argv.remove("live")
    os.environ["CLAUDE_OVERLAY_CLAUDE"] = str(Path.home() / ".local/bin/claude")
from harness import Harness  # noqa: E402

h = Harness("show", settings={"claude.model": "plan:claude-sonnet-5-6"} if LIVE else {})
HELPERS = ("_shots",)
ROLE = "overlay"
LAST = "[...document.querySelectorAll('.message.assistant')].at(-1)?.textContent"


def js(code):
    return h.js(code, ROLE)


def wait(code, what, timeout=10):
    return h.wait_js(code, what, ROLE, timeout)


def write(text):
    js("document.querySelector('.composer textarea').focus()")
    js(f"document.execCommand('insertText', false, {text!r})")


def send(text):
    write(text)
    h.spin(.1)
    js("document.querySelector('.send').click()")


def _shots(*_):
    return [a for m in h.app.store.thread(h.app.current) if m["role"] == "user" for a in m["attachments"]]


def without_overlay(row):
    from PySide6.QtGui import QImage
    assert (row["width"], row["height"]) == (1280, 800), row
    image, w = QImage(str(h.app.media.path(row))), h.app.windows.items["overlay"]
    spot = [image.pixelColor(x, y).name() for x in range(100, 1200, 100) for y in range(100, 700, 100)]
    assert "#16181d" not in spot, "nakładka nie powinna być na zrzucie"
    h.until(w.isVisible, "nakładka wraca")


def setup():
    h.ready("overlay")
    h.until(lambda: h.window("nakładka"), "nakładka")


def sentence():
    if LIVE:
        return
    send("Zobacz NA EKRAN")
    wait(f"{LAST}?.includes('Widzę ekran.')", "odpowiedź po zrzucie")
    assert len(_shots()) == 1
    without_overlay(_shots()[0])
    wait("document.querySelectorAll('.message.user .attachment').length === 1", "zrzut widoczny w rozmowie")
    h.picture("look-prosba")


def eye():
    if LIVE:
        return
    before = len(_shots())
    js("document.querySelector('.composer .eye').click()")
    wait("document.querySelector('.composer .eye.on')", "oko włączone")
    for i in (1, 2):
        send(f"pytanie {i}")
        h.until(lambda: len(_shots()) == before + i and not h.app.engine.active(), "zrzut przy wiadomości", 10)
        h.spin(.2)
    h.picture("look-oko")
    js("document.querySelector('.composer .eye').click()")
    wait("!document.querySelector('.composer .eye.on')", "oko wyłączone")
    send("bez zrzutu")
    h.until(lambda: h.app.store.thread(h.app.current)[-2]["text"] == "bez zrzutu" and not h.app.engine.active(), "zwykła wiadomość")
    assert len(_shots()) == before + 2


def failure():
    if LIVE:
        return
    shooter, take = h.app.desktop.shooter, h.app.desktop.shooter.take
    shooter.take = lambda *a: shooter.ended.emit("brak zgody")
    js("document.querySelector('.composer .eye').click()")
    wait("document.querySelector('.composer .eye.on')", "oko")
    send("ważny tekst")
    wait("document.querySelector('.toast')?.textContent.includes('brak zgody')", "komunikat")
    assert js("document.querySelector('.composer textarea').value") == "ważny tekst", "tekst nie może przepaść"
    shooter.take = take
    js("document.querySelector('.composer .eye').click()")
    js("(() => { const t = document.querySelector('.composer textarea'); t.value = ''; t.dispatchEvent(new Event('input')); return 1 })()")


def shortcut():
    if LIVE:
        return
    for hidden in (False, True):
        if hidden:
            h.app.windows.hide("overlay")
            h.until(lambda: not h.window("nakładka"), "ukryta")
        h.input.key("ctrl+alt+space")
        wait("document.querySelectorAll('.composer .attachment:not(.loading)').length === 1", "załącznik w edytorze")
        h.until(lambda: h.window("nakładka"), "nakładka na wierzchu")
        assert not js("!!document.querySelector('.dialog')")
        h.spin(.4)
        assert js("document.querySelectorAll('.composer .attachment').length") == 1
        js("document.querySelector('.composer .attachment .remove').click()")
        wait("!document.querySelector('.composer .attachment')", "usunięty")


def live():
    if not LIVE:
        return
    sign = subprocess.Popen(["kdialog", "--msgbox", "Hasło dnia: ZIELONY SMOK 58"])
    try:
        h.until(lambda: any("dialog" in w["c"].lower() for w in h.kwin()), "okno z hasłem", 10)
        h.spin(1)
        start = time.time()
        send("Zobacz na ekran: jakie jest hasło dnia? Krótko.")
        h.until(lambda: not h.app.engine.active() and h.app.store.thread(h.app.current)[-1]["status"] != "streaming", "odpowiedź", 40)
        print("      ", f"{time.time() - start:.1f} s |", h.app.store.thread(h.app.current)[-1]["text"], "| zrzuty:", len(_shots()))
        assert "58" in h.app.store.thread(h.app.current)[-1]["text"]
    finally:
        sign.kill()


h.run(globals())
