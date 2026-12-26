from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import PrivateAttr

from app.agent_runtime.runtime.middleware_slots import SUMMARY_SLOT
from app.agent_runtime.runtime.model_response_content import limit_in_metadata
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.skill_evaluation_tools import (
    MAX_STEPS,
    EvaluationToolGate,
    ExecuteCommand,
    TrialStopped,
)
from app.execution_digest import canonical_bytes
from app.observability.conversation_privacy import private_text_diagnostics
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.evaluation_routes import LIMITS

if TYPE_CHECKING:
    from app.skills.intake.agent_transport import PaidReply
    from app.skills.intake.agent_workspace import TrialWorkspace


INPUT_LIMIT, OUTPUT_LIMIT = LIMITS["agent"]
SYSTEM_LIMIT = 16384


class TrialCaller(Protocol):
    async def request(
        self,
        slot: str,
        *,
        messages: list[BaseMessage],
        tools: list[dict],
        input_limit: int,
        output_limit: int,
    ) -> PaidReply: ...


@dataclass(frozen=True, slots=True)
class TrialResult:
    answer: str | None = field(repr=False)
    reason_code: str | None


class _TrialHistory(AgentMiddleware):
    @property
    def name(self) -> str:
        return SUMMARY_SLOT

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        return await handler(request)


def _wire_message(message: BaseMessage) -> dict:
    data: dict = {"role": message.type, "content": message.content}
    if isinstance(message, AIMessage) and message.tool_calls:
        data["tool_calls"] = message.tool_calls
    elif isinstance(message, ToolMessage):
        data["tool_call_id"] = message.tool_call_id
    return data


class MeteredEvaluationModel(BaseChatModel):
    _caller: TrialCaller = PrivateAttr()
    _prefix: str = PrivateAttr()
    _gate: EvaluationToolGate = PrivateAttr()
    _sent: int = PrivateAttr(default=0)

    def __init__(self, caller: TrialCaller, prefix: str, gate: EvaluationToolGate):
        super().__init__(cache=False, disable_streaming=True)
        self._caller = caller
        self._prefix = prefix
        self._gate = gate

    @property
    def _llm_type(self) -> str:
        return "skill-evaluation"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Any:
        if list(tools) != self._gate.definitions:
            raise TrialStopped("evaluation_changed")
        return self.bind(tools=self._gate.definitions)

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise RuntimeError("asynchronous_evaluation_only")

    async def _agenerate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        tools = kwargs.get("tools")
        if (
            self._sent >= MAX_STEPS
            or self._gate.step_count != self._sent + 1
            or not isinstance(tools, list)
            or tools != self._gate.definitions
            or len(messages) < 2
            or not isinstance(messages[0], SystemMessage)
            or messages[0].content != self._gate.prompt
            or not isinstance(messages[1], HumanMessage)
            or messages[1].content != self._gate.record.record["steps"][0]["message"]
            or any(not isinstance(m, AIMessage | ToolMessage) for m in messages[2:])
            or sum(isinstance(m, AIMessage) for m in messages) != self._sent
        ):
            raise TrialStopped("evaluation_changed")
        wire = [_wire_message(m) for m in messages]
        if len(canonical_bytes({"messages": wire, "tools": tools})) > INPUT_LIMIT:
            raise TrialStopped("context_limit")
        slot = f"{self._prefix}/{self._sent}"
        self._sent += 1
        reply = await self._caller.request(
            slot, messages=messages, tools=tools, input_limit=INPUT_LIMIT, output_limit=OUTPUT_LIMIT
        )
        if reply.reason_code is not None:
            raise TrialStopped(reply.reason_code)
        if not isinstance(reply.message, AIMessage) or limit_in_metadata(
            {"finish_reason": reply.finish_reason}
        ):
            raise TrialStopped("invalid_tool_call")
        message = reply.message.model_copy(update={"id": None})
        return ChatResult(generations=[ChatGeneration(message=message)])


async def run_trial(
    *,
    caller: TrialCaller,
    workspace: TrialWorkspace,
    record: AgentRecord,
    case_index: int,
    repeat_index: int,
    execute: ExecuteCommand | None = None,
    skill_name: str = "",
    description: str = "",
) -> TrialResult:
    if (
        record.session_id != str(workspace.trial_id)
        or record.skill != workspace.slug
        or len(record.record["steps"]) != 1
        or record.commands
        or record.accesses
        or record.policy_violation
        or record.invalid_results
        or workspace.outputs
    ):
        raise ValueError("invalid_evaluation_trial")
    workspace.verify()
    arm = "with_skill" if workspace.has_skill else "without_skill"
    gate = EvaluationToolGate(workspace, record, execute, skill_name, description)
    if len(canonical_bytes({"system": gate.prompt, "tools": gate.definitions})) > SYSTEM_LIMIT:
        return TrialResult(None, "context_limit")
    prefix = f"agent/{case_index}/{repeat_index}/{arm}"
    model = MeteredEvaluationModel(caller, prefix, gate)
    with private_text_diagnostics():
        graph = build_agent(
            model,
            [],
            gate.prompt,
            checkpointer=InMemorySaver(),
            middleware=[_TrialHistory(), gate],
            permissions=[],
        )
        try:
            await graph.ainvoke(
                {"messages": [HumanMessage(record.record["steps"][0]["message"])]},
                config={"configurable": {"thread_id": record.session_id}, "callbacks": []},
                durability="sync",
            )
        except TrialStopped as exc:
            return TrialResult(None, str(exc))
        except ModelRefusalError:
            return TrialResult(None, "provider_blocked")
        if not gate.answer:
            return TrialResult(None, "invalid_tool_call")
        return TrialResult(gate.answer, None)
