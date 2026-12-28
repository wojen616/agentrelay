"""Uruchamia aplikację w języku z CLAUDE_OVERLAY_LANG i przegląda ekrany. Użycie: e2e_lang.py pl|en"""
import os
import re
import sys

os.environ["CLAUDE_OVERLAY_LANG"] = LANG = sys.argv.pop(1)

from harness import Harness  # noqa: E402

PL = LANG == "pl"
DIACRITICS = re.compile(r"[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]")
h = Harness("full")


def check(role="full"):
    text = h.js("document.body.innerText + [...document.querySelectorAll('[title],[placeholder],[aria-label]')]"
                ".map((e) => [e.title, e.placeholder, e.getAttribute('aria-label')].join(' ')).join(' ')", role)
    assert PL or not DIACRITICS.search(text), DIACRITICS.split(text)[0][-80:]
    return text


def test_main_window():
    h.ready("full")
    assert h.js("document.documentElement.lang", "full") == LANG
    assert ("Nowa rozmowa" if PL else "New chat") in check()
    assert h.window("pulpit" if PL else "desktop")
    h.picture(f"okno-{LANG}")


def test_settings_pages():
    h.js("[...document.querySelectorAll('.sidebar-bottom button')][0].click()", "full")
    h.wait_js("document.querySelector('.settings-tabs')", role="full")
    for number in range(h.js("document.querySelectorAll('.settings-tabs button').length", "full")):
        h.js(f"document.querySelectorAll('.settings-tabs button')[{number}].click()", "full")
        h.spin(.3)
        check()
        h.picture(f"ustawienia-{number}-{LANG}")
    h.js("document.querySelector('.dialog header button').click()", "full")


def test_overlay():
    h.app.trigger("show")
    h.ready("overlay")
    assert ("Napisz do Claude" if PL else "Message Claude") in check("overlay")
    assert h.window("nakładka" if PL else "overlay")
    h.picture(f"nakladka-{LANG}")


h.run(globals())
