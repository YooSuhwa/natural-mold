"""Recheck the mounted skill set before each model request and filesystem tool."""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.tools import BaseTool

from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy, resolve_runtime_policy
from app.chat_recovery.fence import RunFence, current_run_fence


class SkillEvidenceGuard(AgentMiddleware):
    def __init__(self, verify: Callable[[], Awaitable[None]]):
        self.verify = verify
        self.executor: BaseTool | None = None
        self.owner: RunFence | None = None

    def binds(self, tool: BaseTool, policy: ResolvedRuntimePolicy) -> bool:
        from app.agent_runtime.skill_executor import RootGoalSkillTool

        return bool(
            tool is self.executor
            and isinstance(tool, RootGoalSkillTool)
            and tool.name == "execute_in_skill"
            and self.owner
            and self.owner == current_run_fence()
            and self.owner.contract_version == 1
            and self.owner.skill_policy_mode == "enforce"
            and policy == resolve_runtime_policy({"version": 1})
        )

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
