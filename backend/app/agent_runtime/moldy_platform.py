"""Private read tools for the currently admitted main conversation."""

import json
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PrivateAttr, ValidationError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as DatabaseTimeout
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_proposals import NAME as PROPOSE
from app.agent_runtime.moldy_proposals import ProposalRequest
from app.agent_runtime.moldy_visuals import NAME as VISUAL
from app.agent_runtime.moldy_visuals import VisualRequest
from app.agent_runtime.runtime import tool_texts
from app.chat_recovery.fence import RunFence, current_run_fence, lock_run_fence, open_run_session
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.tools.risk import RISK_METADATA_KEY, ToolRiskLevel, risk_metadata_dict

NAME = "moldy_platform_read"
PROMPT = tool_texts.MAIN_CHAT


@dataclass(frozen=True)
class Boundary:
    cutoff: int
    topics: tuple[str, ...]
    overflow: bool = False


class PlatformRead(StructuredTool):
    _record: Callable[[Boundary], Awaitable[str]] | None = PrivateAttr(default=None)

    def attach_recorder(self, record: Callable[[Boundary], Awaitable[str]]) -> None:
        if self.name != NAME or self._record is not None:
            raise ValueError("invalid_main_reader")
        self._record = record

    async def record(self, boundary: Boundary) -> bool:
        if not self._record:
            return False
        result = json.loads(await self._record(boundary))
        return bool(result.get("revision"))


class ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "agent",
        "conversation",
        "skill",
        "tool",
        "mcp_tool",
        "room",
        "selected",
        "recent_sessions",
        "history",
        "history_range",
        "decisions",
        "summary",
        "active_work",
        "usage",
        "approvals",
        "running",
        "waiting",
        "failed",
    ] = Field(description=tool_texts.READ_FIELDS["kind"])
    query: str = Field(
        default="",
        max_length=120,
        description=tool_texts.READ_FIELDS["query"],
    )
    as_of: AwareDatetime | None = Field(
        default=None,
        description=tool_texts.READ_FIELDS["as_of"],
    )
    since: AwareDatetime | None = Field(default=None, description=tool_texts.READ_FIELDS["since"])
    cursor: str | None = Field(
        default=None,
        max_length=96,
        description=tool_texts.READ_FIELDS["cursor"],
    )


def invalid_main_arguments(tool: PlatformRead, name: str, args: object) -> bool:
    schema = {NAME: ReadRequest, VISUAL: VisualRequest, PROPOSE: ProposalRequest}.get(name)
    if schema is None or tool.name != name or tool.args_schema is not schema:
        return False
    try:
        schema.model_validate(args)
    except ValidationError:
        return True
    return False


Reader = Callable[
    [AsyncSession, ConversationRun, ReadRequest | VisualRequest | ProposalRequest | Boundary],
    Awaitable[dict],
]


_reader: ContextVar[tuple[RunFence, Reader] | None] = ContextVar("main_reader", default=None)


@contextmanager
def main_tools_scope(fence: RunFence, read: Reader) -> Iterator[None]:
    from app.conversation_gate.main_visuals import visual_scope

    token = _reader.set((fence, read))
    try:
        with visual_scope(fence):
            yield
    finally:
        _reader.reset(token)


def bound_reader(fence: RunFence) -> Reader | None:
    bound = _reader.get()
    return bound[1] if bound and bound[0] is fence else None


def _lookup_guidance(request: ReadRequest, result: dict) -> str | None:
    if result.get("links_in_app") is True:
        hint = (
            "The app displays authorized links. Include every exact agent name in plain text "
            "without writing agent links or IDs."
        )
        if (
            not result.get("explicit")
            and request.kind in ("agent", "conversation")
            and (len(result["items"]) > 1 or result.get("more"))
        ):
            return hint + " End by asking the user to choose. Do not choose or delegate."
        return hint
    if request.kind != "agent" or request.cursor or result.get("explicit"):
        return None
    items = result.get("items")
    if not isinstance(items, list):
        return None
    if not items:
        return (
            "Ask one question in the user's language. "
            "예를 들어 “기억나는 역할이나 대화 제목이 있나요?”라고 물어보세요."
        )
    if len(items) > 1 or result.get("more"):
        return (
            "Show each candidate as a clickable [name](url) link. Use every name and URL "
            "exactly as provided. End with a question asking the user to select one of the "
            "links. Do not choose or delegate."
        )
    return None


