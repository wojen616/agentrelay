"""Dwa monitory: zrzut obejmuje oba, selektor pojawia się na każdym, nakładka wraca na swoje miejsce."""
from harness import Harness

h = Harness("full")


def setup():
    h.ready("full")
    assert len(h.qt.screens()) == 2, h.qt.screens()


def region_on_second():
    h.app.desktop.take_screenshot("region")
    sel = h.until(lambda: len(h.app.desktop.shooter.selectors) == 2 and h.app.desktop.shooter.selectors, "dwa selektory", 8)
    h.spin(.6)
    got = sorted(tuple(w["g"]) for w in h.kwin() if "wybór" in w["c"])
    want = sorted((s.geometry().x(), s.geometry().y(), s.geometry().width(), s.geometry().height()) for s in h.qt.screens())
    assert got == want, (got, want)
    x = want[1][0]
    h.input.drag(x + 100, 100, x + 400, 300)
    h.wait_js("document.querySelector('.shots img')?.naturalWidth", "podgląd")
    size = h.js("[document.querySelector('.shots img').naturalWidth, document.querySelector('.shots img').naturalHeight]")
    assert abs(size[0] - 300) <= 2 and abs(size[1] - 200) <= 2, size
    assert not h.app.desktop.shooter.selectors and sel is not None
    h.input.key("esc")


def whole_area():
    row = {}
    h.app.show_shot = lambda a: row.update(a)
    h.app.desktop.take_screenshot("all")
    h.until(lambda: row, "zrzut", 8)
    assert row["width"] / row["height"] > 2.5, row  # dwa ekrany obok siebie (po skalowaniu do limitu API)


def overlay_position_on_second():
    x = h.qt.screens()[1].geometry().x()
    h.app.windows.show("overlay")
    h.until(lambda: h.window("nakładka"), "nakładka")
    h.app.config.set("overlay.geometry", [x + 200, 80, 460, 600])
    h.app.windows.hide("overlay")
    h.until(lambda: not h.window("nakładka"), "ukrycie")
    h.app.windows.show("overlay")
    h.until(lambda: (w := h.window("nakładka")) and w["g"][0] == x + 200, "pozycja na drugim ekranie")


h.run(globals())
