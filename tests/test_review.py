"""Review pracy Claude przez Codexa (atrapy obu programów): migawki zmian, zlecenie, przebieg, poprawki i ponowne review."""
from __future__ import annotations

import json
import subprocess

import pytest
from test_codex import codex, repo, until  # noqa: F401  (fixtura)
from test_core import env, picture, xdg  # noqa: F401  (fixtury)
from test_plan import plan  # noqa: F401  (fixtura)

from claude_overlay.codex import review, snapshots


@pytest.fixture
def work(plan, codex, tmp_path):  # noqa: F811
    e = codex
    e.cfg.set("tools.mode", "ask")
    service = e.start()
    e.engine.work = service.reviews
    folder = repo(tmp_path)
    project = e.store.save_project({"name": "P", "folder": str(folder), "instructions": "Zasada projektu: małe funkcje."})

    def claude(text, cid=None):
        cid = cid or e.store.create_conversation(project["id"])["id"]
        e.engine.send(cid, text, [])
        e.wait()
        reply = e.store.thread(cid)[-1]
        assert reply["status"] == "done", reply["error"]
        return cid, reply["id"]

    def view(cid):
        return service.reviews.view(cid, e.store.thread(cid))

    def finished(cid):
        return until(lambda: (items := view(cid)["items"]) and items[-1]["status"] != "running" and items[-1], "review nie skończył się", 20)

    def run(cid):
        service.reviews.start(cid, view(cid)["target"])
        return finished(cid)

    def prompt(n=-1):
        return e.calls("turn/start")[n]["params"]["input"][0]["text"]

    e.__dict__.update(folder=folder, project=project, claude=claude, view=view, finished=finished, run=run, prompt=prompt, reviews=service.reviews)
    return e


def git(folder, *args):
    return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, check=True).stdout


def untouched(folder):
    """Wszystko, co review i migawki mogłyby zmienić w repozytorium użytkownika."""
    return (git(folder, "status", "--porcelain"), git(folder, "count-objects"), git(folder, "for-each-ref"),
            (folder / ".git" / "index").read_bytes(), {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()})


