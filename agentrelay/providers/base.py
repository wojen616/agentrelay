"""Neutralny interfejs dostawcy modeli. Nowy dostawca = nowa podklasa + wpis w registry."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable


# Dopisek wysyłany po przyciśnięciu FORCE. Samej treści wtrącenia nie powtarza: agent już ją ma albo dostaje ją obok, raz.
FORCE_NOTE = ("[FORCE] Użytkownik przerwał Twoje bieżące działanie, żebyś od razu uwzględnił jego wtrącenie (jest w tej rozmowie, w tej "
              "wiadomości lub tuż przed nią). Traktuj je jako instrukcję o najwyższym priorytecie. To nie jest odmowa ani koniec zadania: "
              "pracuj dalej w zmienionym kształcie i nie powtarzaj tego, co już zrobione. Przerwane działanie mogło się nie dokończyć, "
              "więc sprawdź stan, zanim je powtórzysz.")


@dataclass
class ModelInfo:
    id: str
    name: str
    context: int = 0
    max_output: int = 0
    images: bool = True
    adaptive_thinking: bool = True
    efforts: list[str] = field(default_factory=list)


@dataclass
class Turn:
    """Jedna wiadomość historii: tekst, załączniki i ewentualne surowe bloki dostawcy."""
    role: str
    text: str
    attachments: list[dict] = field(default_factory=list)
    blocks: list[dict] | None = None
    prefix_hash: str | None = None
    model: str | None = None


@dataclass
class Request:
    model: str
    turns: list[Turn]
    system: str = ""
    context_files: list[dict] = field(default_factory=list)
    max_tokens: int = 64000
    effort: str = "medium"
    show_thinking: bool = True
    fallback: bool = True
    approve: Callable[[str, dict], Awaitable[bool]] | None = None  # zgoda użytkownika na użycie narzędzia
    inbox: Any = None  # asyncio.Queue: wtrącenia (uuid, tekst) i FORCE (None, None); plan i Codex
    folder: str = ""  # folder projektu; pusty = folder roboczy z ustawień
    spawned: Callable[[int], None] | None = None  # numer uruchomionego programu (sprzątanie po awarii)
    access: str = ""  # tryb pracy (chat | read | test | write); pusty: według ustawienia `tools.mode`
    mcp: Any = None  # narzędzia aplikacji dla modelu (serwer MCP `sdk`): `name` i `handle(wiadomość)`; obsługuje je tylko plan


@dataclass
class Event:
    """type: start | text | thinking | phase | tool | limits | notice | injected | considered | final"""
    type: str
    text: str = ""
    data: dict[str, Any] = field(default_factory=dict)


class ProviderError(Exception):
    def __init__(self, kind: str, message: str, *, retryable: bool = False, request_id: str | None = None, retry_after: float | None = None, resets: float | None = None):
        super().__init__(message)
        self.info = {"kind": kind, "message": message, "retryable": retryable, "request_id": request_id, "retry_after": retry_after, "resets": resets}


class Provider(ABC):
    id: str
    name: str

    def __init__(self, setting: Callable[[str], Any], get_key: Callable[[], str | None], read_b64: Callable[[dict], str], read_text: Callable[[dict], str]):
        self.setting, self.get_key, self.read_b64, self.read_text = setting, get_key, read_b64, read_text

    @abstractmethod
    def stream(self, request: Request) -> AsyncIterator[Event]:
        """Strumieniuje odpowiedź. Anulowanie zadania asyncio musi zerwać połączenie."""

    @abstractmethod
    async def models(self) -> list[ModelInfo]: ...

    @abstractmethod
    def default_models(self) -> list[ModelInfo]: ...

    async def close(self) -> None: ...
