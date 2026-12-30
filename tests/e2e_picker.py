"""Selektor projektu w belce mini: menu, nowe i niezależne rozmowy, izolacja kontekstu, historia i synchronizacja widoków."""
from harness import OUT, Harness

h = Harness("hidden")
store = h.app.store
made: dict[str, str] = {}
HELPERS = ("open_menu", "checked")

LABEL = "document.querySelector('.picker .name')?.textContent"
INPUT = "document.querySelector('main .composer textarea')"
ITEMS = "[...document.querySelectorAll('.menu .menu-list .menu-item:not([hidden])')].map(b => b.textContent)"


def setup():
    h.spin(1)
    h.input.key("ctrl+space")
    h.until(lambda: h.app.windows.visible("overlay"), "nakładka")
    h.ready("overlay")
    h.app.windows.set_mode("mini")
    h.wait_js("document.documentElement.dataset.mode === 'mini' && document.querySelector('.picker')", "selektor w mini")
    h.until(lambda: (w := h.window("nakładka")) and w["active"], "fokus")


def label(text):
    h.wait_js(f"{LABEL} === {text!r}", f"nazwa w belce: {text}")


def click(selector):
    """Prawdziwe kliknięcie w środek elementu."""
    h.wait_js(f"document.querySelector({selector!r})?.getBoundingClientRect().width", selector)
    h.spin(.3)  # okno mini zmienia rozmiar razem z treścią
    x, y = h.js(f"(() => {{ const r = document.querySelector({selector!r}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2] }})()")
    g = h.window("nakładka")["g"]
    h.input.click(g[0] + x, g[1] + y)


def open_menu():
    click(".picker")
    h.wait_js("document.querySelector('.menu .menu-search') === document.activeElement", "menu z wyszukiwarką")
    h.spin(.4)


def pick(text):
    h.wait_js(f"[...document.querySelectorAll('.menu .menu-item')].some(b => b.querySelector('.grow').textContent === {text!r})", text)
    h.js(f"[...document.querySelectorAll('.menu .menu-item')].find(b => b.querySelector('.grow').textContent === {text!r}).click()")
    h.wait_js("!document.querySelector('.menu')", "menu zamknięte po wyborze")


def checked():
    return h.js("[...document.querySelectorAll('.menu .menu-item')].filter(b => b.querySelectorAll('.icon').length > 1).map(b => b.querySelector('.grow').textContent)")


def answered(text):
    h.wait_js(f"[...document.querySelectorAll('.message.assistant')].at(-1)?.textContent.includes({text!r}) && !document.querySelector('.message.streaming')", f"odpowiedź na {text}")


def send(text):
    h.wait_js(f"document.activeElement === {INPUT}", "fokus w polu")
    h.input.type(text)
    h.input.key("enter")
    answered(text)


def write(text):
    """Wielkie i polskie litery: sztuczna klawiatura ich nie ma."""
    h.js(f"document.execCommand('insertText', false, {text!r})")


def messages(cid):
    return [(m["role"], m["text"]) for m in store.thread(cid)]


def header_without_projects():
    label("Bez projektu")
    assert h.js("document.querySelector('.start').hidden")
    open_menu()
    h.wait_js("document.querySelector('.menu p.muted:not([hidden])')?.textContent === 'Nie ma jeszcze projektów.'")
    assert checked() == ["Nowa rozmowa bez projektu"], checked()
    h.picture("menu-puste")
    h.input.key("esc")
    h.wait_js("!document.querySelector('.menu')", "Escape zamyka menu")
    h.spin(.3)
    assert h.window("nakładka"), "Escape schował okno zamiast menu"


def create_project():
    open_menu()
    pick("Nowy projekt")
    h.wait_js("document.querySelector('.dialog input[type=text]') === document.activeElement", "okno nowego projektu")
    h.spin(.6)
    h.picture("nowy-projekt")
    write("Alfa")
    h.js("(() => { const t = document.querySelectorAll('.dialog textarea'); t[0].value = 'SEKRET-ALFA'; t[1].value = 'KONTEKST-ALFA' })()")
    h.js("document.querySelector('.dialog button[type=submit]').click()")
    label("Alfa")
    made["alfa"] = store.projects()[0]["id"]
    send("pytanie alfa")
    made["a1"] = h.app.current
    assert store.conversation(made["a1"])["project_id"] == made["alfa"]
    assert "SEKRET-ALFA" in h.server.requests[-1]["system"]


