"""Wskaźniki pracy i kategoria „Aktywne” w prawdziwych oknach: lista czatów, selektor celu, wątki, nakładka i mini, okno Codexa, ponowne wczytanie."""
import os
import shutil
from pathlib import Path

tmp = Path(os.environ["XDG_DATA_HOME"]).parent
for name, variable in (("claude", "CLAUDE_OVERLAY_CLAUDE"), ("codex", "CLAUDE_OVERLAY_CODEX")):
    (tmp / f"bin-{name}").mkdir()
    program = tmp / f"bin-{name}" / name
    shutil.copy(Path(__file__).with_name(f"fake_{name}.py"), program)
    program.chmod(0o755)
    os.environ[variable] = str(program)
from harness import Harness  # noqa: E402
from claude_overlay.services import api  # noqa: E402

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6", "tools.mode": "ask"})
HELPERS = ("chat", "wait", "js", "marks", "send", "stop", "row", "click")
made: dict = {}


def js(code, role="full"):
    return h.js(code, role)


def wait(code, what, role="full", timeout=20):
    return h.wait_js(code, what, role, timeout)


def chat(title, parent=None, **options):
    store = h.app.store
    if parent:
        options = {"thread_of": parent, "anchor_id": store.thread(parent)[0]["id"]}
    cid = store.create_conversation(**options)["id"]
    store.add_message(cid, "user", title, None)
    return cid


def row(cid):
    return f"document.querySelector('[data-chat=\"{cid}\"]')"


def marks(element, role="full"):
    """Rodzaje wskaźników z licznikami, np. ['working:3', 'asking:1']."""
    return js(f"[...({element})?.querySelectorAll('.act') ?? []].map(a => a.classList[1] + ':' + (a.querySelector('b')?.textContent ?? 1))", role)


def shows(element, expected, role="full"):
    h.until(lambda: marks(element, role) == expected, f"{element}: {expected}, jest {marks(element, role)}", 20)


def send(cid, text):
    h.app.engine.send(cid, text, [])
    h.app.emit("lists", {})


def stop(cid):
    h.app.engine.stop(cid)
    h.until(lambda: cid not in h.app.engine.active(), "zatrzymane", 15)


def click(selector, role="full"):
    wait(f"document.querySelector('{selector}')", selector, role)
    js(f"document.querySelector('{selector}').click()", role)


def setup():
    h.ready("full")
    h.until(lambda: h.window("Claude"), "okno")
    made["project"] = h.app.store.save_project({"name": "Projekt"})["id"]
    made["idle"] = chat("spokojny czat")
    made["second"] = chat("drugi pracujący czat")
    made["first"] = chat("pierwszy czat z wątkami", project_id=made["project"])
    made["a"] = chat("wątek A", made["first"])
    made["b"] = chat("wątek B", made["first"])
    made["old"] = chat("czat sprzed miesiąca")
    with h.app.store.tx() as con:
        con.execute("UPDATE conversations SET created_at=created_at-2600000, updated_at=updated_at-2600000, title='czat sprzed miesiąca' WHERE id=?", (made["old"],))
    made["c"] = chat("wątek C", made["first"])
    h.app.emit("lists", {})
    wait(row(made["idle"]), "czaty na liście")


LIVE = "[...document.querySelectorAll('.history section.live [data-chat]')].map(e => e.dataset.chat)"


def live(expected, role="full"):
    want = [made[k] for k in expected]
    h.until(lambda: js(LIVE, role) == want, f"Aktywne: {expected}, jest {js(LIVE, role)}", 20)


def rows(cid, role="full"):
    return js(f"document.querySelectorAll('.history [data-chat=\"{cid}\"]').length", role)


def many_chats_marked_without_switching():
    for key in ("first", "a", "b", "second"):
        send(made[key], "WOLNO DLUGO")
    shows(row(made["first"]), ["working:3"])
    shows(row(made["second"]), ["working:1"])
    assert marks(row(made["idle"])) == []
    wait(f"document.querySelector('[data-chat] .act.working i')", "kropka")
    assert js("getComputedStyle(document.querySelector('.act.working i')).animationName") == "act-spin"
    h.picture("wiele-czatow")


