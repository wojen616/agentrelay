"""Lokalny serwer udający Messages API (SSE), razem z regułami walidacji, na których potknąłby się klient.

Zachowaniem steruje treść ostatniej wiadomości użytkownika, np. „SLOW”, „ERR429”, „LONG”.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MARKDOWN = r"""# Nagłówek

Tekst z **pogrubieniem**, `kodem` i wzorem $E = mc^2$. Cena 5$ i 10$ to nie wzór.

$$\int_0^1 x^2\,dx = \frac{1}{3}$$

| Model | Cena |
|---|---:|
| Opus | 4 |

> Cytat

1. Pierwszy
2. Drugi

```python
def hello(name: str) -> str:
    return f"Cześć, {name}!"
```

<script>window.pwned = 1</script><img src=x onerror="window.pwned=1"> ![zdalny](https://example.com/x.png)
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _json(self, status: int, body: dict, **headers):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.send_header("request-id", "req_test")
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, status: int, kind: str, message: str, **headers):
        self._json(status, {"type": "error", "error": {"type": kind, "message": message}, "request_id": "req_test"}, **headers)

    def _authorized(self) -> bool:
        return "good" in (self.headers.get("x-api-key") or self.headers.get("authorization") or "")

    def do_GET(self):
        if not self._authorized():
            return self._error(401, "authentication_error", "invalid x-api-key")
        yes, no = {"supported": True}, {"supported": False}
        effort = {"supported": True, "low": yes, "medium": yes, "high": yes, "xhigh": yes, "max": yes}
        self._json(200, {"data": [{
            "type": "model", "id": i, "display_name": n, "created_at": "2026-01-01T00:00:00Z", "max_input_tokens": 1000000, "max_tokens": 128000,
            "capabilities": {"image_input": yes, "structured_outputs": yes, "thinking": {"supported": True, "types": {"enabled": no, "adaptive": yes}}, "effort": effort,
                             "batch": yes, "citations": yes, "code_execution": yes, "pdf_input": yes, "context_management": {"supported": True}}}
            for i, n in (("claude-opus-5-6", "Claude Opus 5.6"), ("claude-test-9", "Claude Test 9"))], "has_more": False, "first_id": "a", "last_id": "b"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.server.requests.append(body)
        if not self._authorized():
            return self._error(401, "authentication_error", "invalid x-api-key")
        problem = self.validate(body)
        if problem:
            return self._error(400, "invalid_request_error", problem)
        last = next(b["text"] for b in reversed(body["messages"][-1]["content"]) if b["type"] == "text")
        if "ERR429" in last:
            return self._error(429, "rate_limit_error", "limit", retry_after="7")
        if "ERR529" in last:
            return self._error(529, "overloaded_error", "Overloaded")
        if "ERRCTX" in last:
            return self._error(400, "invalid_request_error", "prompt is too long")
        self.stream(body, last)

    @staticmethod
    def validate(body) -> str | None:
        if set(body) & {"temperature", "top_p", "top_k"}:
            return "sampling parameters are not supported"
        messages = body["messages"]
        if not messages or messages[0]["role"] != "user" or messages[-1]["role"] != "user":
            return "messages must start and end with user"
        for a, b in zip(messages, messages[1:]):
            if a["role"] == b["role"] == "assistant":
                return "consecutive assistant"
        for m in messages:
            for block in m["content"]:
                if block["type"] == "text" and not block["text"].strip():
                    return "text content blocks must be non-empty"
                extra = set(block) - {"type", "text", "source", "title", "cache_control", "thinking", "signature", "from", "to", "citations", "data"}
                if extra:
                    return f"Extra inputs are not permitted: {extra}"
                if block["type"] == "thinking" and block["signature"] != f"sig:{Handler.fingerprint(body, messages.index(m))}":
                    return "Invalid `signature` in `thinking` block. The block is bound to a different conversation."
        return None

    @staticmethod
    def fingerprint(body, upto: int) -> int:
        strip = [[{k: v for k, v in b.items() if k != "cache_control"} for b in m["content"] if b["type"] != "thinking"] for m in body["messages"][:upto]]
        return hash(json.dumps([body.get("system"), strip], sort_keys=True)) & 0xFFFFFF

    def _event(self, kind: str, **data):
        self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
        self.wfile.flush()

    def stream(self, body, last: str):
        self.send_response(200)
        for k, v in {"content-type": "text/event-stream", "request-id": "req_test", "connection": "close",
                     "anthropic-ratelimit-requests-limit": "50", "anthropic-ratelimit-requests-remaining": "49"}.items():
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        usage = {"input_tokens": 12, "output_tokens": 1, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 0}
        stop, delay = "end_turn", 0.0
        if "MARKDOWN" in last:
            text = MARKDOWN
        elif "SLOW" in last:
            text, delay = "słowo " * 400, 0.05
        elif "LONG" in last:
            text = "Akapit testowy z treścią.\n\n" * 1500
        elif "NA EKRAN" in last:
            seen = any(b["type"] == "image" for b in body["messages"][-1]["content"])
            text = "Widzę ekran." if seen and "UPARTY" not in last else "Już patrzę. <zobacz_ekran/>" if "WSTEP" in last else "<zobacz_ekran/>"
        elif "CUT" in last:
            text, stop = "To zdanie urywa się w", "max_tokens"
        elif "Kontynuuj swoją" in last:
            text = " połowie."
        else:
            images = sum(b["type"] == "image" for m in body["messages"] for b in m["content"])
            docs = sum(b["type"] == "document" for m in body["messages"] for b in m["content"])
            text = f"Odpowiedź na: {last[:80]} [obrazy={images} dokumenty={docs} wiadomości={len(body['messages'])}]"
        try:
            self._event("message_start", message={"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                                                  "stop_reason": None, "stop_sequence": None, "stop_details": None, "usage": usage})
            self._event("content_block_start", index=0, content_block={"type": "thinking", "thinking": "", "signature": ""})
            self._event("content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "Rozważam pytanie."})
            self._event("content_block_delta", index=0, delta={"type": "signature_delta", "signature": f"sig:{self.fingerprint(body, len(body['messages']))}"})
            self._event("content_block_stop", index=0)
            self._event("content_block_start", index=1, content_block={"type": "text", "text": ""})
            size = 6 if delay else 24
            for i in range(0, len(text), size):
                self._event("content_block_delta", index=1, delta={"type": "text_delta", "text": text[i:i + size]})
                time.sleep(delay)
                if "DROP" in last and i > 60:
                    return
            self._event("content_block_stop", index=1)
            self._event("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage={**usage, "output_tokens": len(text) // 4})
            self._event("message_stop")
        except (BrokenPipeError, ConnectionResetError):
            self.server.disconnects += 1


def serve() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.disconnects = [], 0
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
