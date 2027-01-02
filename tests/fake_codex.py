#!/usr/bin/env python3
"""Atrapa Codex CLI: `--version`, `login status` i podzbiór App Server (JSON-RPC po stdio), bez sieci.

Zachowanie wybierają słowa w prompcie (WOLNO, PADNIJ, LIMIT, ZGODA, ZAPISZ:plik, PROMPT, ZAGNIEZDZONY) i pliki obok programu:
`logged_out`, `limits.json`. Dla zgód i instrukcji: ZGODY (po kolei każdy rodzaj prośby), ROWNOLEGLE (dwie prośby naraz),
NOTATKA (znacznik pamięci na końcu), CZEKAJ:plik (tura trwa, aż pojawi się plik obok programu), BLOK (blok prompt po kawałku: przed etapem 0, 1, 2 i 3 czeka na plik
`blok<nr tury>-<etap>`), SPOZNIONE (po przerwaniu tura mimo to dosyła fragmenty i kończy się sukcesem), BEZSTERU (turn/steer jest odrzucane).
Plik `wolny_ster`: turn/steer działa od razu, ale odpowiedź czeka na plik `odpowiedz_ster`; z plikiem `blad_steru` jest nią błąd. Każde zapytanie trafia do `codex_calls.jsonl`.
"""
import json
import os
import re
import sys
import threading
import time

here = os.path.dirname(os.path.abspath(sys.argv[0]))
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.180.0")
    sys.exit()
if args == ["login", "status"]:
    out_of = os.path.exists(os.path.join(here, "logged_out"))
    print("Not logged in" if out_of else "Logged in using ChatGPT", file=sys.stderr)
    sys.exit(1 if out_of else 0)
if args == ["app-server", "--help"]:
    print("Usage: codex app-server [--stdio]")
    sys.exit()
assert args == ["app-server"], args

lock = threading.Lock()
answers: dict = {}  # odpowiedzi klienta na nasze prośby
interrupted: set = set()
steered: dict = {}  # tury w toku → instrukcje przyjęte przez turn/steer
closed_to_steer: set = set()
asked = 9000
counter = 0
block_turns = 0
threads: dict = {}


def send(data):
    with lock:
        print(json.dumps(data), flush=True)


def note(method, **params):
    send({"method": method, "params": params})


def limits():
    path = os.path.join(here, "limits.json")
    spec = json.load(open(path)) if os.path.exists(path) else {"primary": 12, "secondary": 3}
    window = lambda used, minutes: {"usedPercent": used, "windowDurationMins": minutes, "resetsAt": int(time.time()) + minutes * 60}
    snapshot = {"limitId": "codex", "planType": "plus", "primary": window(spec["primary"], 300), "secondary": window(spec["secondary"], 10080),
                "credits": {"hasCredits": False, "unlimited": False, "balance": "0"}}
    return {"rateLimits": snapshot, "ordinaryUsageAllowed": spec["primary"] < 100}


def ask(method, params):
    """Prośba serwera; zwraca (numer, czekanie na odpowiedź)."""
    global asked
    with lock:
        asked += 1
        number = asked
    answers[number] = event = [threading.Event(), None]
    send({"id": number, "method": method, "params": params})

    def reply():
        event[0].wait(20)
        return json.dumps(event[1], sort_keys=True, separators=(",", ":"))
    return reply


def approvals(base, cwd):
    common = {**base, "itemId": "x1", "startedAtMs": 0}
    requests = [
        ("item/commandExecution/requestApproval", {**common, "command": "make deploy", "cwd": cwd}),
        ("item/fileChange/requestApproval", {**common, "grantRoot": "/poza"}),
        ("item/permissions/requestApproval", {**common, "cwd": cwd, "permissions": {"network": {"enabled": True}, "fileSystem": None}}),
        ("mcpServer/elicitation/request", {**base, "serverName": "narzedzia", "mode": "form", "message": "Uruchomić?",
                                           "requestedSchema": {"type": "object", "properties": {}}}),
        ("item/tool/requestUserInput", {**common, "questions": [{"id": "mcp_tool_call_approval_1", "header": "MCP", "question": "Zezwolić?"}]}),
        ("execCommandApproval", {"conversationId": base["threadId"], "callId": "c", "command": ["rm", "x"], "cwd": cwd}),
        ("applyPatchApproval", {"conversationId": base["threadId"], "callId": "p", "fileChanges": {"/poza/a": {}}}),
    ]
    return "".join(f"{method}={ask(method, params)()} " for method, params in requests)


