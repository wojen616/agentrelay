from __future__ import annotations

from .anthropic_provider import AnthropicProvider
from .base import Provider
from .claude_code import ClaudeCodeProvider

PROVIDERS: dict[str, type[Provider]] = {AnthropicProvider.id: AnthropicProvider, ClaudeCodeProvider.id: ClaudeCodeProvider}


# Dostawcy, których obiekt `Provider` dostarcza adapter (np. Codex), a nie ten rejestr.
EXTERNAL: set[str] = {"codex"}


def provider_for(model: str) -> str:
    """Modele innych dostawców zapisujemy jako `dostawca:model`; bez prefiksu to Anthropic."""
    prefix, sep, _ = model.partition(":")
    return prefix if sep and (prefix in PROVIDERS or prefix in EXTERNAL) else AnthropicProvider.id
