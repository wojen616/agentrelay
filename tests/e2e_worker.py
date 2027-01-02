"""Chat → Worker w prawdziwym oknie Codexa (atrapy CLI): propozycja, odmowa, przeniesienie, folder i wysłanie."""
import json
import os
import shutil
import subprocess
from pathlib import Path

tmp = Path(os.environ["XDG_DATA_HOME"]).parent
for name, variable in (("claude", "AGENTRELAY_CLAUDE"), ("codex", "AGENTRELAY_CODEX")):
    (tmp / f"bin-{name}").mkdir()
    program = tmp / f"bin-{name}" / name
    shutil.copy(Path(__file__).with_name(f"fake_{name}.py"), program)
    program.chmod(0o755)
    os.environ[variable] = str(program)
from harness import Harness  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage  # noqa: E402

TEXT = "sprawdz co zostalo zakonczone z threadow claude, pokomituj co sie da, wypchnij na git i zainstaluj najnowsza wersje"
QUESTION = "To zadanie wymaga trybu Worker. Czy chcesz się przełączyć?"
h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6"})
HELPERS = ("js", "wait", "say", "click", "tab", "mode", "value", "store", "messages", "tasks", "choose", "new_chat", "clear", "work")
REPO = tmp / "claude_ui"
FOLDER = REPO / "agentrelay"  # jak u użytkownika: podfolder repozytorium Git
choice = {"path": None, "asked": 0}


def js(code):
    return h.js(code, "codex")


def wait(code, what, timeout=15):
    return h.wait_js(code, what, "codex", timeout)


def click(selector):
    wait(f"document.querySelector('{selector}')", selector)
    js(f"document.querySelector('{selector}').click()")
    h.spin(.3)


def tab(label):
    js(f"[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === {label!r}).click()")
    h.spin(.4)


def mode():
    return js("document.querySelector('.modes .tab[aria-selected=true]').textContent")


def value(where="main"):
    return js(f"document.querySelector('{where} .composer textarea').value")


def say(text, where="main"):
    before = js(f"document.querySelectorAll('{where} .message.assistant').length")
    js(f"(document.querySelector('{where} .composer textarea').focus(), document.execCommand('insertText', false, {text!r}))")
    h.spin(.2)
    js(f"document.querySelector('{where} .composer .send').click()")
    wait(f"document.querySelectorAll('{where} .message.assistant').length > {before} && !document.querySelector('{where} .message.streaming')", "odpowiedź", 30)


def clear():
    js("(() => { document.querySelectorAll('main .composer .attachment .remove').forEach(b => b.click()); const t = document.querySelector('main .composer textarea'); t.value = ''; t.dispatchEvent(new Event('input')) })()")
    h.spin(.6)


def new_chat():
    click("header [aria-label=\"Nowa rozmowa\"]")
    wait("!document.querySelector('main .message')", "pusta rozmowa")


def store():
    return h.app.store.view("codex")


def messages():
    return [(m["role"], m["text"]) for m in store().thread(h.app.codex.current)]


def tasks():
    return h.app.codex.db.tasks()


def choose():
    """Natywny dialog folderu zastąpiony: zwraca to, co ustawi scenariusz (None = anulowanie)."""
    def pick(title="", start=""):
        choice["asked"] += 1
        path = choice["path"]
        return {"token": h.app.desktop._token([path]), "path": path} if path else None
    h.app.desktop.pick_directory = pick


def setup():
    FOLDER.mkdir(parents=True)
    (FOLDER / "a.py").write_text("x = 1\n")
    for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start"]):
        subprocess.run(["git", "-C", str(REPO), *command], check=True)
    h.ready("full")
    h.until(lambda: h.app.codex.active_module, "Codex", 15)
    choose()
    h.app.show_codex()
    h.ready("codex")
    wait("document.querySelector('.codex-shell')", "okno Codexa")
    tab("Chat")


def proposal_and_refusal_change_nothing():
    new_chat()
    say("Pracujemy nad overlayem")
    assert js("!document.querySelector('.worker-offer')"), "zwykła rozmowa bez propozycji"
    say(TEXT)
    wait("document.querySelector('.worker-offer')", "propozycja")
    assert js("document.querySelector('.worker-offer b').textContent") == QUESTION
    assert js("[...document.querySelectorAll('.worker-offer button')].map(b => b.textContent)") == ["Pozostań w Chat", "Przełącz na Worker"]
    assert js("!document.querySelector('.message.assistant:last-child .markdown').textContent.includes('tryb_worker')"), "znacznik ukryty"
    h.picture("worker-propozycja")
    before = messages()
    js("document.querySelector('.worker-offer button:not(.primary)').click()")
    h.spin(.5)
    assert js("!document.querySelector('.worker-offer')") and mode() == "Chat" and value() == "" and messages() == before and not tasks()


