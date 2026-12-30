"""Panel „Ask Codex” i przekazywanie promptów do Claude w prawdziwych oknach (atrapy obu CLI)."""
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
from PySide6.QtCore import QMimeData, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage  # noqa: E402

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6"})
HELPERS = ("js", "wait", "say", "type_in", "dock_click", "card", "press", "attachments", "busy", "composer_value", "clear_composer", "last_user")
made: dict = {}
CARD = "[...document.querySelectorAll('.dock .prompt-card')].pop()"


def js(code, role="full"):
    return h.js(code, role)


def wait(code, what, role="full", timeout=20):
    return h.wait_js(code, what, role, timeout)


def type_in(selector, text, role="full"):
    js(f"(document.querySelector('{selector}').focus(), document.execCommand('insertText', false, {text!r}))", role)
    h.spin(.15)


def say(text):
    before = js("document.querySelectorAll('.dock .message.assistant').length")
    type_in(".panel-composer textarea", text)
    js("document.querySelector('.dock .send').click()")
    wait(f"document.querySelectorAll('.dock .message.assistant').length > {before} && !document.querySelector('.dock .message.streaming')", f"odpowiedź na {text}")


def dock_click(selector):
    wait(f"document.querySelector('{selector}')", selector)
    js(f"document.querySelector('{selector}').click()")
    h.spin(.3)


def card(code):
    """`c` to ostatnia karta promptu w panelu."""
    return js(f"(() => {{ const c = {CARD}; return {code} }})()")


def press(label, role="full"):
    code = f"[...document.querySelectorAll('.dialog button')].find(b => b.textContent === {label!r})"
    wait(code, label, role)
    js(f"{code}.click()", role)
    h.spin(.3)


def attachments(where):
    return js(f"document.querySelectorAll('{where} .attachment:not(.loading)').length")


def busy():
    return h.app.engine.active() or h.app.codex.engine.active()


def composer_value():
    return js("document.querySelector('main .composer textarea').value")


def clear_composer():
    js("(() => { document.querySelectorAll('main .composer .attachment .remove').forEach(b => b.click()); const t = document.querySelector('main .composer textarea'); t.value = ''; t.dispatchEvent(new Event('input')) })()")
    h.spin(.6)


def last_user(cid):
    return [m for m in h.app.store.thread(cid) if m["role"] == "user"][-1]


def setup():
    h.ready("full")
    h.until(lambda: h.window("Claude"), "okno")
    h.until(lambda: h.app.codex.active_module, "Codex", 15)
    for key, title in (("other", "czat o bazie"), ("main", "czat o interfejsie")):
        cid = h.app.store.create_conversation(model="plan:claude-sonnet-5-6", params={"system": f"zasady {key}"})["id"]
        h.app.store.add_message(cid, "user", title, None)
        made[key] = cid
    h.app.emit("lists", {})
    wait(f"document.querySelector('[data-chat=\"{made['main']}\"]')", "lista")
    js(f"document.querySelector('[data-chat=\"{made['main']}\"]').click()")
    wait("document.querySelector('.dock') && !document.querySelector('.dock').hidden", "panel Ask Codex")


def panel_expands_upwards_and_keeps_the_main_box():
    controls = js("document.querySelectorAll('main .composer .composer-bar button').length")
    collapsed = js("document.querySelector('.dock').getBoundingClientRect().height")
    assert collapsed < 60, collapsed
    assert js("document.querySelector('.dock b').textContent") == "Ask Codex"
    h.picture("panel-zwiniety")
    dock_click(".dock-toggle")
    h.until(lambda: js("document.querySelector('.dock').getBoundingClientRect().height") > 250, "rozwinięty")
    box = "document.querySelector('main .composer').getBoundingClientRect()"
    assert js(f"document.querySelector('.dock').getBoundingClientRect().bottom <= {box}.top"), "panel nad edytorem"
    assert js(f"{box}.bottom <= innerHeight")
    assert js("document.querySelectorAll('main .composer .composer-bar button').length") == controls
    h.picture("panel-rozwiniety")