def block_turn(thread, tid, params, text):
    """Odpowiedź z blokiem prompt w etapach: wstęp, początek bloku, środek, zamknięcie, komentarz."""
    global block_turns
    with lock:
        block_turns += 1
        number = block_turns
    base = {"threadId": thread, "turnId": tid}
    remarks = " ".join(dict.fromkeys(re.findall(r"UWAGA-\d+", text)))
    said = ""

    def gate(stage):
        path = os.path.join(here, f"blok{number}-{stage}")
        for _ in range(1500):
            if tid in interrupted or os.path.exists(path):
                break
            time.sleep(.02)
        return tid not in interrupted

    def emit(part):
        nonlocal said
        said += part
        note("item/agentMessage/delta", **base, itemId="m1", delta=part)

    for stage, parts in enumerate((["Wstęp.\n\n``", "`prom", "pt\n"], [f"POCZĄTEK {number}\n"], [f"Uwagi: {remarks}\n"], ["KONIEC\n```\n\nKomentarz."])):
        if not gate(stage):
            break
        for part in parts:
            emit(part)
            time.sleep(.01)
    else:
        if not gate(4):
            return finish(thread, tid, text, said)
        note("item/completed", **base, item={"id": "m1", "type": "agentMessage", "text": said})
        return note("turn/completed", threadId=thread, turn={"id": tid, "status": "completed", "error": None})
    finish(thread, tid, text, said)


def finish(thread, tid, text, said):
    base = {"threadId": thread, "turnId": tid}
    status = "interrupted"
    if "SPOZNIONE" in text:
        time.sleep(.05)
        for _ in range(3):
            note("item/agentMessage/delta", **base, itemId="m1", delta="STARE ")
        note("item/completed", **base, item={"id": "m1", "type": "agentMessage", "text": said + "STARE CAŁOŚĆ"})
        status = "completed"
    note("turn/completed", threadId=thread, turn={"id": tid, "status": status, "error": None})


