"""Wtrącenie i FORCE na atrapach Claude i Codexa oraz na serwerze zastępczym API (które wtrąceń w trakcie nie przyjmuje).

Atrapy powtarzają zachowanie zaobserwowane na żywych programach (Claude Code 2.1.358, codex-cli 0.180.0).
"""
from __future__ import annotations

import json
import time

import pytest
from test_codex import codex, until  # noqa: F401  (fixtura)
from test_core import env, picture, xdg  # noqa: F401  (fixtury)
from test_plan import plan  # noqa: F401  (fixtura)

from agentrelay.providers.base import FORCE_NOTE

SAID = "zmien kierunek"


def states(e):
    """Kolejne stany przycisku: lista (etap, forced) z każdego zdarzenia."""
    return [[(i["stage"], i["forced"]) for i in p["items"]] for n, p in list(e.events) if n == "interject"]


def lines(plan):
    path = plan.program.parent / "stdin.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def content(line):
    return "".join(b["text"] for b in line["message"]["content"])


def running(plan, text):
    cid = plan.chat()
    plan.engine.send(cid, text, [])
    until(lambda: "zaczynam" in "".join(v["text"] for v in plan.engine.live.values()), "odpowiedź nie ruszyła")
    return cid


def reply(e, cid, store=None):
    end = time.time() + 15
    while e.active():
        assert time.time() < end, "generowanie nie skończyło się na czas"
        time.sleep(.01)
    return (store or e.store).thread(cid)[-1]


# ---- Claude w ramach planu --------------------------------------------------------
@pytest.mark.parametrize("work", ["", "POLECENIEM", "PRZYJMIJ", "POLECENIEM PRZYJMIJ"])
def test_plan_interjection_lets_the_work_continue(plan, work):
    cid = running(plan, f"STERUJ {work}")
    assert plan.engine.interject(cid, SAID)
    until(lambda: lines(plan), "wiadomość nie dotarła do programu")
    sent = lines(plan)[0]
    assert content(sent) == SAID and sent["priority"] == "next"
    if "PRZYJMIJ" in work:
        until(lambda: plan.engine.interjections(cid)[0]["stage"] == "accepted", "brak potwierdzenia przyjęcia")
    time.sleep(.2)
    assert plan.engine.interjections(cid), "samo dostarczenie nie może wyłączyć FORCE"
    (plan.program.parent / "koniec").touch()
    answer = reply(plan.engine, cid, plan.store)
    assert answer["status"] == "done" and answer["text"].count(SAID) == 1 and "po-narzedziu" in answer["text"]
    assert len(lines(plan)) == 1 and not plan.engine.interjections(cid) and states(plan)[-1] == []
    assert not plan.engine.force(cid), "po uwzględnieniu nie ma czego przerywać"


@pytest.mark.parametrize("work", ["", "POLECENIEM", "PRZYJMIJ", "POLECENIEM PRZYJMIJ", "POLKNIJ", "ZGODA"])
def test_plan_force_interrupts_and_resumes_in_the_same_process(plan, work):
    cid = running(plan, f"STERUJ {work}")
    if "ZGODA" in work:
        until(lambda: plan.engine.pending(cid), "brak pytania o zgodę")
    assert plan.engine.interject(cid, SAID)
    assert plan.engine.force(cid) and not plan.engine.force(cid), "drugie FORCE na to samo wtrącenie nic nie robi"
    answer = reply(plan.engine, cid, plan.store)
    assert answer["status"] == "done", answer["error"]
    assert answer["text"].index("zaczynam") < answer["text"].index("po-force"), "dotychczasowy postęp zostaje"
    assert answer["text"].count(SAID) == 1 and len(plan.calls()) == 1
    sent = lines(plan)
    texts = [content(x) for x in sent if x["type"] == "user"]
    assert texts.count(SAID) == 1 and all(t in (SAID, FORCE_NOTE) for t in texts)
    assert texts.count(FORCE_NOTE) == (2 if work == "POLKNIJ" else 1)
    assert [x["request"]["subtype"] for x in sent if x["type"] == "control_request"] == ["interrupt"]
    assert not plan.engine.interjections(cid) and not plan.engine.queued(cid) and not plan.engine.pending(cid)
    assert [[i for i in s] for s in states(plan) if s][-1][0][1], "do uwzględnienia przycisk był w stanie „przerywanie”"


