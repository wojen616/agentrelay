"""Lista dostawców aplikacji. Nowy dostawca: klasa `Adapter` i `register()`; reszta aplikacji pyta tylko tę listę."""
from __future__ import annotations

from .adapter import Adapter
from .registry import EXTERNAL


class Adapters:
    def __init__(self) -> None:
        self.items: dict[str, Adapter] = {}

    def register(self, adapter: Adapter) -> Adapter:
        self.items[adapter.id] = adapter
        if adapter.id != "claude":  # Claude to dostawcy `plan` i `anthropic` z rejestru
            EXTERNAL.add(adapter.id)
        return adapter

    def __getitem__(self, pid: str) -> Adapter:
        if pid not in self.items:
            raise KeyError(f"unknown provider: {pid}")
        return self.items[pid]

    def __iter__(self):
        return iter(list(self.items.values()))

    def __contains__(self, pid: str) -> bool:
        return pid in self.items

    def for_model(self, model: str) -> Adapter | None:
        return next((a for a in self if a.owns(model)), None)

    def ready(self, capability: str = "chat") -> list[Adapter]:
        return [a for a in self if a.status().ready and getattr(a.capabilities(), capability)]

    def describe(self) -> list[dict]:
        return [a.describe() for a in self]