def review_turn(thread, tid, text):
    """Raport review. Pliki obok programu: `review_raw` (odpowiedź spoza formatu), `review_hold` (trwa, dopóki plik istnieje),
    `review_die` (proces pada), `review_limit`. Bez `review_raw` uwagi znikają, gdy diff zawiera „NAPRAWIONE”."""
    base = {"threadId": thread, "turnId": tid}
    has = lambda name: os.path.exists(os.path.join(here, name))
    done = lambda status, error=None: note("turn/completed", threadId=thread, turn={"id": tid, "status": status, "error": error})
    if has("review_die"):
        os._exit(3)
    if has("review_limit"):
        return done("failed", {"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
    while has("review_hold"):
        if tid in interrupted:
            return done("interrupted")
        time.sleep(.02)
    finding = lambda priority, title: {"priority": priority, "title": title, "location": "a.txt:1", "description": f"opis <b>{title}</b>",
                                       "consequences": "skutek",
                                       "suggestion": "ZMIEN:a.txt=NAPRAWIONE" if priority == "critical" else "poprawka"}
    found = [] if "+NAPRAWIONE" in text else [finding("low", "Drobiazg"), finding("critical", "Utrata danych"), finding("medium", "Brak testu")]
    final = open(os.path.join(here, "review_raw")).read() if has("review_raw") else json.dumps(
        {"summary": "Werdykt: do poprawy." if found else "Werdykt: poprawione.", "findings": found, "not_checked": ""}, ensure_ascii=False)
    note("item/completed", **base, item={"id": "m1", "type": "agentMessage", "text": final})
    done("completed")


def turn(thread, tid, params):
    text = "\n".join(i.get("text", "") for i in params["input"])
    base = {"threadId": thread, "turnId": tid}
    done = lambda status, error=None: note("turn/completed", threadId=thread, turn={"id": tid, "status": status, "error": error})
    # Z plikiem `tylko_zlecenie` słowa sterujące liczą się z bieżącego zlecenia, nie z zapisu rozmowy i pamięci.
    orders = text
    if os.path.exists(os.path.join(here, "tylko_zlecenie")):
        orders = re.sub(r"<pamiec_watku.*?</pamiec_watku>|Dotychczasowa rozmowa.*?Bieżąca wiadomość:|## Kontekst od zlecającego.*?(?=\n## |\nZakończ wynikiem)",
                        "", text, flags=re.DOTALL)
    if "PADNIJ" in orders:
        os._exit(3)
    if "LIMIT" in orders:
        return done("failed", {"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
    note("item/reasoning/summaryTextDelta", **base, itemId="r1", summaryIndex=0, delta="Myślę.")
    if "BLOK" in orders:
        return block_turn(thread, tid, params, text)
    begin = lambda name: note("item/started", **base, item={"id": name, "type": "agentMessage", "text": ""})
    words = []
    command = lambda name: ask("item/commandExecution/requestApproval", {**base, "itemId": name, "command": name, "cwd": params["cwd"]})
    if "ZGODA" in orders:
        words.append(f"decyzja={json.loads(command('make deploy')()).get('decision')} ")
    if "ZGODY" in orders:
        words.append(approvals(base, params["cwd"]))
    if "ROWNOLEGLE" in orders:
        for reply in [command("pierwsze"), command("drugie")]:
            words.append(f"rownolegle={json.loads(reply()).get('decision')} ")
    for name in re.findall(r"POLECENIE:([\w.-]+)", orders):  # długie polecenie: trwa, aż pojawi się plik albo przerwanie
        run = {"id": "cmd", "type": "commandExecution", "command": "sleep 99", "status": "inProgress"}
        note("item/started", **base, item=run)
        for _ in range(600):
            if tid in interrupted or os.path.exists(os.path.join(here, name)):
                break
            time.sleep(.02)
        if tid in interrupted:
            return done("interrupted")
        note("item/completed", **base, item={**run, "status": "completed", "exitCode": 0})
    for name in re.findall(r"CZEKAJ:([\w.-]+)", orders):
        for _ in range(600):
            if tid in interrupted or os.path.exists(os.path.join(here, name)):
                break
            time.sleep(.02)
    for name in re.findall(r"ZAPISZ:([\w./-]+)", orders):
        path = os.path.join(params["cwd"], name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("zmiana Codexa\n")
        item = {"id": f"f-{name}", "type": "fileChange", "changes": [{"path": path, "diff": "+zmiana Codexa"}], "status": "completed"}
        note("item/started", **base, item={**item, "status": "inProgress"})
        note("item/completed", **base, item=item)
    begin("m1")
    words += [f"codex{i} " for i in range(300 if "WOLNO" in orders else 3)]
    for word in words:
        if tid in interrupted:
            return done("interrupted")
        note("item/agentMessage/delta", **base, itemId="m1", delta=word)
        time.sleep(.05 if "WOLNO" in orders else .01)
    closed_to_steer.add(tid)
    if steered.get(tid):
        begin("m2")  # następne zapytanie do modelu: ma już wtrącenia w historii
    words += [f"ster={line} " for line in steered.get(tid, [])]
    for line in steered.get(tid, []):
        note("item/agentMessage/delta", **base, itemId="m1", delta=f"ster={line} ")
    final = "".join(words)
    # Atrapa rozpoznania intencji: znacznik tylko wtedy, gdy rozmowa dostała instrukcję trybu Chat.
    if "tryb_worker" in (threads.get(thread, {}).get("developerInstructions") or "") and "pokomituj" in text.split("Bieżąca wiadomość:")[-1]:
        final += '\n\n<tryb_worker operacja="write"/>'
    if "PROMPT" in text:
        final += "\n\n```prompt\nZbuduj moduł X.\n```"
    # Atrapa zlecenia: znacznik pisze sam „konsultant”, nie ma go w wiadomości użytkownika.
    if found := re.search(r"ZLEC: ([^\n]+)", text.split("Bieżąca wiadomość:")[-1]):
        final += f'\n\n<watek tytul="Liczenie">{found[1]}</watek>'
    if "NOTATKA" in text:
        final += '\n\n<pamiec>[{"id":"bez-ikon","typ":"decyzja","stan":"odrzucono","opis":"Bez ikon na liście"}]</pamiec>'
    if "ZAGNIEZDZONY" in text:
        final += "\n\nWstęp.\n\n```prompt\nUruchom:\n\n```bash\nmake test\n```\n\nPopraw błędy.\n```\n\nKomentarz po bloku."
    if "not_checked" in ((params.get("outputSchema") or {}).get("properties") or {}):  # code review
        return review_turn(thread, tid, text)
    if params.get("outputSchema"):
        final = json.dumps({"summary": "Gotowe: atrapa.", "report": final, "findings": ["jedno"], "tests": [], "errors": [], "next_steps": [],
                            "outcome": "success", "question": "", "artifacts": []}, ensure_ascii=False)
    note("thread/tokenUsage/updated", **base, tokenUsage={"last": {"totalTokens": 120, "inputTokens": 100, "outputTokens": 20},
                                                          "total": {"totalTokens": 120, "inputTokens": 100, "outputTokens": 20}, "modelContextWindow": 1000})
    note("item/completed", **base, item={"id": "m1", "type": "agentMessage", "text": final})
    done("completed")


def handle(method, params):
    global counter
    if method == "initialize":
        return {"userAgent": "fake"}
    if method == "config/read":
        return {"config": {"mcp_servers": {"cudzy": {"command": "x"}}}}
    if method == "model/list":
        model = lambda name, default: {"model": name, "displayName": name.upper(), "isDefault": default, "inputModalities": ["text", "image"],
                                       "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}], "defaultReasoningEffort": "low"}
        return {"data": [model("gpt-fake", True), model("gpt-fake-mini", False)]}
    if method == "account/read":
        return {"account": {"type": "chatgpt", "planType": "plus", "email": "ktos@example.com"}}
    if method == "account/rateLimits/read":
        return limits()
    if method == "thread/start":
        counter += 1
        thread = f"th-{os.getpid()}-{counter}"
        threads[thread] = params
        return {"thread": {"id": thread}}
    if method == "thread/resume":
        if not params["threadId"].startswith(("th-", "cli-")):
            raise KeyError("no rollout found")
        threads[params["threadId"]] = params
        return {"thread": {"id": params["threadId"]}}
    if method == "thread/fork":
        if not params["threadId"].startswith(("th-", "cli-")):
            raise KeyError("no rollout found")
        counter += 1
        thread = f"th-{os.getpid()}-{counter}"
        threads[thread] = params
        return {"thread": {"id": thread}}
    if method == "turn/steer":
        tid = params["expectedTurnId"]
        if tid not in steered or tid in closed_to_steer:
            raise KeyError("no active turn to steer")
        said = params["input"][0]["text"].split("\n\n", 1)[-1]
        steered[tid].append(said)
        note("item/started", threadId=params["threadId"], turnId=tid,  # Codex od razu zapisuje ją w historii tury
             item={"id": f"um-{said}", "type": "userMessage", "clientId": params.get("clientUserMessageId"), "content": params["input"]})
        return {"turnId": tid}
    if method in ("thread/unsubscribe", "thread/revert", "thread/backgroundTerminals/clean"):
        return {}
    if method == "thread/list":
        return {"data": [{"id": "cli-1", "name": "Sesja z terminala", "cwd": "/tmp", "updatedAt": 1798000000, "ephemeral": False}]}
    if method == "thread/read":
        return {"thread": {"id": params["threadId"], "name": "Sesja z terminala", "cwd": "/tmp"}}
    if method == "thread/turns/list":
        return {"data": [{"id": "old1", "startedAt": 1798000000, "completedAt": 1798000001, "items": [
            {"type": "userMessage", "content": [{"type": "text", "text": "Pytanie z CLI"}]}, {"type": "agentMessage", "text": "Odpowiedź z CLI"}]}]}
    if method == "turn/interrupt":
        interrupted.add(params["turnId"])
        return {}
    raise KeyError(method)


def late(reply):
    for _ in range(1500):
        if os.path.exists(os.path.join(here, "odpowiedz_ster")):
            break
        time.sleep(.02)
    if os.path.exists(os.path.join(here, "blad_steru")):
        reply = {"id": reply["id"], "error": {"code": -32600, "message": "spóźniony błąd"}}
    send(reply)


for line in sys.stdin:
    data = json.loads(line)
    method, params, number = data.get("method"), data.get("params") or {}, data.get("id")
    with open(os.path.join(here, "codex_calls.jsonl"), "a") as f:
        f.write(json.dumps({**data, "env": sorted(os.environ) if method == "initialize" else None}) + "\n")
    if method is None:
        if number in answers:
            answers[number][1] = data.get("result")
            answers[number][0].set()
    elif number is None:
        continue
    elif method == "turn/start":
        counter += 1
        tid = f"u{counter}"
        if "BEZSTERU" not in "".join(i.get("text", "") for i in params["input"]):
            steered[tid] = []
        send({"id": number, "result": {"turn": {"id": tid}}})
        threading.Thread(target=turn, args=(params["threadId"], tid, params), daemon=True).start()
    else:
        try:
            reply = {"id": number, "result": handle(method, params)}
        except KeyError as exc:
            reply = {"id": number, "error": {"code": -32600, "message": str(exc)}}
        if method == "turn/steer" and os.path.exists(os.path.join(here, "wolny_ster")):
            threading.Thread(target=late, args=(reply,), daemon=True).start()
        else:
            send(reply)
