"""Pełne okno: rozmowa, schowek, przeciąganie, screenshoty, sterowanie bez myszy."""
import os
import subprocess
import sys
from pathlib import Path

from harness import OUT, Harness
from PySide6.QtGui import QColor, QImage

h = Harness("full")
FILES = OUT / "pliki"
FILES.mkdir(exist_ok=True)
LAST = "[...document.querySelectorAll('.message.assistant')].at(-1)"


HELPERS = ("make_files", "clear", "focus_app")


def setup():
    h.ready("full")
    h.until(lambda: (w := h.window("pulpit")) and w["active"], "pełne okno")
    h.wait_js("document.activeElement.tagName === 'TEXTAREA'", "fokus")


def say(text, expect):
    h.js("document.querySelector('.composer textarea').focus()")
    h.js(f"document.execCommand('insertText', false, {text!r})")
    h.input.key("enter")
    h.wait_js(f"{LAST}?.querySelector(':scope > .markdown').textContent.includes({expect!r})", f"odpowiedź na {text}")


def markdown():
    say("MARKDOWN", "zdalny")
    h.spin(.3)
    r = h.js(f"""(() => {{ const m = {LAST}; return {{katex: m.querySelectorAll('.katex').length, table: !!m.querySelector('table td[align=right]'), code: !!m.querySelector('.hljs-keyword'),
        quote: !!m.querySelector('blockquote'), ol: m.querySelectorAll('ol li').length, script: !!m.querySelector('script,img'), pwned: !!window.pwned, blocks: m.querySelectorAll('.md-block').length }} }})()""")
    assert r["katex"] == 2 and r["table"] and r["code"] and r["quote"] and r["ol"] == 2, r
    assert not r["script"] and not r["pwned"], r
    h.picture("markdown")
    h.js(f"{LAST}.querySelector('.code-copy').click()")
    h.until(lambda: "def hello" in h.qt.clipboard().text(), "kopiowanie kodu")


def long_stream():
    """Długa odpowiedź: płynność, brak zgubionych znaków, zgodność ekranu z bazą."""
    h.js("window.gap = 0, window.t = performance.now(), (function f(n) { gap = Math.max(gap, n - t); t = n; requestAnimationFrame(f) })(t), 1")
    say("LONG", "Akapit")
    h.wait_js("!document.querySelector('.message.streaming')", "koniec strumienia", timeout=20)
    n = h.js(f"{LAST}.querySelectorAll('.md-block').length")
    gap = h.js("Math.round(window.gap)")
    print(f"      akapitów: {n}, najdłuższa klatka: {gap} ms")
    assert n == 1500 and gap < 1200, (n, gap)


def stop_and_continue():
    h.js("document.querySelector('.composer textarea').focus()")
    h.input.type("SLOW".lower())
    h.js("document.querySelector('.composer textarea').value = 'SLOW'")
    h.input.key("enter")
    h.wait_js(f"{LAST}?.classList.contains('streaming') && {LAST}.textContent.includes('słowo')", "strumień na żywo")
    a = h.js(f"{LAST}.textContent.length")
    h.spin(.6)
    assert h.js(f"{LAST}.textContent.length") > a, "tekst nie przyrasta"
    h.js("document.querySelector('.send.stop').click()")
    h.wait_js("document.body.textContent.includes('Zatrzymano.')", "zatrzymanie")
    h.js("[...document.querySelectorAll('.tools button')].find(b => b.textContent === 'Kontynuuj').click()")
    h.wait_js(f"{LAST}.textContent.includes('połowie')", "kontynuacja")


def races():
    """Szybkie odpowiedzi w nowych rozmowach: koniec strumienia bywa szybszy niż otwarcie rozmowy."""
    for i in range(15):
        h.js("[...document.querySelectorAll('.sidebar .button.primary')][0].click()")
        h.wait_js("document.querySelector('.empty')")
        say(f"szybka {i}", f"szybka {i}")
        h.wait_js("!document.querySelector('.message.streaming') && !document.querySelector('.send.stop')", f"koniec {i}")
    # Powrót do rozmowy w trakcie strumienia: tekst ma być ciągły, bez dziur i powtórzeń.
    h.js("[...document.querySelectorAll('.sidebar .button.primary')][0].click()")
    h.wait_js("document.querySelector('.empty')")
    h.js("document.querySelector('.composer textarea').focus()")
    h.js("document.execCommand('insertText', false, 'SLOW 🙂')")
    h.input.key("enter")
    h.wait_js(f"{LAST}?.textContent.includes('słowo')")
    for _ in range(4):
        h.js("document.querySelectorAll('.sidebar [data-chat]')[1].click()")
        h.spin(.12)
        h.js("document.querySelectorAll('.sidebar [data-chat]')[0].click()")
        h.spin(.2)
        text = h.js(f"{LAST}.querySelector(':scope > .markdown').textContent.trim()")
        want = ("słowo " * 400)[:len(text)]
        assert text and text == want, text[-60:]
    h.js("document.querySelector('.send.stop').click()")
    h.wait_js("document.body.textContent.includes('Zatrzymano.')")
    shown = h.js(f"{LAST}.querySelector(':scope > .markdown').textContent.trim()")
    assert shown == h.app.store.thread(h.app.current)[-1]["text"].strip()