def test_plan_two_interjections_one_force(plan):
    cid = running(plan, "STERUJ POLECENIEM")
    assert plan.engine.interject(cid, "raz") and plan.engine.interject(cid, "dwa") and plan.engine.force(cid)
    answer = reply(plan.engine, cid, plan.store)
    assert answer["text"].count("raz") == 1 and answer["text"].count("dwa") == 1 and not plan.engine.queued(cid)


def test_plan_interjection_clicked_before_the_request_is_ready(plan):
    cid = plan.chat()
    plan.engine.send(cid, "STERUJ", [])
    assert plan.engine.interject(cid, SAID) and plan.engine.force(cid)  # bez czekania na start programu
    answer = reply(plan.engine, cid, plan.store)
    assert answer["status"] == "done" and answer["text"].count(SAID) == 1 and not plan.engine.queued(cid)


def test_force_without_anything_to_force(plan):
    cid = running(plan, "STERUJ")
    assert not plan.engine.force(cid)
    (plan.program.parent / "koniec").touch()
    reply(plan.engine, cid, plan.store)
    assert not plan.engine.force(cid) and not plan.engine.interject(cid, "po wszystkim")


def test_stop_clears_the_button_and_keeps_the_message(plan):
    cid = running(plan, "STERUJ POLECENIEM")
    assert plan.engine.interject(cid, SAID)
    plan.engine.stop(cid)
    reply(plan.engine, cid, plan.store)
    assert [i["text"] for i in plan.engine.queued(cid)] == [SAID] and states(plan)[-1] == []


# ---- płatne API: nic nie przyjmie w trakcie ---------------------------------------
def api_running(env):  # noqa: F811
    cid = env.chat()
    env.engine.send(cid, "SLOW", [])
    until(lambda: env.engine.live, "odpowiedź nie ruszyła")
    return cid


def test_api_force_stops_and_sends_at_once(env):  # noqa: F811
    cid = api_running(env)
    env.engine.enqueue(cid, "z kolejki", [])
    assert env.engine.interject(cid, SAID)
    assert env.engine.interjections(cid)[0]["stage"] == "queued" and env.engine.active()
    assert env.engine.force(cid) and not env.engine.force(cid)
    until(lambda: len(env.store.thread(cid)) >= 4, "wtrącenie nie poszło od razu")
    rows = env.store.thread(cid)
    assert rows[1]["status"] == "stopped" and rows[1]["text"] and rows[2]["text"] == SAID
    env.wait(30)
    until(lambda: not env.engine.active() and not env.engine.queued(cid), "kolejka nie poszła")
    assert [m["text"] for m in env.store.thread(cid) if m["role"] == "user"] == ["SLOW", SAID, "z kolejki"]
    assert not env.engine.interjections(cid)


def test_api_unqueue_restores_the_button(env):  # noqa: F811
    cid = api_running(env)
    assert env.engine.interject(cid, SAID)
    env.engine.unqueue(cid, env.engine.queued(cid)[0]["id"])
    assert not env.engine.interjections(cid) and not env.engine.force(cid)
    env.engine.stop(cid)
    env.wait()


# ---- rozmowy Codexa ---------------------------------------------------------------
def codex_running(codex, text):  # noqa: F811
    service = codex.start()
    cid = codex.chats().create_conversation(mode="chat")["id"]
    service.engine.send(cid, text, [])
    return service.engine, cid


def steers(codex):  # noqa: F811
    return [c["params"] for c in codex.calls("turn/steer")]


@pytest.mark.parametrize("work", ["WOLNO", "POLECENIE:brama"])
def test_codex_interjection_lets_the_turn_continue(codex, work):  # noqa: F811
    engine, cid = codex_running(codex, work)
    until(lambda: codex.calls("turn/start") and engine.generating.get(cid) and codex.chats().message(engine.generating[cid])["turn_id"], "brak tury")
    assert engine.interject(cid, SAID)
    until(lambda: engine.interjections(cid) and engine.interjections(cid)[0]["stage"] == "accepted", "brak przyjęcia")
    time.sleep(.2)
    assert engine.interjections(cid), "przyjęcie przez turn/steer to jeszcze nie uwzględnienie"
    if "POLECENIE" in work:
        (codex.bin / "brama").touch()
    until(lambda: not engine.interjections(cid), "przycisk nie wrócił", 30)
    answer = reply(engine, cid, codex.chats())
    assert answer["status"] == "done" and answer["text"].count("**Wtrącenie:**") == 1
    assert len(steers(codex)) == 1 and steers(codex)[0]["clientUserMessageId"] and not codex.calls("turn/interrupt")


