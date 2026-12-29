"""Nakładka: skrót globalny, warstwa, pozycja, fokus, tryby, przeciąganie okna."""
import subprocess
import sys

from harness import OUT, Harness

h = Harness("hidden")
# Obca aplikacja, nad którą ma działać nakładka.
other = subprocess.Popen([sys.executable, "-c", """
import sys
from PySide6.QtWidgets import *
a=QApplication(sys.argv); w=QTextEdit(); w.setWindowTitle('OBCA'); w.resize(900,600); w.showFullScreen() if 'full' in sys.argv else w.show(); a.exec()"""])


def setup():
    h.until(lambda: h.window("OBCA"), "obca aplikacja")
    h.spin(2)
    assert not h.window("nakładka") and not h.app.windows.visible("full")
    s = h.app.shortcuts.status()
    assert s["backend"] == "kglobalaccel" and s["actions"]["toggle"]["active"], s


def toggle():
    h.input.key("ctrl+space")
    h.until(lambda: h.app.windows.visible("overlay"), "pokazanie po Ctrl+Space")
    h.ready("overlay")
    w = h.until(lambda: (w := h.window("nakładka")) and w["active"] and w["above"] and w, "fokus i warstwa")
    assert w["skip"] and w["g"][2:] == [460, 640], w
    assert h.window("OBCA") and h.kwin()[-1]["c"] == w["c"]
    h.input.click(300, 400)  # fokus wraca do obcej aplikacji
    h.until(lambda: h.window("OBCA")["active"], "fokus obcej aplikacji")
    assert "nakładka" in h.kwin()[-1]["c"], "nakładka powinna zostać na wierzchu"
    h.picture("nakladka-nad-aplikacja")
    h.input.key("ctrl+space")  # widoczna bez fokusu: przywołaj
    h.until(lambda: h.window("nakładka")["active"], "ponowny fokus")
    h.input.key("ctrl+space")
    h.until(lambda: not h.window("nakładka"), "ukrycie")


def chat():
    h.app.windows.visible("overlay") or h.input.key("ctrl+space")
    h.wait_js("document.activeElement.tagName === 'TEXTAREA'", "fokus w polu tekstowym")
    h.input.type("hej claude")
    h.input.key("ctrl+enter")
    h.wait_js("document.querySelector('.message.assistant > .markdown')?.textContent.includes('Odpowiedź na: hej claude')", "odpowiedź")
    h.picture("nakladka-czat")


def open_overlay():
    h.app.windows.visible("overlay") or h.input.key("ctrl+space")
    h.until(lambda: (w := h.window("nakładka")) and w["active"], "aktywna nakładka")
    h.ready("overlay")
    h.spin(.3)


def drag_and_remember():
    open_overlay()
    g = h.window("nakładka")["g"]
    x, y = g[0] + 215, g[1] + 22
    free = h.js("(() => { const t = document.querySelector('.title').getBoundingClientRect(), p = document.querySelector('[title=\"Nowa rozmowa\"].icon-button').getBoundingClientRect(); return [(t.right + p.left) / 2, t.top + 12, p.left - t.right] })()")
    assert free[2] > 10, f"za mało miejsca do chwytania: {free}"
    x, y = g[0] + free[0], g[1] + free[1]
    h.input.move(x, y)
    h.input.button(True)
    h.spin(.25)
    for i in range(1, 16):
        h.input.move(x - 20 * i, y + 4 * i)
        h.spin(.02)
    h.input.button(False)
    h.spin(.4)
    moved = h.window("nakładka")["g"]
    assert abs(moved[0] - (g[0] - 300)) < 25 and abs(moved[1] - (g[1] + 60)) < 25, (g, moved)
    h.input.key("esc")
    h.until(lambda: not h.window("nakładka"), "Escape ukrywa")
    h.input.key("ctrl+space")
    h.until(lambda: (w := h.window("nakładka")) and w["g"] == moved, "powrót w to samo miejsce")


def resize():
    open_overlay()
    g = h.window("nakładka")["g"]
    x, y = g[0] + g[2] - 4, g[1] + g[3] - 4
    h.input.move(x, y)
    h.input.button(True)
    h.spin(.25)
    for i in range(1, 11):
        h.input.move(x + 6 * i, y - 8 * i)
        h.spin(.02)
    h.input.button(False)
    h.spin(.4)
    n = h.window("nakładka")["g"]
    assert abs(n[2] - g[2] - 60) < 15 and abs(n[3] - g[3] + 80) < 15, (g, n)


