"""Wątki obok głównego czatu: kontekst, praca równoległa i powiadomienia, z atrapą Claude Code."""
import json
import os
import shutil
from pathlib import Path

fake = Path(os.environ["XDG_DATA_HOME"]).parent / "claude"
shutil.copy(Path(__file__).with_name("fake_claude.py"), fake)
fake.chmod(0o755)
os.environ["CLAUDE_OVERLAY_CLAUDE"] = str(fake)
from harness import Harness  # noqa: E402

h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6"})
HELPERS = ("calls", "family")
ROLE = "full"


def js(code):
    return h.js(code, ROLE)


def wait(code, what, timeout=20):
    return h.wait_js(code, what, ROLE, timeout)


def write(where, text):
    js(f"document.querySelector('{where} .composer textarea').focus()")
    js(f"document.execCommand('insertText', false, {text!r})")
    h.spin(.1)
    js(f"document.querySelector('{where} .send').click()")


def calls():
    return [json.loads(line) for line in (fake.parent / "calls.jsonl").read_text().splitlines()]


def family():
    return h.app.current, h.app.store.threads(h.app.current)


def setup():
    h.ready("full")
    h.until(lambda: h.window("Claude"), "okno")


def thread_beside_busy_main():
    write("main", "pierwsze pytanie")
    wait("document.querySelector('main .message.assistant')?.textContent.includes('plan2')", "odpowiedź w głównym")
    h.until(lambda: not h.app.engine.active(), "koniec")
    write("main", "WOLNO pracuj dalej")
    h.until(lambda: h.app.engine.active(), "główny pracuje")
    js("document.querySelector('main .threads').click()")
    wait("document.querySelector('.menu button')", "menu wątków")
    js("document.querySelector('.menu button').click()")
    wait("document.documentElement.classList.contains('with-side')", "panel wątku")
    write(".side", "pytanie w watku")
    wait("document.querySelector('.side .message.assistant')?.textContent.includes('plan2')", "odpowiedź w wątku")
    parent, threads = family()
    assert len(threads) == 1 and parent in h.app.engine.active(), "wątek powinien skończyć, gdy główny jeszcze pisze"
    h.picture("watek")
    text = json.dumps(calls()[-1]["content"], ensure_ascii=False)
    assert "pierwsze pytanie" in text and "wątek poboczny" in text and "pytanie w watku" in text, "kontekst wątku"
    wait("document.querySelector('main .thread-link')", "odnośnik pod wiadomością")
    h.until(lambda: not h.app.engine.active(), "koniec głównego", 30)
    assert "pytanie w watku" not in "".join(m["text"] for m in h.app.store.thread(parent)), "wątek nie może trafić do głównego"


def notification_from_hidden_thread():
    write(".side", "WOLNO drugie")
    h.until(lambda: h.app.engine.active(), "wątek pracuje")
    js("document.querySelector('.side header .icon-button').click()")
    wait("!document.documentElement.classList.contains('with-side')", "zamknięty")
    wait("document.querySelector('.toast.link')?.textContent.includes('odpowiedź gotowa')", "powiadomienie", 30)
    wait("document.querySelector('main .threads.unread')", "kropka")
    h.picture("powiadomienie")
    js("document.querySelector('.toast.link').click()")
    wait("document.querySelector('.side .message.assistant')", "wątek otwarty z powiadomienia")
    wait("!document.querySelector('main .threads.unread')", "przeczytane")
    assert not h.app.unread


