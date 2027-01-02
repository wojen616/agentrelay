"""Zarządzanie z poziomu interfejsu: projekty, foldery, menu rozmowy, eksport i import, klucz, kopie, tryb gry."""
import os
import sys

if "game_mode" in sys.argv:
    os.environ["XDG_CURRENT_DESKTOP"] = "gamescope"
from harness import OUT, Harness

h = Harness("hidden" if "game_mode" in sys.argv else "full")
store = h.app.store
HELPERS = ()


def setup():
    h.ready("full")
    h.until(lambda: (w := h.window("pulpit")) and w["active"], "pełne okno")


def click(text, where="button"):
    """Klika ostatni widoczny element o danej treści (kliknięcie bąbelkuje do przycisku)."""
    h.wait_js(f"[...document.querySelectorAll({where!r})].some(b => b.offsetParent && b.textContent.trim() === {text!r})", f"przycisk {text}")
    h.js(f"[...document.querySelectorAll({where!r})].filter(b => b.offsetParent && b.textContent.trim() === {text!r}).at(-1).click()")


def fill(selector, text):
    h.wait_js(f"document.querySelector({selector!r})", selector)
    h.js(f"(() => {{ const i = document.querySelector({selector!r}); i.focus(); i.select?.(); document.execCommand('insertText', false, {text!r}) }})()")


def chat(text):
    fill(".composer textarea", text)
    h.input.key("enter")
    h.wait_js(f"[...document.querySelectorAll('.message.assistant')].at(-1)?.textContent.includes({text!r}) && !document.querySelector('.message.streaming')", f"odpowiedź na {text}")


def menu(title):
    h.wait_js(f"document.querySelector('.sidebar [data-chat][title=\"{title}\"]')", title)
    h.js(f"document.querySelector('.sidebar [data-chat][title=\"{title}\"]').dispatchEvent(new MouseEvent('contextmenu', {{bubbles: true, cancelable: true}}))")


def project():
    h.js("[...document.querySelectorAll('.history button')].find(b => /projekt/i.test(b.title)).click()")
    fill(".dialog input[type=text]", "Wiki")
    h.js("(() => { const t = document.querySelectorAll('.dialog textarea'); t[0].value = 'Pisz krótko.'; t[1].value = 'Wersja 7.' })()")
    h.app.desktop.pick_files = lambda: {"token": h.app.desktop._token([str(OUT / "opis.md")]), "count": 1}
    (OUT / "opis.md").write_text("# Opis")
    click("Dodaj pliki")
    h.wait_js("document.querySelector('.dialog .attachment')", "plik projektu")
    h.app.desktop.pick_directory = lambda *a: {"token": h.app.desktop._token([str(OUT)]), "path": str(OUT)}
    click("Wybierz folder…")
    h.wait_js(f"document.querySelector('.dialog .folder-path').textContent === {str(OUT)!r}", "folder projektu")
    h.picture("projekt-folder")
    click("Zapisz")
    h.until(lambda: store.projects(), "projekt w bazie")
    h.until(lambda: store.projects()[0]["folder"] == str(OUT), "folder w bazie")
    click("Wiki", ".history button .grow")
    click("Nowa rozmowa w projekcie", ".sidebar button")
    h.wait_js("document.querySelector('.empty h1').textContent === 'Wiki'", "nowa rozmowa w projekcie")
    h.wait_js("document.querySelector('.history').textContent.includes('napisz wiadomość')", "nowa rozmowa widoczna w projekcie")
    h.picture("projekt-nowa")
    chat("pytanie projektowe")
    body = h.server.requests[-1]
    assert "Pisz krótko." in body["system"] and "Wersja 7." in body["system"]
    assert body["messages"][0]["content"][0]["title"] == "opis.md", body["messages"][0]
    h.picture("projekt")


