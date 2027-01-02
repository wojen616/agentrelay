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
    # Starsze profile mają model i effort bezpośrednio w roli.
    if not isinstance(value, dict) or set(value) - {*FIELDS, "by_provider", "last_provider", "auto"}:
        return False
    choices = value.get("by_provider", {})
    return (isinstance(value.get("auto", False), bool) and isinstance(choices, dict)
            and all(isinstance(k, str) and 0 < len(k) <= 120 and isinstance(options, dict)
                    and set(options) <= {"model", "effort"}
                    and all(isinstance(v, str) and len(v) <= 120 for v in options.values())
                    for k, options in choices.items())
            and all(isinstance(v, str) and len(v) <= (20_000 if k == "instructions" else 120)
                    for k, v in value.items() if k not in ("by_provider", "auto")))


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

    def _preferences(self, raw: dict) -> dict:
        """Stary format przeliczamy w pamięci. Zapis dopiero przy edycji tej roli."""
        prefs = dict(raw)
        model = prefs.pop("model", "")
        if model and not prefs.get("provider"):
            owner = self.adapters.for_model(model)
            prefs["provider"] = owner.id if owner else model.partition(":")[0] if ":" in model else "claude"
        if provider := prefs.get("provider"):
            if model or "effort" in prefs:
                prefs["by_provider"] = {**prefs.get("by_provider", {}),
                                        provider: {"model": model, "effort": prefs.pop("effort", "")}}
        return prefs

    def _scope(self, role: str, project_id: str | None) -> dict:
        self.check(role)
        general = self._preferences(self.config["roles"].get(role, {}))
        if not project_id:
            return general
        own = self._preferences(self.project_roles(project_id).get(role, {}))
        if not own.get("provider") and not own.get("auto"):
            return {**general, **{k: own[k] for k in ("instructions", "effort") if own.get(k)}, "inherited": True}
        return {**own, "instructions": own.get("instructions") or general.get("instructions", ""),
                "by_provider": {**general.get("by_provider", {}), **own.get("by_provider", {})}}

    def entry(self, role: str, project_id: str | None = None, provider: str = "") -> dict:
        """Jawne przypisanie oraz opcje dla wskazanego dostawcy (również przy jednorazowym zleceniu)."""
        return self._entry(self._scope(role, project_id), provider)

    @staticmethod
    def _entry(prefs: dict, provider: str = "") -> dict:
        selected = prefs.get("provider", "")
        options = prefs.get("by_provider", {}).get(provider or selected, {})
        return {"provider": selected, "model": options.get("model", ""),
                "effort": prefs.get("effort") or options.get("effort", ""), "instructions": prefs.get("instructions", "")}

    def _auto(self, role: str, capability: str, author: str | None) -> Adapter | None:
        ready = self.adapters.ready(capability)
        if role == "reviewer" and author:
            other = [a for a in ready if a.id != author]
            ready = other or ready
        prefer = "claude" if role in ("consultant", "summarizer") else "codex"
        return next((a for a in ready if a.id == prefer), ready[0] if ready else None)

    def resolve(self, role: str, project_id: str | None = None, author: str | None = None, capability: str = "chat") -> Assignment:
        """Kto teraz pełni rolę. `capability="tasks"`: potrzebny wykonawca zadań w tle."""
        prefs = self._scope(role, project_id)
        wanted = prefs.get("provider", "")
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
        entry = self._entry(prefs, adapter.id)
        model = entry["model"]
        if model and not adapter.owns(model):
            model = ""
        return Assignment(role, adapter, model, entry["effort"], entry["instructions"], BUILTIN.get(role, "read"), bool(wanted))

    def consultant_model(self, project_id: str | None = None) -> str:
        """Pełny identyfikator dla nowej rozmowy. Brak na liście nie unieważnia wyboru."""
        from ..config import DEFAULT_MODEL

        claude = self.config["claude.model"]
        own = self.adapters["claude"] if "claude" in self.adapters else None
        if own and not own.owns(claude):
            claude = DEFAULT_MODEL
        prefs = self._scope("consultant", project_id)
        wanted = prefs.get("provider", "")
        if own and (wanted == "claude" or not wanted and (own.status().ready or not getattr(own, "checked", lambda: True)())):
            model = self._entry(prefs, "claude")["model"]
            return model if model and own.owns(model) else claude
        try:
            found = self.resolve("consultant", project_id)
        except ValueError:
            if wanted:
                raise
            return claude
        if found.model:
            return found.model
        if found.adapter.id == "codex" and self.config["codex.model"]:
            return f"codex:{self.config['codex.model']}"
        models = found.adapter.models()
        if not models:
            raise ValueError(tr("role.not_ready", role=self.label("consultant"), provider=found.adapter.name, detail=""))
        return next((m for m in models if m.get("default")), models[0])["id"]

    # ---- zmiany --------------------------------------------------------------
    def updated(self, role: str, raw: dict, values: dict, project_id: str | None = None) -> dict:
        self.check(role)
        if not valid_entry(values) or set(values) - set(FIELDS):
            raise ValueError(tr("api.bad_args"))
        prefs = self._preferences(raw)
        if "instructions" in values:
            prefs["instructions"] = values["instructions"]
        if "provider" in values:
            previous = prefs.pop("provider", "")
            provider = values["provider"]
            if provider:
                if provider not in self.adapters:
                    raise ValueError(tr("role.no_provider", provider=provider))
                prefs["provider"] = provider
                prefs.pop("auto", None)
                prefs.pop("last_provider", None)
                if legacy_effort := prefs.pop("effort", ""):
                    options = prefs.setdefault("by_provider", {})
                    options.setdefault(provider, {"effort": legacy_effort})
            else:
                if previous:
                    prefs["last_provider"] = previous
                prefs["auto"] = True  # także w projekcie, niezależnie od ustawienia globalnego
        if "model" in values or "effort" in values:
            provider = prefs.get("provider")
            model = values.get("model", "")
            if not provider and model and (owner := self.adapters.for_model(model)):
                provider = prefs["provider"] = owner.id
                prefs.pop("auto", None)
            if provider:
                if provider not in self.adapters:
                    raise ValueError(tr("role.no_provider", provider=provider))
                if model and not self.adapters[provider].owns(model):
                    raise ValueError(tr("api.bad_args"))
                choices = dict(prefs.get("by_provider", {}))
                previous = self.entry(role, None, provider) if project_id else {}
                options = choices.get(provider, previous)
                choices[provider] = {k: values.get(k, options.get(k, "")) for k in ("model", "effort")}
                prefs["by_provider"] = choices
            elif "effort" in values:
                prefs["effort"] = values["effort"]
        return {k: v for k, v in prefs.items() if v}

    def set(self, role: str, values: dict) -> None:
        roles = self.config["roles"]
        roles[role] = self.updated(role, roles.get(role, {}), values)
        self.config.update({"roles": roles, "roles.profile": ""})

    def swapped(self, first: str, second: str, project_id: str | None = None) -> dict[str, dict]:
        """{rola: nowy wykonawca} po zamianie tych, którzy teraz naprawdę pełnią role (w projekcie: jego przypisania)."""
        def actual(role: str) -> dict:
            entry = self.entry(role, project_id)
            if not entry["provider"]:
                chosen = self.resolve(role, project_id, capability="tasks" if role == "worker" else "chat")
                entry = {"provider": chosen.adapter.id, "model": chosen.model, "effort": chosen.effort}
            return {k: entry[k] for k in ("provider", "model", "effort")}

        a, b = actual(first), actual(second)
        return {first: b, second: a}

    def swap(self, first: str = "consultant", second: str = "worker") -> None:
        """Zamienia wykonawców (dostawcę, model i wysiłek); instrukcje zostają przy rolach."""
        roles = self.config["roles"]
        for role, values in self.swapped(first, second).items():
            roles[role] = self.updated(role, roles.get(role, {}), values)
        self.config.update({"roles": roles, "roles.profile": ""})

    def assign_all(self, provider: str) -> None:
        roles = self.config["roles"]
        for role in self.ids():
            roles[role] = self.updated(role, roles.get(role, {}), {"provider": provider})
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
                tasks = role in ("worker", "reviewer")
                found = self.resolve(role, project_id, capability="tasks" if tasks else "chat")
                model, effort = found.model, found.effort
                if tasks:
                    model, effort = found.adapter.resolve(found.adapter.model_name(model), effort)
                elif role == "consultant":
                    model = self.consultant_model(project_id)
                resolved, problem = {"provider": found.adapter.id, "model": model, "effort": effort}, ""
            except ValueError as exc:
                resolved, problem = None, str(exc)
            prefs = self._scope(role, project_id)
            rows.append({"inherited": bool(prefs.get("inherited")), "last_provider": prefs.get("last_provider", ""),
                         "id": role, "label": self.label(role), "custom": role not in BUILTIN, "mode": BUILTIN.get(role, "read"),
                         **entry, "resolved": resolved, "problem": problem})
        return {"roles": rows, "profiles": sorted(self.config["profiles"]), "profile": self.config["roles.profile"]}
