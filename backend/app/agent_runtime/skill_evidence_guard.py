"""Recheck the mounted skill set before each model request and filesystem tool."""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware


class SkillEvidenceGuard(AgentMiddleware):
    def __init__(self, verify: Callable[[], Awaitable[None]]):
        self.verify = verify

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        await self.verify()
        return await handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        await self.verify()
        return await handler(request)

    def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        raise PermissionError("skill_requires_async_admission")

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        raise PermissionError("skill_requires_async_admission")
