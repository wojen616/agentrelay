"""Wygląd w rozdzielczości sesji: nic nie wychodzi poza okno, cele dotykowe mają właściwy rozmiar."""
from harness import Harness

h = Harness("full", {"appearance.context_open": True})


def setup():
    h.ready("full")
    h.app.windows.items["full"].showFullScreen()
    h.spin(.5)


def layout():
    s = h.qt.primaryScreen().geometry()
    h.wait_js("document.querySelector('.composer')")
    h.js("document.querySelector('.composer textarea').focus()")
    h.js("document.execCommand('insertText', false, 'MARKDOWN')")
    h.input.key("enter")
    h.wait_js("document.querySelector('.message.assistant table') && !document.querySelector('.message.streaming')")
    r = h.js("[innerWidth, innerHeight, document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
    assert r[0] == s.width() and r[2] <= r[0] and r[3] <= r[1], (s, r)
    h.picture("pelny")


def overlap(where):
    return h.js(f"""(() => {{ const r = [...document.querySelectorAll('{where}')].map(e => [e.textContent.slice(0, 30), e.getBoundingClientRect(), e.scrollHeight > e.clientHeight + 2]);
        return r.filter(([, a, over], i) => over || i && a.top < r[i - 1][1].bottom - 1).map(x => x[0]) }})()""")


def settings_no_overlap():
    for density in ("comfortable", "touch"):
        h.app.config.set("appearance.density", density)
        h.app.settings_changed({"appearance.density"})
        h.js("document.querySelector('.settings') ? 1 : document.querySelector('.sidebar-bottom button').click()")
        for i in range(8):
            h.js(f"document.querySelectorAll('.settings-tabs .tab')[{i}].click()")
            h.wait_js("document.querySelectorAll('.settings-pane .setting, .settings-pane .pair').length > " + str(0 if i == 4 else 2))  # „Dostęp” ma jeden wiersz, gdy jest wyłączony
            bad = overlap(".settings-pane .setting")
            assert not bad, (density, i, bad)
            cut = h.js("[...document.querySelectorAll('.settings-pane select')].filter(s => { const c = document.createElement('canvas').getContext('2d'); c.font = getComputedStyle(s).font; return c.measureText(s.selectedOptions[0]?.text ?? '').width > s.clientWidth - 34 }).map(s => s.selectedOptions[0].text)")
            assert not cut, ("ucięte", cut)
        h.js("document.querySelectorAll('.settings-tabs .tab')[3].click()")
        h.picture(f"ustawienia-{density}")


def touch_targets():
    h.input.key("esc")
    h.wait_js("!document.querySelector('.dialog')")
    small = h.js("[...document.querySelectorAll('button')].filter(b => b.offsetParent && !b.closest('.off')).map(b => [b.title || b.textContent.slice(0, 20), Math.round(b.getBoundingClientRect().width), Math.round(b.getBoundingClientRect().height)]).filter(([, w, hh]) => Math.min(w, hh) < 40)")
    print("      przyciski poniżej 40 px w trybie dotykowym:", small)
    assert not small
    h.picture("dotyk")


h.run(globals())