def accept_in_existing_chat_keeps_text_files_and_folder():
    choice["path"] = str(FOLDER)
    click(".composer .folder")
    wait("document.querySelector('.composer .folder').textContent.includes('agentrelay')", "folder na przycisku")
    image = QImage(64, 48, QImage.Format.Format_RGB32)
    image.fill(QColor("#22aa55"))
    QGuiApplication.clipboard().setImage(image)
    h.app.show_codex()
    h.spin(.6)
    click(".composer [title=\"Wklej ze schowka\"], .composer [aria-label=\"Wklej ze schowka\"]")
    wait("document.querySelectorAll('.composer .attachment:not(.loading)').length === 1", "załącznik")
    say(TEXT)
    wait("document.querySelector('.worker-offer')", "propozycja")
    before, asked = messages(), choice["asked"]
    js("document.querySelector('.worker-offer .primary').click()")
    wait("document.querySelector('.modes .tab[aria-selected=true]').textContent === 'Worker'", "tryb Worker")
    wait("document.querySelector('main .composer textarea').value.length > 0", "treść w edytorze")
    assert value() == TEXT, value()
    assert js("document.querySelectorAll('main .composer .attachment').length") == 1
    assert js("document.querySelector('.composer .folder').textContent").strip() == "agentrelay"
    assert js("document.querySelector('.worker-bar select:last-of-type').value") == "write"
    assert js("!document.querySelector('.worker-bar .carried').hidden && !document.querySelector('.worker-offer')")
    h.spin(1)
    assert messages() == before and not tasks(), "nic nie wysyła się samo"
    h.picture("worker-przeniesione")
    js("document.querySelector('main .composer .send').click()")
    h.until(lambda: tasks(), "zadanie")
    task = tasks()[0]
    assert task["spec"]["cwd"] == str(FOLDER) and task["spec"]["goal"] == TEXT and task["spec"]["operation"] == "write"
    assert len(task["spec"]["attachments"]) == 1 and "Pracujemy nad overlayem" in task["spec"]["brief"], task["spec"]
    assert choice["asked"] == asked, "folder nie jest wymagany ponownie"
    h.until(lambda: h.app.codex.db.task(task["id"])["status"] == "completed", "zadanie skończone", 30)
    calls = [json.loads(x) for x in (tmp / "bin-codex" / "codex_calls.jsonl").read_text().splitlines()]
    start = [c for c in calls if c.get("method") == "thread/start" and c["params"].get("sandbox") == "workspace-write"][-1]
    row = h.app.codex.db.task(task["id"])
    tree = h.app.codex.worktrees_dir() / task["id"]
    assert row["repo"] == str(REPO) and start["params"]["cwd"] == str(tree / "agentrelay"), (row, start["params"])


def manual_switching_keeps_the_text():
    tab("Chat")
    new_chat()
    clear()
    js("(document.querySelector('main .composer textarea').focus(), document.execCommand('insertText', false, 'szkic ręczny'))")
    h.spin(.6)
    for label in ("Worker", "Chat", "Worker"):
        tab(label)
        assert mode() == label and value() == "szkic ręczny", (label, value())


def missing_folder_can_be_chosen_without_losing_the_task():
    tab("Worker")
    assert h.app.config["codex.workdir"] == ""
    js("(() => { const s = document.querySelector('.worker-bar select:last-of-type'); s.value = 'write' })()")
    count, asked = len(tasks()), choice["asked"]
    choice["path"] = None
    js("document.querySelector('main .composer .send').click()")
    h.until(lambda: choice["asked"] == asked + 1, "dialog folderu")
    wait("document.querySelector('.toast, .toasts')?.textContent.includes('Wybierz folder')", "komunikat")
    assert value() == "szkic ręczny" and len(tasks()) == count
    choice["path"] = str(FOLDER)
    js("document.querySelector('main .composer .send').click()")
    h.until(lambda: len(tasks()) == count + 1, "zadanie po wyborze folderu")
    newest = max(tasks(), key=lambda t: t["created_at"])
    assert newest["spec"]["cwd"] == str(FOLDER) and newest["spec"]["goal"] == "szkic ręczny"
    wait("document.querySelector('main .composer textarea').value === ''", "pole wyczyszczone")


