"""Oficjalne Anthropic API przez oficjalne SDK."""
from __future__ import annotations

import hashlib
import json
import logging
import traceback
from contextlib import aclosing
from typing import Any, AsyncIterator

import anthropic

from .base import Event, ModelInfo, Provider, ProviderError, Request

log = logging.getLogger(__name__)

ALL_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Modele, dla których API przyjmuje serwerowe `fallbacks` przy odmowie klasyfikatora.
FALLBACK_MODELS = {"claude-fable-5-1", "claude-fable-5-2", "claude-opus-5", "claude-opus-5-5", "claude-opus-5-6", "claude-sonnet-5-5", "claude-sonnet-5-6"}
MAX_REQUEST_B64 = 120 * 1024 * 1024  # limit API: 128 MB na żądanie

# Lista startowa, zanim aplikacja pobierze aktualną z /v1/models.
DEFAULTS = [
    ModelInfo("claude-opus-5-6", "Claude Opus 5.6", 1_000_000, 128_000, efforts=ALL_EFFORTS),
    ModelInfo("claude-sonnet-5-6", "Claude Sonnet 5.6", 1_000_000, 128_000, efforts=ALL_EFFORTS),
    ModelInfo("claude-haiku-5-5", "Claude Haiku 5.5", 1_000_000, 128_000, efforts=ALL_EFFORTS),
    ModelInfo("claude-fable-5-2", "Claude Fable 5.2", 1_000_000, 128_000, efforts=ALL_EFFORTS),
    ModelInfo("claude-opus-5-5", "Claude Opus 5.5", 1_000_000, 128_000, efforts=ALL_EFFORTS),
]
THINKING = ("thinking", "redacted_thinking")


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def replay_blocks(blocks: list[dict], keep_thinking: bool, keep_fallback: bool) -> list[dict]:
    """Przygotowuje zapisane bloki do ponownego wysłania.

    Bloki myślenia sprzed ostatniego przełączenia modelu (`fallback`) API każe pominąć,
    a sam znacznik zostawić w miejscu.
    """
    last = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    out = []
    for i, block in enumerate(blocks):
        kind = block.get("type")
        if kind == "text":
            if block.get("text"):
                out.append({"type": "text", "text": block["text"]})
        elif kind in THINKING:
            if keep_thinking and i > last:
                out.append(block)
        elif kind == "fallback" and keep_fallback:
            out.append(block)
    return out