def active_group_lists_busy_chats_once():
    assert js("document.querySelector('.history > section').className") == "live"
    live(["second", "first"])  # ostatnio używany wyżej
    assert js("document.querySelector('.history section.live h3 small').textContent") == "2"
    assert rows(made["first"]) == 1 and rows(made["second"]) == 1 and rows(made["idle"]) == 1
    before = js(f"{row(made['idle'])}.closest('.row-wrap').classList.contains('current')")
    node = js(f"window.__row = {row(made['first'])}, 1")
    assert node == 1
    h.spin(1)  # odpowiedzi nadal płyną: lista się nie przebudowuje
    assert js(f"window.__row === {row(made['first'])}")
    send(made["old"], "WOLNO DLUGO")  # rozmowa sprzed miesiąca
    live(["old", "second", "first"])
    assert js(f"{row(made['idle'])}.closest('.row-wrap').classList.contains('current')") == before
    click(".live-toggle")
    wait("!document.querySelector('section.live [data-chat]') && document.querySelector('section.live h3 small').textContent === '3'", "zwinięte")
    h.until(lambda: h.app.config["appearance.history"].get("liveClosed") is True, "zapamiętane")
    click(".live-toggle")
    wait("document.querySelector('section.live [data-chat]')", "rozwinięte")
    stop(made["old"])
    live(["second", "first"])
    assert rows(made["old"]) == 1


def selection_is_not_activity():
    js(f"{row(made['idle'])}.click()")
    wait(f"{row(made['idle'])}.closest('.row-wrap').classList.contains('current')", "zaznaczony")
    assert marks(row(made["idle"])) == [] and marks(row(made["first"])) == ["working:3"]
    title = "document.querySelector('main > .bar .title + .activity-slot')"
    assert marks(title) == []
    h.picture("zaznaczony-spokojny")


def threads_marked_inside_the_chat():
    js(f"{row(made['first'])}.click()")
    wait("document.querySelector('main .messages').textContent.includes('pierwszy czat')", "otwarty")
    click("main .threads")
    wait("document.querySelectorAll('.threadlist .thread-row').length === 3", "kolumna")
    thread = lambda key: f"document.querySelector('.thread-row[data-thread=\"{made[key]}\"]')"
    shows(thread("a"), ["working:1"])
    shows(thread("b"), ["working:1"])
    shows("document.querySelector('main > .bar .title + .activity-slot')", ["working:3"])
    assert marks(thread("c")) == []
    link = "[...document.querySelectorAll('main .thread-link')].find(l => l.textContent.includes('wątek A'))"
    wait(link, "odnośnik")
    shows(link, ["working:1"])
    send(made["c"], "NARZEDZIE")
    h.until(lambda: h.app.engine.pending(made["c"]), "pytanie o zgodę", 15)
    shows(thread("c"), ["asking:1"])
    shows(row(made["first"]), ["asking:1", "working:3"])
    live(["first", "second"])  # czekający nad pracującym
    h.picture("watki-i-zgoda")


def views_and_filters_keep_the_marks():
    for tab in (1, 0):
        js(f"document.querySelectorAll('.sidebar .tab')[{tab}].click()")
        shows(row(made["first"]), ["asking:1", "working:3"])
    project = "[...document.querySelectorAll('.history .row')].find(r => r.querySelector('small')?.textContent === '1')"
    shows(project, ["asking:1", "working:3"])
    js(f"{project}.click()")
    wait("document.querySelector('.scope')", "widok projektu")
    shows(row(made["first"]), ["asking:1", "working:3"])
    click(".scope .icon-button")
    folder = h.app.store.save_folder("Folder")["id"]
    h.app.store.update_conversation(made["second"], {"folder_id": folder})
    h.app.emit("lists", {})
    live(["first", "second"])  # także czat z folderu jest tylko w „Aktywnych”
    stop(made["second"])
    head = "[...document.querySelectorAll('.folder > .row-wrap')].find(r => r.textContent.includes('Folder'))"
    wait(head, "folder")
    assert marks(head) == []  # rozwinięty: znak jest przy czacie
    js(f"{head}.querySelector('.row').click()")
    send(made["second"], "WOLNO DLUGO")
    live(["first", "second"])
    js(f"{head}.querySelector('.row').click()")


