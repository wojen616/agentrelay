"""Przycisk „Wtrąć” → czerwony FORCE w prawdziwych oknach: czat Claude i zadanie Codexa (atrapy CLI)."""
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

h = Harness("show", settings={"claude.model": "plan:claude-sonnet-5-6"})
HELPERS = ("js", "wait", "write", "send", "button")
BUTTON = "[...document.querySelectorAll('.composer .composer-bar button')].find(b => !b.hidden && ['Wtrąć', 'FORCE'].includes(b.textContent))"


def js(code, role="overlay"):
    return h.js(code, role)


def wait(code, what, role="overlay", timeout=20):
    return h.wait_js(code, what, role, timeout)


def write(text):
    js("document.querySelector('.composer textarea').focus()")
    js(f"document.execCommand('insertText', false, {text!r})")


def send(text):
    write(text)
    h.spin(.1)
    js("document.querySelector('.composer .send').click()")
    h.until(lambda: h.app.engine.live, "odpowiedź ruszyła", 20)


def button():
    return js(f"(b => b && [b.textContent, b.classList.contains('force'), b.disabled, getComputedStyle(b).backgroundColor])({BUTTON})")


def setup():
    h.ready("overlay")
    h.until(lambda: h.window("nakładka"), "nakładka")


def interjection_turns_the_button_red_until_considered():
    send("STERUJ POLECENIEM PRZYJMIJ")
    write("zmien kierunek")
    wait(f"{BUTTON}?.textContent === 'Wtrąć'", "przycisk wtrącenia")
    js(f"{BUTTON}.click()")
    assert button()[:3] == ["FORCE", True, False], "czerwony od razu po kliknięciu"
    wait("document.querySelector('.queued.interjection')?.textContent.includes('przyjęte przez agenta')", "potwierdzenie przyjęcia")
    h.spin(.5)
    assert button()[:2] == ["FORCE", True], "samo dostarczenie nie wyłącza FORCE"
    h.picture("force")
    (tmp / "bin-claude" / "koniec").touch()
    h.until(lambda: not h.app.engine.active(), "koniec", 20)
    wait(f"!{BUTTON} && !document.querySelector('.queued')", "przycisk wrócił do zwykłego stanu")
    (tmp / "bin-claude" / "koniec").unlink()


def second_click_interrupts():
    send("STERUJ POLECENIEM")
    write("stop i zrob inaczej")
    js(f"{BUTTON}.click()")
    js(f"{BUTTON}.click()")  # drugi klik, zanim cokolwiek zdążyło wrócić z silnika
    h.until(lambda: not h.app.engine.active(), "FORCE zakończył turę bez bramki", 20)
    wait("[...document.querySelectorAll('.message.assistant')].at(-1).textContent.includes('po-force')", "praca wznowiona")
    assert js("[...document.querySelectorAll('.message.assistant blockquote')].filter(q => q.textContent.includes('stop i zrob inaczej')).length") == 1
    wait(f"!{BUTTON}", "przycisk zwykły")


def task_button_in_the_codex_window():
    h.app.show_codex()
    h.ready("codex")
    h.until(lambda: h.app.codex.active_module, "Codex", 20)
    wait("document.querySelector('.codex-shell')", "okno Codexa", "codex")
    tasks = h.app.codex.tasks
    task = tasks.create("praca", {"goal": "POLECENIE:brama", "cwd": str(tmp)})
    h.until(lambda: tasks.db.task(task["id"])["stage"].startswith("op:"), "polecenie trwa", 20)
    js("[...document.querySelectorAll('.task-row')].find(r => r.textContent.includes('praca')).click()", "codex")
    field = "document.querySelector('.task-composer textarea')"
    wait(field, "pole instrukcji", "codex")
    js(f"(t => {{ t.value = 'dopisz test'; t.dispatchEvent(new Event('input')) }})({field})", "codex")
    send_button = "document.querySelector('.task-composer .send')"
    js(f"{send_button}.click()", "codex")
    wait(f"{send_button}.textContent === 'FORCE' && {send_button}.classList.contains('force')", "czerwony FORCE", "codex")
    h.spin(.6)
    assert js(f"{send_button}.textContent", "codex") == "FORCE", "przekazanie nie wyłącza FORCE"
    h.picture("force-zadanie")
    js(f"{send_button}.click()", "codex")
    h.until(lambda: tasks.db.task(task["id"])["status"] == "completed", "zadanie po FORCE skończone", 20)
    assert tasks.db.task(task["id"])["instructions"][0]["status"] == "seen"
    wait(f"!document.querySelector('.task-composer .send.force')", "przycisk zwykły", "codex")


h.run(globals())
