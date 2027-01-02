"""Zadania w tle w prawdziwym oknie, z testowym wykonawcą: zlecenie, dalsza rozmowa, automatyczny wynik z podglądem
obrazu, Task Center, anulowanie, pytanie do użytkownika, przyciski z propozycji konsultanta, projekty i zrzuty."""
import asyncio
import json
import tempfile
from pathlib import Path

from harness import Harness  # noqa: E402
from agentrelay.i18n import tr  # noqa: E402
from fakes import FakeAdapter  # noqa: E402
from PySide6.QtCore import QMimeData, QUrl  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402

from agentrelay.providers.adapter import Outcome  # noqa: E402

h = Harness("full")
EFFORT_LOW = "Wysiłek: " + tr("effort.low")
worker = FakeAdapter("drugi")
worker.name = "Codex"
h.app.adapters.register(worker)
h.app.roles.set("worker", {"provider": "drugi"})
HELPERS = ("js", "wait", "send", "press", "script", "result")
gate = asyncio.Event()


def js(code):
    return h.js(code, "full")


def wait(code, what, timeout=15):
    return h.wait_js(code, what, "full", timeout)


def result(**extra):
    base = {"summary": "Wizualizacja gotowa.", "report": "## Raport\n\nWykres zapisany.", "findings": ["Dwie serie"], "tests": [], "errors": [],
            "next_steps": [], "outcome": "success", "question": "", "artifacts": []}
    return Outcome(text=json.dumps({**base, **extra}), finished_turns=1)


async def script(job):
    if "WOLNE" in job.prompt:
        await asyncio.sleep(120)
    if "PYTANIE" in job.prompt and "Odpowiedź użytkownika" not in job.prompt:
        return result(question="Który plik mam zmienić?", summary="Potrzebuję decyzji.")
    if "WYKRES" in job.prompt:
        await gate.wait()
        image = QImage(960, 540, QImage.Format.Format_RGB32)
        image.fill(QColor("#1b1e25"))
        painter = QPainter(image)
        for i, height in enumerate((180, 320, 240, 420, 300)):
            painter.fillRect(110 + i * 160, 480 - height, 100, height, QColor("#e0a458" if i % 2 else "#86c08a"))
        painter.end()
        image.save(str(Path(job.cwd) / "wykres.png"))
        (Path(job.cwd) / "raport.md").write_text("# Raport\n\nPięć słupków.")
        return result(artifacts=["wykres.png", "raport.md"])
    if "POŁOWA" in job.prompt:
        return result(outcome="partial", summary="Zrobiona połowa.")
    return result()


worker.script = script


def send(text):
    before = js("document.querySelectorAll('main .message.assistant').length")
    js(f"(document.querySelector('main .composer textarea').focus(), document.execCommand('insertText', false, {text!r}))")
    h.spin(.2)
    js("document.querySelector('main .composer .send').click()")
    wait(f"document.querySelectorAll('main .message.assistant').length > {before} && !document.querySelector('main .message.streaming')", "odpowiedź", 30)


def press(text, scope="document"):
    wait(f"[...{scope}.querySelectorAll('button')].some(b => b.textContent === {text!r})", f"przycisk {text}")
    js(f"[...{scope}.querySelectorAll('button')].find(b => b.textContent === {text!r}).click()")
    h.spin(.3)


def setup():
    h.ready("full")
    wait("document.querySelector('.statusbar .roles select')", "pasek ról")
    send("Cześć")


