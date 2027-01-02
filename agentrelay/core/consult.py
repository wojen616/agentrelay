"""Stan zadań dla konsultanta, który nie ma narzędzi aplikacji (Codex, klucz API).

Dostaje go w treści bieżącej wiadomości, więc odpowiada z rzeczywistych danych, a nie zgaduje. Działań nie wykonuje
sam: może tylko zaproponować je znacznikiem, który interfejs zamienia w przycisk — wykonuje je kliknięcie użytkownika.
"""
from __future__ import annotations

ACTIONS = ("cancel", "retry", "approve", "open", "handoff", "review", "fix")
LIMIT = 12


def snapshot(tasks: list[dict], names: dict[str, str], total: int = 0) -> str:
    """`tasks`: wiersze listy (`TaskStore.summaries`), najpilniejsze na początku; `total`: ile ich jest wszystkich.
    Pusty napis, gdy nie ma o czym mówić."""
    if not tasks:
        return ""
    lines = []
    for task in tasks[:LIMIT]:
        result = task["summary"] or (task["error"] or {}).get("message") or task["question"]
        state = task["status"] + (f"/{task['outcome']}" if task["outcome"] else "")
        line = f"- {task['id']} [{state}] {names.get(task['provider'], task['provider'])}: {task['title']}"
        lines.append(line + (f" — {' '.join(result.split())[:240]}" if result else ""))
    hidden = max(total, len(tasks)) - len(tasks[:LIMIT])
    more = f"\n(i {hidden} kolejnych; pełna lista jest w Task Center)" if hidden else ""
    return ("<agentrelay_tasks>\nRzeczywisty stan zadań w tle w tym projekcie, z aplikacji AgentRelay. Nie zgaduj niczego ponad to; "
            "nie twierdź, że coś zrobiłeś, jeśli tylko to proponujesz. Gdy użytkownik chce działania na zadaniu, dodaj na końcu odpowiedzi "
            f"<relay action=\"{'|'.join(ACTIONS)}\" task=\"numer\"/> (po jednym na działanie) — pojawi się przycisk, który użytkownik kliknie.\n"
            + "\n".join(lines) + more + "\n</agentrelay_tasks>")