def edit_and_variants():
    h.js("document.querySelector('.composer textarea').focus()")
    say("pierwsza wersja", "pierwsza wersja")
    h.wait_js("!document.querySelector('.message.streaming')")
    h.input.key("up")
    h.wait_js("!document.querySelector('.banner').hidden && document.querySelector('.composer textarea').value === 'pierwsza wersja'", "tryb edycji")
    h.input.type(" dwa")
    h.input.key("enter")
    h.wait_js(f"{LAST}?.textContent.includes('pierwsza wersja dwa')", "odpowiedź po edycji")
    h.wait_js("[...document.querySelectorAll('.variants')].some(v => v.textContent.includes('2/2'))", "warianty")
    h.wait_js("!document.querySelector('.message.streaming')")
    h.js("[...document.querySelectorAll('.message.user .variants button')].at(-2).click()")
    h.wait_js("[...document.querySelectorAll('.variants')].some(v => v.textContent.includes('1/2'))", "poprzednia wersja")


# ---- schowek i przeciąganie ------------------------------------------------------
def source(mode, *files):
    p = subprocess.Popen([sys.executable, str(Path(__file__).with_name("source_app.py")), mode, *map(str, files)])
    w = h.until(lambda: h.window("ZRODLO"), "aplikacja źródłowa", 8)
    return p, w["g"]


def close(p):
    p.kill()
    p.wait()
    h.until(lambda: not h.window("ZRODLO"), "zamknięcie aplikacji źródłowej")


def make_files():
    names = []
    for i, c in enumerate(("red", "green", "blue")):
        image = QImage(400, 300, QImage.Format.Format_RGB32)
        image.fill(QColor(c))
        image.save(str(FILES / f"obraz {i} ąę.png"))
        names.append(FILES / f"obraz {i} ąę.png")
    (FILES / "main.py").write_text("print('hej')\n" * 5)
    (FILES / "dane.csv").write_text("a,b\n1,2\n")
    return [*names, FILES / "main.py", FILES / "dane.csv"]


def chips(n):
    h.wait_js(f"document.querySelectorAll('.composer .attachment:not(.loading)').length === {n}", f"{n} załączników")


def clear():
    h.js("(() => { document.querySelectorAll('.composer .remove').forEach(() => document.querySelector('.composer .remove').click()); const t = document.querySelector('.composer textarea'); t.value = ''; t.dispatchEvent(new Event('input')); t.focus() })()")
    chips(0)


def focus_app():
    g = h.window("pulpit")["g"]
    h.input.click(g[0] + g[2] / 2 + 130, g[1] + g[3] - 95)
    h.until(lambda: h.window("pulpit")["active"], "fokus aplikacji")
    h.js("document.querySelector('.composer textarea').focus()")


def clipboard():
    clear()
    p, g = source("image+text")
    h.input.click(g[0] + 100, g[1] + 100)
    h.until(lambda: h.window("gotowe"), "dane w schowku")
    focus_app()
    h.input.type("mam ")
    h.input.key("ctrl+v")
    chips(1)
    assert h.js("document.querySelector('.composer textarea').value") == "mam tekst z innej aplikacji"
    h.input.key("ctrl+v")  # drugi obraz do tej samej wiadomości
    chips(2)
    close(p)
    p, g = source("files", *make_files())
    h.input.click(g[0] + 100, g[1] + 100)
    h.until(lambda: h.window("gotowe"), "pliki w schowku")
    focus_app()
    h.input.key("ctrl+shift+v")
    chips(7)
    h.picture("wiele-zalacznikow")
    h.input.key("ctrl+enter")
    h.wait_js(f"{LAST}?.textContent.includes('obrazy=5 dokumenty=2')", "wysłane razem")
    close(p)