def independent_chat_is_isolated():
    before = store.conversation(made["a1"]), messages(made["a1"])
    open_menu()
    assert checked() == ["Alfa"], checked()
    pick("Nowa rozmowa bez projektu")
    label("Bez projektu")
    h.wait_js("!document.querySelector('.message') && document.querySelector('.start').hidden", "pusta rozmowa bez pytania o projekt")
    send("pytanie samodzielne")
    made["solo1"] = h.app.current
    conv, body = store.conversation(made["solo1"]), h.server.requests[-1]
    assert conv["project_id"] is None and conv["params"] == {}, conv
    assert "SEKRET-ALFA" not in str(body) and "KONTEKST-ALFA" not in str(body) and "pytanie alfa" not in str(body), body
    assert len(body["messages"]) == 1
    after = store.conversation(made["a1"]), messages(made["a1"])
    assert before[1] == after[1] and before[0]["updated_at"] == after[0]["updated_at"], "poprzednia sesja się zmieniła"
    open_menu()
    pick("Nowa rozmowa bez projektu")
    h.wait_js("!document.querySelector('.message')", "kolejna pusta rozmowa")
    send("drugie samodzielne")
    made["solo2"] = h.app.current
    assert made["solo2"] != made["solo1"] and len(h.server.requests[-1]["messages"]) == 1
    assert messages(made["solo1"])[0] == ("user", "pytanie samodzielne")


def drafts_do_not_leak():
    open_menu()
    pick("Nowy projekt")
    h.wait_js("document.querySelector('.dialog input[type=text]') === document.activeElement")
    write("Żółta łódź z bardzo długą nazwą projektu do skrócenia")
    h.input.key("enter")
    h.wait_js(f"{LABEL}?.startsWith('Żółta') && !document.querySelector('.dialog')", "drugi projekt")
    made["beta"] = next(p["id"] for p in store.projects() if p["id"] != made["alfa"])
    h.wait_js("(() => { const n = document.querySelector('.picker .name'); return n.scrollWidth > n.clientWidth && getComputedStyle(n).textOverflow === 'ellipsis' })()", "skrót nazwy")
    h.spin(.5)
    h.picture("dluga-nazwa")
    h.wait_js(f"document.activeElement === {INPUT}")
    h.input.type("szkic w projekcie")
    h.spin(.6)
    open_menu()
    pick("Nowa rozmowa bez projektu")
    label("Bez projektu")
    h.wait_js(f"{INPUT}.value === ''", "szkic projektu nie przechodzi do rozmowy bez projektu")
    open_menu()
    pick("Żółta łódź z bardzo długą nazwą projektu do skrócenia")
    h.wait_js(f"{INPUT}.value === 'szkic w projekcie'", "szkic wraca z projektem")
    h.js(f"(() => {{ {INPUT}.select(); document.execCommand('delete') }})()")
    h.spin(.6)


def switch_search_and_order():
    open_menu()
    order = h.js(ITEMS)
    assert order[0].startswith("Żółta") and order[1] == "Alfa", order
    h.input.type("zolta lodz")
    h.wait_js(f"{ITEMS}.length === 1", "wyszukiwanie bez polskich znaków")
    h.picture("menu-szukaj")
    h.js("(() => { const i = document.querySelector('.menu-search'); i.select(); document.execCommand('insertText', false, 'xyz') })()")
    h.wait_js("document.querySelector('.menu p.muted:not([hidden])')?.textContent === 'Żaden projekt nie pasuje.'")
    h.js("(() => { const i = document.querySelector('.menu-search'); i.select(); document.execCommand('insertText', false, 'alf') })()")
    h.wait_js(f"{ITEMS}.join() === 'Alfa'")
    h.input.key("enter")
    label("Alfa")
    h.wait_js("document.querySelector('.message.assistant')?.textContent.includes('pytanie alfa')", "ostatnia rozmowa projektu")
    assert h.app.current == made["a1"]
    open_menu()
    assert h.js(ITEMS)[0] == "Alfa", "kolejność według ostatniego użycia"
    h.picture("menu")
    g = h.window("nakładka")["g"]
    h.input.click(g[0] + g[2] - 20, g[1] + g[3] - 20)  # poza menu
    h.wait_js("!document.querySelector('.menu')", "kliknięcie poza menu")
    assert h.app.current == made["a1"]


def keyboard_selection():
    open_menu()
    h.input.key("down")
    h.wait_js("document.activeElement.textContent === 'Nowy projekt'", "strzałka z pola do listy")
    h.input.key("down")
    h.input.key("enter")
    label("Bez projektu")


def history_resume():
    click(".bar button[title='Więcej']")
    h.wait_js("document.querySelector('.menu')")
    pick("pytanie samodzielne")
    label("Bez projektu")
    h.wait_js("document.querySelector('.message.assistant')?.textContent.includes('pytanie samodzielne')", "wznowiona rozmowa")
    h.js(f"{INPUT}.focus()")
    send("dalej")
    assert h.app.current == made["solo1"] and len(h.server.requests[-1]["messages"]) == 3