def consultant_dropdown_does_not_change_the_open_chat_or_swap_roles():
    app = h.app
    cid = app.current
    before = app.store.conversation(cid)
    worker = app.roles.entry("worker")
    control = f"document.querySelector('.statusbar .roles select[aria-label=\"{tr('role.consultant')}\"]')"
    for provider in ("drugi", ""):
        js(f"(() => {{ const s = {control}; s.value = '{provider}'; s.dispatchEvent(new Event('change')) }})()")
        h.until(lambda: app.roles.entry("consultant")["provider"] == provider, "zmiana konsultanta")
        wait(f"{control}.value === '{provider}'", "aktualna rola")
        assert app.roles.entry("worker") == worker and app.store.conversation(cid)["model"] == before["model"]
        assert before["model"] in js("document.querySelector('main .composer button.model').title")
        if provider:  # otwarta rozmowa zostaje przy swoim modelu i użytkownik się o tym dowiaduje
            wait(f"document.getElementById('toasts').textContent.includes({json.dumps(tr('roles.chat_keeps', name=before['model']))})", "informacja o modelu")


def task_from_an_empty_chat_keeps_attachments_and_gets_the_result():
    js("[...document.querySelectorAll('.sidebar button')].find(b => b.textContent.includes('Nowa rozmowa')).click()")
    wait("!document.querySelector('main .message')", "pusty czat")
    note = Path(tempfile.mkdtemp()) / "notatka.py"
    note.write_text("print('hej')\n")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(note))])
    js("document.querySelector('main .composer textarea').focus()")
    h.app.windows.items["full"].send("harvest", h.app.desktop.harvest(mime))
    wait("document.querySelectorAll('main .composer .attachment:not(.loading)').length === 1", "załącznik")
    js("(() => { const t = document.querySelector('main .composer textarea'); t.value = 'Sprawdź notatkę'; t.dispatchEvent(new Event('input')) })()")
    # Model, wysiłek i tryb wybrane jeszcze przed pierwszą wiadomością muszą przejść na rozmowę z zadaniem.
    chosen = next(m for m in h.app.models if m["id"] != h.app.engine.default_model() and "low" in m["efforts"])
    model = chosen["id"]

    def pick(start):  # pozycja menu modelu i wysiłku, wybrana tak jak robi to użytkownik
        js("document.querySelector('main .composer button.model').click()")
        wait(f"[...document.querySelectorAll('button')].some(b => b.textContent.trim().startsWith({start!r}))", f"menu: {start}")
        js(f"[...document.querySelectorAll('button')].find(b => b.textContent.trim().startsWith({start!r})).click()")
    pick(chosen["name"])
    pick(EFFORT_LOW)
    js("(() => { const s = document.querySelector('main .composer select.access'); s.value = 'chat'; s.dispatchEvent(new Event('change')) })()")
    js("document.querySelector('main .composer .new-task').click()")
    wait("document.querySelectorAll('.dialog select').length >= 4", "formularz")
    press("Zleć zadanie", "document.querySelector('.dialog')")
    wait("document.querySelector('main .message .task-card')", "karta w nowej rozmowie")
    conv = h.app.store.conversation(h.app.current)
    assert (conv["model"], conv["params"].get("access"), conv["params"].get("effort")) == (model, "chat", "low"), conv
    assert js("document.querySelector('main .composer textarea').value") == ""
    assert not js("document.querySelector('main .composer .attachment')")
    h.until(lambda: h.app.codex.db.tasks(limit=1)[0]["status"] == "completed", "zadanie skończone")
    task = h.app.codex.db.tasks(limit=1)[0]
    assert task["conversation_id"] == h.app.current and len(task["spec"]["attachments"]) == 1
    wait("document.querySelector('main .messages').textContent.includes('Wizualizacja gotowa')", "wynik w tej rozmowie", 30)
    h.picture("zadanie-z-pustego-czatu")
    js("(() => { const s = document.querySelector('main .composer select.access'); s.value = ''; s.dispatchEvent(new Event('change')) })()")
    h.until(lambda: not h.app.store.conversation(h.app.current)["params"].get("access"), "przywrócony tryb")