def test_review_fix_and_second_review(work):
    (work.folder / "notatki.txt").write_text("prywatne zmiany sprzed zadania\n")  # nieśledzony plik użytkownika
    cid, reply = work.claude("Popraw a.txt, proszę. ZMIEN:a.txt=zepsute ZMIEN:nowy.txt=swiezy")
    state = work.view(cid)
    assert state["target"] == reply and state["tracked"] and not state["items"] and not work.calls("turn/start")

    before = untouched(work.folder)
    first = work.run(cid)
    assert untouched(work.folder) == before
    assert first["status"] == "done" and first["message_id"] == reply and not first["raw"]
    assert [f["priority"] for f in first["report"]["findings"]] == ["critical", "medium", "low"]
    assert set(first["report"]["findings"][0]) == {"priority", "title", "location", "description", "consequences", "suggestion"}
    scope = first["scope"]
    assert scope["separable"] == "full" and sorted(scope["files"]) == ["a.txt", "nowy.txt"] and scope["dirty_before"] == ["notatki.txt"]

    prompt = work.prompt()
    for part in ("Popraw a.txt, proszę.", "Zasada projektu", "+zepsute", "-stare", "+swiezy", "A nowy.txt", "M a.txt", "plan0 plan1", "Write: "):
        assert part in prompt, part
    assert "prywatne zmiany sprzed zadania" not in prompt and "już przed zadaniem: notatki.txt" in prompt

    # tylko odczyt wymuszają parametry sesji, nie treść zlecenia
    session = work.calls("thread/start")[-1]["params"]
    assert session["sandbox"] == "read-only" and session["approvalPolicy"] == "never" and session["cwd"] == str(work.folder)
    assert session["config"]["mcp_servers.cudzy.enabled"] is False and session["config"]["features.apps"] is False
    turn = work.calls("turn/start")[-1]["params"]
    assert turn["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False} and turn["approvalPolicy"] == "never"

    # raport nie wchodzi do historii, którą dostaje Claude
    assert [m["role"] for m in work.store.thread(cid)] == ["user", "assistant"]

    with pytest.raises(ValueError):
        work.reviews.fix(first["id"], [])
    work.reviews.fix(first["id"], [0, 99])
    work.wait()
    said, answer = work.store.thread(cid)[-2:]
    assert said["role"] == "user" and "Utrata danych" in said["text"] and "Brak testu" not in said["text"]
    assert "a.txt:1" in said["text"] and "skutek" in said["text"]
    assert (work.folder / "a.txt").read_text() == "NAPRAWIONE\n"
    state = work.view(cid)
    assert state["target"] == answer["id"] and state["items"][0]["sent"] == [0]

    second = work.run(cid)
    assert second["message_id"] == answer["id"] and second["report"]["findings"] == [] and second["scope"]["separable"] == "full"
    prompt = work.prompt()
    assert "+NAPRAWIONE" in prompt and "+swiezy" in prompt, "zakres to całe zadanie razem z poprawkami"
    assert "Uwagi z poprzedniego review" in prompt and "przekazana Claude" in prompt and "użytkownik nie zlecił" in prompt
    assert "Popraw a.txt, proszę." in prompt
    assert [i["id"] for i in work.view(cid)["items"]] == [first["id"], second["id"]]


def test_report_survives_restart(work):
    from claude_overlay.core.store import Store
    cid, _ = work.claude("ZMIEN:a.txt=nowe")
    done = work.run(cid)
    again = Store(work.cfg.data_dir())
    old, work.service.app.store = work.service.app.store, again
    try:
        work.reviews.recover()
        saved = work.reviews.view(cid, again.thread(cid))
        assert saved["items"][0]["report"] == done["report"] and saved["items"][0]["status"] == "done"
    finally:
        work.service.app.store = old
        again.close()


def test_cancel_and_retry(work):
    cid, reply = work.claude("ZMIEN:a.txt=nowe")
    (work.bin / "review_hold").touch()
    rid = work.reviews.start(cid, reply)
    assert work.reviews.start(cid, reply) == rid, "drugie kliknięcie nie tworzy drugiego review"
    assert work.view(cid)["target"] is None and work.service.busy()
    until(lambda: work.calls("turn/start"), "tura nie ruszyła")
    work.reviews.cancel(rid)
    assert work.finished(cid)["status"] == "cancelled"
    until(lambda: work.calls("turn/interrupt") and not work.reviews.running, "brak przerwania")
    (work.bin / "review_hold").unlink()
    assert work.run(cid)["status"] == "done"
    assert [i["status"] for i in work.view(cid)["items"]] == ["cancelled", "done"]


def test_unexpected_format_is_kept_as_is(work):
    cid, _ = work.claude("ZMIEN:a.txt=nowe")
    (work.bin / "review_raw").write_text("Wszystko wygląda dobrze {ale to nie JSON}.")
    done = work.run(cid)
    assert done["status"] == "done" and done["report"] is None and done["raw"] == "Wszystko wygląda dobrze {ale to nie JSON}."
    work.reviews.fix(done["id"], [])
    work.wait()
    assert "Wszystko wygląda dobrze" in work.store.thread(cid)[-2]["text"]


@pytest.mark.parametrize("marker,kind", [("review_die", "closed"), ("review_limit", "rate_limit")])
def test_failures_are_shown_and_can_be_retried(work, marker, kind):
    cid, _ = work.claude("ZMIEN:a.txt=nowe")
    (work.bin / marker).touch()
    failed = work.run(cid)
    assert failed["status"] == "failed" and failed["error"]["kind"] == kind and failed["error"]["message"]
    (work.bin / marker).unlink()
    assert work.run(cid)["status"] == "done"


def test_exhausted_limit_and_timeout(work):
    cid, _ = work.claude("ZMIEN:a.txt=nowe")
    work.limits(100)
    failed = work.run(cid)
    assert failed["error"]["kind"] == "rate_limit" and not work.calls("turn/start")
    work.limits(5)
    (work.bin / "review_hold").touch()
    work.cfg.set("codex.task_timeout", 60)
    original, review.asyncio.wait_for = review.asyncio.wait_for, lambda job, seconds: original(job, 1 if seconds == 60 else seconds)
    try:
        assert work.run(cid)["error"]["kind"] == "timeout"
    finally:
        review.asyncio.wait_for = original


def test_unavailable_module_and_busy_claude(work):
    cid, reply = work.claude("ZMIEN:a.txt=nowe")
    work.cfg.set("codex.enabled", False)
    with pytest.raises(ValueError):
        work.reviews.start(cid, reply)
    assert not work.view(cid)["items"]
    work.cfg.set("codex.enabled", True)
    (work.bin / "logged_out").touch()
    work.engine.submit(work.service.redetect()).result(20)
    with pytest.raises(ValueError):
        work.reviews.start(cid, reply)
    (work.bin / "logged_out").unlink()
    work.engine.submit(work.service.redetect()).result(20)
    work.engine.send(cid, "WOLNO", [])
    with pytest.raises(ValueError):
        work.reviews.start(cid, reply)
    work.engine.stop(cid)
    work.wait()


def test_app_closing_during_review(work):
    cid, _ = work.claude("ZMIEN:a.txt=nowe")
    (work.bin / "review_hold").touch()
    work.reviews.start(cid, work.view(cid)["target"])
    until(lambda: work.calls("turn/start"), "tura nie ruszyła")
    work.service.shutdown()
    item = work.view(cid)["items"][0]
    assert item["status"] == "failed" and item["error"]["kind"] == "restart"


def test_running_review_after_a_crash_can_be_retried(work):
    cid, reply = work.claude("ZMIEN:a.txt=nowe")
    work.reviews._write("INSERT INTO reviews(id,conversation_id,message_id,status,created_at) VALUES('x',?,?,'running',1)", cid, reply)
    work.reviews.recover()
    item = work.view(cid)["items"][0]
    assert item["status"] == "failed" and item["error"]["kind"] == "restart"


def test_deleting_the_chat_cancels_the_review(work):
    cid, reply = work.claude("ZMIEN:a.txt=nowe")
    (work.bin / "review_hold").touch()
    work.reviews.start(cid, reply)
    until(lambda: work.calls("turn/start"), "tura nie ruszyła")
    work.reviews.drop([cid])
    work.store.delete_conversation(cid)
    until(lambda: not work.reviews.running and work.calls("turn/interrupt"), "review dalej biegnie")
    assert not work.store._all("SELECT * FROM reviews") and not work.store._all("SELECT * FROM work_segments")


def test_thread_review_carries_the_original_request(work):
    chat, _ = work.claude("Chcę nowy eksport danych do CSV.")
    anchor = work.store.thread(chat)[-1]["id"]
    thread = work.store.create_conversation(work.project["id"], thread_of=chat, anchor_id=anchor, task=1)["id"]
    work.claude("Napisz eksport. ZMIEN:a.txt=csv", thread)
    assert work.run(thread)["status"] == "done"
    prompt = work.prompt()
    assert "Pierwotne zlecenie użytkownika (główny czat)\nChcę nowy eksport" in prompt
    assert "Zadanie zlecone do tego wątku\nNapisz eksport." in prompt


def test_answer_without_work_has_no_button(work):
    cid, _ = work.claude("Co to jest CSV?")
    assert work.view(cid)["target"] is None


def test_project_without_git(work, tmp_path):
    folder = tmp_path / "bez-gita"
    folder.mkdir()
    (folder / "a.txt").write_text("stare\n")
    (folder / "obcy.txt").write_text("cudza treść\n")
    work.store.save_project({"folder": str(folder)}, work.project["id"])
    cid, _ = work.claude("ZMIEN:a.txt=nowe ZMIEN:.env=sekret123")
    done = work.run(cid)
    assert done["scope"]["separable"] == "full" and sorted(done["scope"]["files"]) == [".env", "a.txt"]
    prompt = work.prompt()
    assert "-stare" in prompt and "+nowe" in prompt and "cudza treść" not in prompt and "+sekret123" not in prompt
    assert not (folder / ".git").exists()


def test_without_snapshot_it_says_changes_cannot_be_separated(work):
    (work.folder / "user.txt").write_text("wcześniejsza praca\n")
    work.engine.work = None  # praca sprzed tej funkcji
    cid, _ = work.claude("ZMIEN:a.txt=nowe")
    assert work.view(cid)["target"] and not work.view(cid)["tracked"]
    done = work.run(cid)
    assert done["scope"]["separable"] == "none" and done["scope"]["reason"] == "none"
    assert sorted(done["scope"]["files"]) == ["a.txt", "user.txt"]
    prompt = work.prompt()
    assert "Nie da się oddzielić" in prompt and "+nowe" in prompt and "? user.txt" in prompt and "przeczytaj je" in prompt


def test_later_edits_and_parallel_work_are_marked(work):
    cid, _ = work.claude("ZMIEN:a.txt=pierwsze")
    (work.folder / "a.txt").write_text("reczna poprawka\n")  # użytkownik między turami
    work.claude("ZMIEN:b.txt=drugie", cid)
    (work.folder / "b.txt").write_text("po pracy\n")
    scope = work.run(cid)["scope"]
    assert scope["between"] == ["a.txt"] and scope["after_work"] == ["b.txt"]


def test_stop_during_the_snapshot_leaves_nothing_open(work, monkeypatch):
    import time
    slow, real = [], snapshots.Shadow.take

    def take(self):
        slow.append(1)
        time.sleep(.4)
        return real(self)
    monkeypatch.setattr(snapshots.Shadow, "take", take)
    cid = work.store.create_conversation(work.project["id"])["id"]
    work.engine.send(cid, "ZMIEN:a.txt=nowe", [])
    until(lambda: slow, "migawka nie ruszyła")
    work.engine.stop(cid)
    work.engine.stop(cid)
    work.wait()
    assert work.store.thread(cid)[-1]["status"] == "stopped"
    assert [r["finished"] for r in work.store._all("SELECT finished FROM work_segments")] == [1]


def test_home_folder_is_never_snapshotted(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "dom"))
    (tmp_path / "dom").mkdir()
    for folder in (tmp_path / "dom", tmp_path, "/"):
        with pytest.raises(snapshots.Unavailable, match="home"):
            snapshots.root_of(str(folder))


def test_snapshot_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILES", 2)
    for name in "abc":
        (tmp_path / name).write_text(name)
    with pytest.raises(snapshots.Unavailable, match="too_big"):
        snapshots.listing(str(tmp_path))


def test_report_parser():
    item = {"priority": "dziwny", "title": "t", "location": "l", "description": "d", "consequences": "c", "suggestion": "s"}
    parsed = review.parse("Komentarz {x}\n```json\n" + json.dumps({"summary": "ok", "findings": [item]}) + "\n```")
    assert parsed["findings"][0]["priority"] == "medium" and parsed["not_checked"] == ""
    assert review.parse('{"summary": "x"}') is None and review.parse('{"summary": "x", "findings": ["a"]}') is None