def reference_result(request: ReadRequest, result: dict) -> dict:
    response = {"reference_only": True, **result}
    if request.kind == "usage" and "usage" in result:
        response["how_to_read"] = tool_texts.USAGE
    if request.kind == "decisions" and result.get("items") == [] and not request.cursor:
        response["search_hint"] = (
            "No matching decision. If the question names an entity, retry once using only that "
            "name instead of the attribute. Preserve explicit dates. Never repeat a query."
        )
    elif hint := _lookup_guidance(request, result):
        response["search_hint"] = hint
    return response


async def _invoke(
    read: Reader, request: ReadRequest | VisualRequest | ProposalRequest | Boundary
) -> str:
    fence = current_run_fence()
    if not fence or fence.contract_version != 1:
        raise conversation_not_found()
    try:
        async with open_run_session(fence) as db:
            run = await lock_run_fence(db, fence)
            try:
                result = await read(db, run, request)
            except (TimeoutError, DatabaseTimeout, InterfaceError, OperationalError):
                if not isinstance(request, ReadRequest):
                    raise
                return json.dumps({"unavailable": True})
            directory = isinstance(request, ReadRequest) and result.get("links_in_app") is True
            if directory:
                await db.flush([run])
            if (
                directory
                or isinstance(request, (Boundary, ProposalRequest))
                or (
                    isinstance(request, ReadRequest)
                    and request.kind
                    in (
                        "history",
                        "history_range",
                        "decisions",
                        "summary",
                    )
                )
            ):
                await lock_run_fence(db, fence)
                await db.commit()
    except AppError:
        return json.dumps({"unavailable": True})
    if isinstance(request, ReadRequest):
        result = reference_result(request, result)
    elif isinstance(request, VisualRequest):
        from app.conversation_gate.main_visuals import remember

        remember(fence, request, result)
    return json.dumps(result, ensure_ascii=False)


def visual_tool(read: Reader) -> StructuredTool:
    async def render(**kwargs) -> str:
        return await _invoke(read, VisualRequest.model_validate(kwargs))

    return PlatformRead.from_function(
        coroutine=render,
        name=VISUAL,
        description=tool_texts.VISUAL,
        args_schema=VisualRequest,
        metadata={RISK_METADATA_KEY: risk_metadata_dict(ToolRiskLevel.READ_ONLY)},
    )


def tool(read: Reader) -> StructuredTool:
    async def lookup(**kwargs) -> str:
        return await _invoke(read, ReadRequest.model_validate(kwargs))

    async def record(boundary: Boundary) -> str:
        return await _invoke(read, boundary)

    value = PlatformRead.from_function(
        coroutine=lookup,
        name=NAME,
        description=tool_texts.READ,
        args_schema=ReadRequest,
        metadata={RISK_METADATA_KEY: risk_metadata_dict(ToolRiskLevel.READ_ONLY)},
    )

    if not isinstance(value, PlatformRead):
        raise TypeError("invalid_main_reader")
    value.attach_recorder(record)
    return value


def proposal_tool(read: Reader) -> StructuredTool:
    async def suggest(**kwargs) -> str:
        return await _invoke(read, ProposalRequest.model_validate(kwargs))

    return PlatformRead.from_function(
        coroutine=suggest,
        name=PROPOSE,
        description=tool_texts.PROPOSE,
        args_schema=ProposalRequest,
        metadata={RISK_METADATA_KEY: risk_metadata_dict(ToolRiskLevel.READ_ONLY)},
    )
