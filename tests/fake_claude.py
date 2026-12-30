#!/usr/bin/env python3
"""Atrapa Claude Code: ten sam protokół stream-json, bez sieci. Zapisuje, z czym ją uruchomiono."""
import json
import os
import subprocess
import sys
import time


def out(**d):
    print(json.dumps(d), flush=True)


here = os.path.dirname(os.path.abspath(sys.argv[0]))
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": os.environ.get("FAKE_AUTH", "claude.ai"), "subscriptionType": "pro"}))
    sys.exit()
first = json.loads(sys.stdin.readline())
tools_offered = first.get("request", {}).get("subtype") == "initialize" and "--mcp-config" in sys.argv
if tools_offered:  # z narzędziami aplikacji rozmowa zaczyna się od powitania
    out(type="control_response", response={"subtype": "success", "request_id": first["request_id"], "response": {}})
    first = json.loads(sys.stdin.readline())
if first["type"] == "control_request":  # pytanie o limity planu, bez udziału modelu
    ask = json.loads(sys.stdin.readline())
    limit = lambda kind, group, percent, resets, scope=None: {"kind": kind, "group": group, "percent": percent, "resets_at": resets, "scope": scope}
    limits = [limit("session", "session", 44, "2036-12-28T02:20:00+00:00"), limit("weekly_all", "weekly", 7, "2036-12-31T14:00:00+00:00"),
              limit("weekly_scoped", "weekly", 92, None, {"model": {"display_name": "Fable"}})]
    out(type="control_response", response={"subtype": "success", "request_id": ask["request_id"], "response": {"subscription_type": "pro",
        "rate_limits": {"limits": limits, "extra_usage": {"is_enabled": True, "used_credits": 150, "monthly_limit": 2000, "currency": "USD", "decimal_places": 2}}}})
    sys.exit()
message = first["message"]
child = subprocess.Popen(["sleep", "60"])  # potomek, który też musi zniknąć po zatrzymaniu
with open(os.path.join(here, "calls.jsonl"), "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "content": message["content"], "pids": [os.getpid(), child.pid], "cwd": os.listdir(".")}) + "\n")
last = message["content"][-1]["text"]
out(type="system", subtype="init", apiKeySource="ANTHROPIC_API_KEY" if "KLUCZ" in last else "none")
limit = {"status": "rejected" if "LIMIT" in last else "allowed", "resetsAt": 1798424400, "unifiedWindows": {"five_hour": {"utilization": .44, "resetsAt": 1798424400}, "seven_day": {"utilization": .07, "resetsAt": 1798725600}}}
blocked = os.path.join(here, "limit.json")  # test „wyczerpuje” limit plikiem i usuwa go, gdy ma się odnowić
if os.path.exists(blocked):
    with open(blocked) as f:
        spec = json.load(f)
    if spec.get("partial"):  # limit kończy się w środku pracy: po tekście i rozpoczętym działaniu
        ev = lambda **e: out(type="stream_event", event=e, parent_tool_use_id=None)
        ev(type="content_block_start", index=0, content_block={"type": "text"})
        ev(type="content_block_delta", index=0, delta={"type": "text_delta", "text": spec.get("text", "Zaczynam. ")})
        out(type="assistant", parent_tool_use_id=None, message={"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git commit"}}]})
        if spec.get("hang"):
            time.sleep(60)
    out(type="rate_limit_event", rate_limit_info={"status": "rejected", "resetsAt": spec["resets"]})
    out(type="result", is_error=True, api_error_status=429, result="limit")
elif "LIMIT" in last:
    out(type="rate_limit_event", rate_limit_info=limit)
    out(type="result", is_error=True, api_error_status=429, result="limit")
elif "LOGIN" in last:
    out(type="result", is_error=True, api_error_status=401, result="Please run /login")
elif "PADNIJ" not in last:
    ev = lambda **e: out(type="stream_event", event=e, parent_tool_use_id=None)
    ev(type="message_start", message={"model": sys.argv[sys.argv.index("--model") + 1]})
    ev(type="content_block_start", index=0, content_block={"type": "thinking"})
    ev(type="content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "Myślę."})
    ev(type="content_block_start", index=1, content_block={"type": "text"})
    if "NARZEDZIE" in last:
        call = {"command": "echo hej > plik.txt"}
        out(type="assistant", parent_tool_use_id=None, message={"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": call}]})
        out(type="control_request", request_id="r1", request={"subtype": "can_use_tool", "tool_name": "Bash", "input": call})
        answer = json.loads(sys.stdin.readline())["response"]
        assert answer["request_id"] == "r1"
        ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": answer["response"]["behavior"] + " "})
    if tools_offered and "NARZEDZIA:" in last:  # wywołania narzędzi aplikacji: NARZEDZIA:[["nazwa", {...}], ...]
        for n, (name, arguments) in enumerate(json.loads(last.split("NARZEDZIA:", 1)[1].split("\n")[0])):
            out(type="control_request", request_id=f"m{n}", request={"subtype": "mcp_message", "server_name": "codex",
                "message": {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": name, "arguments": arguments}}})
            answer = json.loads(sys.stdin.readline())["response"]["response"]["mcp_response"]["result"]
            with open(os.path.join(here, "tools.jsonl"), "a") as f:
                f.write(json.dumps(answer) + "\n")
    if "WTRAC" in last:  # przyjęcie wtrącenia w trakcie tury albo, przy "POZNO", po wyniku
        extra = json.loads(sys.stdin.readline())
        if "POZNO" in last:
            out(type="result", is_error=False, stop_reason="end_turn", usage={"output_tokens": 1})
        out(type="user", isReplay=True, uuid=extra["uuid"], message=extra["message"])
    if "DELEGUJ" in last and "zleconym" not in last:  # znaczniki pocięte na kawałki, jak w prawdziwym strumieniu
        for part in ("Zlecam dwa zadania. <wa", 'tek tytul="Pierwsze">zrob A</wat', 'ek><watek tytul="Drugie">zrob B', "</watek>"):
            ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": part})
    if "PRZEKAZ" in last:  # zlecenie z wnętrza wątku; zlecony wątek dostaje to samo i próbuje dalej
        ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": 'Oddaję dalej. <watek tytul="Dalsze">zrob C PRZEKAZ</watek>'})
    for i in range(2400 if "DLUGO" in last else 200 if "WOLNO" in last else 3):
        ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": f"plan{i} "})
        time.sleep(.05)
    if "ZAPYTAJ" in last:
        ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": "Który wariant? <cze"})
        ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": "ka/>"})
    ev(type="message_delta", delta={"stop_reason": "end_turn"})
    out(type="rate_limit_event", rate_limit_info=limit)
    out(type="result", is_error=False, stop_reason="end_turn", usage={"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 3, "service_tier": "standard"})
child.kill()
