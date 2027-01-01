"""Kolumna wątków: przełącznik „Bieżący projekt | Wszystkie”, przechodzenie między projektami i pamięć wyboru.

Uruchamiany dwa razy w tym samym katalogu: „first”, potem „restart” (nowy proces na tych samych danych).
"""
import os
import shutil
import sys
import time
from pathlib import Path

tmp = Path(os.environ["XDG_DATA_HOME"]).parent
for name, variable in (("claude", "CLAUDE_OVERLAY_CLAUDE"), ("codex", "CLAUDE_OVERLAY_CODEX")):
    (tmp / f"bin-{name}").mkdir(exist_ok=True)
    program = tmp / f"bin-{name}" / name
    shutil.copy(Path(__file__).with_name(f"fake_{name}.py"), program)
    program.chmod(0o755)
    os.environ[variable] = str(program)
from harness import Harness  # noqa: E402

RESTART = sys.argv.pop(1) == "restart"
h = Harness("full", settings={"claude.model": "plan:claude-sonnet-5-6", **({} if RESTART else {"appearance.threads_open": True, "codex.threads_open": True})})
HELPERS = ("js", "wait", "rows", "scope", "choose", "click", "by_activity", "make", "ident", "selected")


def js(code, role="full"):
    return h.js(code, role)


def wait(code, what, role="full", timeout=15):
    return h.wait_js(code, what, role, timeout)


def rows(role="full"):
    return js("[...document.querySelectorAll('.threadlist .thread-row')].map(e => e.dataset.thread)", role)


def selected(role="full"):
    return js("[...document.querySelectorAll('.thread-scope [aria-selected=true]')].map(e => e.textContent)", role)


def choose(which, role="full"):
    js(f"document.querySelector('.thread-scope [data-scope={which}]').click()", role)


def click(thread, role="full"):
    wait(f"document.querySelector('.thread-row[data-thread=\"{thread}\"]')", "wiersz", role)
    js(f"document.querySelector('.thread-row[data-thread=\"{thread}\"]').click()", role)


def make(store, title, project=None, threads=()):
    """Czat z wątkami o zadanych czasach ostatniej wiadomości."""
    chat = store.create_conversation(project_id=project)["id"]
    anchor = store.add_message(chat, "user", title, created_at=time.time() - 10_000)["id"]
    made = []
    for text, ago in threads:
        made.append(store.create_conversation(project_id=project, thread_of=chat, anchor_id=anchor)["id"])
        store.add_message(made[-1], "user", text, created_at=time.time() - ago)
    return chat, made


def ident():
    return {c["title"]: c["id"] for c in h.app.store.conversations()} | {t["title"]: t["id"] for t in h.app.store.all_threads()}


def by_activity():
    return [t["id"] for t in h.app.store.all_threads() if not t["done"]]


def setup():
    h.ready("full")
    h.until(lambda: h.window("Claude"), "okno")


def first_default_is_current_project():
    alfa, beta = h.app.store.save_project({"name": "Alfa"}), h.app.store.save_project({"name": "Bardzo długa nazwa projektu Beta"})
    make(h.app.store, "czat A", alfa["id"], [("A nowszy", 300), ("A starszy", 900)])
    make(h.app.store, "czat B", beta["id"], [("B najnowszy", 100), ("B zakonczony", 200)])
    make(h.app.store, "czat C", None, [("C bez projektu", 600)])
    h.app.store.set_done(ident()["B zakonczony"], True)
    h.app.emit("lists", {})
    ids = ident()
    wait(f"document.querySelector('[data-chat=\"{ids['czat A']}\"]')", "czaty na liście")
    js(f"document.querySelector('[data-chat=\"{ids['czat A']}\"]').click()")
    h.until(lambda: rows() == [ids["A nowszy"], ids["A starszy"]], "wątki otwartego czatu w kolejności powstania")
    assert selected() == ["Bieżący projekt"] and not js("document.querySelector('.thread-row .project')")
    h.picture("zakres-projekt")


def second_all_lists_every_thread_by_activity():
    ids = ident()
    choose("all")
    h.until(lambda: len(rows()) == 5, "wszystkie wątki")
    assert rows() == [ids[n] for n in ("B najnowszy", "A nowszy", "C bez projektu", "A starszy", "B zakonczony")], "od najnowszych, zakończone w grupie"
    labels = js("[...document.querySelectorAll('.thread-list > .thread-row .project')].map(e => e.textContent)")
    assert labels == ["Bardzo długa nazwa projektu Beta", "Alfa", "Bez projektu", "Alfa"], labels
    assert selected() == ["Wszystkie"] and js("!document.querySelector('.thread-group').open")
    h.until(lambda: h.app.config["appearance.threads_scope"] == "all", "zapis wyboru")
    fits = js("[...document.querySelectorAll('.threadlist, .threadlist > .bar, .thread-list')].every(e => e.scrollWidth <= e.clientWidth + 1)")
    assert fits, "nic nie wystaje z kolumny"
    h.picture("zakres-wszystkie")