def drag_drop():
    clear()
    files = make_files()
    p, g = source("drag", *files)
    a = h.window("pulpit")["g"]
    h.input.move(g[0] + 100, g[1] + 100)
    h.input.button(True)
    h.spin(.1)
    tx, ty = a[0] + a[2] - 150, a[1] + a[3] - 200
    for i in range(1, 25):
        h.input.move(g[0] + 100 + (tx - g[0] - 100) * i / 24, g[1] + 100 + (ty - g[1] - 100) * i / 24)
        h.spin(.03)
    assert h.js("document.documentElement.classList.contains('dropping')"), "brak podświetlenia celu"
    h.input.button(False)
    chips(5)
    assert not h.js("document.documentElement.classList.contains('dropping')")
    close(p)
    clear()


def draft_survives():
    h.js("document.querySelector('.composer textarea').focus()")
    h.input.type("szkic")
    h.spin(.6)
    h.app.windows.items["full"].load()
    h.ready("full")
    h.wait_js("document.querySelector('.composer textarea')?.value === 'szkic'", "szkic po przeładowaniu")
    clear()


# ---- screenshoty -----------------------------------------------------------------
def shot_region():
    h.input.key("ctrl+shift+s")
    h.until(lambda: h.app.desktop.shooter.selectors, "selektor", 8)
    s = h.app.desktop.shooter.selectors[0]
    h.until(lambda: s.isActiveWindow() and s.width() == 1280, "selektor na pełnym ekranie")
    assert h.window("wybór")["g"] == [0, 0, 1280, 800], h.window("wybór")
    h.input.drag(200, 200, 600, 450)
    h.wait_js("document.querySelector('.shots img')?.naturalWidth", "podgląd")
    w, hh = h.js("[document.querySelector('.shots img').naturalWidth, document.querySelector('.shots img').naturalHeight]")
    assert abs(w - 400) <= 2 and abs(hh - 250) <= 2, (w, hh)
    h.picture("screenshot-podglad")
    h.js("[...document.querySelectorAll('.dialog button')].find(b => b.textContent === 'Kolejny screenshot').click()")
    h.until(lambda: h.app.desktop.shooter.selectors, "drugi selektor", 8)
    h.spin(.4)
    h.input.key("enter")  # cały ekran
    h.wait_js("document.querySelectorAll('.shots img').length === 2", "dwa zrzuty")
    h.input.key("enter")
    chips(2)
    clear()


def shot_whole():
    from PySide6.QtGui import QImage

    def leftovers():  # XDG_RUNTIME_DIR jest wspólny z pulpitem, więc liczą się tylko katalogi powstałe w tym teście
        return set(Path(os.environ["XDG_RUNTIME_DIR"]).glob("claude-overlay-*"))

    row, before = {}, leftovers()
    h.app.show_shot, original = lambda a: row.update(a), h.app.show_shot
    h.app.desktop.take_screenshot("all")
    h.until(lambda: row, "zrzut całości", 8)
    h.app.show_shot = original
    assert (row["width"], row["height"]) == (1280, 800), row
    image = QImage(str(h.app.media.path(row)))
    assert image.pixelColor(640, 400).name() != "#16181d", "aplikacja nie powinna być na zrzucie"
    h.input.key("ctrl+shift+s")
    h.until(lambda: h.app.desktop.shooter.selectors, "selektor", 8)
    h.spin(.4)
    h.input.key("esc")
    h.until(lambda: not h.app.desktop.shooter.selectors and h.app.windows.visible("full"), "anulowanie przywraca okno")
    assert not leftovers() - before, "pozostały pliki tymczasowe"