def mini():
    open_overlay()
    h.app.windows.set_mode("mini")
    h.wait_js("document.documentElement.dataset.mode === 'mini'")
    h.spin(.6)
    g = h.window("nakładka")["g"]
    assert g[2] == 560 and g[3] < 400, g
    h.picture("mini")
    h.input.type("mini pytanie")
    h.input.key("enter")
    h.wait_js("[...document.querySelectorAll('.message.assistant')].at(-1)?.textContent.includes('mini pytanie')", "odpowiedź w mini")
    h.spin(.5)
    h.picture("mini-odpowiedz")
    h.input.key("ctrl+space")
    h.until(lambda: not h.window("nakładka"), "ukrycie mini")
    h.input.key("ctrl+space")
    h.until(lambda: (w := h.window("nakładka")) and w["g"][2] == 560, "powrót w trybie mini")
    h.app.windows.set_mode("overlay")
    h.wait_js("document.documentElement.dataset.mode === 'overlay'")


def mini_asks_where():
    """Nowa rozmowa w mini pyta o projekt; wybór z klawiatury, pisanie bez wyboru to szybkie pytanie."""
    store = h.app.store
    project = store.save_project({"name": "Testowy"})["id"]
    h.app.emit("lists", {})
    open_overlay()
    h.input.key("ctrl+shift+space")
    h.wait_js("document.querySelector('.empty')", "nowa rozmowa")
    h.app.windows.set_mode("mini")
    h.wait_js("document.activeElement.classList.contains('start-quick')", "pytanie o miejsce pracy")
    h.spin(.5)
    h.picture("mini-start")
    h.input.key("left")
    h.input.key("enter")
    h.wait_js("document.activeElement.closest('.start-list')", "lista projektów")
    h.picture("mini-projekty")
    h.input.key("esc")
    h.wait_js("document.activeElement.classList.contains('start-quick')", "powrót do pytania")
    h.input.key("left")
    h.input.key("enter")
    h.wait_js("document.activeElement.closest('.start-list')")
    h.input.key("enter")
    h.wait_js("document.activeElement.tagName === 'TEXTAREA' && document.querySelector('.start').hidden", "fokus w polu")
    h.wait_js("document.querySelector('.model').textContent.includes('Testowy')", "nazwa projektu")
    h.app.windows.set_mode("overlay")
    h.app.windows.set_mode("mini")
    h.wait_js("document.documentElement.dataset.mode === 'mini'")
    h.spin(.4)
    assert h.js("document.querySelector('.start').hidden"), "pyta ponownie po zwinięciu"
    h.input.type("w projekcie")
    h.input.key("enter")
    h.wait_js("document.querySelector('.message.assistant')?.textContent.includes('w projekcie')", "odpowiedź")
    assert store.conversation(h.app.current)["project_id"] == project
    h.input.key("ctrl+shift+space")
    h.wait_js("document.activeElement.classList.contains('start-quick')", "pytanie przy kolejnej rozmowie")
    h.input.type("poza projektem")
    h.wait_js("document.activeElement.value === 'poza projektem'", "pisanie trafia do pola")
    h.input.key("enter")
    h.wait_js("document.querySelector('.message.assistant')?.textContent.includes('poza projektem')", "odpowiedź")
    assert store.conversation(h.app.current)["project_id"] is None
    assert h.js("document.querySelector('.start').hidden")
    store.delete_project(project)
    h.app.emit("lists", {})
    h.app.windows.set_mode("overlay")
    h.wait_js("document.documentElement.dataset.mode === 'overlay'")


def mini_excludes_full():
    open_overlay()
    h.app.windows.set_mode("mini")
    h.app.trigger("full")
    h.ready("full")
    h.until(lambda: h.window("pulpit") and not h.window("nakładka"), "pełne okno zamyka mini")
    h.input.key("ctrl+space")
    h.until(lambda: h.window("nakładka") and not h.window("pulpit"), "mini zamyka pełne okno")
    for action in ("launch", "search", "new", "show"):
        h.app.trigger(action)
        h.spin(.4)
        assert h.window("nakładka") and not h.window("pulpit"), action
    h.input.key("esc")
    h.app.windows.set_mode("overlay")
    h.wait_js("document.documentElement.dataset.mode === 'overlay'")


