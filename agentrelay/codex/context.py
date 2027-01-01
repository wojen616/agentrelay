"""Kontekst przekazywany Codexowi: tylko to, czego wymaga zadanie, i zawsze do wglądu przed wysłaniem.

Historii rozmów nie przesyłamy automatycznie. Plików nie wklejamy: Codex czyta je sam w katalogu zadania.
"""
from __future__ import annotations

import re

KINDS = {"analyze": "Analiza", "review": "Code review", "consult": "Konsultacja", "plan": "Planowanie",
         "implement": "Implementacja", "test": "Testy", "docs": "Dokumentacja", "debug": "Analiza błędu"}
FIELDS = (("goal", "Cel"), ("description", "Opis"), ("context", "Kontekst od zlecającego"), ("constraints", "Ograniczenia"),
          ("criteria", "Kryteria ukończenia"), ("output", "Oczekiwany format wyniku"))
ACCESS = {"read": "Tylko odczyt: nie zmieniaj plików.",
          "test": "Możesz uruchamiać testy i polecenia w katalogu roboczym. Nie zmieniaj kodu źródłowego.",
          "write": "Możesz zmieniać pliki wyłącznie w katalogu roboczym. Nie commituj i nie wypychaj zmian."}
LIMIT = 12_000  # znaków na jedną sekcję kontekstu projektu
# Znacznik, którym model w Chat proponuje przejście do Workera (czyta go web/js/workerOffer.js).
WORKER_MARK = re.compile(r'\n?[ \t]*<tryb_worker(?:\s+operacja="(?:read|test|write)")?\s*/>\s*$')


def clip(text: str, limit: int = LIMIT) -> str:
    return text if len(text) <= limit else text[:limit] + "\n[…obcięte]"


def tail(text: str, limit: int = LIMIT) -> str:
    """Przy rozmowie liczy się jej koniec, więc obcinamy początek."""
    return text if len(text) <= limit else "[…obcięte]\n" + text[-limit:]


def build(title: str, spec: dict, project: dict | None, reports: list[tuple[str, str]], policy: str, isolated: bool = False,
          inputs: list[tuple[str, str]] = ()) -> str:
    """Pełna treść, którą dostaje wykonawca. `policy`: minimal (samo zlecenie) albo project (także instrukcje projektu
    i wcześniejsze wyniki `reports`). `inputs`: wyniki zadań, na które to zadanie czekało; idą zawsze i w całości."""
    operation = spec.get("operation", "read")
    parts = [f"# Zadanie: {title}", f"Rodzaj: {KINDS.get(spec.get('kind', ''), 'Zadanie')}. {ACCESS[operation]}"]
    if isolated:
        parts.append("Pracujesz w osobnym drzewie roboczym Git z ostatniego commita. Niezatwierdzonych zmian użytkownika tu nie ma.")
    if spec.get("inherited") or spec.get("seeded"):
        parts.append("Drzewo robocze zawiera już zmiany z wcześniejszych zadań tej rozmowy: rozwijaj je, nie zaczynaj od nowa.")
    for key, label in FIELDS:
        if value := str(spec.get(key) or "").strip():
            parts.append(f"## {label}\n{value}")
    if files := spec.get("files"):
        parts.append("## Zakres plików\nPracuj tylko w tych ścieżkach (względem katalogu repozytorium):\n" + "\n".join(f"- {f}" for f in files))
    if names := spec.get("attachment_names"):
        parts.append("## Załączniki od użytkownika\nDołączone do tego zlecenia:\n" + "\n".join(f"- {n}" for n in names))
    if policy == "project" and project:
        for key, label in (("instructions", "Instrukcje projektu"), ("context", "Ustalenia i decyzje projektu")):
            if value := (project.get(key) or "").strip():
                parts.append(f"## {label}\n{clip(value)}")
    if policy == "project" and reports:
        parts.append("## Wcześniejsze zadania w tym katalogu\n" + "\n".join(f"- {name}: {clip(summary, 600)}" for name, summary in reports))
    if policy == "project" and (brief := str(spec.get("brief") or "").strip()):
        parts.append(f"## Skrót rozmowy (dołączony automatycznie)\n{brief}")
    if inputs:
        parts.append("## Wyniki zadań, na których się opierasz\n" + "\n\n".join(f"### {name}\n{clip(text)}" for name, text in inputs))
    if previous := spec.get("previous"):
        parts.append(f"## Dotychczasowy przebieg tego zadania\n{clip(previous)}\nKontynuuj od tego miejsca; nie powtarzaj zrobionej pracy.")
    parts.append("W polu artifacts podaj ścieżki (względem katalogu roboczego) plików, które są rezultatem dla użytkownika: obrazów, raportów, "
                 "dokumentów, paczek. Tylko pliki naprawdę utworzone w tym zadaniu; gdy ich nie ma, zostaw pustą listę.")
    parts.append("W polu outcome oceń uczciwie: success tylko, gdy cel jest w pełni osiągnięty i sprawdzony; partial, gdy czegoś brakuje; "
                 "failed, gdy się nie udało. Pole question wypełnij tylko, gdy bez decyzji użytkownika nie da się skończyć.")
    parts.append("Zakończ wynikiem w wymaganym formacie. Pisz w języku zlecenia. Jeśli czegoś nie dało się sprawdzić, napisz to wprost "
                 "i nie przedstawiaj przypuszczeń jako wyników.")
    return "\n\n".join(parts)


# Ustrukturyzowany wynik (`outputSchema` tury), żeby Claude dostawał dane, a nie zrzut sesji.
_TEXT, _LIST = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"summary": _TEXT, "report": _TEXT, "findings": _LIST, "tests": _LIST, "errors": _LIST, "next_steps": _LIST,
                   "outcome": {"type": "string", "enum": ["success", "partial", "failed"]}, "question": _TEXT, "artifacts": _LIST},
    "required": ["summary", "report", "findings", "tests", "errors", "next_steps", "outcome", "question", "artifacts"],
}
