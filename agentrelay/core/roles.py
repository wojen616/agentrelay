"""Role: kto w aplikacji robi co. Rola wskazuje dostawcę, model, wysiłek i instrukcje; uprawnienia są osobno.

Puste pole `provider` znaczy „automatycznie”: konsultant to Claude (jak dotąd), praca trafia do Codexa, gdy jest
dostępny, a przegląd do innego dostawcy niż autor. Dzięki temu aplikacja działa bez konfiguracji i przy jednym
zainstalowanym programie.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ..i18n import tr
from ..providers.adapter import Adapter
from ..providers.adapters import Adapters

# rola → domyślny tryb zadania
BUILTIN = {"consultant": "chat", "worker": "write", "reviewer": "read", "planner": "read", "auditor": "read", "debugger": "test",
           "prompt_writer": "chat", "summarizer": "chat"}
FIELDS = ("provider", "model", "effort", "instructions")
NAME = re.compile(r"^[a-z][a-z0-9_]{1,30}$")


def valid_entry(value: Any) -> bool:
    return isinstance(value, dict) and set(value) <= set(FIELDS) and all(isinstance(v, str) and len(v) <= (20_000 if k == "instructions" else 120) for k, v in value.items())


def valid_roles(value: Any) -> bool:
    return isinstance(value, dict) and len(value) <= 40 and all(NAME.match(str(k)) and valid_entry(v) for k, v in value.items())


def valid_profiles(value: Any) -> bool:
    return isinstance(value, dict) and len(value) <= 40 and all(isinstance(k, str) and 0 < len(k) <= 60 and valid_roles(v) for k, v in value.items())


def valid_custom(value: Any) -> bool:
    return isinstance(value, list) and len(value) <= 30 and all(
        isinstance(r, dict) and set(r) == {"id", "name"} and NAME.match(str(r["id"])) and isinstance(r["name"], str) and 0 < len(r["name"]) <= 60 for r in value)


@dataclass
class Assignment:
    role: str
    adapter: Adapter
    model: str  # pełny identyfikator; pusty: domyślny model dostawcy
    effort: str
    instructions: str
    mode: str  # domyślny tryb zadań tej roli
    explicit: bool  # dostawcę wybrał użytkownik


class Roles:
    def __init__(self, config, adapters: Adapters, project_roles=lambda project_id: {}):
        self.config, self.adapters, self.project_roles = config, adapters, project_roles

    def ids(self) -> list[str]:
        return [*BUILTIN, *(r["id"] for r in self.config["roles.custom"])]

    def label(self, role: str) -> str:
        if role in BUILTIN:
            return tr(f"role.{role}")
        return next((r["name"] for r in self.config["roles.custom"] if r["id"] == role), role)

    def check(self, role: str) -> None:
        if role not in self.ids():
            raise ValueError(tr("role.unknown", role=role))

    def entry(self, role: str, project_id: str | None = None) -> dict:
        """Ustawienie roli: projekt nadpisuje globalne w tych polach, które sam ustala."""
        self.check(role)
        entry = {f: "" for f in FIELDS} | self.config["roles"].get(role, {})
        if project_id:
            own = self.project_roles(project_id).get(role, {})
            if own.get("provider") or own.get("model"):
                entry |= {"provider": own.get("provider", ""), "model": own.get("model", "")}
            entry |= {k: v for k, v in own.items() if v and k in ("effort", "instructions")}
        return entry

    def _auto(self, role: str, capability: str, author: str | None) -> Adapter | None:
        ready = self.adapters.ready(capability)
        if role == "reviewer" and author:
            other = [a for a in ready if a.id != author]
            ready = other or ready
        prefer = "claude" if role in ("consultant", "summarizer") else "codex"
        return next((a for a in ready if a.id == prefer), ready[0] if ready else None)

    def resolve(self, role: str, project_id: str | None = None, author: str | None = None, capability: str = "chat") -> Assignment:
        """Kto teraz pełni rolę. `capability="tasks"`: potrzebny wykonawca zadań w tle."""
        entry = self.entry(role, project_id)
        model = entry["model"]
        wanted = entry["provider"] or (model and (a := self.adapters.for_model(model)) and a.id) or ""
        if wanted:
            if wanted not in self.adapters:
                raise ValueError(tr("role.no_provider", provider=wanted))
            adapter = self.adapters[wanted]
            status = adapter.status()
            if not status.ready or not getattr(adapter.capabilities(), capability):
                raise ValueError(tr("role.not_ready", role=self.label(role), provider=adapter.name, detail=status.detail))
        else:
            adapter = self._auto(role, capability, author)
            if not adapter:
                raise ValueError(tr("role.nobody", role=self.label(role)))
        if model and not adapter.owns(model):
            model = ""
        return Assignment(role, adapter, model, entry["effort"], entry["instructions"], BUILTIN.get(role, "read"), bool(wanted))

    # ---- zmiany --------------------------------------------------------------
    def set(self, role: str, values: dict) -> None:
        self.check(role)
        roles = dict(self.config["roles"])
        entry = {**roles.get(role, {}), **values}
        if "provider" in values and "model" not in values:  # model należał do poprzedniego dostawcy
            entry["model"] = ""
        if entry.get("provider") and entry["provider"] not in self.adapters:
            raise ValueError(tr("role.no_provider", provider=entry["provider"]))
        roles[role] = {k: v for k, v in entry.items() if v}
        self.config.update({"roles": roles, "roles.profile": ""})

    def swapped(self, first: str, second: str, project_id: str | None = None) -> dict[str, dict]:
        """{rola: nowy wykonawca} po zamianie tych, którzy teraz naprawdę pełnią role (w projekcie: jego przypisania)."""
        def actual(role: str) -> dict:
            entry = self.entry(role, project_id)
            if not entry["provider"]:
                chosen = self.resolve(role, project_id)
                entry |= {"provider": chosen.adapter.id}
            return {k: entry[k] for k in ("provider", "model", "effort")}

        a, b = actual(first), actual(second)
        return {first: b, second: a}

    def swap(self, first: str = "consultant", second: str = "worker") -> None:
        """Zamienia wykonawców (dostawcę, model i wysiłek); instrukcje zostają przy rolach."""
        for role, values in self.swapped(first, second).items():
            self.set(role, values)

    def assign_all(self, provider: str) -> None:
        roles = dict(self.config["roles"])
        if provider and provider not in self.adapters:
            raise ValueError(tr("role.no_provider", provider=provider))
        for role in self.ids():
            entry = {k: v for k, v in roles.get(role, {}).items() if k == "instructions"}
            roles[role] = {**entry, **({"provider": provider} if provider else {})}
        self.config.update({"roles": roles, "roles.profile": ""})

    def add_custom(self, role: str, name: str) -> None:
        if not NAME.match(role) or role in self.ids() or not name.strip():
            raise ValueError(tr("role.bad_name"))
        self.config.set("roles.custom", [*self.config["roles.custom"], {"id": role, "name": name.strip()[:60]}])

    def remove_custom(self, role: str) -> None:
        self.config.update({"roles.custom": [r for r in self.config["roles.custom"] if r["id"] != role],
                            "roles": {k: v for k, v in self.config["roles"].items() if k != role}})

    def save_profile(self, name: str) -> None:
        name = name.strip()[:60]
        if not name:
            raise ValueError(tr("store.empty_name"))
        self.config.update({"profiles": {**self.config["profiles"], name: self.config["roles"]}, "roles.profile": name})

    def load_profile(self, name: str) -> None:
        if name not in self.config["profiles"]:
            raise ValueError(tr("role.no_profile", name=name))
        self.config.update({"roles": self.config["profiles"][name], "roles.profile": name})

    def delete_profile(self, name: str) -> None:
        self.config.update({"profiles": {k: v for k, v in self.config["profiles"].items() if k != name},
                            **({"roles.profile": ""} if self.config["roles.profile"] == name else {})})

    def describe(self, project_id: str | None = None) -> dict:
        rows = []
        for role in self.ids():
            entry = self.entry(role, project_id)
            try:
                found = self.resolve(role, project_id)
                resolved, problem = {"provider": found.adapter.id, "model": found.model}, ""
            except ValueError as exc:
                resolved, problem = None, str(exc)
            rows.append({"id": role, "label": self.label(role), "custom": role not in BUILTIN, "mode": BUILTIN.get(role, "read"),
                         **entry, "resolved": resolved, "problem": problem})
        return {"roles": rows, "profiles": sorted(self.config["profiles"]), "profile": self.config["roles.profile"]}
