#!/usr/bin/env python3
"""Atrapa Codex CLI: `--version`, `login status` i podzbiór App Server (JSON-RPC po stdio), bez sieci.

Zachowanie wybierają słowa w prompcie (WOLNO, PADNIJ, LIMIT, ZGODA, ZAPISZ:plik, PROMPT) i pliki obok programu:
`logged_out`, `limits.json`. Każde zapytanie trafia do `codex_calls.jsonl`.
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
counter = 0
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


def turn(thread, tid, params):
    text = "\n".join(i.get("text", "") for i in params["input"])
    base = {"threadId": thread, "turnId": tid}
    done = lambda status, error=None: note("turn/completed", threadId=thread, turn={"id": tid, "status": status, "error": error})
    if "PADNIJ" in text:
        os._exit(3)
    if "LIMIT" in text:
        return done("failed", {"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
    note("item/reasoning/summaryTextDelta", **base, itemId="r1", summaryIndex=0, delta="Myślę.")
    words = []
    if "ZGODA" in text:
        number = 9000 + int(tid[1:])
        answers[number] = event = [threading.Event(), None]
        send({"id": number, "method": "item/commandExecution/requestApproval", "params": {**base, "itemId": "c1", "command": "make deploy", "cwd": params["cwd"]}})
        event[0].wait(20)
        words.append(f"decyzja={(event[1] or {}).get('decision')} ")
    for name in re.findall(r"ZAPISZ:([\w./-]+)", text):
        path = os.path.join(params["cwd"], name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("zmiana Codexa\n")
        item = {"id": f"f-{name}", "type": "fileChange", "changes": [{"path": path, "diff": "+zmiana Codexa"}], "status": "completed"}
        note("item/started", **base, item={**item, "status": "inProgress"})
        note("item/completed", **base, item=item)
    words += [f"codex{i} " for i in range(300 if "WOLNO" in text else 3)]
    for word in words:
        if tid in interrupted:
            return done("interrupted")
        note("item/agentMessage/delta", **base, itemId="m1", delta=word)
        time.sleep(.05 if "WOLNO" in text else .01)
    final = "".join(words)
    if "PROMPT" in text:
        final += "\n\n```prompt\nZbuduj moduł X.\n```"
    if params.get("outputSchema"):
        final = json.dumps({"summary": "Gotowe: atrapa.", "report": final, "findings": ["jedno"], "tests": [], "errors": [], "next_steps": []}, ensure_ascii=False)
    note("thread/tokenUsage/updated", **base, tokenUsage={"last": {"totalTokens": 120, "inputTokens": 100, "outputTokens": 20},
                                                          "total": {"totalTokens": 120, "inputTokens": 100, "outputTokens": 20}, "modelContextWindow": 1000})
    note("item/completed", **base, item={"id": "m1", "type": "agentMessage", "text": final})
    done("completed")


def handle(method, params):
    global counter
    if method == "initialize":
        return {"userAgent": "fake"}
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
        return {"turnId": params["expectedTurnId"]}
    if method in ("thread/unsubscribe", "thread/revert"):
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
        send({"id": number, "result": {"turn": {"id": tid}}})
        threading.Thread(target=turn, args=(params["threadId"], tid, params), daemon=True).start()
    else:
        try:
            send({"id": number, "result": handle(method, params)})
        except KeyError as exc:
            send({"id": number, "error": {"code": -32600, "message": str(exc)}})