def task_from_the_composer_runs_in_the_background():
    js("(() => { const t = document.querySelector('main .composer textarea'); t.value = 'WYKRES sprzedaży'; t.dispatchEvent(new Event('input')) })()")
    js("document.querySelector('main .composer .new-task').click()")
    wait("document.querySelectorAll('.dialog select').length >= 4", "formularz z wykonawcą")
    press("Zleć zadanie", "document.querySelector('.dialog')")
    wait("document.querySelector('.chip.running')", "licznik w toku")
    wait("document.querySelector('.active-tasks li')", "aktywne zlecenie")
    wait("document.querySelector('main .composer textarea').value === ''", "edytor wyczyszczony po zleceniu")
    send("W międzyczasie rozmawiamy dalej")  # Worker nie blokuje konsultanta
    assert h.app.codex.tasks.running, "zadanie już się skończyło"
    h.picture("zadanie-w-toku")


def result_arrives_by_itself_with_an_image_preview():
    h.app.engine.loop.call_soon_threadsafe(gate.set)
    wait("document.querySelector('main .message .task-card .artifact.image img')", "miniatura obrazu w rozmowie", 30)
    assert js("document.querySelector('main .message .task-card').textContent.includes('Codex')")
    assert js("document.querySelectorAll('main .message .task-card .artifact').length") == 2
    h.picture("wynik-w-rozmowie")
    js("document.querySelector('.artifact.image .artifact-thumb').click()")
    wait("document.querySelector('.dialog .artifact-full')?.naturalWidth === 960", "powiększenie")
    h.picture("podglad-obrazu")
    h.input.key("esc")
    wait("!document.querySelector('.dialog')", "zamknięty podgląd")


def preview_cache_stays_bounded():
    js("import(new URL('results.js', document.querySelector('script[type=module]').src).href).then(async (m) => { for (let i = 0; i < 90; i++) await m.preview({ id: `brak-${i}` }).catch(() => {}); "
       "await m.preview({ id: 'brak-89' }, true).catch(() => {}); window.cache = [m.previews.size, m.THUMBNAILS, m.previews.has('brak-89'), m.previews.has('brak-0')] })")
    wait("window.cache", "pamięć podręczna", 30)
    assert js("window.cache") == [40, 40, True, False]


def discuss_fills_the_composer():
    press("Omów", "document.querySelector('main .task-card')")
    wait("document.querySelector('main .composer textarea').value.startsWith('Omówmy wynik')", "treść w edytorze")
    js("(() => { const t = document.querySelector('main .composer textarea'); t.value = ''; t.dispatchEvent(new Event('input')) })()")


def task_center_shows_history_and_cancels_without_another_agent():
    js("document.querySelector('.task-center') || [...document.querySelectorAll('.chip')].find(b => b.textContent === 'Task Center').click()")
    wait("document.querySelector('.task-center .task-row')", "lista")
    js("document.querySelector('.task-center .task-row').click()")
    wait("document.querySelector('.task-center .task-detail .artifact')", "szczegóły z plikami")
    assert js("document.querySelectorAll('.task-center .events li').length >= 4")
    h.picture("task-center")
    before = len(worker.jobs)
    h.app.codex.tasks.create("długie", {"goal": "WOLNE liczenie", "operation": "read"}, "user")
    wait("document.querySelector('.task-center .task-row.running')", "działające na liście")
    js("document.querySelector('.task-center .task-row.running').click()")
    press("Anuluj", "document.querySelector('.task-center .task-detail')")
    wait("document.querySelector('.task-center .task-row.cancelled')", "anulowane")
    assert len(worker.jobs) == before + 1 and not h.app.codex.tasks.running


def question_waits_for_the_user_and_resumes():
    h.app.codex.tasks.create("z pytaniem", {"goal": "PYTANIE o plik", "operation": "read"}, "user")
    wait("document.querySelector('.chip.attention')", "wymaga uwagi")
    js("[...document.querySelectorAll('.task-center .tab')].find(t => t.textContent === 'Wymagają uwagi').click()")
    wait("document.querySelector('.task-center .task-row.input')", "na liście uwagi")
    js("document.querySelector('.task-center .task-row.input').click()")
    wait("document.querySelector('.task-center .task-question textarea')", "pytanie")
    h.picture("pytanie-wykonawcy")
    js("(() => { const t = document.querySelector('.task-center .task-question textarea'); t.value = 'main.py'; })()")
    press("Odpowiedz", "document.querySelector('.task-center')")
    h.until(lambda: h.app.codex.db.tasks(limit=1)[0]["status"] == "completed", "dokończone po odpowiedzi")
    h.input.key("esc")
    wait("!document.querySelector('.task-center')", "Esc zamyka panel")


