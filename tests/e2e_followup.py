"""Wiadomość w trakcie generowania promptu w prawdziwych oknach: Ask Codex i Prompt Workshop (atrapa Codexa)."""
import os
import shutil
from pathlib import Path

tmp = Path(os.environ["XDG_DATA_HOME"]).parent
binaries = tmp / "bin-codex"
binaries.mkdir()
program = binaries / "codex"
shutil.copy(Path(__file__).with_name("fake_codex.py"), program)
program.chmod(0o755)
os.environ["AGENTRELAY_CODEX"] = str(program)
from harness import Harness  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6"})
HELPERS = ("js", "wait", "type_in", "click", "gate", "turns", "thread", "started", "copy_and_check")
turn = [0]  # numer tury z blokiem w atrapie
CARDS = "[...document.querySelectorAll('{root} .prompt-card')]"


def js(code, role="full"):
    return h.js(code, role)


def wait(code, what, role="full", timeout=20):
    return h.wait_js(code, what, role, timeout)


def type_in(selector, text, role="full"):
    js(f"(document.querySelector('{selector}').focus(), document.execCommand('insertText', false, {text!r}))", role)
    h.spin(.15)


def click(editor, label, role="full"):
    code = f"[...document.querySelectorAll('{editor} .composer-bar button')].find(b => !b.hidden && b.textContent === {label!r})"
    wait(code, label, role)
    js(f"{code}.click()", role)


def gate(number, *stages):
    for stage in stages:
        (binaries / f"blok{number}-{stage}").write_text("")


def turns():
    path = binaries / "codex_calls.jsonl"
    return path.read_text().count('"method": "turn/start"')


def thread():
    engine = h.app.codex.engine
    return engine.store.thread(made["cid"])


made: dict = {}


def started(root, role, message, send="click"):
    """Wysyła pierwszą wiadomość i czeka, aż w strumieniu pojawi się początek bloku."""
    editor = root[1]
    type_in(f"{editor} textarea", message, role)
    js(f"document.querySelector('{editor} .send').click()", role)
    turn[0] += 1
    gate(turn[0], 0, 1)
    wait(f"document.querySelector('{root[0]} .message.streaming')?.textContent.includes('POCZĄTEK {turn[0]}')", "blok w strumieniu", role)
    made["cid"] = h.app.codex.engine.active()[0]


def copy_and_check(root, role, remarks):
    """Jedna karta z kompletnym promptem; „Kopiuj” daje dokładnie jej treść."""
    scope = root[0]
    wait(f"!document.querySelector('{scope} .message.streaming') && {CARDS.format(root=scope)}.length === 1", "jedna karta", role)
    expected = f"POCZĄTEK {turn[0]}\nUwagi: {remarks}\nKONIEC"
    h.until(lambda: not h.app.codex.engine.active(), "koniec")
    QGuiApplication.clipboard().setText("")
    js(f"{CARDS.format(root=scope)}[0].querySelector('.prompt-copy').click()", role)
    h.until(lambda: QGuiApplication.clipboard().text(), "schowek")
    assert QGuiApplication.clipboard().text() == expected, QGuiApplication.clipboard().text()
    said = js(f"[...document.querySelectorAll('{scope} .message.user > .markdown')].map(n => n.textContent)", role)
    assert said[1:] == remarks.split(), said
    assert js(f"document.querySelectorAll('{scope} .message.assistant').length", role) == 1


PANEL = (".dock", ".panel-composer")
WINDOW = ("main > .chat", ".composer")


def setup():
    h.ready("full")
    h.until(lambda: h.window("AgentRelay"), "okno")
    h.until(lambda: h.app.codex.active_module, "Codex", 15)
    wait("document.querySelector('.dock') && !document.querySelector('.dock').hidden", "panel Ask Codex")
    js("document.querySelector('.dock-toggle').click()")
    h.spin(.5)