def new_chat_first_message_and_side_thread():
    js("document.querySelector('header [aria-label=\"Nowa rozmowa\"]').click()")
    tab("Chat")
    new_chat()
    say(TEXT)
    click(".worker-offer .primary")
    wait("document.querySelector('main .composer textarea').value.length > 0", "treść w edytorze")
    assert value() == TEXT and mode() == "Worker"
    assert js("document.querySelector('.worker-bar .carried').hidden"), "pierwsza wiadomość nie ma wcześniejszego kontekstu"
    tab("Chat")
    clear()
    # wątek obok czatu
    click(".message.assistant [aria-label=\"Więcej\"]")
    js("[...document.querySelectorAll('.menu-item')].find(b => b.textContent.includes('Odpowiedz w wątku')).click()")
    wait("document.documentElement.classList.contains('with-side')", "panel wątku")
    say("w wątku: pokomituj i wypchnij", ".side")
    click(".side .worker-offer .primary")
    wait("document.querySelector('.modes .tab[aria-selected=true]').textContent === 'Worker'", "tryb Worker")
    wait("document.querySelector('main .composer textarea').value === 'w wątku: pokomituj i wypchnij'", "treść z wątku")
    assert js("!document.querySelector('.worker-bar .carried').hidden"), "kontekst czatu i wątku"


def work(text, operation="write", done=True):
    """Zlecenie z edytora w trybie Worker; rozmowa i pole zostają na miejscu."""
    before = js("document.querySelectorAll('main .task-card').length")
    tab("Worker")
    js(f"document.querySelector('.worker-bar select:last-of-type').value = {operation!r}")
    js(f"(document.querySelector('main .composer textarea').focus(), document.execCommand('insertText', false, {text!r}))")
    h.spin(.2)
    js("document.querySelector('main .composer .send').click()")
    wait(f"document.querySelectorAll('main .task-card').length === {before + 1}", "karta zadania")
    if done:
        wait("!document.querySelector('main .task-card:is(.running, .queued, .approval)') && document.querySelector('main .message.task:last-child .task-card.completed')", "koniec zadania", 30)
    assert js("!document.querySelector('main .composer').hidden && !document.querySelector('main .composer textarea').disabled && !document.querySelector('main .chat').hidden"), "pole zostaje"
    assert mode() == "Worker", "nic nie przełącza się samo"


def one_conversation_through_many_mode_changes():
    (tmp / "bin-codex" / "tylko_zlecenie").write_text("")
    choice["path"] = str(FOLDER)
    js("document.querySelector('header [aria-label=\"Nowa rozmowa\"]').click()")
    tab("Chat")
    new_chat()
    clear()
    say("Analiza: pomysl o eksporcie")
    cid = h.app.codex.current
    work("ZAPISZ:e1.txt")
    assert h.app.codex.current == cid and value() == ""
    h.picture("worker-karta")
    click("main .message.task:last-child .task-card .discuss")
    assert mode() == "Chat"
    say("Omow rezultat")
    work("popraw ZAPISZ:e2.txt")
    click("main .message.task:last-child .task-card .continue-worker")
    assert mode() == "Worker"
    work("jeszcze ZAPISZ:e3.txt")
    tab("Chat")
    say("Konsultacja")
    work("uruchom testy", "test")
    tab("Chat")
    say("Dalej rozmawiamy")

    thread = store().thread(cid)
    kinds = [(m["role"], m["kind"]) for m in thread]
    talk, job = [("user", "normal"), ("assistant", "normal")], [("user", "work"), ("assistant", "task")]
    assert kinds == talk + job + talk + job * 2 + talk + job + talk, kinds
    assert js("document.querySelectorAll('main .message').length") == len(thread), "bez duplikatów na ekranie"
    assert js("document.querySelectorAll('main .task-card').length") == 4
    assert len({c for c in js("[...document.querySelectorAll('main .message')].map(m => m.dataset.id)")}) == len(thread)
    last = [t for t in tasks() if t["spec"].get("chat") == cid and t["integration"] == "pending"]
    assert len(last) == 1 and {f["path"].split("/")[-1] for f in h.app.codex.tasks.review(last[0]["id"])["files"]} == {"e1.txt", "e2.txt", "e3.txt"}
    h.picture("worker-wiele-przejsc")


