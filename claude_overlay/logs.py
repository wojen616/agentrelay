"""Logi diagnostyczne. Nie trafiają do nich treści rozmów ani dane uwierzytelniające."""
from __future__ import annotations

import logging
import logging.handlers
import re
import sys

from . import paths

_SECRET = re.compile(r"(sk-ant-[\w-]{4})[\w-]+|((?:x-api-key|authorization)['\"]?\s*[:=]\s*['\"]?(?:bearer\s+)?)[^\s'\",}]+", re.I)


def redact(text: str) -> str:
    return _SECRET.sub(lambda m: (m.group(1) or m.group(2)) + "***", text)


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup(verbose: bool = False) -> None:
    directory = paths.private_dir(paths.state_dir())
    fmt = _RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file = logging.handlers.RotatingFileHandler(directory / "claude-overlay.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file.setFormatter(fmt)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = [file, console]
    root.setLevel(logging.INFO)
    logging.getLogger("claude_overlay").setLevel(logging.DEBUG if verbose else logging.INFO)
    # Biblioteki HTTP na poziomie DEBUG wypisują treść żądań, więc trzymamy je wyżej.
    for name in ("anthropic", "httpx2", "httpcore2", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
