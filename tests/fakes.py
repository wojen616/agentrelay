"""Testowy dostawca: pełny `Adapter` bez programów i sieci. Pokazuje też, ile trzeba, żeby dodać dostawcę."""
from __future__ import annotations

import asyncio

from agentrelay.providers.adapter import MODES, Adapter, Capabilities, Job, Outcome, Status


class FakeAdapter(Adapter):
    def __init__(self, pid: str = "fake", ready: bool = True):
        self.id, self.name, self.ready = pid, pid.title(), ready
        self.jobs: list[Job] = []
        self.script = None  # async (job) -> Outcome
        self.exhausted = False
        self.resets = None

    def status(self) -> Status:
        return Status(True, self.ready, "1.0", "" if self.ready else "wyłączony")

    def capabilities(self) -> Capabilities:
        return Capabilities(tasks=True, modes=MODES, approvals=True, interject=True, effort=True)

    def models(self) -> list[dict]:
        return [{"id": f"{self.id}:big", "name": "Big", "efforts": ["low", "high"], "images": True, "default": True}]

    def owns(self, model: str) -> bool:
        return model.partition(":")[0] == self.id or self.id == "claude" and ":" not in model

    def limit_exhausted(self) -> bool:
        return self.exhausted

    def limit_resets(self):
        return self.resets

    async def execute(self, job: Job) -> Outcome:
        self.jobs.append(job)
        if self.script:
            return await self.script(job)
        await asyncio.sleep(.01)
        return Outcome(text='{"summary": "Zrobione.", "report": "Raport.", "findings": [], "tests": [], "errors": [], "next_steps": [], '
                            '"outcome": "success", "question": "", "artifacts": []}', finished_turns=1)