def hidden_history_still_signals():
    click("main > .bar .badged")
    wait("document.documentElement.classList.contains('no-sidebar')", "historia schowana")
    js(f"{row(made['idle'])}.click()")
    wait("document.querySelector('main .messages').textContent.includes('spokojny')", "spokojny otwarty")
    shows("document.querySelector('main > .bar .badged')", ["asking:1", "working:4"])  # wszystkie poza otwartym; liczby w plakietce chowa styl
    h.picture("plakietka")
    click("main > .bar .badged")
    wait("!document.documentElement.classList.contains('no-sidebar')", "historia wraca")


def overlay_minimised_and_restored():
    h.app.trigger("show")
    h.ready("overlay")
    badge = "document.querySelector('.bar .badged')"
    wait(badge, "nakładka", "overlay")
    h.until(lambda: marks(badge, "overlay"), "plakietka w nakładce")
    js(f"{badge}.click()", "overlay")
    item = "[...document.querySelectorAll('.menu-item')].find(i => i.textContent.includes('drugi pracujący'))"
    wait(item, "menu", "overlay")
    shows(item, ["working:1"], "overlay")
    asking = "[...document.querySelectorAll('.menu-item .act.asking i')][0]"
    assert js(f"getComputedStyle({asking}).backgroundColor", "overlay") == "rgb(232, 130, 60)", "kolor znaku w menu"
    h.picture("nakladka-menu")
    stop(made["second"])
    shows(item, [], "overlay")  # otwarte menu też się odświeża
    h.input.key("esc")
    h.app.windows.hide("overlay")
    h.spin(.5)
    send(made["second"], "WOLNO DLUGO")
    stop(made["b"])
    h.app.trigger("show")
    h.spin(.8)
    js(f"{badge}.click()", "overlay")
    first = "[...document.querySelectorAll('.menu-item')].find(i => i.textContent.includes('pierwszy czat'))"
    shows(first, ["asking:1", "working:2"], "overlay")
    shows(item, ["working:1"], "overlay")
    h.input.key("esc")
    h.app.trigger("mini")
    wait("document.documentElement.dataset.mode === 'mini'", "mini", "overlay")
    h.until(lambda: marks(badge, "overlay"), "plakietka w mini")
    h.spin(.5)
    h.picture("mini")
    api.window_action(h.app, "overlay", "mode", "overlay")
    wait("document.documentElement.dataset.mode === 'overlay'", "pełna nakładka", "overlay")


def reopened_interface_restores_state():
    h.app.windows.items["overlay"].load()
    h.app.windows.items["full"].load()
    h.app.trigger("full")
    h.ready("full")
    wait(row(made["first"]), "lista po wczytaniu")
    shows(row(made["first"]), ["asking:1", "working:2"])
    shows(row(made["second"]), ["working:1"])
    assert marks(row(made["idle"])) == []


def cancelling_and_errors_clear_up():
    ask = h.app.engine.pending(made["c"])
    h.app.engine.answer(made["c"], ask["id"], "allow")
    h.until(lambda: made["c"] not in h.app.engine.active(), "koniec C")
    shows(row(made["first"]), ["working:2", "unread:1"])
    stop(made["first"])
    shows(row(made["first"]), ["working:1", "unread:1"])
    stop(made["a"])
    shows(row(made["first"]), ["unread:1"])  # skończony wątek C, którego nikt nie czytał
    send(made["c"], "LOGIN")
    shows(row(made["first"]), ["error:1"])
    live(["second"])
    h.picture("blad")


