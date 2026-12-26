from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from app.agent_runtime.skill_evaluation_tools import evaluation_instructions
from app.exceptions import AppError
from app.execution_digest import canonical_bytes, digest
from app.models.skill import Skill
from app.schemas.skill_builder import JsonValue

from . import agent_file_tools, agent_transport, paid
from .agent_grade import grading_messages
from .agent_record import AgentRecord
from .evidence import held

PROMPT_VERSION = "independent-5"


def _context_limit() -> AppError:
    return AppError(
        "context_limit", "평가 입력을 줄이거나 입력 한도가 더 큰 모델을 선택해 주세요.", 409
    )


def _check_request(route: dict, messages: list[BaseMessage], tools: list[dict]) -> None:
    try:
        agent_transport.prepare_call(
            route=route,
            messages=messages,
            tools=tools,
            input_limit=route["input_limit"],
            output_limit=route["output_limit"],
        )
    except agent_transport.PreparationError as exc:
        if exc.reason_code == "context_limit":
            raise _context_limit() from None
        raise held() from None


def check(skill: Skill, routes: dict, selected: Sequence[JsonValue] = ()) -> str:
    from app.agent_runtime.skill_evaluation_agent import SYSTEM_LIMIT

    prompt, definitions = evaluation_instructions(
        agent_file_tools.schemas(),
        slug=skill.slug,
        skill_name=skill.name,
        description=skill.description or "",
    )
    runner = routes["agent"]
    instructions = canonical_bytes({"system": prompt, "tools": definitions})
    if len(instructions) > min(SYSTEM_LIMIT, runner["input_limit"]):
        raise _context_limit()
    for case in selected:
        if not isinstance(case, dict):
            raise held()
        task = case["input"]
        if not isinstance(task, str | dict):
            raise held()
        record = AgentRecord("", skill.slug, task)
        message = record.record["steps"][0]["message"]
        _check_request(runner, [SystemMessage(prompt), HumanMessage(message)], definitions)
        if paid.positive(case) and paid.has_goal(case):
            _check_request(routes["grade"], grading_messages(case, "", []), [])
    return digest([prompt, definitions, paid.grading_prompt(PROMPT_VERSION)])
