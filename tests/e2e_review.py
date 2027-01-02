"""Review przez Codexa w prawdziwym oknie (atrapy Claude i Codexa): przycisk, postęp, anulowanie, raport, poprawki, ponowienie."""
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
binaries = tmp / "bin-codex"
from harness import Harness  # noqa: E402

folder = tmp / "projekt"
folder.mkdir()
for command in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
    subprocess.run(["git", "-C", folder, *command], check=True)
(folder / "a.txt").write_text("stare\n")
subprocess.run(["git", "-C", folder, "add", "."], check=True)
subprocess.run(["git", "-C", folder, "commit", "-qm", "start"], check=True)

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6", "tools.mode": "ask"})
HELPERS = ("js", "wait", "click", "claude", "show")
made: dict = {}


def js(code, role="full"):
    return h.js(code, role)


def wait(code, what, timeout=20):
    return h.wait_js(code, what, "full", timeout)


def click(selector):
    wait(f"document.querySelector('{selector}') && !document.querySelector('{selector}').disabled", selector)
    js(f"document.querySelector('{selector}').click()")


def claude(text):
    h.app.engine.send(made["cid"], text, [])
    h.until(lambda: not h.app.engine.active(), "Claude nie skończył", 20)


def show():
    """Wczytuje okno od nowa; strona otwiera bieżącą rozmowę aplikacji, jak po ponownym uruchomieniu."""
    h.app.current = made["cid"]
    window = h.app.windows.items["full"]
    window.ready = False
    window.load()
    h.ready("full")


def setup():
    h.ready("full")
    h.until(lambda: h.window("AgentRelay"), "okno")
    h.until(lambda: h.app.codex.active_module, "Codex", 15)
    project = h.app.store.save_project({"name": "Projekt", "folder": str(folder)})
    made["cid"] = h.app.store.create_conversation(project["id"])["id"]
    claude("Popraw plik. ZMIEN:a.txt=zepsute")
    show()
    wait("document.querySelector('.message.assistant')", "rozmowa")


def button_appears_only_after_work_and_nothing_runs_by_itself():
    wait("document.querySelector('.review-offer .review-start')?.textContent.includes('Code review')", "przycisk")
    h.spin(1)
    assert not h.app.codex.reviews.running and not (binaries / "codex_calls.jsonl").read_text().count('"method": "turn/start"')
    h.picture("1-przycisk")


def running_review_can_be_cancelled_and_retried():
    (binaries / "review_hold").touch()
    click(".review-offer .review-start")
    wait("document.querySelector('.review[data-status=running] .review-cancel')", "postęp")
    wait("document.querySelector('.review-progress').textContent.includes('Recenzent')", "etap")
    h.picture("2-w-toku")
    click(".review-cancel")
    wait("document.querySelector('.review[data-status=cancelled] .review-again')", "anulowano")
    (binaries / "review_hold").unlink()
    click(".review-again")
    wait("document.querySelector('.review[data-status=done]')", "raport")


def report_is_grouped_and_rendered_as_text():
    done = ".review[data-status=done]"
    assert js(f"[...document.querySelectorAll('{done} .priority h4')].map((n) => n.textContent)") == ["Krytyczne (1)", "Średnie (1)", "Niskie (1)"]
    text = js(f"document.querySelector('{done}').textContent")
    for part in ("Lokalizacja", "a.txt:1", "Konsekwencje", "Poprawka", "Podsumowanie", "Werdykt: do poprawy.", "opis <b>Utrata danych</b>", "Zmienione pliki: a.txt"):
        assert part in text, part
    assert js(f"document.querySelectorAll('{done} dd b').length") == 0
    h.picture("3-raport")