def project_chat_delegates_to_threads():
    js("document.querySelector('.side header .icon-button').click()")
    wait("!document.documentElement.classList.contains('with-side')", "zamknięty")
    cid = h.app.current
    project = h.app.store.save_project({"name": "Projekt"})
    h.app.store.update_conversation(cid, {"project_id": project["id"]})
    write("main", "DELEGUJ to")
    wait("document.querySelectorAll('main .message.report').length === 2", "wyniki w głównym", 40)
    h.until(lambda: not h.app.engine.active(), "koniec")
    assert "<watek" not in js("document.querySelector('main .messages').textContent")
    wait("document.querySelectorAll('main .thread-link').length >= 3", "odnośniki do zadań")
    js("document.querySelector('main .scroller').scrollTop = 1e9")
    h.picture("zadania")
    js("document.querySelector('main .message.report .tools .button').click()")
    wait("document.querySelector('.side .message.user')?.textContent.includes('zrob')", "wątek z wyniku")
    h.picture("zadanie-watek")


def mark_thread_done_and_reopen():
    total = len(h.app.store.threads(h.app.current))
    links = "document.querySelectorAll('main .thread-links > .thread-link').length"
    before = js(links)
    wait("!document.querySelector('.side .thread-mark').disabled", "wątek wolny")
    js("document.querySelector('.side .thread-mark').click()")
    wait("document.querySelector('.side .thread-mark.on')", "oznaczony")
    wait("document.querySelector('main .thread-done .thread-link')", "grupa zakończonych pod wiadomością")
    assert js(links) == before and not js("document.querySelector('main .thread-done').open")
    js("document.querySelector('main .threads').click()")
    wait("document.querySelector('.menu .fold')", "grupa w menu")
    visible = "[...document.querySelectorAll('.menu .menu-item')].filter(e => e.offsetParent).length"
    closed = js(visible)
    assert closed == total - 1 + 2, "nowy wątek, aktywne i zwinięta grupa"
    js("document.querySelector('.menu .fold').click()")
    assert js(visible) == closed + 1
    h.picture("zakonczone")
    js("document.querySelector('.menu-shade').dispatchEvent(new PointerEvent('pointerdown'))")
    js("document.querySelector('.side .thread-mark').click()")
    wait("!document.querySelector('main .thread-done')", "przywrócony")
    js("document.querySelector('.side .thread-mark').click()")
    wait("document.querySelector('main .thread-done')", "znów zakończony")
    write(".side", "wracam")
    wait("!document.querySelector('main .thread-done')", "wiadomość przywraca wątek")
    h.until(lambda: not h.app.engine.active(), "koniec")


def limit_holds_the_thread_until_resumed():
    blocked = fake.parent / "limit.json"  # atrapa „wyczerpuje” limit, póki ten plik istnieje
    blocked.write_text(json.dumps({"resets": 2_000_000_000}))
    write(".side", "praca przy limicie")
    wait("document.querySelector('.side .limit-wait')", "status czekania w wątku")
    wait("document.querySelector('main .thread-link')?.closest('.message') && document.querySelector('main').textContent.includes('czeka na limit')", "oznaczenie w głównym")
    h.picture("limit")
    js("document.querySelector('.side .limit-wait .button:not(.primary)').click()")
    wait("document.querySelector('.side .limit-wait')?.textContent.includes('anulowane')", "anulowane")
    blocked.unlink()
    js("document.querySelector('.side .limit-wait .primary').click()")
    wait("!document.querySelector('.side .limit-wait')", "wznowione")
    h.until(lambda: not h.app.engine.active(), "koniec")
    assert not h.app.store.waits()


def no_notification_when_watched_and_overlay():
    js("document.querySelectorAll('.toast').forEach(t => t.remove())")
    write(".side", "trzecie")
    h.until(lambda: not h.app.engine.active(), "koniec")
    h.spin(.5)
    assert not js("document.querySelector('.toast.link')"), "nie powiadamiamy o wątku, na który patrzymy"
    h.app.trigger("show")
    h.ready("overlay")
    h.until(lambda: h.js("!!document.querySelector('main .thread-link')", "overlay"), "odnośnik w nakładce")
    h.js("document.querySelector('main .thread-link').click()", "overlay")
    h.until(lambda: h.js("!!document.querySelector('.side .message.assistant')", "overlay"), "wątek w nakładce")
    h.picture("nakladka")


h.run(globals())
