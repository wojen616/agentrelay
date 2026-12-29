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
from claude_overlay.services import api  # noqa: E402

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
    wait("document.documentElement.classList.contains('with-threads')", "kolumna wątków")
    js("document.querySelector('.thread-new').click()")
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


def thread_stays_open_across_chats():
    parent = h.app.current
    other = h.app.store.create_conversation()["id"]
    h.app.store.add_message(other, "user", "inny czat", None)
    h.app.emit("lists", {})
    thread = h.app.store.threads(parent)[0]["id"]
    shows_thread = "document.documentElement.classList.contains('with-side') && document.querySelector('.side .messages').textContent.includes('pytanie w watku')"
    wait(f"document.querySelector('[data-chat=\"{other}\"]')", "drugi czat na liście")
    js(f"document.querySelector('[data-chat=\"{other}\"]').click()")
    wait("document.querySelector('main .messages').textContent.includes('inny czat')", "drugi czat")
    h.spin(.3)
    assert js(shows_thread), "wątek zostaje otwarty po przełączeniu czatu"
    write(".side", "dopisek z innego czatu")
    wait("document.querySelector('.side .messages').textContent.includes('dopisek z innego czatu')", "wiadomość w wątku")
    h.until(lambda: not h.app.engine.active(), "koniec")
    wait("document.querySelectorAll('.side .message.assistant').length === 2", "odpowiedź w wątku")
    assert "dopisek" in "".join(m["text"] for m in h.app.store.thread(thread))
    assert [m["text"] for m in h.app.store.thread(other)] == ["inny czat"] and h.app.current == other
    wait("!document.querySelector('.side .closed-thread').hidden", "skończony wątek zamyka się także z innego czatu")
    js("document.querySelector('.side .reopen').click()")
    wait("document.querySelector('.side .closed-thread').hidden", "przywrócony z innego czatu")
    js("document.querySelector('.side .thread-mark').click()")
    wait("!document.querySelector('.side .closed-thread').hidden", "ręcznie zakończony z innego czatu")
    js("document.querySelector('.side .reopen').click()")
    wait("document.querySelector('.side .closed-thread').hidden", "znów przywrócony")
    h.app.emit("new_chat", {})
    wait("!document.querySelector('main .message')", "nowy czat")
    h.spin(.3)
    assert js(shows_thread), "wątek zostaje otwarty przy nowym czacie"
    js(f"document.querySelector('[data-chat=\"{parent}\"]').click()")
    wait("document.querySelector('main .thread-link')", "powrót")
    assert js(shows_thread)
    api.chat_delete(h.app, other)


def deleting_parent_closes_its_thread():
    parent = h.app.current
    doomed = h.app.store.create_conversation()["id"]
    anchor = h.app.store.add_message(doomed, "user", "do usunięcia", None)["id"]
    thread = h.app.store.create_conversation(thread_of=doomed, anchor_id=anchor)["id"]
    h.app.store.add_message(thread, "user", "watek do usuniecia", None)
    h.app.emit("goto_thread", {"thread": thread, "parent": doomed})
    wait("document.querySelector('.side .messages').textContent.includes('watek do usuniecia')", "wątek otwarty")
    js(f"document.querySelector('[data-chat=\"{parent}\"]').click()")
    wait("document.querySelector('main .thread-link')", "powrót")
    assert js("document.documentElement.classList.contains('with-side')")
    api.chat_delete(h.app, doomed)
    wait("!document.documentElement.classList.contains('with-side')", "wątek usuniętego czatu się zamyka")
    js("document.querySelector('.thread-row').click()")
    wait("document.querySelector('.side .messages').textContent.includes('pytanie w watku')", "z powrotem w wątku")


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


