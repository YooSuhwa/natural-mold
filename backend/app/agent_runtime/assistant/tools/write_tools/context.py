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

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.tools.helpers import get_agent_with_eager_load
from app.authz.assistant_scope import WRITE
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import require_execution_prefix
from app.models.agent import Agent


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
