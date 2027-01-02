"""Pełna zgoda na zadanie Codexa i instrukcje w trakcie pracy Workera, na atrapie CLI."""
from __future__ import annotations


import pytest
from test_codex import codex, repo, until  # noqa: F401  (fixtura)
from agentrelay.codex import isolation
from test_core import env, picture, xdg  # noqa: F401  (fixtury)



def start_task(codex, goal, cwd, operation="write", conversation=None, **spec):  # noqa: F811
    if not isolation.repo_of(str(cwd)):  # prośby o wyjście z piaskownicy zdarzają się tylko przy zapisie
        codex.cfg.set("tasks.isolation", "shared")
    return codex.service.tasks.create("zadanie", {"goal": goal, "cwd": str(cwd), "operation": operation, **spec},
                                      conversation_id=conversation)["id"]


def asking(codex, tid):  # noqa: F811
    return until(lambda: codex.service.tasks.asks.get(tid), "brak pytania o zgodę")[0]


def report(codex, tid):  # noqa: F811
    task = codex.finished(tid)
    assert task["status"] == "completed", task["error"]
    return task["result"]["report"]


def turns(codex):  # noqa: F811
    return [c["params"] for c in codex.calls("turn/start")]


def statuses(codex, tid):  # noqa: F811
    return [i["status"] for i in codex.service.db.task(tid)["instructions"]]


ALLOWED = ['item/commandExecution/requestApproval={"decision":"accept"}', 'item/fileChange/requestApproval={"decision":"accept"}',
           'item/permissions/requestApproval={"permissions":{"network":{"enabled":true}},"scope":"turn"}',
           'mcpServer/elicitation/request={"_meta":null,"action":"accept","content":{}}',
           'item/tool/requestUserInput={"answers":{"mcp_tool_call_approval_1":{"answers":["Allow"]}}}',
           'execCommandApproval={"decision":"approved"}', 'applyPatchApproval={"decision":"approved"}']


# ---- pełna zgoda ----------------------------------------------------------------
def test_one_full_consent_covers_every_kind_of_request(codex, tmp_path):  # noqa: F811
    codex.start()
    tid = start_task(codex, "ZGODY", tmp_path)
    first = asking(codex, tid)
    assert first["tool"] == "codex_command"
    codex.service.tasks.approve(tid, everything=True, ask=first["id"])
    said = report(codex, tid)
    for expected in ALLOWED:
        assert expected in said
    assert "acceptForSession" not in said and tid in codex.service.tasks.full
    assert len([n for n in codex.notes if "zgodę" in n]) == 1  # jedno pytanie, jedno powiadomienie


def test_single_consent_asks_again_and_reject_refuses(codex, tmp_path):  # noqa: F811
    codex.start()
    tid = start_task(codex, "ZGODY", tmp_path)
    seen = []
    for kind in ("codex_command", "codex_files", "codex_permissions", "codex_mcp", "codex_mcp", "codex_command", "codex_files"):
        ask = until(lambda: (e := codex.service.tasks.asks.get(tid)) and e[0]["id"] not in seen and e[0], "kolejne pytanie")
        assert ask["tool"] == kind
        seen.append(ask["id"])
        codex.service.tasks.reject(tid, ask=ask["id"])
        codex.service.tasks.approve(tid, ask=ask["id"])  # spóźnione drugie kliknięcie niczego nie zatwierdza
    said = report(codex, tid)
    assert said.count('"decision":"decline"') == 2 and '"permissions":{}' in said and '"action":"decline"' in said
    assert said.count('"decision":"denied"') == 2 and "accept\"" not in said and not codex.service.tasks.full


def test_consent_belongs_to_one_task_and_can_be_revoked(codex, tmp_path):  # noqa: F811
    service = codex.start()
    codex.cfg.set("tasks.workers", 3)
    one = start_task(codex, "BEZSTERU CZEKAJ:dalej", tmp_path, description="1", files=["a"])
    service.tasks.allow_all(one)
    other = start_task(codex, "ZGODA", tmp_path, description="2", files=["b"])
    wanted = asking(codex, other)  # zgoda pierwszego nie obejmuje drugiego
    assert not service.tasks.asks.get(one)
    service.tasks.reject(other, ask=wanted["id"])
    assert "decyzja=decline" in report(codex, other)
    service.tasks.revoke(one)
    service.tasks.interject(one, "ZGODA")  # prośba po cofnięciu zgody
    (codex.bin / "dalej").write_text("")
    ask = asking(codex, one)
    service.tasks.approve(one, ask=ask["id"])
    assert "decyzja=accept" in report(codex, one)
    third = start_task(codex, "ZGODA", tmp_path, description="3")
    wanted = asking(codex, third)  # nowe zlecenie zaczyna bez zgody
    service.tasks.reject(third, ask=wanted["id"])
    codex.finished(third)


