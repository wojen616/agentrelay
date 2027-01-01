"""Ile historii dostaje model. Aplikacja ma własny zapis rozmowy, więc nie musi wysyłać go w całości.

Dopóki rozmowa mieści się w budżecie, idzie bez zmian (i trafia w pamięć podręczną dostawcy). Dłuższa dostaje
skrót najstarszych tur: po jednej linii z każdej, bez załączników i bez pytania modelu o streszczenie, więc nie
kosztuje to dodatkowych tokenów. Granica przesuwa się skokami, żeby początek zapytania długo pozostawał ten sam.
"""
from __future__ import annotations

from dataclasses import replace

from ..providers.base import Turn

STEP = 8  # o tyle tur przesuwa się granica skrótu
ATTACHMENT_TOKENS = 1500  # zgrubny koszt obrazu lub dokumentu
LINE = 220


def tokens(text: str) -> int:
    return len(text) // 3 + 1


def cost(turn: Turn) -> int:
    return tokens(turn.text) + ATTACHMENT_TOKENS * len(turn.attachments)


def _line(turn: Turn) -> str:
    text = " ".join(turn.text.split())
    files = "".join(f" [załącznik: {a['name']}]" for a in turn.attachments)
    who = "Użytkownik" if turn.role == "user" else "Asystent"
    return f"- {who}: {text[:LINE]}{'…' if len(text) > LINE else ''}{files}"


def fit(turns: list[Turn], budget: int) -> tuple[list[Turn], int]:
    """(tury do wysłania, ile najstarszych zastąpił skrót). `budget` w przybliżonych tokenach."""
    if budget <= 0 or len(turns) < 3 or sum(map(cost, turns)) <= budget:
        return turns, 0
    kept, total = len(turns), 0
    while kept > 0 and total + cost(turns[kept - 1]) <= budget * .7:
        kept -= 1
        total += cost(turns[kept])
    cut = min(-(-kept // STEP) * STEP, len(turns) - 1)  # w górę do pełnego skoku; ostatnia tura zawsze zostaje
    while cut < len(turns) - 1 and turns[cut].role != "user":
        cut += 1
    if cut <= 0:
        return turns, 0
    lines = [_line(t) for t in turns[:cut] if t.text.strip() or t.attachments]
    limit, used, shown = int(budget * .15), 0, []
    for line in reversed(lines):  # przy ciasnocie ważniejsze są nowsze
        used += tokens(line)
        if used > limit:
            break
        shown.append(line)
    omitted = len(lines) - len(shown)
    digest = "\n".join(([f"(pominięto {omitted} najstarszych wiadomości)"] if omitted else []) + shown[::-1])
    first = replace(turns[cut], text=f"[Skrót wcześniejszej części tej rozmowy; pełny zapis jest w aplikacji]\n{digest}\n\n{turns[cut].text}",
                    blocks=None, prefix_hash=None)
    return [first, *turns[cut + 1:]], cut
