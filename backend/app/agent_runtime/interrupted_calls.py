"""Tell the model which interrupted call may have been processed.

Deep Agents closes a call that has no result before the next turn, saying that it may have been
cancelled. A write that left may have taken effect instead, and so may one that ended beside the
call that stopped the turn, but a model that reads "cancelled" sends it again. Its receipt tells
them apart. An answer can say in words that the call failed and a receipt does not tell a lookup
from a write, so the text claims neither.

The receipts belong to the run, so a leased run, which no worker owns, is told the same.
"""

from typing import Any
from uuid import UUID

from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain.agents.middleware import AgentState
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.config import get_config
from langgraph.runtime import Runtime

from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.agent_runtime.tools.ask_user import ask_user
from app.chat_recovery.fence import current_run_fence
from app.chat_recovery.receipts import call_endings
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from app.tool_gateway.dispatch import run_session


def _current_run() -> tuple[UUID, UUID] | None:
    """The company and the id of the run on this turn, as its tool calls are recorded."""
    if fence := current_run_fence():
        return fence.tenant.tenant_id, fence.run_id
    configurable = get_config().get("configurable", {})
    try:
        return (
            UUID(str(configurable.get(CHECKPOINT_TENANT_KEY))),
            UUID(str(configurable.get("moldy_run_id"))),
        )
    except ValueError:
        return None


class InterruptedCalls(PatchToolCallsMiddleware):
    @property
    def name(self) -> str:
        """Takes the framework's slot, and keeps the node name saved repairs are read by."""
        return PatchToolCallsMiddleware.__name__

    async def abefore_agent(
        self, state: AgentState[Any], runtime: Runtime[Any]
    ) -> dict[str, Any] | None:
        update = self.before_agent(state, runtime)
        if update is None or (run := _current_run()) is None:
            return update
        tenant_id, run_id = run
        answered = {m.tool_call_id for m in state["messages"] if isinstance(m, ToolMessage)}
        asked = {
            call["id"]
            for m in state["messages"]
            if isinstance(m, AIMessage)
            for call in m.tool_calls
            if call["id"]
        }
        closed = {
            m.tool_call_id: m
            for m in update["messages"]
            if isinstance(m, ToolMessage)
            and m.tool_call_id not in answered
            and m.name != ask_user.name
        }
        async with run_session(tenant_id) as db:
            endings = await call_endings(db, tenant_id, run_id, closed, asked=asked)
        for call_id, ending in endings.items():
            message = closed[call_id]
            ended = (
                "호출은 끝났지만 결과가 남지 않았습니다"
                if ending == "finished"
                else "호출의 결과를 받지 못했습니다"
            )
            message.content = (
                f"{message.name} {ended}. 조회였다면 다시 호출해도 됩니다. {MAY_HAVE_RUN}"
            )
        return update


__all__ = ["InterruptedCalls"]