def test_parallel_requests_of_one_task_do_not_hang(codex, tmp_path):  # noqa: F811
    service = codex.start()
    tid = start_task(codex, "ROWNOLEGLE", tmp_path)
    ask = asking(codex, tid)
    service.tasks.approve(tid, everything=True, ask=ask["id"])
    assert report(codex, tid).count("rownolegle=accept") == 2
    tid = start_task(codex, "ROWNOLEGLE", tmp_path, description="2")
    first = asking(codex, tid)
    service.tasks.approve(tid, ask=first["id"])
    second = until(lambda: (e := service.tasks.asks.get(tid)) and e[0]["id"] != first["id"] and e[0], "drugie pytanie")
    service.tasks.reject(tid, ask=second["id"])
    said = report(codex, tid)
    assert "rownolegle=accept" in said and "rownolegle=decline" in said


def test_consent_given_before_start_and_dropped_on_retry(codex, tmp_path):  # noqa: F811
    service = codex.start()
    codex.cfg.set("tasks.autonomy", "manual")
    codex.cfg.set("tasks.isolation", "shared")
    task = service.tasks.create("a", {"goal": "ZGODA", "cwd": str(tmp_path), "operation": "write"}, "claude")
    assert task["status"] == "approval"
    service.tasks.approve(task["id"], everything=True)
    assert "decyzja=accept" in report(codex, task["id"])
    service.db.update_task(task["id"], status="failed")
    service.tasks.retry(task["id"])
    asking(codex, task["id"])
    assert task["id"] not in service.tasks.full
    service.tasks.cancel(task["id"])
    codex.finished(task["id"], ("cancelled",))
    assert not service.tasks.asks


def test_integration_follows_the_task_consent(codex, tmp_path, monkeypatch):  # noqa: F811
    service = codex.start()
    cid = codex.chat()
    folder = repo(tmp_path)
    asked, grants = [], []

    async def ask(tool, detail, always=None):
        asked.append(tool)
        grants.append(always)
        always()
        return True
    bridge = service.claude_tools(cid, ask)
    run = lambda name, **args: codex.engine.submit(bridge.call(name, args)).result(10)
    tid = start_task(codex, "ZAPISZ:nowy.txt", folder, "write", conversation=cid)
    codex.finished(tid)
    assert not run("codex_integrate_task", task_id=tid)["isError"]
    assert asked == ["codex_integrate"] and tid in service.tasks.full
    other = start_task(codex, "ZAPISZ:drugi.txt", folder, "write", conversation=cid)
    codex.finished(other)
    assert other not in service.tasks.full
    service.tasks.allow_all(other)
    assert not run("codex_integrate_task", task_id=other)["isError"] and len(asked) == 1
    assert (folder / "nowy.txt").exists() and (folder / "drugi.txt").exists()


def test_always_on_a_codex_prompt_does_not_trust_claude_tools(codex):  # noqa: F811
    engine = codex.engine
    granted = []
    future = engine.submit(engine._ask("rozmowa", "m", "codex_integrate", "x", lambda: granted.append(1)))
    ask = until(lambda: engine.pending("rozmowa"), "pytanie")
    engine.answer("rozmowa", ask["id"], "always")
    assert future.result(5) is True and granted == [1] and "rozmowa" not in engine.trusted and not engine.grants


# ---- instrukcje w trakcie pracy --------------------------------------------------
def test_instructions_steer_the_running_turn(codex, tmp_path):  # noqa: F811
    service = codex.start()
    tid = start_task(codex, "CZEKAJ:dalej", tmp_path)
    until(lambda: codex.calls("turn/start"), "tura")
    service.tasks.interject(tid, "pierwsza")
    service.tasks.interject(tid, "druga")
    until(lambda: statuses(codex, tid) == ["sent", "sent"], "przekazane")
    assert service.db.task(tid)["status"] == "running"
    (codex.bin / "dalej").write_text("")
    said = report(codex, tid)
    assert "ster=pierwsza" in said and "ster=druga" in said
    assert len(turns(codex)) == 1 and len(codex.calls("thread/start")) == 1 and not codex.calls("turn/interrupt")