def finished_thread_closes_and_reopens():
    total = len(h.app.store.threads(h.app.current))
    wait("document.querySelector('.side .closed-thread:not([hidden]) .reopen')", "przycisk „Otwórz ponownie”")
    wait("document.querySelector('.threadlist .thread-group')", "grupa zakończonych w kolumnie")
    assert all(t["done"] for t in h.app.store.threads(h.app.current)), "skończone wątki są zamknięte"
    assert not js("document.querySelector('.thread-group').open")
    js("document.querySelector('.thread-group summary').click()")
    assert js("document.querySelectorAll('.threadlist .thread-row').length") == total
    h.picture("zakonczone")
    js("document.querySelector('.side .reopen').click()")
    wait("document.querySelector('.side .closed-thread').hidden", "przywrócony")
    h.spin(.5)
    assert sum(not t["done"] for t in h.app.store.threads(h.app.current)) == 1, "nie zamyka się sam bez nowej odpowiedzi"
    write(".side", "wracam")
    h.until(lambda: not h.app.engine.active(), "koniec")
    wait("!document.querySelector('.side .closed-thread').hidden", "znów zamknięty")


def question_marks_the_list_and_icon():
    write(".side", "ZAPYTAJ")
    wait("document.querySelector('.threadlist .thread-row.attention')?.textContent.includes('czeka na odpowiedź')", "oznaczenie na liście")
    wait("document.querySelector('main .threads.attention')", "kropka na ikonie")
    assert "czeka/" not in js("document.querySelector('.side .messages').textContent")
    h.spin(.3)
    sizes = js("['main', '.side', '.threadlist'].map(s => { const e = document.querySelector(s); return [e.offsetWidth, e.scrollWidth] })")
    assert sizes[0][0] >= 320 and sizes[1][0] >= 320 and not js("document.documentElement.classList.contains('threads-float')") and all(inner <= outer + 1 for outer, inner in sizes), f"czat i wątek obok kolumny: {sizes}"
    h.picture("pytanie")
    js("document.querySelector('main .threads').click()")
    wait("!document.documentElement.classList.contains('with-threads')", "kolumna schowana")
    assert js("!!document.querySelector('main .threads.attention')") and h.app.config["appearance.threads_open"] is False
    h.picture("kropka-bez-kolumny")
    js("document.querySelector('main .threads').click()")
    wait("document.documentElement.classList.contains('with-threads')", "kolumna wraca")
    write(".side", "pierwszy")
    wait("!document.querySelector('main .threads.attention') && !document.querySelector('.thread-row.attention')", "oznaczenie znika")
    h.until(lambda: not h.app.engine.active(), "koniec")


def request_from_a_thread_creates_a_new_one():
    total = len(h.app.store.threads(h.app.current))
    write(".side", "PRZEKAZ")
    h.until(lambda: len(h.app.store.threads(h.app.current)) == total + 1, "nowy wątek", 20)
    h.until(lambda: not h.app.engine.active(), "koniec", 20)
    wait("document.querySelector('main .messages').textContent.includes('zlecił nowe zadanie')", "informacja w głównym czacie")
    wait("document.querySelector('.threadlist .thread-row.attention')", "zablokowana pętla czeka na użytkownika")
    h.picture("zlecenie-z-watku")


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


def column_in_overlay():
    on = lambda code: h.js(code, "overlay")
    until = lambda code, what: h.wait_js(code, what, "overlay")
    until("document.documentElement.classList.contains('with-threads')", "stan kolumny wspólny dla okien")
    assert not on("document.documentElement.classList.contains('threads-float')")
    widths = on("[document.querySelector('.stage').clientWidth, document.querySelector('.threadlist').offsetWidth]")
    assert widths[0] >= 270 and widths[1] >= 180, widths
    h.picture("nakladka-watek-i-kolumna")
    on("document.querySelector('.side header .icon-button').click()")
    until("!document.documentElement.classList.contains('with-side')", "zamknięty wątek")
    h.picture("nakladka-kolumna")
    assert on("[...document.querySelectorAll('main > .bar .icon-button')].filter(b => b.offsetParent).every(b => b.getBoundingClientRect().right <= document.querySelector('main').getBoundingClientRect().right + 1)"), "nagłówek się mieści"
    h.app.windows.items["overlay"].resize(360, 600)
    until("document.documentElement.classList.contains('threads-float')", "w wąskim oknie kolumna nakłada się")
    h.picture("nakladka-waska")
    on("document.querySelector('.thread-row').click()")
    until("!document.documentElement.classList.contains('with-threads') && document.documentElement.classList.contains('with-side')", "wybór chowa nałożoną kolumnę")


h.run(globals())