def finished_everything_removes_marks():
    stop(made["second"])
    h.app.store.set_done(made["c"], True)
    h.app.emit("thread", {"conversation": made["first"]})
    shows(row(made["first"]), ["unread:1"])  # wątek zamknięty, ale jego wyniku nikt nie widział
    h.app.unread.clear()  # tak jak po otwarciu wątku
    h.app.emit("thread", {"conversation": made["first"]})
    wait("!document.querySelector('.act')", "żadnych wskaźników")


def finished_reply_is_green_until_opened():
    js(f"{row(made['old'])}.click()")
    send(made["idle"], "praca")
    h.until(lambda: made["idle"] not in h.app.engine.active(), "koniec", 20)
    shows(row(made["idle"]), ["unread:1"])
    live([])
    assert js("!document.querySelector('section.live')")
    h.picture("nieprzeczytane")
    js(f"{row(made['idle'])}.click()")
    shows(row(made["idle"]), [])


def codex_window_and_worker():
    h.until(lambda: h.app.codex.active_module, "Codex", 15)
    task = h.app.codex.tasks.create("Zadanie z czatu", {"goal": "WOLNO"}, "user", conversation_id=made["idle"])
    shows(row(made["idle"]), ["working:1"])
    h.app.show_codex()
    h.ready("codex")
    wait("document.querySelector('.codex-shell')", "okno Codexa", "codex")
    cid = h.app.store.view("codex").create_conversation()["id"]
    other = h.app.store.view("codex").create_conversation()["id"]
    h.app.store.view("codex").add_message(other, "user", "inny czat Codexa", None)
    h.app.codex.engine.send(cid, "WOLNO", [])
    shows(row(cid), ["working:1"], "codex")
    wait("document.querySelector('.task-row.running .status-dot')", "zadanie Workera", "codex")
    h.picture("codex")
    h.app.codex.engine.stop(cid)
    h.app.codex.tasks.cancel(task["id"])
    shows(row(cid), [], "codex")
    shows(row(made["idle"]), [])


def target_list_groups_busy_chats():
    store = h.app.store.view("codex")
    talk = store.create_conversation()["id"]
    store.add_message(talk, "user", "potrzebuję promptu", None)
    store.add_message(talk, "assistant", "```prompt\nzrób porządek\n```", store.thread(talk)[0]["id"])
    send(made["second"], "WOLNO DLUGO")
    h.app.show_codex({"open": talk})
    box = "document.querySelector('select.prompt-target')"
    wait(f"{box}?.options.length > 2", "lista celów", "codex")
    group = f"[...({box}.querySelector('optgroup')?.children ?? [])].map(o => o.value)"
    h.until(lambda: js(group, "codex") == [made["second"]], f"aktywne w selektorze: {js(group, 'codex')}", 15)
    assert js(f"{box}.querySelector('optgroup').label", "codex").endswith("(1)")
    js(f"{box}.value = '{made['first']}', {box}.dispatchEvent(new Event('change'))", "codex")
    wait(f"{box}.value === '{made['first']}'", "wybrany odbiorca", "codex")
    send(made["old"], "WOLNO DLUGO")  # nowy aktywny czat wskakuje na górę grupy
    h.until(lambda: js(group, "codex") == [made["old"], made["second"]], f"kolejność: {js(group, 'codex')}", 15)
    assert js(f"{box}.value", "codex") == made["first"], "wybrany odbiorca się nie zmienia"
    h.picture("selektor")
    stop(made["old"])
    stop(made["second"])
    h.until(lambda: js(group, "codex") == [], "grupa znika", 15)


def themes_and_still_mode():
    send(made["second"], "WOLNO DLUGO")
    h.app.config.set("appearance.theme", "light")
    h.app.config.set("appearance.animations", False)
    h.app.settings_changed({"appearance.theme", "appearance.animations"})
    h.app.trigger("full")
    shows(row(made["second"]), ["working:1"])
    wait("getComputedStyle(document.querySelector('.act.working i')).animationName === 'none'", "bez animacji")
    h.picture("jasny")
    stop(made["second"])


h.run(globals())
