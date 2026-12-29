"""Limity konta Codex: tylko to, co zwraca App Server (`account/rateLimits/read`). Odczyt nie pyta modelu.

Limit konta to co innego niż kontekst modelu i licznik tokenów sesji; te dwa są przy rozmowie (`tokens`).
Czego Codex nie podał, tego nie zgadujemy: pole zostaje puste i interfejs pokazuje N/A.
"""
from __future__ import annotations

import time
from typing import Any

LEVELS = ((90, "red"), (75, "orange"), (50, "yellow"), (0, "green"))
STALE = 15 * 60


def _window(limit_id: str, name: str, key: str, data: dict) -> dict:
    used = data.get("usedPercent")
    return {"id": f"{limit_id}:{key}", "limit": name, "minutes": data.get("windowDurationMins"), "used": used,
            "left": None if used is None else max(0, 100 - used), "resets": data.get("resetsAt")}


def empty() -> dict[str, Any]:
    return {"available": False, "plan": "", "windows": [], "credits": None, "spend": None, "reached": "", "allowed": None,
            "updated": 0, "level": "gray", "problem": ""}


def parse(response: dict, now: float | None = None) -> dict[str, Any]:
    main = response.get("rateLimits") or {}
    buckets = response.get("rateLimitsByLimitId") or {main.get("limitId") or "codex": main}
    windows = []
    for limit_id, snapshot in buckets.items():
        name = (snapshot or {}).get("limitName") or ""
        for key in ("primary", "secondary"):
            if (snapshot or {}).get(key):
                windows.append(_window(limit_id, name, key, snapshot[key]))
    spend = main.get("individualLimit")
    out = {**empty(), "available": True, "plan": main.get("planType") or "", "windows": windows, "credits": main.get("credits"),
           "spend": spend and {k: spend.get(k) for k in ("unit", "limit", "used", "remainingPercent", "resetsAt")},
           "reached": main.get("rateLimitReachedType") or ("spend_control" if main.get("spendControlReached") else ""),
           "allowed": response.get("ordinaryUsageAllowed"), "updated": now or time.time()}
    out["level"] = level(out)
    return out


def merge(current: dict, pushed: dict) -> dict:
    """Powiadomienie `account/rateLimits/updated` niesie jeden limit i bywa niepełne: puste pola zostają."""
    snapshot = pushed.get("rateLimits") or {}
    limit_id = snapshot.get("limitId") or "codex"
    windows = {w["id"]: w for w in current["windows"]}
    for key in ("primary", "secondary"):
        if snapshot.get(key):
            new = _window(limit_id, snapshot.get("limitName") or "", key, snapshot[key])
            windows[new["id"]] = new
    out = {**current, "available": True, "windows": list(windows.values()), "updated": time.time()}
    for field, key in (("plan", "planType"), ("credits", "credits"), ("reached", "rateLimitReachedType")):
        if snapshot.get(key) is not None:
            out[field] = snapshot[key]
    out["level"] = level(out)
    return out


def exhausted(data: dict, now: float | None = None) -> bool:
    now = now or time.time()
    open_windows = [w for w in data["windows"] if not w["resets"] or w["resets"] > now]
    if any((w["used"] or 0) >= 100 for w in open_windows):
        return True
    # Sama flaga bez okna do odnowienia obowiązuje do następnego odczytu.
    return data["allowed"] is False or bool(data["reached"]) and (not data["windows"] or bool(open_windows))


def remaining(data: dict, now: float | None = None) -> float | None:
    """Najmniejszy zapas spośród okien w procentach; None: brak danych."""
    now = now or time.time()
    left = [100 if w["resets"] and w["resets"] <= now else w["left"] for w in data["windows"] if w["left"] is not None]
    if exhausted(data, now):
        return 0
    return min(left) if left else None


def resets_at(data: dict, now: float | None = None) -> float | None:
    """Kiedy odnowi się najbardziej zużyte z okien, które blokują pracę."""
    now = now or time.time()
    full = [w["resets"] for w in data["windows"] if w["resets"] and w["resets"] > now and (w["used"] or 0) >= 90]
    if full:
        return max(full)
    upcoming = [w["resets"] for w in data["windows"] if w["resets"] and w["resets"] > now]
    return min(upcoming) if upcoming else None


def level(data: dict) -> str:
    if not data["available"]:
        return "gray"
    if exhausted(data):
        return "red"
    used = [w["used"] for w in data["windows"] if w["used"] is not None]
    if not used:
        return "gray"
    return next(color for threshold, color in LEVELS if max(used) >= threshold)


class Warnings:
    """Jedno powiadomienie na próg w danym okresie limitu."""

    def __init__(self) -> None:
        self.seen: set[tuple] = set()

    def check(self, data: dict, warn: float) -> list[dict]:
        out = []
        for w in data["windows"]:
            used = w["used"]
            if used is None:
                continue
            for threshold in sorted({warn, 100}, reverse=True):
                if used >= threshold:
                    mark = (w["id"], w["resets"], threshold)
                    if mark not in self.seen:
                        self.seen.add(mark)
                        out.append(w)
                    break
        return out