class AnthropicProvider(Provider):
    id = "anthropic"
    name = "Anthropic"

    def __init__(self, *args: Any):
        super().__init__(*args)
        self._client: anthropic.AsyncAnthropic | None = None
        self._signature: tuple | None = None
        self._info = {m.id: m for m in DEFAULTS}

    # ---- klient --------------------------------------------------------------
    def client(self) -> anthropic.AsyncAnthropic:
        key = self.get_key()
        signature = (key, self.setting("claude.base_url"), self.setting("claude.timeout"), self.setting("claude.retries"))
        if self._client is None or signature != self._signature:
            options: dict[str, Any] = {
                "timeout": anthropic.Timeout(float(self.setting("claude.timeout")), connect=15.0),
                "max_retries": int(self.setting("claude.retries")),
            }
            if key:
                options["api_key"] = key
            if self.setting("claude.base_url"):
                options["base_url"] = self.setting("claude.base_url")
            # Bez klucza SDK samo szuka ANTHROPIC_API_KEY albo profilu `ant auth login`.
            self._client = anthropic.AsyncAnthropic(**options)
            self._signature = signature
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.close()
            self._client = None

    # ---- modele --------------------------------------------------------------
    def default_models(self) -> list[ModelInfo]:
        return list(DEFAULTS)

    async def models(self) -> list[ModelInfo]:
        try:
            result = []
            async for m in self.client().models.list():
                caps = m.capabilities
                supported = lambda node: bool(node and getattr(node, "supported", False))
                adaptive, images, efforts = True, True, list(ALL_EFFORTS)
                if caps:
                    images = supported(caps.image_input)
                    types = getattr(caps.thinking, "types", None)
                    adaptive = supported(getattr(types, "adaptive", None))
                    efforts = [e for e in ALL_EFFORTS if supported(getattr(caps.effort, e, None))] if supported(caps.effort) else []
                result.append(ModelInfo(m.id, m.display_name or m.id, m.max_input_tokens or 0, m.max_tokens or 0, images, adaptive, efforts))
        except Exception as exc:
            raise self.translate(exc) from exc
        self._info.update({m.id: m for m in result})
        return result

    # ---- budowanie żądania ---------------------------------------------------
    def _file_block(self, a: dict) -> dict:
        if a["kind"] == "image":
            return {"type": "image", "source": {"type": "base64", "media_type": a["mime"], "data": self.read_b64(a)}}
        if a["kind"] == "pdf":
            return {"type": "document", "title": a["name"], "source": {"type": "base64", "media_type": "application/pdf", "data": self.read_b64(a)}}
        return {"type": "document", "title": a["name"], "source": {"type": "text", "media_type": "text/plain", "data": self.read_text(a)}}

    def _user_content(self, text: str, attachments: list[dict]) -> list[dict]:
        content: list[dict] = []
        images = [a for a in attachments if a["kind"] == "image"]
        for a in attachments:
            if a["kind"] == "image" and len(images) > 1:
                content.append({"type": "text", "text": f"Obraz {images.index(a) + 1} ({a['name']}):"})
            content.append(self._file_block(a))
        if text.strip() or not content:
            content.append({"type": "text", "text": text or "."})
        return content

    def build(self, req: Request, allow_thinking: bool = True) -> tuple[dict, str]:
        """Zwraca (parametry żądania, skrót prefiksu).

        Blok myślenia jest ważny tylko w niezmienionej rozmowie, która go wytworzyła.
        Dla każdej odpowiedzi pamiętamy skrót wszystkiego, co ją poprzedzało; gdy instrukcje
        lub historia się zmieniły, odsyłamy sam tekst zamiast ryzykować błąd 400.
        """
        info = self._info.get(req.model)
        use_fallback = req.fallback and req.model in FALLBACK_MODELS
        # Skróty liczymy z odwołań (sha), nie z danych base64 — szybko i stabilnie.
        light = lambda text, atts: [text, [[a["sha"], a["name"], a["kind"]] for a in atts]]
        running = [req.system, light("", req.context_files)]
        intact = allow_thinking
        for turn in req.turns:
            if turn.role == "assistant":
                if any(b.get("type") in THINKING for b in turn.blocks or []) and turn.prefix_hash != digest(running):
                    intact = False
                running.append(["assistant", turn.text])
            else:
                running.append(["user", *light(turn.text, turn.attachments)])
        prefix = digest(running)

        messages: list[dict] = []
        for turn in req.turns:
            if turn.role == "user":
                content = self._user_content(turn.text, turn.attachments)
            else:
                content = replay_blocks(turn.blocks, intact, use_fallback) if turn.blocks else []
                if not any(b["type"] == "text" for b in content):
                    content = [{"type": "text", "text": turn.text}] if turn.text.strip() else []
                if not content:
                    continue
            if messages and messages[-1]["role"] == turn.role:
                messages[-1]["content"] += content
            else:
                messages.append({"role": turn.role, "content": content})
        if req.context_files and messages:
            files = [self._file_block(a) for a in req.context_files]
            files[-1]["cache_control"] = {"type": "ephemeral"}
            messages[0]["content"] = files + messages[0]["content"]

        params: dict[str, Any] = {
            "model": req.model, "messages": messages,
            "max_tokens": min(req.max_tokens, info.max_output or req.max_tokens) if info else req.max_tokens,
            "cache_control": {"type": "ephemeral"},
        }
        if req.system.strip():
            params["system"] = req.system
        if info is None or info.adaptive_thinking:
            params["thinking"] = {"type": "adaptive", "display": "summarized" if req.show_thinking else "omitted"}
        efforts = info.efforts if info else ALL_EFFORTS
        if req.effort in efforts:
            params["output_config"] = {"effort": req.effort}
        if use_fallback:
            params["fallbacks"] = "default"
            params["betas"] = [FALLBACK_BETA]
        return params, prefix

    # ---- strumień ------------------------------------------------------------
    async def stream(self, request: Request) -> AsyncIterator[Event]:
        params, prefix = self.build(request)
        size = sum(len(b.get("source", {}).get("data", "")) for m in params["messages"] for b in m["content"])
        if size > MAX_REQUEST_B64:
            raise ProviderError("too_large", "Załączniki w tej rozmowie przekraczają limit 128 MB na żądanie. Usuń część plików lub rozpocznij nową rozmowę.")
        has_thinking = any(b.get("type") in THINKING for m in params["messages"] for b in m["content"])
        try:
            try:
                async with aclosing(self._attempt(params, prefix)) as events:  # przerwanie w pół słowa musi od razu zamknąć połączenie
                    async for event in events:
                        yield event
            except anthropic.BadRequestError:
                # Jedyna sytuacja, w której sami ponawiamy: API mogło odrzucić stare bloki myślenia
                # (np. po zmianie klucza na inną organizację). Błąd 400 przychodzi przed treścią.
                if not has_thinking:
                    raise
                params, prefix = self.build(request, allow_thinking=False)
                async with aclosing(self._attempt(params, prefix)) as events:
                    async for event in events:
                        yield event
        except ProviderError:
            raise
        except Exception as exc:
            raise self.translate(exc) from exc

    async def _attempt(self, params: dict, prefix: str) -> AsyncIterator[Event]:
        async with self.client().beta.messages.stream(**params) as stream:
            headers = stream.response.headers
            limits = {k.removeprefix("anthropic-ratelimit-"): v for k, v in headers.items() if k.startswith("anthropic-ratelimit-")}
            yield Event("start", data={"limits": limits, "request_id": headers.get("request-id"), "prefix_hash": prefix})
            async for event in stream:
                if event.type == "content_block_start":
                    kind = event.content_block.type
                    if kind == "fallback":
                        yield Event("notice", "Model odmówił odpowiedzi ze względów bezpieczeństwa; kontynuuje model zastępczy.")
                    elif kind in ("text", *THINKING):
                        yield Event("phase", "thinking" if kind in THINKING else "text")
                elif event.type == "content_block_delta":
                    if event.delta.type == "text_delta":
                        yield Event("text", event.delta.text)
                    elif event.delta.type == "thinking_delta" and event.delta.thinking:
                        yield Event("thinking", event.delta.thinking)
            final = await stream.get_final_message()
        if final.stop_reason is None:  # serwer zamknął połączenie przed końcem odpowiedzi
            raise ProviderError("network", "Połączenie z API zostało przerwane w trakcie odpowiedzi.", retryable=True, request_id=headers.get("request-id"))
        blocks = [b.model_dump(mode="json", by_alias=True, exclude_unset=True, exclude={"parsed_output"}, warnings=False) for b in final.content]
        details = final.stop_details.model_dump(mode="json") if final.stop_details else None
        yield Event("final", data={"blocks": blocks, "stop_reason": final.stop_reason, "stop_details": details, "model": final.model,
                                   "usage": final.usage.model_dump(mode="json", exclude_none=True)})

    # ---- błędy ---------------------------------------------------------------
    @staticmethod
    def translate(exc: Exception) -> ProviderError:
        if isinstance(exc, ProviderError):
            return exc
        rid = getattr(exc, "request_id", None)
        detail = ""
        body = getattr(exc, "body", None)
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            detail = str(body["error"].get("message") or "")
        E = ProviderError
        if isinstance(exc, anthropic.APITimeoutError):
            return E("timeout", "Przekroczono czas oczekiwania na odpowiedź API.", retryable=True)
        if isinstance(exc, anthropic.APIConnectionError):
            return E("network", "Brak połączenia z API Anthropic. Sprawdź internet i spróbuj ponownie.", retryable=True)
        if isinstance(exc, anthropic.AuthenticationError):
            return E("auth", "Klucz API jest niepoprawny lub został cofnięty. Sprawdź go w Ustawieniach → Claude.", request_id=rid)
        if isinstance(exc, anthropic.PermissionDeniedError):
            return E("permission", f"Klucz nie ma uprawnień do tej operacji. {detail}".strip(), request_id=rid)
        if isinstance(exc, anthropic.NotFoundError):
            return E("model", "Ten model nie istnieje lub nie jest dostępny dla Twojej organizacji. Wybierz inny.", request_id=rid)
        if isinstance(exc, anthropic.RateLimitError):
            try:
                after = float(exc.response.headers.get("retry-after", ""))
            except ValueError:
                after = None
            wait = f" Spróbuj ponownie za {int(after)} s." if after else " Odczekaj chwilę i spróbuj ponownie."
            return E("rate_limit", f"Osiągnięto limit API.{wait} {detail}".strip(), retryable=True, request_id=rid, retry_after=after)
        if isinstance(exc, anthropic.APIStatusError):
            status = exc.status_code
            if status == 402:
                return E("billing", "Problem z płatnością lub brak środków na koncie API. Sprawdź Billing w Claude Console.", request_id=rid)
            if status == 413:
                return E("too_large", "Żądanie jest zbyt duże. Usuń część załączników lub zacznij nową rozmowę.", request_id=rid)
            if status == 529:
                return E("overloaded", "API jest chwilowo przeciążone. Spróbuj ponownie za chwilę.", retryable=True, request_id=rid)
            if status >= 500:
                return E("server", f"Błąd po stronie API ({status}). Spróbuj ponownie.", retryable=True, request_id=rid)
            return E("request", f"API odrzuciło żądanie ({status}). {detail}".strip(), request_id=rid)
        if type(exc).__name__ == "CredentialsError" or isinstance(exc, (anthropic.AnthropicError, TypeError)) and "authentication" in str(exc).lower():
            return E("no_key", "Brak klucza API. Dodaj go w Ustawieniach → Claude.")
        # Bez treści wyjątku: komunikaty walidacji potrafią cytować rozmowę.
        log.error("Nieoczekiwany błąd dostawcy: %s\n%s", type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__)))
        return E("unknown", f"Nieoczekiwany błąd ({type(exc).__name__}).", retryable=True)
