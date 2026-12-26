from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.agent_runtime import skill_executor, skill_executor_audit, skill_sandbox
from app.exceptions import AppError
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from tests.conftest import TestSession


class CommandTrial:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(skill_executor_audit, "async_session", TestSession)
        self.slug = "demo-private"
        self.run_id = uuid4()
        self.trial_id = uuid4()
        self.skill = {"scripts/run.py": b"print('ok')", "SKILL.md": b"Demo"}
        self.inputs = {"sales/day.csv": b"x,y\n1,2\n"}
        self.outputs: dict[str, bytes] = {}
        self.has_skill = True
        self.changed = False
        self.observations: list[dict[str, Any]] = []
        self.descriptor = SkillRuntimeDescriptor(
            id=uuid4(),
            slug=self.slug,
            name="Demo",
            description="demo",
            original_storage_path=root / "original",
            runtime_storage_path=root / "copy",
        )
        self.ctx = SkillToolContext(
            thread_id="no-conversation",
            output_dir=root / "output",
            runtime_root=root,
            tenant_id=uuid4(),
            user_id=uuid4(),
            descriptors={self.slug: self.descriptor},
            audit_kind="skill_evaluation.agent",
            run_id=str(self.run_id),
            evaluation_observer=self.observations.append,
        )
        self.pending: dict[UUID, str | None] = {}
        self.removed: dict[UUID, str | None] = {}
        self.hooks = skill_sandbox.EvaluationSandboxHooks(
            self.reserve, self.bind, self.release, self.authorize
        )

    @property
    def scripts(self) -> tuple[str, ...]:
        return tuple(name for name in self.skill if name.startswith("scripts/"))

    def verify(self) -> None:
        if self.changed:
            raise AppError("evaluation_changed", "자료가 변경됐어요.", 409)

    def replace_outputs(self, outputs: dict[str, bytes]) -> None:
        self.outputs = outputs

    async def authorize(self, argv: list[str]) -> None:
        assert argv[1] in self.scripts

    async def reserve(self, key: UUID) -> bool:
        assert key not in self.pending and key not in self.removed
        self.pending[key] = None
        return True

    async def bind(self, key: UUID, sandbox_id: str) -> bool:
        assert self.pending[key] is None
        self.pending[key] = sandbox_id
        return True

    async def release(self, key: UUID) -> bool:
        self.removed[key] = self.pending.pop(key)
        return True

    async def execute(self, *args: str) -> dict[str, Any]:
        return await skill_executor.execute_evaluation_command(
            self.ctx, self, self.hooks, list(args) if args else ["python", "scripts/run.py"]
        )
