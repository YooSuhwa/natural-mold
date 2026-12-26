from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.tool import tool_call

from app.agent_runtime import evaluation_sandbox, skill_executor_audit
from app.agent_runtime.sandbox_contract import SkillSandboxError
from app.config import settings
from app.marketplace.skill_runtime import SkillRuntimeDescriptor, SkillToolContext
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake.agent_caller import AgentCaller
from app.skills.intake.agent_materials import AgentMaterials
from app.skills.intake.agent_transport import PaidReply
from app.skills.intake.evaluation_trials import add_trial, cleanup_query

_SECRET = "PRIVATE-SYNTHETIC-VALUE"
_EXPECTED = "ONLY-ON-GRADER"
_SCRIPT = "scripts/build.py"
_COMMAND = AIMessage(
    "",
    tool_calls=[
        tool_call(name="execute_in_skill", args={"argv": ["python", _SCRIPT, _SECRET]}, id="run")
    ],
)
_ANSWER = AIMessage("합계는 36입니다.")
_CASE = {
    "input": "매출 합계를 구해 줘",
    "expected_skill": "sales",
    "expected": _EXPECTED,
    "expected_script": _SCRIPT,
    "checks": [
        {"type": "command_succeeded", "script": _SCRIPT},
        {"type": "file_exists", "path": "report.txt"},
    ],
}


@pytest.fixture
async def scenario(db, job, tmp_path, monkeypatch):
    owner, run = job
    monkeypatch.setattr(settings, "data_root", tmp_path)
    run.kind = "agent"
    slots = [
        {"case_index": 0, "repeat_index": 0, "arm": arm} for arm in ("with_skill", "without_skill")
    ]
    run.run_config = {
        "v": 2,
        "quote": {"kind": "agent", "timeout": 3600, "trial_timeout": 600, "trials": slots},
    }
    await db.commit()
    descriptor = SkillRuntimeDescriptor(
        id=run.skill_id,
        slug="sales",
        name="매출",
        description="매출 합산",
        original_storage_path=tmp_path / "original",
        runtime_storage_path=tmp_path / "copy",
    )
    runtime = SkillToolContext(
        thread_id=str(run.id),
        run_id=str(run.id),
        output_dir=tmp_path / "out",
        runtime_root=tmp_path,
        descriptors={"sales": descriptor},
        user_id=owner.user_id,
        tenant_id=owner.tenant_id,
        audit_kind="skill_evaluation",
        requires_sandbox=True,
    )
    materials = AgentMaterials(
        "sales",
        "source",
        (_SCRIPT,),
        (("SKILL.md", b"Guide"), (_SCRIPT, b"pass")),
        ((0, (("input.csv", b"file contents"),)),),
    )

    async def make(case=None, arm="with_skill"):
        trial = await add_trial(db, owner, run.id, case_index=0, repeat_index=0, arm=arm)
        assert trial
        await db.commit()
        context = SkillEvaluationContext(
            run_id=run.id,
            skill_id=run.skill_id,
            evaluation_set_id=run.evaluation_set_id,
            skill_version=run.skill_version,
            skill_content_hash=run.skill_content_hash,
            evals=[case or _CASE],
            runtime_context=runtime,
            organization=owner,
            config=run.run_config,
        )
        return {
            "db": db,
            "context": context,
            "started_at": datetime.now(UTC).replace(tzinfo=None),
            "deadline": asyncio.get_running_loop().time() + 600,
            "materials": materials,
            "trial": trial,
        }

    return make


def _model(monkeypatch, *replies):
    planned = iter(replies)
    seen = {}

    async def request(self, slot, *, messages, tools, input_limit, output_limit):
        assert not self.db.in_transaction()
        assert slot not in seen
        seen[slot] = (messages, tools)
        self.secrets.add(_SECRET)
        response = next(planned)
        if isinstance(response, BaseException):
            raise response
        known = response != "provider_unknown"
        cost = Decimal("0.12500000") if known else None
        self.events.append(
            {
                "slot": slot,
                "tokens_in": 3,
                "tokens_out": 5,
                "tokens_measured": known,
                "cost_usd": str(cost) if known else None,
            }
        )
        if isinstance(response, str):
            return PaidReply(reason_code=response, cost_usd=cost)
        return PaidReply(message=response, finish_reason="stop", cost_usd=cost)

    monkeypatch.setattr(AgentCaller, "request", request)
    return seen


def _sandbox(monkeypatch, *, fail=None, pending=False, mismatched=False):
    authorized = []

    async def authorize(self):
        assert not self.db.in_transaction()
        authorized.append(self.workspace.trial_id)
        if fail:
            raise fail

    async def execute(workspace, hooks, argv, timeout_seconds, observer):
        key = uuid4()
        assert await hooks.reserve(key)
        try:
            assert await hooks.bind(key, "evaluation-sandbox")
            await hooks.authorize(argv)
            command = {
                "state": "finished",
                "skill": "other" if mismatched else workspace.slug,
                "argv": argv,
                "started": True,
                "returncode": 0,
                "stdout": "완료",
                "stderr": "",
                "sandbox_id": "evaluation-sandbox",
            }
            observer(command)
            if pending:
                raise SkillSandboxError("sandbox_error")
            workspace.replace_outputs({"report.txt": b"unshared output body"})
            return command
        finally:
            if not pending:
                assert await hooks.release(key)

    def unexpected():
        pytest.fail("평가와 관계없는 기본 DB로 감사 이벤트를 보내면 안 됩니다.")

    monkeypatch.setattr(AgentCaller, "authorize", authorize)
    monkeypatch.setattr(evaluation_sandbox, "run_evaluation_sandbox", execute)
    monkeypatch.setattr(skill_executor_audit, "async_session", unexpected)
    return authorized


def _path(args):
    return (
        Path(settings.data_root)
        / "skill-evaluation-runs"
        / str(args["context"].run_id)
        / str(args["trial"].id)
    )


async def _clean(args):
    db, context = args["db"], args["context"]
    assert not db.in_transaction()
    assert not _path(args).exists()
    assert await db.scalar(cleanup_query(context.organization, context.run_id)) is None