# ---- bez myszy ---------------------------------------------------------------------
def gamepad():
    from claude_overlay.desktop.gamepad import EVENT, Pad
    r, w = os.pipe()
    os.set_blocking(r, False)
    h.app.gamepads.adopt("test", r, Pad(), "Wirtualny pad")
    ev = lambda k, c, v: os.write(w, EVENT.pack(0, 0, k, c, v))

    def press(code):
        ev(1, code, 1)
        h.spin(.05)
        ev(1, code, 0)
        h.spin(.12)

    def hat(axis, v):
        ev(3, axis, v)
        h.spin(.05)
        ev(3, axis, 0)
        h.spin(.12)
    h.until(lambda: h.app.windows.items["full"].isActiveWindow(), "aktywne okno")
    h.js("document.querySelector('.composer textarea').focus()")
    hat(17, -1)
    inside = h.js("document.activeElement.className")
    assert h.js("document.activeElement.tagName !== 'TEXTAREA'") and h.js("document.documentElement.classList.contains('pad')"), inside
    for _ in range(12):
        hat(16, -1)
        if h.js("!!document.activeElement.closest('.sidebar')"):
            break
    assert h.js("!!document.activeElement.closest('.sidebar')"), "D-pad nie doszedł do historii"
    h.picture("pad-fokus")
    before = h.js("document.querySelector('.scroller').scrollTop")
    ev(3, 4, -32000)
    h.spin(.5)
    ev(3, 4, 0)
    h.spin(.1)
    h.js("document.querySelector('.message').focus()")
    ev(3, 4, 32000)
    h.spin(.4)
    ev(3, 4, 0)
    print("      przewinięcie gałką:", before, "→", h.js("document.querySelector('.scroller').scrollTop"))
    press(0x133)  # X: pole tekstowe
    assert h.js("document.activeElement.tagName") == "TEXTAREA"
    h.input.type("z pada")
    h.wait_js("document.querySelector('.composer textarea').value === 'z pada'")
    press(0x13b)  # Start: wyślij
    h.wait_js(f"{LAST}?.textContent.includes('z pada')", "wysłane padem")
    h.wait_js("!document.querySelector('.message.streaming')")
    press(0x13d)  # L3: nowa rozmowa
    h.wait_js("document.querySelector('.empty')", "nowa rozmowa")
    press(0x137)
    h.wait_js("!document.querySelector('.empty')", "RB: rozmowa z listy")
    held = []
    h.app.gamepads.button.connect(held.append)
    ev(3, 1, 32767)
    h.spin(.9)
    ev(3, 1, 0)
    assert 3 <= held.count("down") <= 8, held
    os.close(w)
    h.until(lambda: "test" not in h.app.gamepads.pads, "odłączenie pada")


def keyboard_only():
    h.js("document.activeElement.blur()")
    h.input.key("ctrl+shift+f")
    h.wait_js("document.activeElement.type === 'search'", "szukanie")
    h.input.type("z pada")
    h.wait_js("document.querySelectorAll('.result mark').length", "wyniki")
    h.input.key("down")
    h.input.key("enter")
    h.wait_js("!document.querySelector('.dialog')", "wybrany wynik")


def touch():
    b = h.js("(() => { const r = document.querySelector('.sidebar .button.primary').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2] })()")
    g = h.window("pulpit")["g"]
    top = g[3] - h.app.windows.items["full"].height()
    h.input.tap(g[0] + b[0], g[1] + top + b[1])
    h.wait_js("document.querySelector('.empty')", "dotknięcie „Nowa rozmowa”")


def settings_pages():
    for i, page in enumerate(("appearance", "overlay", "shortcuts", "claude", "access", "data", "gamepad", "about")):
        h.js("document.querySelector('.settings') ? 1 : document.querySelector('.sidebar-bottom button').click()")
        h.js(f"document.querySelectorAll('.settings-tabs .tab')[{i}].click()")
        h.wait_js("document.querySelectorAll('.settings-pane .setting, .settings-pane .pair').length > " + str(0 if page == "access" else 2), f"strona {page}")
        h.picture(f"ustawienia-{page}")
    h.input.key("esc")
    h.wait_js("!document.querySelector('.dialog')", "Esc zamyka ustawienia")
    h.js("[...document.querySelectorAll('main .bar button')].at(-1).click()")
    h.wait_js("document.querySelector('.context h3')", "panel kontekstu")
    for theme in ("light", "midnight"):
        h.app.config.set("appearance.theme", theme)
        h.app.settings_changed({"appearance.theme"})
        h.picture(f"motyw-{theme}")


def memory():
    total = {}
    for f in Path("/proc").glob("[0-9]*/smaps_rollup"):
        try:
            pid = f.parent
            if os.getpgid(int(pid.name)) == os.getpgid(0) and ("QtWebEngine" in (pid / "cmdline").read_text() or int(pid.name) == os.getpid()):
                total[(pid / "comm").read_text().strip() + pid.name] = int(next(line for line in f.read_text().splitlines() if line.startswith("Pss:")).split()[1]) // 1024
        except (OSError, StopIteration):
            pass
    print("      pamięć PSS (MB):", sum(total.values()), total)


h.run(globals())