def running_state_stays_visible_and_cancel_does_not_block():
    work("CZEKAJ:nigdy-e2e", "read", done=False)
    wait("!document.querySelector('.run-state').hidden", "stan zadania")
    tab("Chat")
    assert js("!document.querySelector('.run-state').hidden && !document.querySelector('.run-stop').hidden")
    wait("document.querySelector('main .task-card .task-composer textarea')", "instrukcje dla zadania")
    h.picture("worker-w-toku")
    click(".run-stop")
    wait("document.querySelector('main .message.task:last-child .task-card.cancelled')", "anulowane", 20)
    wait("document.querySelector('.run-state').hidden", "pasek znika")
    wait("document.querySelector('main .message.task:last-child > .markdown').textContent.includes('anulowane')", "ślad w rozmowie")
    assert mode() == "Chat"
    say("po anulowaniu")
    h.until(lambda: not h.app.codex.tasks.running and not h.app.codex.engine.active(), "nic nie zostało")


def task_view_leads_back_to_the_conversation():
    count = len(store().thread(h.app.codex.current))
    cid = h.app.codex.current
    js("document.querySelector('main .task-card .actions button:not(.primary)').click()")
    wait("!document.querySelector('.task-view').hidden && document.querySelector('.task-next .discuss')", "widok zadania")
    h.picture("worker-widok-zadania")
    click(".task-next .discuss")
    wait("document.querySelector('.task-view').hidden && !document.querySelector('main .composer').hidden", "powrót")
    assert h.app.codex.current == cid and mode() == "Chat" and len(store().thread(cid)) == count


def details_of_the_first_task_in_an_empty_chat_keep_it_in_the_chat():
    tab("Chat")
    new_chat()
    clear()
    tab("Worker")
    assert h.app.codex.current is None
    js("(document.querySelector('main .composer textarea').focus(), document.execCommand('insertText', false, 'zlecenie z formularza'))")
    h.spin(.3)
    click(".worker-bar .button:not(.carried)")
    wait("document.querySelectorAll('.dialog select').length >= 4", "formularz")
    js("[...document.querySelectorAll('.dialog button')].find(b => b.textContent === 'Zleć zadanie').click()")
    wait("document.querySelector('main .task-card')", "karta w nowej rozmowie")
    task = max(tasks(), key=lambda t: t["created_at"])
    assert task["spec"]["goal"] == "zlecenie z formularza" and task["conversation_id"] == h.app.codex.current is not None
    assert value() == ""


def details_form_keeps_the_automatic_brief_apart_from_typed_context():
    tab("Chat")
    new_chat()
    clear()
    say("PRYWATNA HISTORIA")
    tab("Worker")
    js("(document.querySelector('main .composer textarea').focus(), document.execCommand('insertText', false, 'z dopiskiem'))")
    h.spin(.3)
    click(".worker-bar .button:not(.carried)")
    wait("document.querySelector('.dialog .brief')?.textContent.includes('PRYWATNA HISTORIA')", "skrót osobno")
    assert js("document.querySelectorAll('.dialog textarea')[1].value") == ""
    count = len(tasks())
    choice["path"] = str(FOLDER)
    js("[...document.querySelectorAll('.dialog button')].find(b => b.textContent === 'Zleć zadanie').click()")
    h.until(lambda: len(tasks()) == count + 1, "zadanie")
    task = max(tasks(), key=lambda t: t["created_at"])
    assert "PRYWATNA HISTORIA" in task["spec"]["brief"] and not task["spec"]["context"], task["spec"]


def minimal_context_keeps_the_chat_out_of_the_worker():
    h.app.config.set("tasks.context", "minimal")
    h.app.emit("settings", h.app.config.all())
    tab("Chat")
    new_chat()
    clear()
    say("PRYWATNA NOTATKA")
    say(TEXT)
    click(".worker-offer .primary")
    wait("document.querySelector('main .composer textarea').value.length > 0", "treść w edytorze")
    assert js("document.querySelector('.worker-bar .carried').hidden")
    count = len(tasks())
    choice["path"] = str(FOLDER)
    js("document.querySelector('main .composer .send').click()")
    h.until(lambda: len(tasks()) == count + 1, "zadanie")
    task = max(tasks(), key=lambda t: t["created_at"])
    assert "PRYWATNA" not in json.dumps(task["spec"]) + task["sent"], task["spec"]
    h.app.config.set("tasks.context", "project")
    h.app.emit("settings", h.app.config.all())


h.run(globals())