def pin_off():
    open_overlay()
    h.app.config.set("overlay.always_on_top", False)
    h.app.settings_changed({"overlay.always_on_top"})
    h.until(lambda: not h.window("nakładka")["above"], "odpięcie")
    h.app.config.set("overlay.always_on_top", True)
    h.app.settings_changed({"overlay.always_on_top"})
    h.until(lambda: h.window("nakładka")["above"], "przypięcie")


def to_full():
    open_overlay()
    h.app.windows.action("overlay", "full", None)
    h.ready("full")
    h.until(lambda: (w := h.window("pulpit")) and w["active"], "pełne okno")
    h.until(lambda: not h.window("nakładka"), "ukrycie nakładki")
    h.wait_js("document.querySelector('.composer')", "interfejs", "full")
    h.app.windows.action("full", "overlay", None)
    h.until(lambda: (w := h.window("nakładka")) and w["active"] and not h.window("pulpit"), "powrót do nakładki")


def over_fullscreen():
    game = subprocess.Popen([sys.executable, "-c", """
import sys
from PySide6.QtWidgets import *
a=QApplication(sys.argv); w=QLabel('GRA'); w.setWindowTitle('GRA'); w.setStyleSheet('background:#234'); w.showFullScreen(); a.exec()"""])
    h.until(lambda: (w := h.window("GRA")) and w["full"] and w["active"], "gra na pełnym ekranie", 8)
    h.spin(.3)
    h.input.key("ctrl+space")
    h.until(lambda: "nakładka" in h.kwin()[-1]["c"] and h.kwin()[-1]["active"], "nakładka nad pełnym ekranem")
    h.picture("nad-pelnym-ekranem")
    h.input.click(200, 600)
    h.until(lambda: h.window("GRA")["active"], "fokus gry")
    print("      po kliknięciu w grę na wierzchu jest:", h.kwin()[-1]["c"])
    game.kill()


def blur_hides():
    h.app.config.set("overlay.on_blur", "hide")
    open_overlay()
    h.input.click(300, 400)
    h.until(lambda: not h.window("nakładka"), "ukrycie po utracie fokusu")
    h.app.config.set("overlay.on_blur", "stay")


def new_from_hidden():
    """Skrót nowej rozmowy wygrywa z przywracaniem ostatniej, które rusza przy pokazaniu okna."""
    for i in range(12):
        h.app.windows.visible("overlay") or h.input.key("ctrl+space")
        h.wait_js("document.activeElement.tagName === 'TEXTAREA'")
        h.js("document.execCommand('insertText', false, 'tresc')")
        h.input.key("enter")
        h.wait_js("document.querySelector('.message.assistant') && !document.querySelector('.message.streaming')", "odpowiedź")
        h.spin(.15)
        h.app.windows.hide("overlay")
        h.spin(.15)
        h.input.key("ctrl+shift+space")
        h.until(lambda: h.app.windows.visible("overlay"), "pokazanie")
        h.wait_js("document.querySelector('.empty')", f"nowa rozmowa {i}", timeout=3)
        h.spin(.15)
        assert h.js("!!document.querySelector('.empty')"), "wróciła stara rozmowa"


def new_and_rebind():
    h.input.key("ctrl+shift+space")
    h.until(lambda: (w := h.window("nakładka")) and w["active"], "Ctrl+Shift+Space")
    h.wait_js("document.querySelector('.empty') && document.querySelector('.title').textContent === 'Nowa rozmowa'", "nowa rozmowa")
    assert not h.app.shortcuts.check("toggle", "Ctrl+Shift+S")["ok"], "konflikt wewnętrzny"
    taken = h.app.shortcuts.check("toggle", "Meta+E")
    print("      kontrola Meta+E:", taken["problem"] or "wolny")
    h.app.config.set("shortcuts.keys", {**h.app.config["shortcuts.keys"], "toggle": "Ctrl+Alt+K"})
    h.app.settings_changed({"shortcuts.keys"})
    h.input.key("ctrl+space")
    h.spin(.4)
    assert h.window("nakładka"), "stary skrót nadal działa"
    h.input.key("ctrl+alt+k")
    h.until(lambda: not h.window("nakładka"), "nowy skrót")


h.run(globals())
