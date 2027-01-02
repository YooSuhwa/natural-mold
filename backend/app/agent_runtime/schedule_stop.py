"""A schedule's own stop condition ("이런 상태가 되면 멈춰 주세요").

The owner writes the condition. In every run the agent judges it and, when it is met, calls
``stop_this_schedule`` with a one-line reason. The call only records the request on the row of this
run: the schedule pauses when the run ends successfully (:func:`stop_on_success`), so a run that
fails, is refused or waits for an approval stops nothing until it ends. A manual run ("지금 실행")
records the judgement without pausing, so the owner can try the condition.

The run keeps the condition it started with, like its instruction, and the digest of what the owner
wrote. A condition edited while the run was going is not applied by that run, and one the input
check masked for the model still belongs to its schedule.
"""

from __future__ import annotations

import hashlib
import uuid

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.runtime_config import ScheduleStop
from app.authz.org_context import OrgContext
from app.database import async_session, tenant_session
from app.guardrails.detectors import mask_secret_spans
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.tools.risk import ToolRiskLevel, attach_tool_risk, risk_metadata_dict

NAME = "stop_this_schedule"
MAX_LENGTH = 500
_ENDED = ("success", "failed", "skipped", "canceled")


class _StopInput(BaseModel):
    reason: str = Field(
        min_length=1,
        max_length=MAX_LENGTH,
        description="멈춤 조건이 충족됐다고 판단한 근거 한 문장. 사용자가 예약 목록에서 읽습니다.",
    )


def normalize(value: str | None) -> str | None:
    """The stored condition: whitespace collapsed, ``None`` for "no condition"."""
    text = " ".join((value or "").split())
    if len(text) > MAX_LENGTH:
        raise ValueError(f"stop_condition must be at most {MAX_LENGTH} characters")
    return text or None


def digest(condition: str | None) -> str | None:
    return hashlib.sha256(condition.encode()).hexdigest() if condition else None


def stop_of(run: AgentTriggerRun) -> ScheduleStop | None:
    return ScheduleStop(run.id, run.stop_condition) if run.stop_condition else None


def prompt(stop: ScheduleStop) -> str:
    return (
        "## 예약 멈춤 조건\n"
        "이 대화는 예약으로 실행됩니다. 예약을 만든 사람이 다음 조건을 정했습니다.\n"
        f"<stop_condition>\n{stop.condition}\n</stop_condition>\n"
        "이번 실행에서 확인한 사실로 조건이 충족되었는지 판단하세요. 충족되었을 때만 "
        f"{NAME}을 한 번 부르고, 그렇게 판단한 이유를 한 문장으로 적으세요. 확인하지 못했거나 "
        "애매하면 부르지 마세요. 불러도 이번 실행은 계속됩니다. 요청받은 일을 끝까지 하고, "
        "답변에 조건이 충족되었다고 적으세요."
    )


def tool(stop: ScheduleStop, context: OrgContext) -> BaseTool:
    """Needs no approval: the owner asked for the pause and can undo it."""

    async def request_stop(reason: str) -> str:
        async with tenant_session(context, maker=async_session) as db:
            run = await db.scalar(
                select(AgentTriggerRun)
                .where(AgentTriggerRun.id == stop.trigger_run_id)
                .with_for_update()
            )
            if run is None or run.status in _ENDED:
                return "이미 끝난 실행이라 예약을 멈추지 못했습니다."
            text = mask_secret_spans(redact_protocol_data("messages", " ".join(reason.split())))
            run.stop_reason = text[:MAX_LENGTH]
            manual = run.source != "scheduled"
            await db.commit()
        if manual:
            return (
                "판단을 기록했습니다. 사용자가 직접 실행한 것이라 예약은 계속됩니다. "
                "남은 일을 마치고 조건이 충족됐다고 알려 주세요."
            )
        return (
            "이번 실행이 끝나면 예약을 일시정지합니다. "
            "남은 일을 마치고 조건이 충족됐다고 알려 주세요."
        )

    return attach_tool_risk(
        StructuredTool.from_function(
            coroutine=request_stop,
            name=NAME,
            description=(
                "이 예약의 멈춤 조건이 충족됐을 때만 부릅니다. "
                "이번 실행이 끝나면 예약이 일시정지됩니다."
            ),
            args_schema=_StopInput,
        ),
        risk_metadata_dict(ToolRiskLevel.READ_ONLY),
    )


async def waiting_stop(db: AsyncSession, conversation_id: uuid.UUID) -> ScheduleStop | None:
    """The stop of the schedule run whose approval a resumed chat run continues."""
    run = await db.scalar(
        select(AgentTriggerRun)
        .where(
            AgentTriggerRun.conversation_id == conversation_id,
            AgentTriggerRun.status == "waiting",
            AgentTriggerRun.stop_condition.is_not(None),
        )
        .order_by(AgentTriggerRun.started_at.desc())
        .limit(1)
    )
    return None if run is None else stop_of(run)


async def stop_on_success(db: AsyncSession, trigger: AgentTrigger, run_id: uuid.UUID) -> bool:
    """Pause ``trigger`` when its scheduled run asked for it; returns whether it did.

    Both rows are read here, not from the objects the executor holds: the tool wrote the request
    in its own session, and the owner may have edited or paused the schedule during the run.
    """
    asked = (
        await db.execute(
            select(
                AgentTriggerRun.source,
                AgentTriggerRun.stop_condition_sha256,
                AgentTriggerRun.stop_reason,
                AgentTrigger.status,
                AgentTrigger.stop_condition,
            )
            .join(AgentTrigger, AgentTrigger.id == AgentTriggerRun.trigger_id)
            .where(AgentTriggerRun.id == run_id)
            .with_for_update(of=AgentTrigger)
        )
    ).one_or_none()
    if (
        asked is None
        or asked.stop_reason is None
        or asked.source != "scheduled"
        or asked.status != "active"
        or digest(asked.stop_condition) != asked.stop_condition_sha256
    ):
        return False
    trigger.status = "paused"
    trigger.stop_reason = asked.stop_reason
    trigger.next_run_at = None
    return True


__all__ = [
    "MAX_LENGTH",
    "NAME",
    "digest",
    "normalize",
    "prompt",
    "stop_of",
    "stop_on_success",
    "tool",
    "waiting_stop",
]