@pytest.mark.parametrize("work", ["WOLNO", "POLECENIE:brama", "BEZSTERU WOLNO"])
def test_codex_force_continues_in_the_same_session(codex, work):  # noqa: F811
    engine, cid = codex_running(codex, work)
    until(lambda: engine.generating.get(cid) and codex.chats().message(engine.generating[cid])["turn_id"], "brak tury")
    if "BEZSTERU" not in work:
        until(lambda: work != "WOLNO" or "codex2" in "".join(v["text"] for v in engine.live.values()), "brak tekstu")
    assert engine.interject(cid, SAID) and engine.force(cid) and not engine.force(cid)
    answer = reply(engine, cid, codex.chats())
    assert answer["status"] == "done", answer["error"]
    first, second = codex.calls("turn/start")
    assert second["params"]["threadId"] == first["params"]["threadId"] and len(codex.calls("turn/interrupt")) == 1
    prompt = "\n".join(i["text"] for i in second["params"]["input"])
    # Przyjęte przez turn/steer nie idzie drugi raz; odrzucone idzie dokładnie raz.
    assert prompt.startswith("[FORCE]") and prompt.count(SAID) == (1 if "BEZSTERU" in work else 0)
    assert answer["text"].count(SAID) >= 1 and answer["text"].count("**Wtrącenie:**") == 1
    assert answer["turn_id"] != "" and not engine.interjections(cid) and not engine.queued(cid)
    if work == "WOLNO":
        assert "codex0" in answer["text"].split("**Wtrącenie:**")[0], "tekst sprzed przerwania zostaje"


# ---- zadania Codexa (Worker) -------------------------------------------------------
def task_running(codex, tmp_path, goal):  # noqa: F811
    service = codex.start()
    task = service.tasks.create("praca", {"goal": goal, "cwd": str(tmp_path)})
    until(lambda: codex.calls("turn/start") and service.db.task(task["id"])["stage"] not in ("", "prepare"), "zadanie nie ruszyło")
    return service, task["id"]


def instruction(service, tid):
    return service.db.task(tid)["instructions"][-1]


def test_task_instruction_stays_open_until_the_model_uses_it(codex, tmp_path):  # noqa: F811
    service, tid = task_running(codex, tmp_path, "POLECENIE:brama")
    service.tasks.interject(tid, SAID)
    until(lambda: instruction(service, tid)["status"] == "sent", "nie przekazano")
    time.sleep(.3)
    assert instruction(service, tid)["status"] == "sent", "samo przekazanie nie wyłącza FORCE"
    (codex.bin / "brama").touch()
    codex.finished(tid, ("completed",))
    assert instruction(service, tid)["status"] == "seen"
    assert len(codex.calls("turn/start")) == 1 and not codex.calls("turn/interrupt") and not service.tasks.force(tid)


@pytest.mark.parametrize("goal", ["POLECENIE:brama", "WOLNO", "BEZSTERU POLECENIE:brama"])
def test_task_force(codex, tmp_path, goal):  # noqa: F811
    service, tid = task_running(codex, tmp_path, goal)
    service.tasks.interject(tid, SAID)
    assert service.tasks.force(tid) and not service.tasks.force(tid)
    done = codex.finished(tid)
    assert done["status"] == "completed", done["error"]
    first, second = codex.calls("turn/start")
    assert second["params"]["threadId"] == first["params"]["threadId"] and len(codex.calls("turn/interrupt")) == 1
    prompt = "\n".join(i["text"] for i in second["params"]["input"])
    everywhere = prompt.count(SAID) + sum(SAID in c["input"][0]["text"] for c in steers(codex) if "BEZSTERU" not in goal)
    assert prompt.startswith("[FORCE]") and everywhere == 1
    assert codex.calls("thread/backgroundTerminals/clean"), "przerwane polecenie nie może zostać przy życiu"
    assert instruction(service, tid)["status"] == "seen" and instruction(service, tid)["forced"]


def test_task_force_while_waiting_for_approval(codex, tmp_path):  # noqa: F811
    service = codex.start()
    codex.cfg.set("tasks.isolation", "shared")
    tid = service.tasks.create("praca", {"goal": "ZGODA", "cwd": str(tmp_path), "operation": "write"})["id"]
    codex.finished(tid, ("approval",))
    service.tasks.interject(tid, SAID)
    assert service.tasks.force(tid)
    assert codex.finished(tid)["status"] == "completed" and not service.tasks.asks