def screenshots_paste_and_files():
    dock_click(".panel-composer [aria-label=\"Screenshot\"], .panel-composer [title=\"Screenshot\"], .panel-composer [title=\"Zrzut ekranu\"]")
    js("[...document.querySelectorAll('.menu-item')].find(b => b.textContent.includes('Bieżący monitor')).click()")
    wait("document.querySelector('.dialog .shots img')", "podgląd zrzutu")
    press("Dodaj do wiadomości")
    wait("document.querySelectorAll('.panel-composer .attachment').length === 1", "zrzut w panelu")
    image = QImage(300, 200, QImage.Format.Format_RGB32)
    image.fill(QColor("#22aa55"))
    QGuiApplication.clipboard().setImage(image)
    h.spin(.6)
    dock_click(".panel-composer [title=\"Wklej ze schowka\"]")
    wait("document.querySelectorAll('.panel-composer .attachment').length === 2", "obraz ze schowka")
    note = tmp / "notatka.py"
    note.write_text("print('hej')\n")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(note))])
    js("document.querySelector('.panel-composer textarea').focus()")
    h.app.windows.items["full"].send("harvest", h.app.desktop.harvest(mime))
    wait("document.querySelectorAll('.panel-composer .attachment').length === 3", "plik")
    assert attachments("main .composer") == 0


def collapsing_keeps_drafts_and_the_reply_runs_on():
    type_in(".panel-composer textarea", "WOLNO mój szkic")
    dock_click(".dock-toggle")
    dock_click(".dock-toggle")
    assert js("document.querySelector('.panel-composer textarea').value") == "WOLNO mój szkic" and attachments(".panel-composer") == 3
    js("document.querySelector('.dock .send').click()")
    h.until(lambda: h.app.codex.engine.active(), "Codex pracuje")
    dock_click(".dock-toggle")
    wait("document.querySelector('.dock-status').dataset.state === 'working'", "sygnał generowania")
    h.picture("panel-generuje")
    before = len(h.app.store.view("codex").thread(h.app.store.consultation(made["main"]))[-1]["text"])
    h.until(lambda: not h.app.codex.engine.active(), "koniec odpowiedzi", 40)
    assert len(h.app.store.view("codex").thread(h.app.store.consultation(made["main"]))[-1]["text"]) > before
    wait("document.querySelector('.dock-status').dataset.state === 'unread'", "nieprzeczytana odpowiedź")
    h.picture("panel-nieprzeczytane")
    dock_click(".dock-toggle")
    wait("document.querySelector('.dock-status').dataset.state === ''", "przeczytana")
    assert js("document.querySelector('.dock .message.user .attachment') !== null"), "historia z załącznikami"


def prompt_versions_collect_the_screenshots():
    say("PROMPT")
    wait(f"{CARD}?.querySelectorAll('.prompt-file').length === 3", "karta z załącznikami")
    assert card("c.querySelector('.prompt-text').textContent") == "Zbuduj moduł X."
    say("doprecyzuj")
    say("PROMPT jeszcze raz")
    wait("document.querySelectorAll('.dock .prompt-card').length === 2", "druga wersja")
    assert js("[...document.querySelectorAll('.dock .prompt-card header b')].map(b => b.textContent)") == ["Prompt dla Claude · wersja 1", "Prompt dla Claude · wersja 2"]
    say("ZAGNIEZDZONY")
    wait("document.querySelectorAll('.dock .prompt-card').length === 3", "prompt z kodem")
    assert card("c.querySelector('.prompt-text').textContent") == "Uruchom:\n\n```bash\nmake test\n```\n\nPopraw błędy."
    assert card("c.querySelectorAll('.prompt-file').length") == 3
    assert card("c.querySelector('.prompt-target').selectedOptions[0].textContent") == "Aktywny: czat o interfejsie"
    h.picture("karta-promptu")


