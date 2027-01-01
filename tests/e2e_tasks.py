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