def proposed_action_is_a_button_not_an_automatic_action():
    task = h.app.codex.db.tasks(limit=1)[0]
    cid = h.app.current
    leaf = h.app.store.conversation(cid)["leaf_id"]
    h.app.store.add_message(cid, "assistant", f'Mogę to otworzyć.\n<relay action="open" task="{task["id"]}"/>', leaf)
    h.app.emit("thread", {"conversation": cid})
    wait("document.querySelector('[data-relay=open]')", "przycisk propozycji")
    assert "<relay" not in js("document.querySelector('main .messages').textContent") and not js("document.querySelector('.task-center')")
    js("document.querySelector('[data-relay=open]').click()")
    wait("document.querySelector('.task-center .task-detail')", "otwarte po kliknięciu")
    h.input.key("esc")
    h.spin(.8)  # klawisz dochodzi przez kompozytor z opóźnieniem


def settings_swap_roles_and_show_projects():
    h.app.store.save_project({"name": "LightRec"})
    js("document.querySelector('.sidebar-bottom button.grow').click()")
    wait("document.querySelector('.settings-tabs')", "ustawienia")
    press("Modele i role", "document.querySelector('.settings-tabs')")
    wait("document.querySelectorAll('.role-row').length >= 8", "role")
    press("⇄", "document.querySelector('.settings-pane')")
    h.until(lambda: h.app.config["roles"].get("consultant", {}).get("provider") == "drugi", "zamiana ról")
    h.picture("ustawienia-role")
    press("Projekty", "document.querySelector('.settings-tabs')")
    wait("document.querySelector('.project summary')", "projekty")
    js("document.querySelector('.project summary').click()")
    wait("document.querySelector('.project').textContent.includes('Nic jeszcze')", "stan projektu")
    press("Powiadomienia", "document.querySelector('.settings-tabs')")
    wait("document.querySelector('.settings-pane .switch[aria-label=\"Ukończone zadanie\"]')", "typy powiadomień")
    js("document.querySelector('.settings-pane .switch[aria-label=\"Ukończone zadanie\"]').click()")
    h.until(lambda: h.app.config["notify.muted"] == ["completed"], "wyciszone")
    h.input.key("esc")


def compare_and_second_opinion_have_buttons():
    second = FakeAdapter("trzeci")
    second.name, second.script = "Trzeci", script
    h.app.adapters.register(second)
    js("document.querySelector('.task-center') || [...document.querySelectorAll('.chip')].find(b => b.textContent === 'Task Center').click()")
    press("Porównaj modele", "document.querySelector('.task-center')")
    wait("document.querySelectorAll('.opinion-who input').length >= 2", "wykonawcy")
    js("(() => { document.querySelector('.dialog textarea').value = 'Który format zapisu?'; for (const id of ['drugi', 'trzeci']) document.querySelector(`.opinion-who input[value=${id}]`).click() })()")
    h.picture("porownanie")
    press("Zleć", "document.querySelector('.dialog')")
    wait("[...document.querySelectorAll('.task-center .task-row')].filter(r => r.textContent.includes('Który format')).length >= 3", "dwie analizy i zestawienie")
    h.until(lambda: len(second.jobs) == 1, "drugi wykonawca dostał analizę")