def chat_menu():
    menu("pytanie projektowe")
    h.wait_js("document.querySelector('.menu')", "menu")
    h.picture("menu")
    click("Zmień nazwę", ".menu button")
    fill(".dialog input", "Nowa nazwa")
    h.input.key("enter")
    cid = store.conversations()[0]["id"]
    h.until(lambda: store.conversation(cid)["title"] == "Nowa nazwa", "zmiana nazwy")
    for label, key in (("Przypnij", "pinned"), ("Dodaj do ulubionych", "favorite")):
        menu("Nowa nazwa")
        click(label, ".menu button")
        h.until(lambda: store.conversation(cid)[key], label)
    menu("Nowa nazwa")
    click("Przenieś do folderu…", ".menu button")
    click("Nowy…", ".menu button")
    fill(".dialog input", "Praca")
    h.input.key("enter")
    h.until(lambda: store.conversation(cid)["folder_id"], "folder")
    menu("Nowa nazwa")
    click("Duplikuj rozmowę", ".menu button")
    h.until(lambda: len(store.conversations()) == 2, "duplikat")
    copy = next(c for c in store.conversations() if c["id"] != cid)
    menu(copy["title"])
    click("Archiwizuj", ".menu button")
    h.until(lambda: len(store.conversations()) == 1, "archiwum")
    click("Archiwum", ".tab")
    h.wait_js(f"document.querySelector('[data-chat=\"{copy['id']}\"]')", "widok archiwum")
    menu(copy["title"])
    click("Usuń", ".menu button")
    click("Usuń", ".dialog button")
    h.until(lambda: not store.conversations(archived=True), "usunięcie")
    click("Wszystkie", ".tab")


def export_import():
    for fmt, label in (("md", "Markdown (.md)"), ("txt", "Tekst (.txt)"), ("json", "Pełna kopia z załącznikami (.json)")):
        target = OUT / f"rozmowa.{fmt}"
        h.app.desktop.pick_save = lambda name, t=target: h.app.desktop._token([str(t)])
        menu("Nowa nazwa")
        click("Eksportuj…", ".menu button")
        click(label, ".menu button")
        h.until(lambda: target.exists() and "pytanie projektowe" in target.read_text(), f"eksport {fmt}")
    before = len(store.conversations())
    h.app.desktop.pick_open = lambda *a: h.app.desktop._token([str(OUT / "rozmowa.json")])
    click("Ustawienia", ".sidebar-bottom button")
    click("Dane", ".settings-tabs .tab")
    click("Importuj…")
    h.until(lambda: len(store.conversations()) == before + 1, "import")
    h.wait_js("!document.querySelector('.settings')", "otwarcie zaimportowanej rozmowy")
    click("Ustawienia", ".sidebar-bottom button")
    click("Dane", ".settings-tabs .tab")
    click("Utwórz kopię")
    h.until(lambda: any(not f.name.startswith("auto-") for f in (OUT / "data").rglob("*.zip")), "kopia zapasowa")
    click("Wyczyść")
    h.spin(.3)
    h.input.key("esc")
    h.wait_js("!document.querySelector('.dialog')", "zamknięcie")


def api_key():
    vault = h.app.vault
    vault.set = lambda p, v: vault._memory.update({p: v}) or True
    vault.delete = lambda p: vault._memory.update({p: None})
    click("Ustawienia", ".sidebar-bottom button")
    click("Dostawcy", ".settings-tabs .tab")
    fill(".settings input[type=password]", "sk-ant-wrong-000000000000000000")
    h.input.key("enter")
    h.wait_js("/klucz/i.test(document.querySelector('#toasts')?.textContent ?? '') && document.querySelector('#toasts .error')", "komunikat o złym kluczu")
    h.picture("zly-klucz")
    fill(".settings input[type=password]", "sk-ant-good-0000000000000000ABCD")
    h.input.key("enter")
    h.wait_js("document.querySelector('#toasts')?.textContent.includes('Połączenie z API działa')", "sprawdzony klucz")
    h.wait_js("document.querySelector('.settings code').textContent.endsWith('ABCD')", "skrót klucza")
    assert "good-0000" not in h.js("document.documentElement.outerHTML"), "klucz został w stronie"
    h.input.key("esc")


def native_dialog():
    del h.app.desktop.pick_files
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QGuiApplication
    seen = []

    def look():
        if QGuiApplication.modalWindow():
            seen.append(QGuiApplication.modalWindow().title())
            h.input.key("esc")
        elif len(seen) < 1:
            QTimer.singleShot(100, look)
    QTimer.singleShot(500, look)
    h.js("document.querySelector('.composer button[title*=\"ałącz\"], .composer button[title*=\"lik\"]').click()")
    h.until(lambda: seen, "systemowe okno wyboru plików", 8)
    h.spin(.5)
    chat("po oknie")


def game_mode():
    assert h.app.game_mode and h.window("pulpit")["full"], h.kwin()
    assert not h.app.windows.visible("overlay")
    h.app.trigger("toggle")
    h.spin(.3)
    assert not h.window("nakładka"), "w trybie gry nie ma osobnej nakładki"
    chat("tryb gry")


if "game_mode" not in sys.argv:
    del game_mode
h.run(globals())
