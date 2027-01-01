"""Status review na liście czatów, klikalne linki i okno pamięci w prawdziwym oknie (atrapy Claude i Codexa)."""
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

from agentrelay.desktop import links  # noqa: E402

opened: list = []
links._hand = lambda url: opened.append(("system", url.toString()))
links._spawn = lambda argv: opened.append(("run", argv))
links.default_editor = lambda: ("org.kde.kate.desktop", ["kate"])

folder = tmp / "projekt"
(folder / "src").mkdir(parents=True)
for command in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
    subprocess.run(["git", "-C", folder, *command], check=True)
(folder / "a.txt").write_text("stare\n")
(folder / "src" / "main.ts").write_text("x\n" * 200)
(folder / "Moje notatki.txt").write_text("n\n")
subprocess.run(["git", "-C", folder, "add", "."], check=True)
subprocess.run(["git", "-C", folder, "commit", "-qm", "start"], check=True)

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6", "tools.mode": "ask", "tasks.delegated": "threads"})
HELPERS = ("js", "wait", "click")
made: dict = {}


def js(code, role="full"):
    return h.js(code, role)


def wait(code, what, timeout=20):
    return h.wait_js(code, what, "full", timeout)


def click(selector):
    wait(f"document.querySelector(`{selector}`) && !document.querySelector(`{selector}`).disabled", selector)
    js(f"document.querySelector(`{selector}`).click()")


def show(cid):
    h.app.current = cid
    window = h.app.windows.items["full"]
    window.ready = False
    window.load()
    h.ready("full")


def badge(cid):
    return f'.review-badge[data-review-chat="{cid}"]'


def setup():
    h.ready("full")
    h.until(lambda: h.window("AgentRelay"), "okno")
    h.until(lambda: h.app.codex.active_module, "Codex", 15)
    project = h.app.store.save_project({"name": "Projekt", "folder": str(folder)})
    for key, text in (("cid", "Popraw plik. ZMIEN:a.txt=zepsute"), ("other", "Inny czat")):
        made[key] = h.app.store.create_conversation(project["id"])["id"]
        h.app.engine.send(made[key], text, [])
        h.until(lambda: not h.app.engine.active(), "Claude nie skończył", 20)
    said = (f"Zobacz https://example.com/strona. Plik src/main.ts:125:8 oraz katalog `{folder}/src` i \"Moje notatki.txt\", "
            f"a brak/pliku.py nie istnieje. [dokument](src/main.ts)")
    h.app.store.add_message(made["other"], "user", said, h.app.store.thread(made["other"])[-1]["id"])
    show(made["other"])
    wait("document.querySelector('.message.user a.app-link')", "linki")


def paths_and_addresses_become_links_and_open():
    wait("document.querySelectorAll('.message.user a.app-link').length >= 4", "cztery linki")
    found = js("[...document.querySelectorAll('.message.user a.app-link')].map((a) => a.textContent)")
    for part in ("https://example.com/strona", "src/main.ts:125:8", f"{folder}/src", "Moje notatki.txt"):
        assert part in found, (part, found)
    assert not any("brak" in f for f in found), found
    assert "nie istnieje" in js("[...document.querySelectorAll('.message.user')].pop().textContent")
    for text in ("https://example.com/strona", "src/main.ts:125:8", f"{folder}/src"):
        count = len(opened)
        js(f"[...document.querySelectorAll('.message.user a.app-link')].find((a) => a.textContent === `{text}`).click()")
        h.until(lambda: len(opened) > count, f"otwarcie {text}")
    assert opened[0] == ("system", "https://example.com/strona"), opened
    assert opened[1] == ("run", ["kate", "--line", "125", "--column", "8", str(folder / "src" / "main.ts")]), opened
    assert opened[2] == ("system", (folder / "src").as_uri()), opened
    assert js("location.pathname").endswith("index.html")
    h.picture("1-linki")


def chat_without_review_looks_as_before():
    assert js("document.querySelectorAll('.review-badge, .review-filters .review-filter').length") == 0


def running_review_is_visible_from_another_chat():
    (binaries / "review_hold").touch()
    target = h.app.codex.reviews.view(made["cid"], h.app.store.thread(made["cid"]))["target"]
    made["review"] = h.app.codex.reviews.start(made["cid"], target)
    wait(f"document.querySelector('{badge(made['cid'])}.running')", "w toku na liście")
    assert "Review w toku" in js(f"document.querySelector('{badge(made['cid'])}').textContent")
    assert js(f"document.querySelectorAll('.review-badge[data-review-chat]').length") == 1
    h.picture("2-w-toku")
    (binaries / "review_hold").unlink()
    wait(f"document.querySelector('{badge(made['cid'])}.findings.unread .review-new')", "wynik nieprzeczytany")
    assert "3 uwagi" in js(f"document.querySelector('{badge(made['cid'])}').textContent")
    h.picture("3-uwagi")


def filter_and_click_lead_to_the_report():
    click('.review-filter[data-filter="unread"]')
    wait(f"document.querySelector('{badge(made['cid'])}') && !document.querySelector('.sidebar').textContent.includes('Inny czat')", "filtr")
    click('.review-filter[data-filter="live"]')
    wait(f"!document.querySelector('{badge(made['cid'])}')", "nic nie trwa")
    click('.review-filter[data-filter="all"]')
    click(badge(made["cid"]))
    wait("document.querySelector('.review[data-status=done]')", "raport")
    wait(f"document.querySelector('{badge(made['cid'])}.findings:not(.unread)')", "przeczytane, status zostaje")
    wait("document.querySelector('.review a.app-link')", "lokalizacja w raporcie jest linkiem")
    h.picture("4-raport")


def status_survives_reload():
    show(made["other"])
    wait(f"document.querySelector('{badge(made['cid'])}.findings:not(.unread)')", "po wczytaniu")


def memory_dialog_shows_the_thread_and_clears_it():
    show(made["cid"])
    wait("document.querySelector('.dock') && !document.querySelector('.dock').hidden", "panel Ask Codex")
    click(".dock-toggle")
    click(".dock-memory")
    wait("document.querySelector('.memory-entry')", "wpisy pamięci")
    text = js("document.querySelector('.memory-list').textContent")
    assert "Popraw plik." in text and "wymaga poprawy" in text, text
    h.picture("5-pamiec")
    click(".memory-clear")
    wait("document.querySelectorAll('.dialog').length === 2", "potwierdzenie")
    js("[...[...document.querySelectorAll('.dialog')].pop().querySelectorAll('button')].find((b) => b.textContent === 'Wyczyść pamięć').click()")
    wait("document.querySelector('.memory-list').textContent.includes('Pamięć jest pusta')", "wyczyszczona")


h.run(globals())
