"""Pierwsze uruchomienie z planem, bez klucza API. Argument „live” używa prawdziwego Claude Code (zużywa limit)."""
import os
import shutil
import sys
from pathlib import Path

LIVE = "live" in sys.argv
OUT_DIR = Path(os.environ["XDG_DATA_HOME"]).parent
if LIVE:
    sys.argv.remove("live")
else:
    fake = OUT_DIR / "claude"
    shutil.copy(Path(__file__).with_name("fake_claude.py"), fake)
    os.environ["AGENTRELAY_CLAUDE"] = str(fake)
os.environ["AGENTRELAY_CLAUDE"] = os.environ.get("AGENTRELAY_CLAUDE") or str(Path.home() / ".local/bin/claude")
import harness  # noqa: E402

del os.environ["ANTHROPIC_API_KEY"]
h = harness.Harness("full", vault=True)
LAST = "[...document.querySelectorAll('.message.assistant')].at(-1)"


def send(text, timeout=10):
    h.js("document.querySelector('.composer textarea').focus()")
    h.js(f"document.execCommand('insertText', false, {text!r})")
    h.input.key("enter")
    h.wait_js("document.querySelector('.message.streaming')", "start")
    h.wait_js("!document.querySelector('.message.streaming')", "koniec", timeout=timeout)
    return h.js(f"{LAST}.textContent")


def setup():
    h.ready("full")
    h.until(lambda: h.app.plan["ready"], "wykryty plan", 15)
    h.until(lambda: h.app.config["claude.model"].startswith("plan:"), "domyślny model z planu", 15)
    h.spin(.5)
    assert not h.js("!!document.querySelector('.dialog')"), "plan wystarcza, więc nie prosimy o klucz"
    assert all(m["id"].startswith("plan:") for m in h.app.models)


def conversation():
    if LIVE:
        h.app.config.set("claude.model", "plan:claude-haiku-5-5")
        from PySide6.QtGui import QColor, QImage
        image = QImage(80, 60, QImage.Format.Format_RGB32)
        image.fill(QColor("red"))
        h.js(f"(() => {{ window.pytania = 1; return 1 }})()")
        a = h.app.media.add_image(image, "kolor.png")
        pdf = OUT_DIR / "a.pdf"
        from PySide6.QtGui import QPainter, QPdfWriter
        w = QPdfWriter(str(pdf))
        p = QPainter(w)
        p.drawText(800, 800, "Haslo: BANAN 77")
        p.end()
        b = h.app.media.add_file(str(pdf))
        cid = h.app.store.create_conversation()["id"]
        h.app.engine.send(cid, "Jaki kolor ma obraz i jakie hasło jest w PDF? Krótko.", [a["id"], b["id"]])
        h.until(lambda: not h.app.engine.active(), "odpowiedź", 40)
        m = h.app.store.thread(cid)[-1]
        print("      ", m["status"], m["text"], m["error"])
        assert "77" in m["text"] and "czerw" in m["text"].lower()
        print("      ", send("Zapamiętaj słowo: latarnia. Odpowiedz tylko: ok", 40)[-80:])
        answer = send("Jakie słowo miałeś zapamiętać?", 40)
        print("      ", answer[-120:])
        assert "latarni" in answer.lower() and "<turn" not in answer
        print("      ", h.app.store.thread(h.app.current)[-1]["usage"])
    else:
        assert "plan2" in send("pytanie")
    h.app.config.set("appearance.context_open", True)
    h.app.settings_changed({"appearance.context_open"})
    h.wait_js("document.querySelector('.context').textContent.includes('Limity planu')", "limit planu")
    if not LIVE:
        h.wait_js("document.querySelector('.usage-ring small')?.textContent === '44%'", "kółko użycia")
        h.js("document.querySelector('.usage-ring').click()")
        h.wait_js("document.querySelector('.dialog')?.textContent.includes('92% wykorzystane')", "okno użycia")
        h.picture("plan-uzycie")
        h.input.key("esc")
    h.picture("plan-czat")


def consent():
    if LIVE:
        return
    h.app.config.set("tools.mode", "ask")
    h.app.settings_changed({"tools.mode"})
    h.js("document.querySelector('.composer textarea').focus()")
    h.js("document.execCommand('insertText', false, 'NARZEDZIE')")
    h.input.key("enter")
    h.wait_js("document.querySelector('.approval pre')?.textContent === 'echo hej > plik.txt'", "pytanie o zgodę")
    h.picture("plan-zgoda")
    h.app.trigger("mini")
    h.ready("overlay")
    h.wait_js("(() => { const r = document.querySelector('.approval .primary')?.getBoundingClientRect(); return r && r.height > 0 && r.bottom <= innerHeight })()", "zgoda widoczna w trybie mini", role="overlay")
    h.picture("plan-zgoda-mini")
    h.js("document.querySelector('.approval .primary').click()", "overlay")
    h.app.trigger("full")
    h.wait_js("!document.querySelector('.message.streaming')", "koniec", timeout=10)
    assert "allow" in h.js(f"{LAST}.textContent") and not h.js("!!document.querySelector('.approval')")


def settings():
    h.js("document.querySelector('.sidebar-bottom button').click()")
    h.js("[...document.querySelectorAll('.settings-tabs .tab')].find(t => t.textContent === 'Dostawcy').click()")
    h.wait_js("document.querySelector('.settings-pane').textContent.includes('Połączono z planem Pro')", "stan planu")
    h.picture("plan-ustawienia")
    h.js("[...document.querySelectorAll('.settings-tabs .tab')].find(t => t.textContent === 'Uprawnienia').click()")
    h.wait_js("document.querySelector('.settings-pane').textContent.includes('Folder roboczy')", "dostęp")
    h.picture("plan-dostep")
    h.input.key("esc")


h.run(globals())