def chosen_findings_go_to_claude_and_review_repeats():
    done = ".review[data-status=done]"
    click(f"{done} .review-all")  # odznacz wszystkie
    wait(f"document.querySelector('{done} .review-fix').disabled", "nic nie zaznaczone")
    click(f"{done} .priority.critical input")
    wait(f"document.querySelector('{done} .review-fix').textContent.endsWith('(1)')", "jedna zaznaczona")
    click(f"{done} .review-fix")
    wait("document.querySelectorAll('.message.user').length === 2", "zlecenie poprawek")
    said = js("document.querySelectorAll('.message.user > .markdown')[1].textContent")
    assert "Utrata danych" in said and "Brak testu" not in said, said
    h.until(lambda: (folder / "a.txt").read_text() == "NAPRAWIONE\n" and not h.app.engine.active(), "poprawka", 20)
    wait("document.querySelector('.review-offer .review-start')?.textContent.includes('Sprawdź poprawki')", "ponowna weryfikacja")
    wait(f"document.querySelector('{done} .finding small.sent')", "znak przekazania")
    click(".review-offer .review-start")
    wait("[...document.querySelectorAll('.review[data-status=done]')].some((n) => n.textContent.includes('Werdykt: poprawione.'))", "drugi raport")
    assert js("document.querySelectorAll('.review[data-status=done]').length") == 2
    js("document.querySelector('.chat .scroller').scrollTop = 1e6")
    h.picture("4-po-poprawkach")


def reports_stay_after_reload_and_in_the_narrow_overlay():
    show()
    wait("document.querySelectorAll('.review').length === 3", "trzy wpisy w historii")
    h.app.trigger("show")
    h.ready("overlay")
    h.wait_js("document.querySelectorAll('.review').length === 3", "nakładka", "overlay", 20)
    wide = h.js("[...document.querySelectorAll('.review')].every((n) => n.scrollWidth <= n.clientWidth + 1)", "overlay")
    assert wide, "raport wystaje poza wąskie okno"
    h.picture("5-nakladka")


def disabled_module_keeps_history_without_buttons():
    h.app.roles.set("reviewer", {"provider": "codex"})  # wybrany recenzent niedostępny: bez cichej podmiany
    h.app.config.set("codex.enabled", False)
    h.app.codex.settings_changed({"codex.enabled"})
    h.app.emit("settings", h.app.config.all())
    wait("document.querySelectorAll('.review').length === 3 && !document.querySelector('.review-start')", "bez przycisków")


def project_reviewer_beats_the_global_one():
    """Codex wyłączony: o przycisku decyduje Recenzent projektu, nie ogólny."""
    project = h.app.store.conversation(made["cid"])["project_id"]

    def assign(general, own):
        h.app.roles.set("reviewer", {"provider": general})
        h.app.store.save_project_roles(project, {"reviewer": {"provider": own} if own else {}})
        h.app.emit("settings", h.app.config.all())
    assign("codex", "claude")
    wait("document.querySelector('.review-start')?.title.startsWith('Claude')", "przycisk od Recenzenta projektu")
    menu = "[...document.querySelectorAll('.message.assistant [aria-label=\"Więcej\"]')].at(-1)"
    asks = "document.body.textContent.includes('Poproś recenzenta o review')"
    click_js = lambda code: js(f"{code}.click()")
    click_js(menu)
    wait(asks, "druga prośba o review w menu, choć Codex jest wyłączony")
    js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
    wait(f"!{asks}", "menu zamknięte")
    assign("claude", "codex")
    wait("!document.querySelector('.review-start')", "projekt wskazuje niedostępnego recenzenta")
    assign("codex", "")


def without_codex_the_automatic_reviewer_is_claude():
    h.app.roles.set("reviewer", {"provider": ""})
    h.app.emit("settings", h.app.config.all())
    wait("document.querySelector('.review-start')?.title.startsWith('Claude')", "przycisk z Claude")
    click(".review-start")
    wait("document.querySelectorAll('.review[data-status=done]').length === 3", "review od Claude", 30)
    h.picture("6-review-claude")


h.run(globals())