def attachments_can_be_previewed_and_chosen():
    card("c.querySelector('.prompt-thumb').click()")
    wait("document.querySelector('.dialog img.preview')?.naturalWidth", "podgląd w powiększeniu")
    h.picture("podglad")
    h.input.key("esc")
    h.spin(.3)
    checked = f"[...{CARD}.querySelectorAll('.prompt-file input')].filter(i => i.checked).length"
    card("c.querySelector('.prompt-file input').click()")
    wait(f"{checked} === 2", "odznaczony")
    card("c.querySelector('.prompt-options input').click()")  # „Dołącz screenshoty”
    wait(f"{checked} === 1", "bez screenshotów zostaje plik")
    card("c.querySelector('.prompt-options input').click()")
    wait(f"{checked} === 2", "z powrotem")
    card("c.querySelector('.prompt-file .remove').click()")
    wait(f"{CARD}.querySelectorAll('.prompt-file').length === 2", "usunięty z zestawu")
    assert js("document.querySelectorAll('.dock .message.user .attachment').length") == 3, "historia zostaje"
    card("[...c.querySelectorAll('button')].find(b => b.textContent.startsWith('Przywróć')).click()")
    wait(f"{CARD}.querySelectorAll('.prompt-file').length === 3", "przywrócony")
    card("[...c.querySelectorAll('button')].find(b => b.textContent === 'Zaznacz wszystkie').click()")
    wait(f"{checked} === 3", "wszystkie")


def copy_takes_only_the_prompt():
    card("c.querySelector('.prompt-copy').click()")
    h.until(lambda: QGuiApplication.clipboard().text().startswith("Uruchom:"), "schowek")
    assert QGuiApplication.clipboard().text() == "Uruchom:\n\n```bash\nmake test\n```\n\nPopraw błędy."


def insert_respects_the_draft_and_never_sends():
    count = len(h.app.store.thread(made["main"]))
    type_in("main .composer textarea", "mój własny szkic")
    card("c.querySelector('.prompt-insert').click()")
    press("Anuluj")
    assert composer_value() == "mój własny szkic" and attachments("main .composer") == 0
    card("c.querySelector('.prompt-insert').click()")
    press("Dopisz")
    wait("document.querySelectorAll('main .composer .attachment').length === 3", "pliki w edytorze")
    assert composer_value().startswith("mój własny szkic\n\nUruchom:") and composer_value().endswith("Popraw błędy.")
    h.spin(.6)
    assert len(h.app.store.thread(made["main"])) == count and not h.app.engine.active()
    assert js("document.querySelector('.dock').classList.contains('open')"), "wstawienie nie zwija panelu"
    h.picture("wstawiony")
    card("c.querySelector('.prompt-insert').click()")
    press("Dopisz")
    h.spin(.5)
    assert attachments("main .composer") == 3, "bez duplikatów"
    clear_composer()


def send_to_another_chat_exactly_once():
    card(f"(c.querySelector('.prompt-target').value = '{made['other']}', c.querySelector('.prompt-target').dispatchEvent(new Event('change')))")
    wait(f"{CARD}.querySelector('.prompt-target').value === '{made['other']}'", "wybrany cel")
    type_in("main .composer textarea", "szkic w aktywnym")
    count, other = len(h.app.store.thread(made["main"])), len(h.app.store.thread(made["other"]))
    card("(c.querySelector('.prompt-run').click(), c.querySelector('.prompt-run').click())")  # podwójne kliknięcie
    wait("!document.querySelector('.dock').classList.contains('open')", "panel się zwija")
    h.until(lambda: not busy(), "Claude kończy", 30)
    h.spin(.5)
    thread = h.app.store.thread(made["other"])
    assert len(thread) == other + 2, [m["text"][:40] for m in thread]
    sent = last_user(made["other"])
    assert sent["text"].startswith("Uruchom:") and [a["kind"] for a in sent["attachments"]] == ["image", "image", "text"]
    assert all(h.app.media.path(a).is_file() for a in sent["attachments"])
    assert h.app.store.conversation(made["other"])["params"] == {"system": "zasady other"}
    assert len(h.app.store.thread(made["main"])) == count and composer_value() == "szkic w aktywnym"
    clear_composer()
    dock_click(".dock-toggle")
    wait(f"{CARD}.querySelector('.prompt-sent')?.textContent.includes('czat o bazie')", "ślad wysłania")
    assert js("document.querySelectorAll('.dock .message').length") >= 8, "historia zostaje"