def ask_codex_restarts_on_interjection():
    started(PANEL, "full", "BLOK zrób prompt")
    before = turns()
    type_in(".panel-composer textarea", "UWAGA-1")
    h.spin(1)
    assert turns() == before and h.app.codex.engine.active(), "samo pisanie niczego nie przerywa"
    click(".panel-composer", "Wtrąć")
    turn[0] += 1
    wait("document.querySelectorAll('.dock .message.user').length === 2", "wtrącenie jako osobna wiadomość")
    gate(turn[0], 0, 1)
    wait(f"document.querySelector('.dock .message.streaming')?.textContent.includes('POCZĄTEK {turn[0]}')", "nowa generacja")
    assert js(f"!document.querySelector('.dock').textContent.includes('POCZĄTEK {turn[0] - 1}')"), "stary blok zniknął"
    h.picture("po-wtraceniu")
    gate(turn[0], 2, 3, 4)
    copy_and_check(PANEL, "full", "UWAGA-1")


def ask_codex_workshop_queue_button_and_quick_messages():
    js("document.querySelector('.dock-new').click()")
    wait("!document.querySelector('.dock .message')", "nowe zadanie")
    js("[...document.querySelectorAll('.dock-tools .tab')].find(t => t.textContent === 'Prompt Workshop').click()")
    h.spin(.4)
    started(PANEL, "full", "BLOK warsztat")
    for n in (2, 3):
        type_in(".panel-composer textarea", f"UWAGA-{n}")
        click(".panel-composer", "Do kolejki")
        h.until(lambda: not js("document.querySelector('.panel-composer textarea').value"), "pole puste")
    wait("document.querySelectorAll('.dock .message.user').length === 3", "obie wiadomości")
    assert js("!document.querySelector('.panel-composer .queued')"), "nic nie czeka w kolejce"
    # Numer ostatniej tury z blokiem zależy od tego, czy pośrednia zdążyła ruszyć.
    for number in range(turn[0] + 1, turn[0] + 3):
        gate(number, 0, 1, 2, 3, 4)
    h.until(lambda: not h.app.codex.engine.active(), "koniec")
    turn[0] = turns()
    copy_and_check(PANEL, "full", "UWAGA-2 UWAGA-3")


def prompt_workshop_in_the_codex_window():
    h.app.show_codex()
    h.ready("codex")
    wait("document.querySelector('.codex-shell')", "okno Codexa", "codex")
    js("document.querySelector('header [aria-label=\"Nowa rozmowa\"]').click()", "codex")
    js("[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === 'Prompt Workshop').click()", "codex")
    h.spin(.5)
    started(WINDOW, "codex", "BLOK z okna")
    gate(turn[0], 2, 3)  # blok domknięty, trwa już tylko komentarz
    wait("document.querySelector('main > .chat .message.streaming').textContent.includes('Komentarz')", "koniec bloku", "codex")
    type_in(".composer textarea", "UWAGA-4", "codex")
    js("document.querySelector('.composer textarea').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true}))", "codex")
    turn[0] += 1
    gate(turn[0], 0, 1, 2, 3, 4)
    wait(f"{CARDS.format(root='main > .chat')}.length === 2 && !document.querySelector('main > .chat .message.streaming')", "gotowa wersja i nowa", "codex")
    assert js("document.querySelector('main > .chat').textContent.includes('zostały tylko gotowe wersje')", "codex")
    h.until(lambda: not h.app.codex.engine.active(), "koniec")
    QGuiApplication.clipboard().setText("")
    js(f"{CARDS.format(root='main > .chat')}[1].querySelector('.prompt-copy').click()", "codex")
    h.until(lambda: QGuiApplication.clipboard().text(), "schowek")
    assert QGuiApplication.clipboard().text() == f"POCZĄTEK {turn[0]}\nUwagi: UWAGA-4\nKONIEC"
    h.picture("warsztat")


def reopened_chat_shows_the_same():
    h.app.windows.items["codex"].load()
    h.ready("codex")
    wait(f"{CARDS.format(root='main > .chat')}.length === 2", "historia po przeładowaniu", "codex")
    assert [m["role"] for m in thread()] == ["user", "assistant", "user", "assistant"]


h.run(globals())