def switch_while_generating():
    send_to = made["solo1"]
    write("SLOW odpowiedź")
    h.input.key("enter")
    h.wait_js("document.querySelector('.message.streaming')", "trwa generowanie")
    open_menu()
    pick("Alfa")
    label("Alfa")
    h.wait_js("!document.querySelector('.message.streaming') && document.querySelector('.message.assistant')?.textContent.includes('pytanie alfa')")
    assert send_to in h.app.engine.active(), "przełączenie przerwało poprzednią odpowiedź"
    open_menu()
    pick("Nowa rozmowa bez projektu")
    h.wait_js("!document.querySelector('.message')")
    assert send_to in h.app.engine.active()
    h.until(lambda: send_to not in h.app.engine.active(), "koniec odpowiedzi w tle", 20)
    assert store.thread(send_to)[-1]["status"] == "done"


def modes_stay_in_sync():
    open_menu()
    pick("Alfa")
    label("Alfa")
    h.app.windows.set_mode("overlay")
    h.wait_js("document.documentElement.dataset.mode === 'overlay' && !document.querySelector('.picker')", "pełna nakładka")
    h.wait_js("document.querySelector('.model').textContent.includes('Alfa') && document.querySelector('.message.assistant')?.textContent.includes('pytanie alfa')")
    h.app.windows.set_mode("mini")
    h.wait_js("document.documentElement.dataset.mode === 'mini'")
    label("Alfa")
    open_menu()
    pick("Nowa rozmowa bez projektu")
    h.app.windows.set_mode("overlay")
    h.wait_js("document.documentElement.dataset.mode === 'overlay' && !document.querySelector('.message')")
    assert "·" not in h.js("document.querySelector('.model').textContent")


def unsent_chat_survives_reload_and_other_window():
    h.app.windows.set_mode("mini")
    h.wait_js("document.documentElement.dataset.mode === 'mini'")
    open_menu()
    pick("Nowa rozmowa bez projektu")
    assert h.app.current is None and h.app.config["session.pending"] == {"project_id": None}
    overlay = h.app.windows.items["overlay"]
    overlay.load()
    h.ready("overlay")
    h.wait_js("document.documentElement.classList.contains('ready')", role="overlay")
    label("Bez projektu")
    h.wait_js("!document.querySelector('.message')", "po ponownym wczytaniu nie wraca stara rozmowa")
    # pełne okno: ta sama aktywna rozmowa, także niezapisana w projekcie
    open_menu()
    pick("Żółta łódź z bardzo długą nazwą projektu do skrócenia")
    h.until(lambda: h.app.config["session.pending"] == {"project_id": made["beta"]}, "zapamiętany projekt")
    h.app.trigger("full")
    h.ready("full")
    h.wait_js("document.querySelector('.composer .model')?.textContent.includes('Żółta') && !document.querySelector('.message')", "pełne okno widzi projekt", "full")
    h.app.windows.hide("full")
    h.app.trigger("mini")
    h.until(lambda: h.app.windows.visible("overlay"), "powrót do mini")
    label_now = h.js(LABEL, "overlay")
    assert label_now.startswith("Żółta"), label_now


def deleted_project():
    h.until(lambda: (w := h.window("nakładka")) and w["active"], "fokus")
    store.delete_project(made["beta"])
    h.app.emit("lists", {})
    label("Bez projektu")
    h.until(lambda: h.app.config["session.pending"] == {"project_id": None}, "usunięty projekt znika z rozmowy")
    assert store.conversation(made["a1"])["project_id"] == made["alfa"]


def drag_by_header():
    """Belka z selektorem nadal przeciąga okno."""
    h.until(lambda: (w := h.window("nakładka")) and w["active"], "fokus")
    h.spin(.5)
    g = h.window("nakładka")["g"]
    x, y = h.js("(() => { const r = document.querySelector('main .bar .grow').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, r.width] })()")[:2]
    h.input.move(g[0] + x, g[1] + y)
    h.input.button(True)
    h.spin(.25)
    for i in range(1, 16):
        h.input.move(g[0] + x - 16 * i, g[1] + y + 6 * i)
        h.spin(.02)
    h.input.button(False)
    h.spin(.4)
    moved = h.window("nakładka")["g"]
    assert moved[0] < g[0] - 150 and moved[1] > g[1] + 50, (g, moved)


def narrow_window():
    w = h.app.windows.items["overlay"]
    for width in (320, 420):
        w.resize(width, w.height())
        h.spin(.6)
        r = h.js("(() => { const b = document.querySelector('main .bar'); return [b.scrollWidth, b.clientWidth, document.querySelector('.picker').getBoundingClientRect().width] })()")
        assert r[0] <= r[1] and r[2] > 30, (width, r)
        h.picture(f"waskie-{width}")
    w.resize(560, w.height())


h.run(globals())
