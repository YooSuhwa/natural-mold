"""Assistant 쓰기 도구 — 공유 컨텍스트.

클로저 캡처(agent_id/user_id/async_session_factory) 대신 명시적 객체로 전달한다.
`session_factory`는 `build_write_tools`가 호출 시점에 패키지 전역
`async_session_factory`를 읽어 주입한다 (테스트 monkeypatch 표면 유지 —
그룹 모듈이 `async_session_factory`를 직접 import하면 patch를 우회하므로 금지).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.tools.helpers import get_agent_with_eager_load
from app.authz.agent_access import is_owner
from app.authz.agent_owner_settings import changed_owner_settings
from app.authz.assistant_scope import WRITE
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import require_execution_prefix
from app.models.agent import Agent

_OWNER_SETTING_NAMES: Final = {
    "model_connection": "모델 연결",
    "identity_mode": "credential 사용 방식",
    "recursion_limit": "재귀 한도",
    "human_in_the_loop": "사용자 승인 게이트",
    "pii": "PII 보호",
    "model_call_limit": "모델 호출 제한",
    "tool_call_limit": "도구 호출 제한",
}


@dataclass(frozen=True, slots=True)
class WriteToolContext:
    """쓰기 도구 그룹 빌더가 공유하는 실행 컨텍스트."""

    session_factory: Callable[[], AsyncSession]
    agent_id: uuid.UUID
    org_context: OrgContext
    dedicated_chat: bool = False

    @property
    def user_id(self) -> uuid.UUID:
        return self.org_context.user_id


async def get_agent_with_session(
    ctx: WriteToolContext,
    session: AsyncSession,
) -> Agent | None:
    """The target agent for a write tool; the actor needs ``can_edit`` (plan 11.7)."""
    if ctx.dedicated_chat:
        await require_execution_prefix(session, ctx.org_context)
    return await get_agent_with_eager_load(session, ctx.agent_id, ctx.org_context, permission=WRITE)


async def owner_refusal(
    ctx: WriteToolContext, session: AsyncSession, agent: Agent, **changes: Any
) -> str | None:
    """The answer when ``changes`` touch what only the agent's owner may change. They were
    built on the values ``agent`` was read with, so they are also refused once somebody
    saved newer ones; the row stays locked until the caller commits."""
    if is_owner(agent, ctx.org_context):
        return None
    latest = (
        await session.execute(
            select(*(getattr(Agent, name) for name in changes))
            .where(Agent.id == agent.id)
            .with_for_update()
            .execution_options(autoflush=False)
        )
    ).one()
    if any(getattr(latest, name) != getattr(agent, name) for name in changes):
        return "다른 사람이 방금 이 설정을 바꿨습니다. 바꾸지 않았으니 다시 시도해 주세요."
    changed = changed_owner_settings(agent, ctx.org_context, **changes)
    if not changed:
        return None
    return owner_only_answer(changed)


def owner_only_answer(settings: list[str]) -> str:
    names = ", ".join(_OWNER_SETTING_NAMES.get(name, name) for name in settings)
    return (
        f"소유자만 바꿀 수 있는 설정입니다: {names}. 바꾸지 않았습니다. 소유자에게 부탁해 주세요."
    )
