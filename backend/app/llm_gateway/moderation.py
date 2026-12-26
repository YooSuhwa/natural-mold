"""Record moderation per invocation without putting a user's scope in the SDK cache."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from .adapters import metered_guard, reported_usage, send_once
from .contracts import CallSpec, Route

if TYPE_CHECKING:
    from openai.types import ModerationCreateResponse

    from app.agent_runtime.runtime_config import AgentConfig


@dataclass(frozen=True, slots=True)
class Moderation:
    spec: CallSpec
    route: Route

    @classmethod
    def for_agent(
        cls,
        cfg: AgentConfig,
        *,
        model_name: str,
        base_url: str,
        model_id: UUID | None = None,
    ) -> Moderation:
        context = cfg.org_context
        run_id = cfg.room_execution.run_id if cfg.room_execution else None
        if cfg.conversation_run_id:
            run_id = UUID(cfg.conversation_run_id)
        spec = CallSpec(
            "moderation",
            context.tenant_id,
            context.org_id,
            context.user_id,
            UUID(cfg.agent_id) if cfg.agent_id else None,
            run_id,
        )
        credential = cfg.resolved_model_credential_id or cfg.llm_credential_id
        route = Route(
            "openai",
            model_name,
            "",
            base_url=base_url,
            model_id=model_id,
            credential_id=UUID(credential) if credential else None,
        )
        return cls(spec, route)

    async def send(
        self,
        text: str,
        model: str,
        attempt: Callable[[], Awaitable[ModerationCreateResponse]],
    ) -> ModerationCreateResponse:
        if model != self.route.model_name:
            raise PermissionError("moderation_model_changed")
        return await send_once(
            metered_guard(self.spec, self.route),
            attempt,
            measure=lambda response: reported_usage(response.model_dump()),
            input_tokens=(len(text) + 1) // 2,
        )

    def bind(self, params: dict[str, Any]) -> None:
        params["client"] = _Client(_Sync(self, params["client"]))
        params["async_client"] = _Client(_Async(self, params["async_client"]))


@dataclass(frozen=True, slots=True)
class _Client[Resource]:
    moderations: Resource


@dataclass(frozen=True, slots=True)
class _Sync:
    call: Moderation
    client: Any = field(repr=False)

    def create(self, *, input: str, model: str) -> ModerationCreateResponse:
        async def attempt() -> ModerationCreateResponse:
            return await asyncio.to_thread(self.client.moderations.create, input=input, model=model)

        return asyncio.run(self.call.send(input, model, attempt))


@dataclass(frozen=True, slots=True)
class _Async:
    call: Moderation
    client: Any = field(repr=False)

    async def create(self, *, input: str, model: str) -> ModerationCreateResponse:
        return await self.call.send(
            input, model, lambda: self.client.moderations.create(input=input, model=model)
        )
