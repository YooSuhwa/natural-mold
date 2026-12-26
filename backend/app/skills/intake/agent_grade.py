from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.agent_runtime.runtime.model_response_content import hit_output_limit
from app.execution_digest import canonical_bytes

from . import paid
from .evaluation import grade
from .evaluation_routes import LIMITS

PROMPT_VERSION = "independent-5"

if TYPE_CHECKING:
    from app.agent_runtime.skill_evaluation_agent import TrialCaller

    class GradeFiles(Protocol):
        def files(self) -> list[dict]: ...

    class GradeCaller(TrialCaller, Protocol):
        @property
        def workspace(self) -> GradeFiles: ...


def grading_instructions() -> str:
    return (
        "Judge the requested outcome. The files field lists actual output file names. "
        "Check requested files against this list. You see the final answer, including "
        "all content inside inline code and fenced code blocks. Compare the answer "
        "item by item against the expected result, checking values, types, counts, "
        "order and required formatting. Do not impose unspecified whitespace or layout "
        "rules. Execution is assessed separately. "
        "Require execution logs or a process explanation only if explicitly requested "
        "in the final answer. For a mismatch, distinguish the expected value from the "
        "observed value in the reason.\n"
        + paid.grading_prompt(PROMPT_VERSION)
        + "\nOutput only the raw verdict object, even when the answer is Markdown. "
        "Its first character must be { and its last character must be }. "
        "Use no backticks or surrounding text."
    )


def grading_messages(case: dict, answer: str, files: list[str]) -> list[BaseMessage]:
    payload = {
        "task": case["input"],
        "expected": case["expected"],
        "answer": answer,
        "files": files,
    }
    body = canonical_bytes(payload).decode()
    return [SystemMessage(grading_instructions()), HumanMessage(body)]


async def grade_goal(
    caller: GradeCaller,
    *,
    case: dict,
    answer: str,
    case_index: int,
    repeat_index: int,
    arm: str,
) -> tuple[dict | None, str | None]:
    if not paid.positive(case) or not paid.has_goal(case):
        return None, None
    files = [item["name"] for item in caller.workspace.files()]
    input_limit, output_limit = LIMITS["grade"]
    for attempt in range(2):
        reply = await caller.request(
            f"grade/{case_index}/{repeat_index}/{arm}/{attempt}",
            messages=grading_messages(case, answer, files),
            tools=[],
            input_limit=input_limit,
            output_limit=output_limit,
        )
        if reply.reason_code:
            return None, reply.reason_code
        if reply.cost_usd is None:
            return None, "provider_unknown"
        message = reply.message
        if (
            not isinstance(message, AIMessage)
            or reply.finish_reason not in ("stop", "end_turn")
            or hit_output_limit(message)
            or message.tool_calls
            or message.invalid_tool_calls
            or not isinstance(message.content, str)
            or not message.content.strip()
        ):
            return None, "invalid_tool_call"
        try:
            return grade(message.content, with_reason=True), None
        except (ValueError, TypeError, RecursionError):
            continue
    return None, "grader_error"
