"""Wiadomość wysłana w trakcie generowania promptu: przerwanie i nowa, kompletna generacja (atrapa Codexa)."""
from __future__ import annotations

import pytest
from test_codex import codex, until  # noqa: F401  (fixtury)
from test_core import env, picture, xdg  # noqa: F401

from claude_overlay.codex import prompts
from claude_overlay.codex.engine import FOLLOWUP_NOTE


class Run:
    def __init__(self, codex, mode="workshop", first="BLOK zrób prompt", cid=None, files=()):
        self.codex = codex
        if not codex.service.active_module:
            codex.start()
        self.engine = codex.service.engine
        self.cid = cid or codex.chats().create_conversation(mode=mode)["id"]
        self.engine.send(self.cid, first, list(files))

    def gate(self, turn, *stages):
        for stage in stages:
            (self.codex.bin / f"blok{turn}-{stage}").write_text("")

    def rows(self):
        return self.codex.chats().thread(self.cid)

    def text(self):
        """Treść, którą widzą okna: baza bywa w trakcie strumienia o sekundę starsza."""
        row = self.rows()[-1]
        return self.engine.live.get(row["id"], row)["text"]

    def shows(self, part):
        until(lambda: self.rows()[-1]["role"] == "assistant" and part in self.text(), f"nie ma „{part}” w: {self.text()!r}")

    def turns(self, n):
        until(lambda: len(self.codex.calls("turn/start")) == n, f"{len(self.codex.calls('turn/start'))} tur zamiast {n}")

    def finish(self, turn):
        self.gate(turn, 0, 1, 2, 3, 4)
        until(lambda: self.cid not in self.engine.active(), "odpowiedź się nie skończyła")
        return self.rows()

    def input(self, n=-1):
        return "\n".join(i.get("text", "") for i in self.codex.calls("turn/start")[n]["params"]["input"])

    def check(self, turn, *remarks):
        """Jedna, kompletna wersja promptu z ostatniej tury i ze wszystkimi uwagami; wiadomości osobno."""
        rows = self.rows()
        everything = [b["text"] for m in rows if m["role"] == "assistant" for b in prompts.blocks(m["text"])]
        assert everything == [f"POCZĄTEK {turn}\nUwagi: {' '.join(remarks)}\nKONIEC"]
        assert [m["role"] for m in rows][-1] == "assistant" and rows[-1]["status"] == "done"
        assert sum(m["role"] == "assistant" for m in rows) == 1
        assert not any("UWAGA" in m["text"].replace("Uwagi: " + " ".join(remarks), "") for m in rows if m["role"] == "assistant")
        assert "STARE" not in "".join(m["text"] for m in rows) and "Wtrącenie" not in "".join(m["text"] for m in rows)


@pytest.mark.parametrize("mode", ["workshop", "chat"])
@pytest.mark.parametrize("send", ["interject", "enqueue"])
@pytest.mark.parametrize("stages,marker", [((0,), "```prompt"), ((0, 1), "POCZĄTEK"), ((0, 1, 2, 3), "Komentarz")],
                         ids=["początek", "środek", "koniec"])
def test_message_during_the_block_restarts_from_scratch(codex, mode, send, stages, marker):  # noqa: F811
    run = Run(codex, mode)
    run.gate(1, *stages)
    run.shows(marker)
    complete = bool(prompts.blocks(run.text()))  # blok domknięty przed wiadomością zostaje jako osobna wersja
    if send == "interject":
        assert run.engine.interject(run.cid, "UWAGA-1")
    else:
        assert run.engine.enqueue(run.cid, "UWAGA-1", [])
    run.turns(2)
    run.finish(2)
    if not complete:
        run.check(2, "UWAGA-1")
        assert [(m["role"], m["text"]) for m in run.rows()][:2] == [("user", "BLOK zrób prompt"), ("user", "UWAGA-1")]
    else:
        first, old, said, new = run.rows()
        assert old["stop_reason"] == "superseded" and old["text"].endswith("```") and "Komentarz" not in old["text"]
        assert said["text"] == "UWAGA-1" and prompts.last(new["text"]) == "POCZĄTEK 2\nUwagi: UWAGA-1\nKONIEC"
    assert codex.calls("turn/interrupt") and not codex.calls("turn/steer") and not run.engine.queued(run.cid)
    assert FOLLOWUP_NOTE in run.input() and "BLOK zrób prompt" in run.input()


def test_workshop_restarts_before_the_block_appears(codex):  # noqa: F811
    run = Run(codex)
    run.turns(1)
    assert run.engine.interject(run.cid, "UWAGA-1")
    run.turns(2)
    run.finish(2)
    run.check(2, "UWAGA-1")


