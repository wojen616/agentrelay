"""Gotowe zlecenia w odpowiedziach Codexa: bloki kodu z językiem `prompt`. Jedyne miejsce, które je rozpoznaje.

Zwykły parser Markdown kończy blok na pierwszym wewnętrznym płocie tej samej długości, więc prompt z kodem w środku
by się rozpadł. Tu płot z językiem otwiera w prompcie blok wewnętrzny, a o płocie bez języka decyduje jego otoczenie.
"""
from __future__ import annotations

import re

FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*(.*?)[ \t]*$")


def _fence(line: str):
    """(wcięcie, płot, język) albo None."""
    found = FENCE.match(line)
    if not found or (found[2][0] == "`" and "`" in found[3]):
        return None
    words = found[3].split()
    return len(found[1]), found[2], words[0].lower() if words else ""


def _closes(line: str, marks: str) -> bool:
    found = _fence(line)
    return bool(found and not found[2] and found[1][0] == marks[0] and len(found[1]) >= len(marks))


def _opens_inner(lines: list[str], at: int, marks: str) -> bool:
    """Płot bez języka i nie krótszy niż zewnętrzny: otwiera blok wewnętrzny czy zamyka prompt?

    Otwiera, gdy przed nim jest pusta linia albo dwukropek, zaraz po nim treść, a do następnego promptu zostają jeszcze
    co najmniej dwa takie płoty (jeden na zamknięcie bloku wewnętrznego, jeden na zamknięcie promptu).
    """
    before = lines[at - 1].rstrip()
    if (before and not before.endswith(":")) or at + 1 >= len(lines) or not lines[at + 1].strip():
        return False
    left = 0
    for line in lines[at + 1:]:
        found = _fence(line)
        if found and found[2] == "prompt":
            break
        left += _closes(line, marks)
    return left >= 2


def _end_of_prompt(lines: list[str], start: int, marks: str) -> int | None:
    """Numer linii zamykającej prompt; None, gdy blok nie jest domknięty."""
    inner = ""
    for at in range(start, len(lines)):
        found = _fence(lines[at])
        if not found:
            continue
        if inner:
            if _closes(lines[at], inner):
                inner = ""
        elif found[1][0] != marks[0] or len(found[1]) < len(marks):
            if len(found[1]) >= 3 and (found[2] or found[1][0] != marks[0]):
                inner = found[1]
        elif found[2]:
            inner = found[1]
        elif len(marks) == 3 and len(found[1]) == 3 and _opens_inner(lines, at, marks):
            inner = found[1]
        else:
            return at
    return None


def blocks(text: str) -> list[dict]:
    """Domknięte bloki `prompt` po kolei: `from` i `to` to numery linii płotów, `text` to sama zawartość."""
    lines = text.split("\n")
    out, at, other = [], 0, ""
    while at < len(lines):
        found = _fence(lines[at])
        if other:  # inny blok kodu: ```prompt w środku jest tylko przykładem
            if _closes(lines[at], other):
                other = ""
        elif found and found[2] == "prompt":
            end = _end_of_prompt(lines, at + 1, found[1])
            if end is None:
                break
            indent = found[0]
            body = [line[min(indent, len(line) - len(line.lstrip(" "))):] for line in lines[at + 1:end]]
            content = "\n".join(body).strip("\n")
            if content.strip():
                out.append({"from": at, "to": end, "text": content})
            at = end
        elif found:
            other = found[1]
        at += 1
    return out


def opened(text: str) -> bool:
    """Czy treść ma już początek bloku `prompt`, domkniętego albo nie."""
    other = ""
    for line in text.split("\n"):
        found = _fence(line)
        if other:
            if _closes(line, other):
                other = ""
        elif found and found[2] == "prompt":
            return True
        elif found:
            other = found[1]
    return False


def last(text: str) -> str:
    found = blocks(text)
    return found[-1]["text"].strip() if found else ""