def missing_file_and_errors_allow_a_retry():
    card("(c.querySelector('.prompt-target').value = '', c.querySelector('.prompt-target').dispatchEvent(new Event('change')))")
    h.spin(.5)
    count = len(h.app.store.thread(made["main"]))
    attachment = h.app.store.view("codex").thread(h.app.store.consultation(made["main"]))[0]["attachments"][1]
    path = h.app.media.path(attachment)
    path.rename(tmp / "odlozony")
    card("c.querySelector('.prompt-run').click()")
    wait("document.querySelector('.dialog')?.textContent.includes('Brakuje załączników')", "ostrzeżenie")
    h.picture("brak-pliku")
    press("Anuluj")
    assert len(h.app.store.thread(made["main"])) == count and js("document.querySelector('.dock').classList.contains('open')")
    (tmp / "odlozony").rename(path)
    original = h.app.engine.send
    h.app.engine.send = lambda *a: (_ for _ in ()).throw(ValueError("sieć padła"))
    card("c.querySelector('.prompt-run').click()")
    wait(f"{CARD}.querySelector('.problem')?.textContent.includes('sieć padła')", "błąd na karcie")
    assert card("c.querySelectorAll('.prompt-file input:checked').length") == 3 and not card("c.querySelector('.prompt-run').disabled")
    assert js("document.querySelector('.dock').classList.contains('open')")
    h.picture("blad-wysylki")
    h.app.engine.send = original
    card("c.querySelector('.prompt-run').click()")
    wait("!document.querySelector('.dock').classList.contains('open')", "po udanym ponowieniu")
    h.until(lambda: not busy(), "Claude kończy", 30)
    assert len(h.app.store.thread(made["main"])) == count + 2
    assert [a["kind"] for a in last_user(made["main"])["attachments"]] == ["image", "image", "text"]
    wait("document.querySelector('main > .chat .message.user:nth-last-child(2) .attachment')", "załączniki w czacie Claude")
    h.picture("wyslane")


def each_chat_has_its_own_consultation():
    dock_click(".dock-toggle")
    type_in(".panel-composer textarea", "niewysłane w pierwszym")
    h.spin(.6)
    js(f"document.querySelector('[data-chat=\"{made['other']}\"]').click()")
    wait("!document.querySelector('.dock .message') && document.querySelector('.panel-composer textarea').value === ''", "pusta konsultacja")
    say("PROMPT")
    wait(f"{CARD}", "karta w drugim czacie")
    assert card("c.querySelectorAll('.prompt-file').length") == 0, "cudze zrzuty nie przechodzą"
    js(f"document.querySelector('[data-chat=\"{made['main']}\"]').click()")
    wait("document.querySelectorAll('.dock .prompt-card').length === 3 && document.querySelector('.panel-composer textarea').value === 'niewysłane w pierwszym'", "powrót")
    dock_click(".dock-new")
    wait("!document.querySelector('.dock .message')", "nowe zadanie")


def workshop_mode_and_first_message_of_a_new_chat():
    js("[...document.querySelectorAll('.dock-tools .tab')].find(t => t.textContent === 'Prompt Workshop').click()")
    wait("document.querySelector('.panel-composer textarea').placeholder.length > 0 && document.querySelector('.dock-tools .tab[aria-selected=true]').textContent === 'Prompt Workshop'", "warsztat")
    js("[...document.querySelectorAll('.sidebar button')].find(b => b.textContent.includes('Nowa rozmowa')).click()")
    wait("!document.querySelector('main > .chat .message') && !document.querySelector('.dock .message')", "nowy czat")
    say("PROMPT od zera")
    wait(f"{CARD}?.querySelector('.prompt-refine')", "przyciski dopracowania")
    card("c.querySelector('.prompt-run').click()")
    h.until(lambda: h.app.current not in (None, made["main"], made["other"]), "nowy czat Claude")
    h.until(lambda: not busy(), "Claude kończy", 30)
    new = h.app.current
    assert last_user(new)["text"] == "Zbuduj moduł X." and h.app.store.consultation(new)
    dock_click(".dock-toggle")
    wait(f"{CARD}?.querySelector('.prompt-sent')", "konsultacja przeszła z nowym czatem")
    made["new"] = new