def test_refused_instruction_continues_the_same_session(codex, tmp_path):  # noqa: F811
    service = codex.start()
    folder = repo(tmp_path)
    tid = start_task(codex, "BEZSTERU ZAPISZ:a.md CZEKAJ:dalej", folder, "write")
    until(lambda: codex.calls("turn/start"), "tura")
    service.tasks.interject(tid, "dopisz ZAPISZ:b.md")
    until(lambda: codex.calls("turn/steer"), "próba sterowania")
    assert statuses(codex, tid) == ["waiting"]
    (codex.bin / "dalej").write_text("")
    task = codex.finished(tid)
    assert task["status"] == "completed" and statuses(codex, tid) == ["seen"]
    assert task["result"]["files_changed"] == ["a.md", "b.md"] and task["integration"] == "pending"  # postęp został
    assert len(turns(codex)) == 2 and len(codex.calls("thread/start")) == 1
    assert turns(codex)[0]["threadId"] == turns(codex)[1]["threadId"] and "dopisz" in turns(codex)[1]["input"][0]["text"]
    assert turns(codex)[1]["outputSchema"]


def test_instruction_during_approval_and_at_the_very_end(codex, tmp_path, monkeypatch):  # noqa: F811
    service = codex.start()
    tid = start_task(codex, "ZGODA", tmp_path)
    ask = asking(codex, tid)
    service.tasks.interject(tid, "w trakcie pytania")
    service.tasks.approve(tid, ask=ask["id"])
    assert "ster=w trakcie pytania" in report(codex, tid)

    # Instrukcja przychodzi po ostatniej turze, w trakcie zbierania wyniku.
    collect, late = service.tasks._collect, []

    def slow(task_id, state, hidden):
        if not late:
            late.append(service.tasks.interject(task_id, "na sam koniec"))
        return collect(task_id, state, hidden)
    monkeypatch.setattr(service.tasks, "_collect", slow)
    before = len(turns(codex))
    tid = start_task(codex, "krótkie", tmp_path)
    codex.finished(tid)
    assert statuses(codex, tid) == ["seen"] and len(turns(codex)) == before + 2
    with pytest.raises(ValueError, match="nie przekazano"):
        service.tasks.interject(tid, "za późno")


def test_instructions_wait_for_start_and_are_marked_when_stopped(codex, tmp_path):  # noqa: F811
    service = codex.start()
    service.tasks.pause(True)
    tid = start_task(codex, "krótkie", tmp_path)
    service.tasks.interject(tid, "od początku")
    assert statuses(codex, tid) == ["waiting"]
    service.tasks.pause(False)
    codex.finished(tid)
    assert statuses(codex, tid) == ["seen"] and "od początku" in turns(codex)[0]["input"][1]["text"]

    tid = start_task(codex, "BEZSTERU CZEKAJ:nigdy", tmp_path)
    until(lambda: len(codex.calls("turn/start")) == 2, "tura")
    service.tasks.interject(tid, "nie zdąży")
    service.tasks.cancel(tid)
    codex.finished(tid, ("cancelled",))
    assert statuses(codex, tid) == ["dropped"]
    with pytest.raises(ValueError):
        service.tasks.interject(tid, "po zatrzymaniu")


def test_parallel_tasks_keep_their_own_instructions_and_consent(codex, tmp_path):  # noqa: F811
    service = codex.start()
    codex.cfg.set("tasks.workers", 3)
    ids = [start_task(codex, f"CZEKAJ:wszystkie ZGODA {n}", tmp_path, description=str(n), files=[f"cz{n}"]) for n in range(3)]
    wanted = [asking(codex, tid)["id"] for tid in ids]
    service.tasks.approve(ids[0], everything=True, ask=wanted[0])
    service.tasks.approve(ids[1], ask=wanted[1])
    service.tasks.reject(ids[2], ask=wanted[2])
    for n, tid in enumerate(ids):
        service.tasks.interject(tid, f"dla-{n}")
    until(lambda: all(statuses(codex, t) == ["sent"] for t in ids), "przekazane")
    (codex.bin / "wszystkie").write_text("")
    said = [report(codex, t) for t in ids]
    assert set(service.tasks.full) == {ids[0]}
    for n, text in enumerate(said):
        assert f"ster=dla-{n}" in text and text.count("ster=") == 1
    assert "decyzja=accept" in said[0] and "decyzja=decline" in said[2]


def test_restart_marks_unsent_instructions(codex, tmp_path):  # noqa: F811
    service = codex.start()
    tid = start_task(codex, "BEZSTERU CZEKAJ:nigdy", tmp_path)
    until(lambda: codex.calls("turn/start"), "tura")
    service.tasks.interject(tid, "x")
    service.db.recover()
    assert statuses(codex, tid) == ["dropped"]
    service.tasks.cancel(tid)
    codex.finished(tid, ("cancelled", "failed"))