def third_threads_open_in_their_project():
    ids = ident()
    js("[...document.querySelectorAll('.sidebar .history button.row')].find(b => b.textContent.startsWith('Alfa')).click()")
    wait("document.querySelector('.sidebar .scope')?.textContent.includes('Alfa')", "widok projektu Alfa")
    for name, chat, project in (("B najnowszy", "czat B", "Bardzo długa"), ("C bez projektu", "czat C", None), ("A starszy", "czat A", None)):
        click(ids[name])
        wait(f"document.querySelector('main .messages').textContent.includes('{chat}')", chat)
        wait(f"document.querySelector('.side .messages').textContent.includes('{name}')", name)
        h.spin(.5)
        assert h.app.current == ids[chat] and js(f"document.querySelector('.side .messages').textContent.includes('{name}')"), "otwarty jest wybrany wątek, nie domyślny"
        assert selected() == ["Wszystkie"] and len(rows()) == 5
        assert js("document.querySelector('.thread-row.current').dataset.thread") == ids[name]
        if name == "B najnowszy":
            assert js("document.querySelector('.sidebar .scope').textContent").startswith(project), "widok projektu przechodzi za wątkiem"
            h.picture("zakres-inny-projekt")
        if name == "C bez projektu":
            assert not js("document.querySelector('.sidebar .scope')"), "czat bez projektu: wszystkie czaty"


def fourth_new_activity_moves_to_the_top():
    ids = ident()
    assert rows()[0] != ids["A starszy"]
    js("document.querySelector('.side .composer textarea').focus()")
    js("document.execCommand('insertText', false, 'dalej')")
    h.spin(.1)
    js("document.querySelector('.side .send').click()")
    h.until(lambda: rows()[:1] == [ids["A starszy"]], "wątek z nową wiadomością na górze")
    h.until(lambda: not h.app.engine.active(), "koniec", 20)
    h.spin(.5)
    assert rows()[:len(by_activity())] == by_activity()


def fifth_lists_follow_changes_and_modes_switch():
    ids = ident()
    alfa = next(p for p in h.app.store.projects() if p["name"] == "Alfa")
    h.app.store.save_project({"name": "Gamma"}, alfa["id"])
    h.app.emit("lists", {})
    wait("[...document.querySelectorAll('.thread-row .project')].some(e => e.textContent === 'Gamma')", "nowa nazwa projektu")
    choose("project")
    h.until(lambda: sorted(rows()) == sorted([ids["A nowszy"], ids["A starszy"]]), "znów tylko otwarty czat")
    assert selected() == ["Bieżący projekt"] and not js("document.querySelector('.thread-row .project')")
    click(ids["A nowszy"])  # dotychczasowe otwieranie
    wait("document.querySelector('.side .messages').textContent.includes('A nowszy')", "wątek z bieżącego czatu")
    assert h.app.current == ids["czat A"]
    choose("all")
    h.until(lambda: len(rows()) == 5, "z powrotem wszystkie")
    h.until(lambda: h.app.config["appearance.threads_scope"] == "all", "zapis")


def sixth_overlay_shares_the_choice():
    h.app.trigger("show")
    h.ready("overlay")
    h.until(lambda: selected("overlay") == ["Wszystkie"] and len(rows("overlay")) == 5, "nakładka z tym samym zakresem")
    assert js("[...document.querySelectorAll('.threadlist, .threadlist > .bar, .thread-list')].every(e => e.scrollWidth <= e.clientWidth + 1)", "overlay")
    h.picture("zakres-nakladka")
    h.app.windows.items["overlay"].resize(360, 600)
    wait("document.documentElement.classList.contains('threads-float')", "wąska nakładka", "overlay")
    h.picture("zakres-nakladka-waska")
    ids = ident()
    click(ids["B najnowszy"], "overlay")
    wait("document.querySelector('.side .messages')?.textContent.includes('B najnowszy') && !document.documentElement.classList.contains('with-threads')",
         "wątek otwarty, nałożona kolumna schowana", "overlay")
    assert h.app.config["appearance.threads_scope"] == "all"
    h.app.config.set("appearance.threads_open", True)


def seventh_codex_window_has_its_own_choice():
    h.until(lambda: h.app.codex.active_module, "wykrycie Codexa", 15)
    store = h.app.codex.engine.store
    make(store, "codex X", None, [("watek codexa X", 50)])
    make(store, "codex Y", None, [("watek codexa Y", 20)])
    h.app.trigger("codex")
    h.ready("codex")
    wait("document.querySelector('.thread-scope')", "przełącznik w oknie Codexa", "codex")
    assert selected("codex") == ["Bieżący projekt"]
    choose("all", "codex")
    h.until(lambda: len(rows("codex")) == 2, "wątki Codexa bez wątków Claude")
    names = js("[...document.querySelectorAll('.threadlist .thread-row .name')].map(e => e.textContent)", "codex")
    assert names == ["watek codexa Y", "watek codexa X"], names
    for name, chat in (("watek codexa X", "codex X"), ("watek codexa Y", "codex Y")):
        js(f"[...document.querySelectorAll('.thread-row')].find(r => r.textContent.includes('{name}')).click()", "codex")
        wait(f"document.querySelector('.side .messages').textContent.includes('{name}') && document.querySelector('main .messages').textContent.includes('{chat}')", name, "codex")
    h.until(lambda: h.app.config["codex.threads_scope"] == "all", "zapis")
    h.picture("zakres-codex")


def restarted_choice_is_remembered():
    assert h.app.config["appearance.threads_scope"] == "all"
    wait("document.querySelector('.thread-scope')", "kolumna")
    h.until(lambda: selected() == ["Wszystkie"] and len(rows()) == 5, "zbiorcza lista od razu po starcie")
    assert rows()[:len(by_activity())] == by_activity()
    h.picture("zakres-po-restarcie")


for name in [n for n, f in list(globals().items()) if callable(f) and getattr(f, "__module__", "") == "__main__" and n != "setup" and n not in HELPERS]:
    if name.startswith("restarted") != RESTART:
        del globals()[name]
h.run(globals())