def project_has_its_own_roles():
    project = h.app.store.save_project({"name": "Osobny"})["id"]
    js("document.querySelector('.task-center header .icon-button').click()")
    js("document.querySelector('.sidebar-bottom button.grow').click()")
    wait("document.querySelector('.settings-tabs')", "ustawienia")
    press("Modele i role", "document.querySelector('.settings-tabs')")
    wait("document.querySelector('.settings-pane select[aria-label=\"Dotyczy\"]')", "zakres")
    js(f"(() => {{ const s = document.querySelector('.settings-pane select[aria-label=\"Dotyczy\"]'); s.value = '{project}'; s.dispatchEvent(new Event('change')) }})()")
    h.spin(.5)
    wait("document.querySelector('.settings-pane select[aria-label=\"Wykonawca\"]')", "role projektu")
    js("(() => { const s = document.querySelector('.settings-pane select[aria-label=\"Wykonawca\"]'); s.value = 'trzeci'; s.dispatchEvent(new Event('change')) })()")
    h.until(lambda: h.app.store.project_roles(project).get("worker", {}).get("provider") == "trzeci", "rola projektu")
    assert h.app.roles.entry("worker")["provider"] != "trzeci"
    wait("document.querySelector('.settings-pane textarea[aria-label^=\"Wykonawca:\"]')", "instrukcje roli")
    js("(() => { const t = document.querySelector('.settings-pane textarea[aria-label^=\"Wykonawca:\"]'); t.value = 'TYLKO W TYM PROJEKCIE'; t.dispatchEvent(new Event('change')) })()")
    h.until(lambda: h.app.store.project_roles(project).get("worker", {}).get("instructions") == "TYLKO W TYM PROJEKCIE", "instrukcje projektu")
    assert h.app.roles.entry("worker").get("instructions") != "TYLKO W TYM PROJEKCIE"
    assert not js("[...document.querySelectorAll('.settings-pane *')].some(e => e.childNodes.length === 1 && e.textContent === '0')")
    h.picture("role-projektu")
    h.input.key("esc")
    h.spin(.8)


def role_bar_follows_the_project_of_the_open_chat():
    app = h.app
    app.roles.set("consultant", {"provider": "drugi"})
    app.roles.set("worker", {"provider": "trzeci"})
    chats = {}
    for name, consultant, executor in (("Pierwszy", "trzeci", "drugi"), ("Drugi", "drugi", "drugi")):
        project = app.store.save_project({"name": name})["id"]
        app.store.save_project_roles(project, {"consultant": {"provider": consultant}, "worker": {"provider": executor}})
        cid = app.store.create_conversation(project)["id"]
        app.store.add_message(cid, "user", name)
        chats[name] = (project, cid)
    consultant = f"document.querySelector('.statusbar .roles select[aria-label=\"{tr('role.consultant')}\"]')"

    def show(name, expected):
        js(f"import('co://app/js/state.js').then(m => m.open('{chats[name][1]}'))")
        wait(f"{consultant}?.value === '{expected}'", f"rola projektu {name}")
    show("Pierwszy", "trzeci")
    show("Drugi", "drugi")
    show("Pierwszy", "trzeci")
    before = dict(app.config["roles"])
    js("document.querySelector('.statusbar .roles .swap').click()")
    first, second = chats["Pierwszy"][0], chats["Drugi"][0]
    h.until(lambda: app.store.project_roles(first)["consultant"]["provider"] == "drugi", "zamiana w projekcie")
    wait(f"{consultant}?.value === 'drugi'", "pasek po zamianie")
    h.until(lambda: app.store.conversation(chats["Pierwszy"][1])["model"] == "drugi:big", "model konsultanta projektu")
    assert dict(app.config["roles"]) == before and app.store.project_roles(second)["consultant"]["provider"] == "drugi"
    assert app.store.project_roles(first)["worker"]["provider"] == "trzeci"
    h.picture("pasek-rol-projektu")