# ---- spóźniona odpowiedź na turn/steer -------------------------------------------
def slow_steer(codex, *extra):  # noqa: F811
    for name in ("wolny_ster", *extra):
        (codex.bin / name).touch()


def turn_running(codex, engine, cid):  # noqa: F811
    until(lambda: engine.generating.get(cid) and codex.chats().message(engine.generating[cid])["turn_id"], "brak tury")


def window_chat(codex, text):  # noqa: F811
    """Rozmowa z Codexem w głównym oknie (`CodexChat`)."""
    service = codex.start()
    engine = service.app.engine
    engine.provider_id = lambda model: "codex"
    engine.providers["codex"] = service.adapter.provider()
    cid = service.app.store.create_conversation(None)["id"]
    service.app.store.update_conversation(cid, {"model": "codex:gpt-fake"})
    engine.send(cid, text, [])
    return service, engine, cid


def start_chat(codex, where, text):  # noqa: F811
    if where == "okno-codexa":
        engine, cid = codex_running(codex, text)
        return engine, cid, codex.chats()
    service, engine, cid = window_chat(codex, text)
    return engine, cid, service.app.store


@pytest.mark.parametrize("where", ["okno-codexa", "glowne-okno"])
def test_force_does_not_wait_for_a_late_steer_reply(codex, where):  # noqa: F811
    slow_steer(codex)
    engine, cid, store = start_chat(codex, where, "POLECENIE:brama")
    until(lambda: codex.calls("turn/start"), "brak tury")
    assert engine.interject(cid, SAID)
    until(lambda: steers(codex), "nie wysłano turn/steer")
    assert engine.force(cid)
    until(lambda: codex.calls("turn/interrupt"), "FORCE czekał na odpowiedź turn/steer", 5)
    assert len(codex.calls("turn/start")) == 1, "następna tura czeka na rozliczenie wysłanej wiadomości"
    (codex.bin / "odpowiedz_ster").touch()
    answer = reply(engine, cid, store)
    assert answer["status"] == "done", answer["error"]
    first, second = codex.calls("turn/start")
    assert SAID not in "\n".join(i["text"] for i in second["params"]["input"]) and len(steers(codex)) == 1
    assert answer["text"].count("**Wtrącenie:**") == 1 and not engine.queued(cid)


@pytest.mark.parametrize("where", ["okno-codexa", "glowne-okno"])
@pytest.mark.parametrize("error", [False, True])
def test_turn_completed_before_the_steer_reply_delivers_once(codex, where, error):  # noqa: F811
    slow_steer(codex, *(["blad_steru"] if error else []))
    engine, cid, store = start_chat(codex, where, "CZEKAJ:brama")
    until(lambda: codex.calls("turn/start"), "brak tury")
    assert engine.interject(cid, SAID)
    until(lambda: steers(codex), "nie wysłano turn/steer")
    (codex.bin / "brama").touch()
    time.sleep(1)  # tura się skończyła, odpowiedź na turn/steer jeszcze nie przyszła
    assert engine.active(), "rozmowa zamknięta przed rozliczeniem wysłanej wiadomości"
    (codex.bin / "odpowiedz_ster").touch()
    answer = reply(engine, cid, store)
    until(lambda: not engine.active() and not engine.queued(cid), "rozmowa nie skończyła")
    assert answer["status"] == "done" and answer["text"].count("**Wtrącenie:**") == 1
    assert len(codex.calls("turn/start")) == 1 and len(steers(codex)) == 1, "wiadomość poszła drugi raz"
    assert [m["text"] for m in store.thread(cid) if m["role"] == "user"] == ["CZEKAJ:brama"]


@pytest.mark.parametrize("error", [False, True])
def test_task_force_does_not_wait_for_a_late_steer_reply(codex, tmp_path, error):  # noqa: F811
    slow_steer(codex, *(["blad_steru"] if error else []))
    service, tid = task_running(codex, tmp_path, "POLECENIE:brama")
    service.tasks.interject(tid, SAID)
    until(lambda: steers(codex), "nie wysłano turn/steer")
    assert service.tasks.force(tid)
    until(lambda: codex.calls("turn/interrupt"), "FORCE czekał na odpowiedź turn/steer", 5)
    (codex.bin / "odpowiedz_ster").touch()
    done = codex.finished(tid)
    assert done["status"] == "completed", done["error"]
    second = codex.calls("turn/start")[1]
    assert SAID not in "\n".join(i["text"] for i in second["params"]["input"]) and len(steers(codex)) == 1
    assert instruction(service, tid)["status"] == "seen"
