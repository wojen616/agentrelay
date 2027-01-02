"""Claude jako dostawca: plan przez Claude Code (rozmowy i zadania z narzędziami) albo płatne API (tylko rozmowy)."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import aclosing
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from ..config import DEFAULT_MODEL
from ..i18n import tr
from . import claude_code
from .adapter import Adapter, Capabilities, Job, Outcome, Status
from .base import FORCE_NOTE, ProviderError, Request, Turn

log = logging.getLogger(__name__)
INSTRUCTION = ("[Dodatkowa instrukcja od użytkownika do trwającego zadania. Uwzględnij ją przy najbliższej okazji i kontynuuj pracę, "
               "zachowując to, co już zrobiłeś. Raport końcowy ma obejmować całe zadanie.]")
RESULT_FORMAT = ("Zakończ odpowiedź jednym obiektem JSON (bez bloku kodu) o polach: summary (2–3 zdania), report (pełny raport, markdown), "
                 "findings, tests, errors, next_steps, artifacts (listy napisów; artifacts to ścieżki plików będących rezultatem), "
                 "outcome (success, partial albo failed) i question (pytanie do użytkownika, gdy bez jego decyzji nie da się "
                 "skończyć; inaczej pusty napis). Wszystkie pola są wymagane, także puste listy.")
def result_format(schema: dict | None) -> str:
    """Claude nie ma wymuszania schematu, więc kształt wyniku dostaje w instrukcji: zadania albo wskazany."""
    if not schema or "report" in schema.get("properties", {}):
        return RESULT_FORMAT
    return ("Zakończ odpowiedź jednym obiektem JSON (bez bloku kodu) zgodnym ze schematem:\n" + json.dumps(schema, ensure_ascii=False))


FILE_TOOLS = ("Edit", "Write", "NotebookEdit")


def decide(mode: str, cwd: str, tool: str, args: dict) -> str:
    """„allow”, „ask” albo „deny” dla narzędzia w zadaniu. Poza tym, co tu dozwolone, CLI nie ma narzędzia wcale."""
    path = str(args.get("file_path") or args.get("notebook_path") or args.get("path") or "")
    inside = False
    if path and cwd:
        try:
            inside = (Path(cwd) / path).resolve().is_relative_to(Path(cwd).resolve())
        except OSError:
            pass
    if tool in FILE_TOOLS:
        if mode != "write":
            return "deny"
        return "allow" if inside else "ask"
    if tool in ("Read", "Glob", "Grep"):
        return "allow" if inside or not path else "ask"
    if tool == "Bash":
        return "ask" if mode in ("test", "write") else "deny"
    return "deny"


class ClaudeAdapter(Adapter):
    id, name, color = "claude", "Claude", "#e08a5b"

    def __init__(self, setting: Callable[[str], Any], engine, state: Callable[[], dict], api_ready: Callable[[], bool], api_models: Callable[[], list[dict]]):
        """`state`: wynik `claude_code.status()` trzymany przez aplikację."""
        self.setting, self.engine, self.state, self.api_ready, self.api_models = setting, engine, state, api_ready, api_models
        self.checked: Callable[[], bool] = lambda: True  # czy stan logowania i klucza jest już znany

    def owns(self, model: str) -> bool:
        prefix, sep, _ = model.partition(":")
        return not sep or prefix in ("plan", "anthropic")

    def status(self) -> Status:
        plan, key = self.state(), self.api_ready()
        detail = tr("diag.claude_ready", plan=plan["type"] or "?") if plan["ready"] else tr("provider.api_key") if key \
            else tr("diag.claude_logged_out" if plan["installed"] else "diag.not_found")
        return Status(bool(plan["installed"]) or key, bool(plan["ready"]) or key, plan.get("version", ""), detail)

    async def refresh(self) -> None:
        self.state().update(await asyncio.to_thread(claude_code.status))

    def capabilities(self) -> Capabilities:
        plan = self.state()["ready"]
        return Capabilities(tasks=plan, modes=("chat", "read", "test", "write") if plan else ("chat",), approvals=plan, interject=plan,
                            pdf=True, usage=plan, effort=True)

    def models(self) -> list[dict]:
        plan = [asdict(m) for m in self.engine.provider("plan").default_models()] if self.state()["ready"] else []
        return plan + (self.api_models() if self.api_ready() or not plan else [])

    def _task_model(self, model: str) -> str:
        if model and ":" not in model and not model.startswith("claude"):
            return model
        configured = self.setting("claude.model")
        if not self.owns(configured):  # dawniej zapisany model innego dostawcy
            configured = DEFAULT_MODEL
        return (model or configured).partition(":")[2] or (model or configured)

    def resolve(self, model: str, effort: str) -> tuple[str, str]:
        return self._task_model(model), effort or "medium"

    async def execute(self, job: Job) -> Outcome:
        """Jedna sesja `claude -p` na zadanie; instrukcje w trakcie idą tą samą drogą co wtrącenia w rozmowie."""
        if not self.state()["ready"]:
            return Outcome("error", error={"kind": "no_plan", "message": tr("provider.claude_tasks_need_plan"), "retryable": False})
        provider = self.engine.provider("plan")
        inbox: asyncio.Queue = asyncio.Queue()
        out = Outcome()
        text: list[str] = []
        thinking: list[str] = []
        ops: dict[str, dict] = {}
        sent: set[str] = set()
        answered = 0  # odtąd model odpowiada z ostatnią dosłaną instrukcją

        async def approve(tool: str, args: dict) -> bool | str:
            verdict = decide(job.mode, job.cwd, tool, args)
            if verdict == "allow":
                return True
            if verdict == "deny":
                return tr("provider.denied_by_mode")
            return await job.approve(f"claude_{tool}", claude_code.describe(tool, args))

        def push() -> None:
            for item in job.waiting():
                if item["id"] not in sent:
                    sent.add(item["id"])
                    inbox.put_nowait((item["id"], f"{INSTRUCTION}\n\n{item['text']}"))

        async def steer() -> None:
            while True:
                job.wake.clear()
                push()
                if job.forcing():
                    inbox.put_nowait((None, None))
                    job.forced()
                try:
                    await asyncio.wait_for(job.wake.wait(), 1)
                except asyncio.TimeoutError:
                    pass

        extra = job.waiting()
        prompt = "\n\n".join([job.prompt, *(f"{INSTRUCTION}\n\n{i['text']}" for i in extra)])
        sent.update(i["id"] for i in extra)
        request = Request(model=self._task_model(job.model), turns=[Turn("user", prompt, job.attachments)],
                          system="\n\n".join(s for s in (job.instructions_text, result_format(job.schema)) if s), effort=job.effort or "medium",
                          folder=job.cwd, access=job.mode, approve=approve, inbox=inbox, spawned=job.spawned)
        steering = asyncio.create_task(steer())

        async def run() -> None:
            nonlocal answered
            async with aclosing(provider.stream(request)) as events:
                async for event in events:
                    if event.type == "text":
                        text.append(event.text)
                    elif event.type == "thinking":
                        thinking.append(event.text)
                    elif event.type == "tool":
                        ops[str(len(ops))] = {"type": "command" if event.text.startswith("Bash") else "file" if event.text.split(":")[0] in FILE_TOOLS else "tool",
                                              "label": event.text, "status": "completed"}
                        job.progress(stage=f"op:{event.text[:160]}", thinking="".join(thinking), ops=list(ops.values()))
                    elif event.type == "phase":
                        job.progress(stage=event.text, thinking="".join(thinking), ops=list(ops.values()))
                    elif event.type == "injected":
                        job.mark({event.text}, "sent")
                    elif event.type == "considered":
                        answered = len(text)
                        job.mark({event.text}, "seen")
                    elif event.type == "start":
                        job.mark({i["id"] for i in extra}, "sent")
                    elif event.type == "final":
                        out.usage, out.finished_turns = event.data["usage"], 1
                        out.model = self.model_name(event.data.get("model") or "")

        try:
            await asyncio.wait_for(run(), job.timeout)
        except asyncio.TimeoutError:
            out.status, out.error = "error", {"kind": "timeout", "message": tr("codex.task_timeout", seconds=int(job.timeout)), "retryable": True}
        except ProviderError as exc:
            out.status, out.error = "error", exc.info
        finally:
            steering.cancel()
            await asyncio.gather(steering, return_exceptions=True)
            out.text, out.thinking, out.ops = "".join(text), "".join(thinking), list(ops.values())
            out.final = "".join(text[answered:]) if answered else None
        return out

    def limit_left(self) -> float | None:
        used = [w["used"] for w in (self.engine.limits or {}).get("plan", [])]
        return round(100 - 100 * max(used)) if used else None

    def limit_resets(self) -> float | None:
        full = [w["resets"] for w in (self.engine.limits or {}).get("plan", []) if w["used"] >= 1]
        return max(full) if full else None