@pytest.mark.parametrize("send", ["interject", "enqueue"])
def test_chat_message_sent_just_before_the_block_restarts_when_it_opens(codex, send):  # noqa: F811
    run = Run(codex, "chat")
    run.turns(1)
    until(lambda: run.rows()[-1]["turn_id"], "tura nie ruszyła")
    getattr(run.engine, send)(run.cid, "UWAGA-1", *([[]] if send == "enqueue" else []))
    assert len(codex.calls("turn/start")) == 1  # jeszcze zwykła rozmowa
    run.gate(1, 0)
    run.turns(2)
    run.finish(2)
    run.check(2, "UWAGA-1")
    assert not run.engine.queued(run.cid)


def test_quick_messages_and_a_second_restart_keep_every_remark(codex):  # noqa: F811
    run = Run(codex)
    run.gate(1, 0, 1)
    run.shows("POCZĄTEK")
    for n in (1, 2, 3):
        assert run.engine.interject(run.cid, f"UWAGA-{n}")
    run.turns(2)
    run.gate(2, 0, 1)
    run.shows("POCZĄTEK 2")
    run.engine.enqueue(run.cid, "UWAGA-4", [])
    run.turns(3)
    run.finish(3)
    run.check(3, "UWAGA-1", "UWAGA-2", "UWAGA-3", "UWAGA-4")
    assert [m["text"] for m in run.rows()[:-1]] == ["BLOK zrób prompt", "UWAGA-1", "UWAGA-2", "UWAGA-3", "UWAGA-4"]


def test_late_events_of_the_old_turn_are_ignored(codex):  # noqa: F811
    run = Run(codex, first="BLOK SPOZNIONE zrób prompt")
    run.gate(1, 0, 1)
    run.shows("POCZĄTEK")
    old = run.rows()[-1]["id"]
    run.engine.interject(run.cid, "UWAGA-1")
    run.turns(2)
    run.finish(2)
    run.check(2, "UWAGA-1")
    with pytest.raises(KeyError):
        codex.chats().message(old)
    assert codex.chats().conversation(run.cid)["prompt"] == "POCZĄTEK 2\nUwagi: UWAGA-1\nKONIEC"
    assert [v["text"] for v in codex.service.db.prompts(run.cid) if v["text"]] == [codex.chats().conversation(run.cid)["prompt"]]


def test_earlier_session_is_forked_so_codex_forgets_the_broken_turn(codex):  # noqa: F811
    run = Run(codex, first="cześć")
    until(lambda: run.cid not in run.engine.active(), "pierwsza odpowiedź")
    earlier = run.rows()[-1]
    run.engine.send(run.cid, "BLOK zrób prompt", [])
    run.gate(1, 0, 1)
    run.shows("POCZĄTEK")
    run.engine.interject(run.cid, "UWAGA-1")
    run.turns(3)
    run.finish(2)
    fork = codex.calls("thread/fork")
    assert [c["params"]["lastTurnId"] for c in fork] == [earlier["turn_id"]]
    assert "BLOK zrób prompt" in run.input() and "UWAGA-1" in run.input()
    assert run.rows()[:2][1]["text"] == earlier["text"]  # ukończona odpowiedź bez zmian


def test_screenshot_of_the_interrupted_request_is_sent_again(codex):  # noqa: F811
    codex.start()
    shot = codex.media.add_image(picture(), "a.png")
    run = Run(codex, files=[shot["id"]])
    run.gate(1, 0, 1)
    run.shows("POCZĄTEK")
    run.engine.enqueue(run.cid, "UWAGA-1", [])
    run.turns(2)
    assert [i["type"] for i in codex.calls("turn/start")[-1]["params"]["input"]].count("localImage") == 1
    run.finish(2)


def test_stop_while_restarting_keeps_the_message_in_the_queue(codex):  # noqa: F811
    run = Run(codex)
    run.gate(1, 0, 1)
    run.shows("POCZĄTEK")

    def both():  # w jednym obiegu pętli, więc przerwanie na pewno jeszcze trwa
        run.engine.interject(run.cid, "UWAGA-1")
        run.engine.stop(run.cid)
    run.engine.loop.call_soon_threadsafe(both)
    until(lambda: run.cid not in run.engine.active(), "nie zatrzymano")
    assert [i["text"] for i in run.engine.queued(run.cid)] == ["UWAGA-1"] and len(codex.calls("turn/start")) == 1


def test_ordinary_chat_still_steers_and_queues(codex):  # noqa: F811
    run = Run(codex, "chat", "CZEKAJ:dalej opowiedz coś")
    until(lambda: run.rows()[-1]["turn_id"], "tura nie ruszyła")
    assert run.engine.interject(run.cid, "dopisek")
    until(lambda: codex.calls("turn/steer"), "brak turn/steer")
    assert not run.engine.enqueue(run.cid, "potem", [])
    assert [i["text"] for i in run.engine.queued(run.cid)] == ["potem"]
    (codex.bin / "dalej").write_text("")
    until(lambda: run.cid not in run.engine.active() and not run.engine.queued(run.cid), "rozmowa nie skończyła się")
    assert len(codex.calls("turn/start")) == 2 and not codex.calls("turn/interrupt")
    assert "Wtrącenie:** dopisek" in run.rows()[1]["text"]
