"""Okno Codexa w prawdziwym KWin: skrót, rozmowa, przypinanie, Prompt Workshop, delegowanie i wyłączenie modułu (atrapy obu CLI)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

tmp = Path(os.environ["XDG_DATA_HOME"]).parent
for name, variable in (("claude", "CLAUDE_OVERLAY_CLAUDE"), ("codex", "CLAUDE_OVERLAY_CODEX")):
    (tmp / f"bin-{name}").mkdir()
    program = tmp / f"bin-{name}" / name
    shutil.copy(Path(__file__).with_name(f"fake_{name}.py"), program)
    program.chmod(0o755)
    os.environ[variable] = str(program)
from harness import Harness  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage  # noqa: E402

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6"})
HELPERS = ("claude", "codex", "say", "tell")


def claude(code):
    return h.js(code, "full")


def codex(code):
    return h.js(code, "codex")


def say(role, text):
    """Pisze w edytorze wskazanego okna i wysyła przyciskiem."""
    h.js(f"(document.querySelector('.composer textarea').focus(), document.execCommand('insertText', false, {text!r}))", role)
    h.spin(.15)
    h.js("document.querySelector('.composer .send').click()", role)


def tell(code, what, timeout=15):
    return h.wait_js(code, what, "codex", timeout)


def setup():
    h.ready("full")
    h.until(lambda: h.app.codex.active_module, "wykrycie Codexa", 15)
    h.wait_js("document.querySelector('.codex-header') && !document.querySelector('.codex-header').hidden", "przycisk w nagłówku", "full")


def global_shortcut_opens_window():
    h.spin(1)
    h.input.key("ctrl+alt+space")
    h.ready("codex")
    h.until(lambda: h.window("Codex"), "okno Codexa w KWin")
    tell("document.querySelector('.codex-shell')", "strona")
    w = h.window("Codex")["g"]
    screen = h.qt.primaryScreen().geometry()
    assert w[2] <= screen.width() and w[3] <= screen.height(), (w, screen)
    h.picture("codex-okno")


def chat_streams_and_limit_badge():
    say("codex", "cześć")
    tell("document.querySelector('.message.assistant')?.textContent.includes('codex2')", "odpowiedź")
    tell("document.querySelector('.usage-badge')?.textContent.includes('%')", "wskaźnik limitu")
    codex("document.querySelector('.usage-badge').click()")
    h.spin(.4)
    h.picture("codex-limity")
    h.input.key("esc")
    h.spin(.3)


def dock_and_undock_keep_the_stream():
    say("codex", "WOLNO")
    tell("[...document.querySelectorAll('.message.assistant')].pop()?.textContent.includes('codex3')", "strumień")
    before = codex("[...document.querySelectorAll('.message.assistant')].pop().textContent.length")
    codex("document.querySelector('header [title*=\"Przypnij do okna\"]').click()")
    h.until(lambda: h.app.windows.docked() and not h.window("Codex"), "przypięcie")
    h.spin(.6)
    codex("[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === 'Prompt Workshop').click()")
    h.spin(.4)
    h.picture("codex-przypiety-warsztat")
    codex("[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === 'Chat').click()")
    h.spin(.2)
    h.picture("codex-przypiety")
    assert codex("[...document.querySelectorAll('.message.assistant')].pop().textContent.length") > before, "strumień stanął"
    assert h.app.codex.chats.active(), "generowanie przerwane"
    codex("document.querySelector('header [title*=\"Odepnij\"]').click()")
    h.until(lambda: not h.app.windows.docked() and h.window("Codex"), "odpięcie")
    codex("document.querySelector('.composer .send').click()")
    h.until(lambda: not h.app.codex.chats.active(), "zatrzymanie")
    tell("document.querySelector('.message.assistant:last-child .status')?.textContent.includes('Zatrzymano')", "status")


def workshop_hands_prompt_to_claude():
    codex("[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === 'Prompt Workshop').click()")
    say("codex", "PROMPT")
    tell("document.querySelector('.prompt-editor').value === 'Zbuduj moduł X.'", "gotowy prompt")
    h.picture("codex-warsztat")
    codex("[...document.querySelectorAll('.workshop button')].find(b => b.textContent === 'Send to Claude').click()")
    h.wait_js("document.querySelector('main .composer textarea').value === 'Zbuduj moduł X.'", "prompt w edytorze Claude", "full")
    assert not h.app.engine.active(), "wysłanie do Claude nie może samo uruchamiać zadania"
    claude("(document.querySelector('main .composer textarea').value = '', document.querySelector('main .composer textarea').dispatchEvent(new Event('input')))")


def claude_delegates_while_user_chats():
    spec = {"title": "Druga opinia", "goal": "WOLNO", "kind": "consult", "operation": "read"}
    say("full", "NARZEDZIA:" + json.dumps([["codex_delegate_task", spec]]))
    h.until(lambda: h.app.codex.tasks.running, "zadanie rusza")
    codex("[...document.querySelectorAll('.modes .tab')].find(t => t.textContent === 'Chat').click()")
    codex("document.querySelector('header [aria-label=\"Nowa rozmowa\"]').click()")
    say("codex", "w trakcie zadania")
    tell("document.querySelector('.message.assistant')?.textContent.includes('codex2')", "rozmowa obok zadania")
    assert h.app.codex.tasks.running, "zadanie powinno nadal biec"
    h.app.show_codex()
    codex("document.querySelector('header [aria-label=\"Aktywność agentów\"]').click()")
    tell("document.querySelector('.dashboard .task-row')", "panel agentów")
    codex("[...document.querySelectorAll('.dashboard .task-row')].pop().click()")
    tell("document.querySelector('.dashboard .task-detail')", "szczegóły zadania")
    h.picture("codex-panel")
    h.input.key("esc")
    h.wait_js("document.querySelector('.message.report')?.textContent.includes('Druga opinia')", "wynik w rozmowie Claude", "full", 30)
    h.app.windows.show("full")
    h.picture("claude-raport")


def message_actions_in_claude():
    h.app.windows.show("full")
    claude("document.querySelector('.message.assistant [aria-label=\"Więcej\"]').click()")
    h.wait_js("document.body.textContent.includes('Poproś Codexa o review') && document.body.textContent.includes('Zleć Codexowi')", "menu wiadomości", "full")
    h.picture("claude-menu")
    claude("[...document.querySelectorAll('button')].find(b => b.textContent.includes('Wyślij do Codexa')).click()")
    h.until(lambda: h.window("Codex"), "okno Codexa")
    tell("document.querySelector('.composer textarea').value.length > 0", "treść w edytorze Codexa")
    codex("(document.querySelector('.composer textarea').value = '', document.querySelector('.composer textarea').dispatchEvent(new Event('input')))")


def settings_page():
    h.app.windows.show("full")
    h.app.send_to_claude({"settings": "codex"})
    h.wait_js("document.body.textContent.includes('Autonomia delegowania')", "ustawienia", "full")
    h.picture("ustawienia-codex")
    h.input.key("esc")


def geometry_and_compact_are_remembered():
    h.app.show_codex()
    h.until(lambda: h.window("Codex"), "okno")
    codex("document.querySelector('header [title=\"Tryb kompaktowy\"]').click()")
    h.until(lambda: h.app.config["codex.compact"], "tryb kompaktowy")
    h.spin(.6)
    small = h.window("Codex")["g"]
    h.picture("codex-kompaktowy")
    h.app.windows.hide("codex")
    h.until(lambda: not h.window("Codex"), "ukrycie")
    h.app.show_codex()
    h.until(lambda: h.window("Codex"), "powrót")
    h.spin(.5)
    assert h.window("Codex")["g"][2:] == small[2:], (h.window("Codex")["g"], small)
    codex("document.querySelector('header [title=\"Tryb kompaktowy\"]').click()")


def screenshot_and_clipboard_attachments():
    h.app.show_codex()
    h.until(lambda: h.window("Codex"), "okno")
    codex("document.querySelector('header [aria-label=\"Nowa rozmowa\"]').click()")
    codex("document.querySelector('.composer [aria-label=\"Screenshot\"], .composer [title=\"Screenshot\"], .composer [title=\"Zrzut ekranu\"]').click()")
    codex("[...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Bieżący monitor').click()")
    tell("document.querySelectorAll('.composer .attachment').length === 1", "zrzut w Codexie", 20)
    image = QImage(60, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("#22aa55"))
    QGuiApplication.clipboard().setImage(image)
    h.app.show_codex()
    h.spin(.6)
    codex("document.querySelector('.composer [aria-label=\"Wklej ze schowka\"], .composer [title=\"Wklej ze schowka\"]').click()")
    tell("document.querySelectorAll('.composer .attachment').length === 2", "obraz ze schowka")
    h.picture("codex-zalaczniki")
    say("codex", "co widać")
    tell("document.querySelector('.message.assistant')?.textContent.includes('codex2')", "odpowiedź")


def drag_and_drop_from_another_application():
    note = tmp / "notatka.py"
    note.write_text("print('hej')\n")
    h.app.show_codex()  # źródło otwiera się potem, więc leży na wierzchu
    h.spin(.5)
    count = codex("document.querySelectorAll('.composer .attachment').length")
    source = subprocess.Popen([sys.executable, str(Path(__file__).with_name("source_app.py")), "drag", str(note)])
    try:
        g = h.until(lambda: h.window("ZRODLO"), "aplikacja źródłowa", 10)["g"]
        a = h.window("Codex")["g"]
        x, y = g[0] + 100, g[1] + 100
        tx, ty = a[0] + a[2] - 150, a[1] + a[3] - 200
        h.input.move(x, y)
        h.input.button(True)
        h.spin(.1)
        for i in range(1, 25):
            h.input.move(x + (tx - x) * i / 24, y + (ty - y) * i / 24)
            h.spin(.03)
        h.input.button(False)
        tell(f"document.querySelectorAll('.composer .attachment').length === {count + 1}", "upuszczony plik")
    finally:
        source.kill()
        source.wait()


def approve_review_and_apply_in_the_dashboard():
    folder = tmp / "projekt"
    folder.mkdir()
    for command in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["commit", "-qm", "s", "--allow-empty"]):
        subprocess.run(["git", "-C", folder, *command], check=True)
    task = h.app.codex.tasks.create("Nowy plik", {"goal": "ZAPISZ:wynik.txt", "cwd": str(folder), "operation": "write"}, "claude")
    assert task["status"] == "approval", task
    h.app.show_codex()
    codex("document.querySelector('header [aria-label=\"Aktywność agentów\"]').click()")
    tell("[...document.querySelectorAll('.dashboard .task-row.approval')].length === 1", "zadanie czeka na zgodę")
    codex("document.querySelector('.dashboard .task-row.approval').click()")
    tell("[...document.querySelectorAll('.dashboard .task-detail button')].some(b => b.textContent === 'Zezwól')", "przycisk zgody")
    h.picture("codex-zgoda")
    codex("[...document.querySelectorAll('.dashboard .task-detail button')].find(b => b.textContent === 'Zezwól').click()")
    tell("[...document.querySelectorAll('.dashboard .task-detail button')].some(b => b.textContent === 'Przejrzyj zmiany')", "zmiany do przejrzenia")
    assert not (folder / "wynik.txt").exists()
    codex("[...document.querySelectorAll('.dashboard .task-detail button')].find(b => b.textContent === 'Przejrzyj zmiany').click()")
    tell("document.querySelector('pre.diff')?.textContent.includes('zmiana Codexa')", "diff")
    h.picture("codex-diff")
    codex("[...document.querySelectorAll('button')].find(b => b.textContent === 'Scal z projektem').click()")
    h.until(lambda: (folder / "wynik.txt").exists(), "scalenie")
    h.input.key("esc")
    h.spin(.3)


def overlay_keeps_codex_in_the_menu():
    h.app.windows.show("overlay")
    h.ready("overlay")
    h.spin(.5)
    on = lambda code: h.js(code, "overlay")
    on("[...document.querySelectorAll('.bar .icon-button')].find(b => b.title === 'Więcej').click()")
    h.wait_js("document.body.textContent.includes('Okno Codexa') && document.body.textContent.includes('Aktywność agentów')", "menu nakładki", "overlay")
    h.picture("nakladka-menu")
    h.input.key("esc")
    h.app.windows.hide("overlay")


def disabling_leaves_claude_working():
    h.app.config.set("codex.enabled", False)
    h.app.settings_changed({"codex.enabled"})
    h.until(lambda: not h.app.codex.active_module, "wyłączenie")
    h.wait_js("document.querySelector('.codex-header').hidden", "przycisk znika", "full")
    h.app.windows.show("full")
    count = len(h.app.store.thread(h.app.current))
    say("full", "dalej bez Codexa")
    h.until(lambda: len(h.app.store.thread(h.app.current)) == count + 2 and not h.app.engine.active(), "Claude odpowiada")
    assert h.app.store.thread(h.app.current)[-1]["status"] == "done"
    assert "codex" in h.app.shortcuts.disabled and h.app.codex.client.process is None


h.run(globals())
