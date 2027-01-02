"""Współpraca agentów: przekazanie, przegląd, poprawki z weryfikacją, druga opinia i porównanie.

Wszystko to zwykłe zadania w kolejce, więc obowiązują je te same zgody i limity. Nic nie uruchamia się samo:
każdy krok zleca użytkownik (albo konsultant w jego imieniu), łańcuch ma najwyżej `MAX_CHAIN` ogniw, a przekazanie
nie podnosi uprawnień.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..codex import isolation
from ..core.store import new_id
from ..i18n import tr
from .store import UNFINISHED

if TYPE_CHECKING:
    from ..codex.service import CodexService

DIFF_LIMIT = 30_000
MAX_COMPARE = 4


def state_of(task: dict) -> str:
    """Stan pracy do przekazania: tylko to, co wykonawca naprawdę zgłosił i zrobił, bez jego rozumowania."""
    result = task["result"] or {}
    parts = [f"Poprzednie zadanie {task['id']} ({task['title']}), status: {task['status']}.", f"Cel: {task['spec']['goal']}",
             result.get("summary", ""), result.get("report", "")[:6000], task["error"]["message"] if task["error"] else ""]
    for label, key in (("Zmienione pliki", "files_changed"), ("Uwagi", "findings"), ("Testy", "tests"), ("Błędy", "errors"), ("Zostało", "next_steps")):
        if result.get(key):
            parts.append(f"{label}:\n" + "\n".join(f"- {item}" for item in result[key][:40]))
    if extra := [i["text"] for i in task["instructions"] if i["status"] != "dropped"]:
        parts.append("Dodatkowe instrukcje użytkownika:\n" + "\n".join(f"- {t}" for t in extra))
    return "\n\n".join(p for p in parts if p)


class Collaboration:
    def __init__(self, service: CodexService):
        self.service = service

    @property
    def tasks(self):
        return self.service.tasks

    @property
    def db(self):
        return self.service.db

    def _other(self, provider: str, role: str, project: str | None) -> str:
        """Wskazany dostawca albo przypisany do roli; bez przypisania — inny niż autor, jeśli jakiś jest gotowy."""
        if self.service.role_entry(role, project).get("provider"):
            return ""
        adapters = getattr(self.service.app, "adapters", None) or []
        return next((a.id for a in adapters if a.id != provider and a.status().ready and a.capabilities().tasks), "")

    def _settle_source(self, tid: str, by: str = "user") -> dict:
        """Przekazanie działającego zadania jest kontrolowane: najpierw je zatrzymujemy, potem bierzemy jego stan."""
        task = self.db.task(tid)
        if task["status"] in UNFINISHED:
            self.tasks.cancel(tid, "moved" if by == "user" else "agent")
            end = time.monotonic() + 15
            while self.db.task(tid)["status"] in UNFINISHED or tid in self.tasks.running:
                if time.monotonic() > end:
                    raise ValueError(tr("task.stop_before_change"))
                time.sleep(.05)
        return self.db.task(tid)

    def _follow(self, task: dict, title: str, spec: dict, role: str, provider: str, model: str, source: str,
                limit: str | None = None) -> dict:
        spec = {"cwd": task["spec"]["cwd"], "files": task["spec"]["files"], **spec}
        return self.tasks.create(title, spec, source, task["priority"], task["conversation_id"], project_id=task["spec"].get("project"),
                                 role=role, provider=provider, model=model, parent_id=task["id"], limit=limit,
                                 # Następca pracuje tak jak poprzednik: zmiana ustawienia nie zdejmuje mu izolacji.
                                 isolation_mode=self.isolation_of(task))

    def isolation_of(self, task: dict) -> str:
        """Sposób pracy następcy. Dopóki są niezastosowane zmiany w drzewie, zostaje przy kopii."""
        kept = task["worktree"] and task["integration"] == "pending"
        return "shared" if self.tasks.shared(task["spec"]) and not kept else "worktree"

    def _handoff_order(self, task: dict, provider: str, note: str) -> tuple[str, dict, str]:
        goal = "\n\n".join(p for p in (task["spec"]["goal"], note.strip()) if p)
        provider = provider or self._other(task["provider"], task["role"], task["spec"].get("project"))
        spec = {"goal": goal, "operation": task["spec"]["operation"], "kind": task["spec"]["kind"], "takeover": task["id"]}
        return tr("task.title_handoff", title=task["title"]), spec, provider

    def handoff_preview(self, tid: str, provider: str = "") -> dict:
        """Co się stanie przy przekazaniu: kto, w jakim trybie, gdzie i które niezastosowane zmiany przejmie."""
        task = self.db.task(tid)
        _, spec, provider = self._handoff_order(task, provider, "")
        return self._takeover(task, spec["operation"], provider, task["status"] in UNFINISHED)

    def fix_preview(self, tid: str) -> dict:
        """To samo dla „Popraw”: poprawki robi autor i to jego zmiany przejmują."""
        author = self._fix_source(self.db.task(tid))[1]
        return self._takeover(author, author["spec"]["operation"], author["provider"], False)

    def _takeover(self, task: dict, operation: str, provider: str, running: bool) -> dict:
        provider = self.tasks.executor(task["role"], task["spec"].get("project"), provider, "", "", operation)[0]
        how = "read" if operation == "read" else "shared" if operation == "write" and self.isolation_of(task) == "shared" else "worktree"
        files = []
        # Drzewo działającego zadania będzie niezastosowane dopiero po zatrzymaniu.
        if (running or task["integration"] == "pending") and task["worktree"] and operation == "write" and Path(task["worktree"]).is_dir():
            try:
                files = [f["path"] for f in isolation.changes(task["worktree"], task["base"])["files"]]
            except (isolation.GitError, OSError):
                files = ["?"]
        plan = {"provider": self.tasks.adapter_for(provider).name, "operation": operation, "isolation": how, "files": files[:40],
                "count": len(files), "running": running}
        lines = [tr("handoff.who", name=plan["provider"], operation=tr(f"operation.{operation}")), tr(f"handoff.{how}"),
                 tr("handoff.takes", count=len(files), files=", ".join(files[:40])) if files else tr("handoff.takes_none"),
                 tr("handoff.stops") if running else ""]
        # Czy użytkownik ma to potwierdzić, gdy zleca ktoś w jego imieniu: są zmiany albo działające zadanie może je zaraz mieć.
        return {**plan, "text": "\n".join(x for x in lines if x),
                "confirm": bool(files) or running and operation == "write" and how == "worktree"}

    def handoff(self, tid: str, provider: str = "", note: str = "", model: str = "", source: str = "user",
                limit: str | None = None) -> dict:
        task = self.db.task(tid)
        if len(self.tasks.chain(tid)) >= self.tasks.max_chain:  # sprawdzone przed zatrzymaniem pracy
            raise ValueError(tr("task.chain_too_long", count=self.tasks.max_chain))
        title, spec, provider = self._handoff_order(task, provider, note)
        # Następca musi dać się zlecić, zanim zatrzymamy poprzednika: rzuca na złą specyfikację lub wykonawcę.
        self.tasks.draft(title, {"cwd": task["spec"]["cwd"], "files": task["spec"]["files"], **spec}, task["spec"].get("project"),
                         task["conversation_id"], task["role"], provider, model)
        task = self._settle_source(tid, source)
        return self._follow(task, title, {**spec, "previous": state_of(task)}, task["role"], provider, model, source, limit)

    def review(self, tid: str, provider: str = "", model: str = "", source: str = "user", depends: list[str] | None = None,
               limit: str | None = None) -> dict:
        """Przegląd wyniku (i diffu) przez innego wykonawcę; zawsze tylko odczyt."""
        task = self.db.task(tid)
        if task["status"] in UNFINISHED and not depends:
            raise ValueError(tr("task.not_finished"))
        provider = provider or self._other(task["provider"], "reviewer", task["spec"].get("project"))
        return self._follow(task, tr("task.title_review", title=task["title"]),
                            {"goal": tr("task.review_goal"), "operation": "read", "kind": "review", "diff_of": tid,
                             "previous": "" if depends else state_of(task), "depends": depends or []},
                            "reviewer", provider, model, source, limit)

    def _fix_source(self, found: dict) -> tuple[dict | None, dict]:
        """(przegląd, autor): poprawki z przeglądu robi autor przeglądanego zadania."""
        review = found if found["spec"]["kind"] == "review" and found["parent_id"] else None
        return review, self.db.task(review["parent_id"]) if review else found

    def fix(self, tid: str, note: str = "", verify: bool = False, source: str = "user", limit: str | None = None) -> dict:
        """Poprawki u autora. `tid` to przegląd (wtedy autorem jest jego rodzic) albo samo zadanie do poprawienia."""
        found = self.db.task(tid)
        if found["status"] in UNFINISHED:
            raise ValueError(tr("task.not_finished"))
        review, author = self._fix_source(found)
        previous = "\n\n".join(state_of(t) for t in ((author, review) if review else (author,)))
        goal = note.strip() or (tr("task.fix_goal") if review else "")
        if not goal:
            raise ValueError(tr("common.empty_message"))
        operation = author["spec"]["operation"]
        task = self._follow({**author, "id": (review or author)["id"]}, tr("task.title_fix", title=author["title"]),
                            {"goal": goal, "operation": operation, "kind": "implement" if operation == "write" else author["spec"]["kind"],
                             "previous": previous, "takeover": author["id"]}, author["role"], author["provider"], "", source, limit)
        if verify:
            self.review(task["id"], review["provider"] if review else "", source=source, depends=[task["id"]], limit=limit)
        return task

    def opinion(self, question: str, provider: str = "", context: str = "", conversation_id: str | None = None,
                project_id: str | None = None, cwd: str = "", source: str = "user") -> dict:
        provider = provider or self._other("", "auditor", project_id)
        return self.tasks.create(tr("task.title_opinion", title=question[:50]),
                                 {"goal": question, "context": context, "operation": "read", "kind": "consult", "cwd": cwd},
                                 source, 0, conversation_id, project_id=project_id, role="auditor", provider=provider)

    def compare(self, goal: str, providers: list[str], conversation_id: str | None = None, project_id: str | None = None,
                cwd: str = "", summarize: bool = True, source: str = "user", limit: str | None = None) -> list[dict]:
        """Niezależne analizy tego samego przez kilku wykonawców i (opcjonalnie) zestawienie, gdy wszyscy skończą."""
        providers = list(dict.fromkeys(providers))[:MAX_COMPARE]
        if len(providers) < 2:
            raise ValueError(tr("task.compare_two"))
        group, spec = new_id()[:12], {"goal": goal, "operation": "read", "kind": "analyze", "cwd": cwd}
        made = [self.tasks.create(tr("task.title_compare", provider=self.tasks.adapter_for(p).name, title=goal[:40]), spec, source, 0,
                                  conversation_id, project_id=project_id, role="auditor", provider=p, group_id=group, limit=limit)
                for p in providers]
        if summarize:
            made.append(self.tasks.create(tr("task.title_summary", title=goal[:50]),
                                          {"goal": tr("task.summary_goal", goal=goal), "operation": "read", "kind": "analyze", "cwd": cwd,
                                           "depends": [t["id"] for t in made]},
                                          source, 0, conversation_id, project_id=project_id, role="summarizer", group_id=group,
                                          limit=limit))
        return made

    def diff_text(self, tid: str) -> str:
        """Diff zachowany jako artefakt, więc dostępny także po integracji i po usunięciu drzewa roboczego."""
        task = self.db.task(tid)
        for row in self.tasks.current_artifacts(task):
            if row["kind"] == "diff":
                return Path(row["file"]).read_text("utf-8", "replace")[:DIFF_LIMIT]
        # Próba przerwana przed raportem nie ma zapisanego diffu, ale jej zmiany nadal leżą w drzewie.
        if task["integration"] == "pending" and task["worktree"] and Path(task["worktree"]).is_dir():
            try:
                return isolation.changes(task["worktree"], task["base"])["patch"].decode("utf-8", "replace")[:DIFF_LIMIT]
            except (isolation.GitError, OSError):
                pass
        return ""