def codex_window_uses_the_same_handoff():
    h.app.show_codex()
    h.ready("codex")
    wait("document.querySelector('.codex-shell')", "okno Codexa", "codex")
    js("[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === 'Chat').click()", "codex")
    js("document.querySelector('header [aria-label=\"Nowa rozmowa\"]').click()", "codex")
    image = QImage(64, 48, QImage.Format.Format_RGB32)
    image.fill(QColor("#aa2255"))
    QGuiApplication.clipboard().setImage(image)
    h.spin(.6)
    js("document.querySelector('.composer [title=\"Wklej ze schowka\"], .composer [aria-label=\"Wklej ze schowka\"]').click()", "codex")
    wait("document.querySelectorAll('.composer .attachment').length === 1", "obraz", "codex")
    type_in(".composer textarea", "PROMPT z okna", "codex")
    js("document.querySelector('.composer .send').click()", "codex")
    last = "[...document.querySelectorAll('.prompt-card')].pop()"
    wait(f"{last}?.querySelectorAll('.prompt-file').length === 1", "ta sama karta", "codex")
    h.picture("okno-codexa-karta")
    target = made["other"]
    js(f"(() => {{ const s = {last}.querySelector('.prompt-target'); s.value = '{target}'; s.dispatchEvent(new Event('change')) }})()", "codex")
    wait(f"{last}.querySelector('.prompt-target').value === '{target}'", "cel", "codex")
    count = len(h.app.store.thread(target))
    js(f"{last}.querySelector('.prompt-insert').click()", "codex")
    h.app.windows.show("full")
    wait("document.querySelector('main .composer textarea').value === 'Zbuduj moduł X.' && document.querySelectorAll('main .composer .attachment').length === 1", "wstawione z okna Codexa")
    assert h.app.current == target and len(h.app.store.thread(target)) == count
    clear_composer()
    h.app.show_codex()
    js(f"{last}.querySelector('.prompt-run').click()", "codex")
    h.until(lambda: len(h.app.store.thread(target)) == count + 2 and not busy(), "wysłane z okna Codexa", 30)
    assert last_user(target)["text"] == "Zbuduj moduł X." and len(last_user(target)["attachments"]) == 1
    h.app.windows.hide("codex")


def survives_reload():
    h.app.windows.show("full")
    js(f"document.querySelector('[data-chat=\"{made['new']}\"]').click()")
    wait("document.querySelector('.dock .prompt-card')", "przed przeładowaniem")
    h.app.windows.items["full"].load()
    h.ready("full")
    wait("document.querySelector('.dock.open .prompt-card .prompt-sent')", "panel, historia i ślad po przeładowaniu")


def small_windows():
    h.app.trigger("show")
    h.ready("overlay")
    wait("document.querySelector('.dock .prompt-card')", "panel w nakładce", "overlay")
    fits = "(() => { const c = document.querySelector('main .composer').getBoundingClientRect(), d = document.querySelector('.dock').getBoundingClientRect(); return c.bottom <= innerHeight + 1 && d.top >= 0 && d.bottom <= c.top + 1 && c.right <= innerWidth + 1 && d.right <= innerWidth + 1 && document.querySelector('.dock .send').getBoundingClientRect().bottom <= d.bottom + 1 })()"
    for width, height in ((520, 640), (380, 460)):
        h.app.windows.items["overlay"].resize(width, height)
        h.spin(1)
        h.picture(f"male-{width}x{height}")
        size = js("[innerWidth, innerHeight]", "overlay")
        assert js(fits, "overlay"), (width, height, size, js("[document.querySelector('.dock').getBoundingClientRect().toJSON(), document.querySelector('main .composer').getBoundingClientRect().toJSON()]", "overlay"))
    h.app.trigger("mini")
    wait("document.documentElement.dataset.mode === 'mini'", "mini", "overlay")
    h.until(lambda: h.app.windows.items["overlay"].height() > 400, "mini rośnie z panelem")
    h.spin(1)
    h.picture("mini-rozwiniety")
    assert js(fits, "overlay")
    js("document.querySelector('.dock-toggle').click()", "overlay")
    h.spin(1)
    h.picture("mini-zwiniety")


def light_theme_and_module_off():
    h.app.windows.show("full")
    h.app.config.set("appearance.theme", "light")
    h.app.settings_changed({"appearance.theme"})
    js("document.querySelector('.dock-toggle').click()")
    h.spin(.6)
    if not js("document.querySelector('.dock').classList.contains('open')"):
        js("document.querySelector('.dock-toggle').click()")
    h.spin(.6)
    h.picture("jasny")
    h.app.config.set("codex.enabled", False)
    h.app.settings_changed({"codex.enabled"})
    wait("document.querySelector('.dock').hidden", "panel znika po wyłączeniu modułu")


h.run(globals())