def preview_is_confirmed_by_the_delegation():
    js("document.querySelector('main .composer .new-task').click()")
    wait("document.querySelectorAll('.dialog select').length >= 4", "formularz")
    js("(() => { const t = document.querySelector('.dialog textarea'); t.value = 'Opisz projekt' })()")
    press(tr("codex.preview"), "document.querySelector('.dialog')")
    wait("document.querySelector('.dialog pre.sent:not([hidden])')?.textContent.includes('Opisz projekt')", "podgląd")
    project = h.app.store.conversation(h.app.current)["project_id"]
    h.app.store.save_project({"instructions": "NOWA REGUŁA"}, project)  # dochodzi po obejrzeniu
    press("Zleć zadanie", "document.querySelector('.dialog')")
    wait("document.querySelector('.dialog pre.sent').textContent.includes('NOWA REGUŁA')", "podgląd odświeżony przed wysłaniem")
    assert not [t for t in h.app.codex.db.tasks() if t["spec"]["goal"] == "Opisz projekt"]
    press("Zleć zadanie", "document.querySelector('.dialog')")
    h.until(lambda: [t for t in h.app.codex.db.tasks() if t["spec"]["goal"] == "Opisz projekt"], "zlecone po ponownym potwierdzeniu")
    wait("!document.querySelector('.dialog')", "formularz zamknięty")


def earlier_attempts_stay_on_the_card():
    h.app.roles.set("worker", {"provider": "drugi"})
    cid = h.app.store.create_conversation()["id"]
    h.app.store.add_message(cid, "user", "próby")
    js(f"import('co://app/js/state.js').then(m => m.open('{cid}'))")
    task = h.app.codex.tasks.create("Połówka", {"goal": "POŁOWA", "operation": "read"}, conversation_id=cid, card=True)
    h.until(lambda: h.app.codex.db.task(task["id"])["status"] == "completed", "pierwsza próba")
    wait("document.querySelector('main .task-card.completed .retry')", "ponowienie na karcie")
    js("document.querySelector('main .task-card .retry').click()")
    h.until(lambda: h.app.codex.db.task(task["id"])["attempts"] == 2 and h.app.codex.db.task(task["id"])["status"] == "completed", "druga próba")
    wait("document.querySelector('main .task-card .attempt-history section')", "historia prób")
    js("document.querySelector('main .task-card .attempt-history summary').click()")
    assert "Zrobiona połowa" in js("document.querySelector('main .task-card .attempt-history').textContent")
    h.picture("historia-prob")


def role_change_does_not_widen_an_empty_chat():
    real = h.app.engine.provider_id
    # Nowy konsultant ma w teście narzędzia jak Claude przez plan: bez wybranego trybu mógłby zapisywać.
    h.app.engine.provider_id = lambda model: "plan" if model.startswith("trzeci:") else real(model)
    h.app.roles.set("consultant", {"provider": "drugi"})
    h.app.config.set("tools.mode", "full")
    h.app.emit("roles", h.app.roles.describe())
    js("[...document.querySelectorAll('.sidebar button')].find(b => b.textContent.includes('Nowa rozmowa')).click()")
    wait("!document.querySelector('main .message')", "pusty czat")
    bar = f"document.querySelector('.statusbar .roles select[aria-label=\"{tr('role.consultant')}\"]')"
    wait(f"{bar}?.value === 'drugi'", "konsultant bez narzędzi")
    js(f"(() => {{ const s = {bar}; s.value = 'trzeci'; s.dispatchEvent(new Event('change')) }})()")
    wait("document.querySelector('main .composer select.access')?.value === 'chat'", "dostęp został na rozmowie")
    h.picture("zmiana-roli-bez-poszerzenia")
    h.app.engine.provider_id = real
    h.app.config.set("tools.mode", "ask")
    h.app.roles.set("consultant", {"provider": ""})


def approval_in_the_window_names_its_request():
    h.app.config.set("tasks.autonomy", "manual")
    task = h.app.codex.tasks.create("za zgodą", {"goal": "POŁOWA za zgodą", "operation": "read"}, "agent")
    js("document.querySelector('.task-center') || [...document.querySelectorAll('.chip')].find(b => b.textContent === 'Task Center').click()")
    wait("[...document.querySelectorAll('.task-center .task-row.approval')].some(r => r.textContent.includes('za zgodą'))", "na liście")
    js("[...document.querySelectorAll('.task-center .task-row.approval')].find(r => r.textContent.includes('za zgodą')).click()")
    wait("document.querySelector('.task-center .task-detail .approval button.once')", "zgoda")
    js("document.querySelector('.task-center .task-detail .approval button.once').click()")
    h.until(lambda: h.app.codex.db.task(task["id"])["status"] == "completed", "ruszyło po zgodzie")
    h.app.config.set("tasks.autonomy", "semi")


def handoff_says_who_and_how_before_it_happens():
    wait("document.querySelector('.task-center .task-detail button.handoff')", "przycisk przekazania")
    before = len(h.app.codex.db.tasks())
    js("document.querySelector('.task-center .task-detail button.handoff').click()")
    wait("[...document.querySelectorAll('button')].some(b => b.textContent.trim() === 'Codex' && b.closest('.menu'))", "wybór wykonawcy")
    js("[...document.querySelectorAll('.menu button')].find(b => b.textContent.trim() === 'Codex').click()")
    wait("document.querySelector('.dialog .ask p')?.textContent.includes('Wykonawca: Codex')", "co się stanie")
    assert len(h.app.codex.db.tasks()) == before and "Tylko odczyt" in js("document.querySelector('.dialog .ask p').textContent")
    h.picture("przekazanie-potwierdzenie")
    js("document.querySelector('.dialog .ask [type=submit]').click()")
    h.until(lambda: len(h.app.codex.db.tasks()) == before + 1, "przekazane po potwierdzeniu")
    wait("!document.querySelector('.dialog')", "zamknięte")
    js("document.querySelector('.task-center header .icon-button').click()")


def fix_says_who_and_what_before_it_orders():
    before = len(h.app.codex.db.tasks())
    js("document.querySelector('.task-center') || [...document.querySelectorAll('.chip')].find(b => b.textContent === 'Task Center').click()")
    wait("document.querySelector('.task-center .task-row.completed')", "skończone zadanie na liście")
    js("document.querySelector('.task-center .task-row.completed').click()")
    wait("document.querySelector('.task-center .task-detail button.fix')", "przycisk poprawek")
    js("document.querySelector('.task-center .task-detail button.fix').click()")
    wait("document.querySelector('.dialog .ask p')?.textContent.includes('Wykonawca:')", "kto poprawi i co przejmie")
    assert "zmian do przejęcia" in js("document.querySelector('.dialog .ask p').textContent")
    h.picture("poprawki-potwierdzenie")
    js("document.querySelector('.dialog .ask button[type=button]').click()")
    wait("!document.querySelector('.dialog')", "bez zlecenia")
    assert len(h.app.codex.db.tasks()) == before
    js("document.querySelector('.task-center header .icon-button').click()")


def whole_window_fits_the_screen():
    h.app.windows.items["full"].showFullScreen()
    h.until(lambda: js("innerWidth") == 1920, "pełny ekran")
    h.app.roles.set("consultant", {"provider": ""})
    h.app.emit("roles", h.app.roles.describe())
    js("document.querySelector('.task-center') || [...document.querySelectorAll('.chip')].find(b => b.textContent === 'Task Center').click()")
    wait("document.querySelector('.task-center .task-row')", "lista")
    h.spin(.5)
    h.picture("calosc")
    print("układ", js("JSON.stringify([innerWidth, document.documentElement.scrollWidth, document.querySelector('main .composer').getBoundingClientRect().right, document.querySelector('.task-center').getBoundingClientRect().left, document.body.className])"))
    assert js("document.documentElement.scrollWidth <= innerWidth && document.querySelector('main .composer').getBoundingClientRect().right <= document.querySelector('.task-center').getBoundingClientRect().left + 1")
    h.picture("calosc")


h.run(globals())
