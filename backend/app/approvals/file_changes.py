"""File approvals of a run nobody watches: a new file is free, a file that was there asks.

A scheduled run, an Agent API call or a workflow step may write its own new files and keep
working on them. Changing a file that was there before follows the run path's approval
setting, as every other call does (``app/approvals/unattended.py``): it waits for the inbox
or is answered BLOCKED. A setting for the tool itself ("always ask", a rule, the company's
always-ask list, a guardrail rule) still holds for new files. A subagent follows the same
answer as the run.

What the run made is kept as path → content hashes in the graph state (``FILES``). It is saved
together with the write that made it, goes down to subagents and comes back with their
answer, and starts empty with every new run, not with a resumed one. A file somebody else
changed in the meantime has none of those hashes and counts as one that was there. So does
a file that another tool (a skill's script) made during the run.

The approval step asks its question again when the run resumes, and an answer that flips
would skip a rejection. ``FileApprovalStep`` therefore decides once per call and saves that
with the model's answer (``ASKS``); a call nobody decided on asks. A call that did not ask
is checked again by ``FileChangeGate`` right before it writes. An approval is for the file
as it was when the call asked: if somebody else changed it since, the call is not made and
the agent has to ask again. The change it approved does not make the file the run's own, so
the next change to that file asks as well.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Annotated, Any, Final, NotRequired, TypedDict

from deepagents.backends.utils import validate_path
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain.agents.middleware.types import ExtendedModelResponse, PrivateStateAttr
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.config import get_config
from langgraph.types import Command, Overwrite

from app.approvals.tool_modes import ToolApprovalPlan, args_text, legacy_always_from
from app.guardrails.tool_risk import DEFAULT_ACTIONS, RiskAction, ToolRiskPolicy, level_of
from app.tools.keys import builtin_key, ref_of
from app.tools.risk import default_deepagents_interrupt_policy

if TYPE_CHECKING:
    from app.guardrails.middleware import Guard

FILE_TOOLS: Final = ("write_file", "edit_file")
FILES: Final = "moldy_run_files"
ASKS: Final = "moldy_file_asks"
_RELAXABLE: Final[RiskAction] = "approval_relaxable"
_UNREADABLE: Final = "unreadable"
_DEFAULT_ASKS: Final = frozenset({"company_forced", "risk_default"})
_BLOCKED: Final = (
    "이 실행이 직접 쓰지 않은 파일은 사람의 승인 없이 바꿀 수 없습니다. "
    "결과는 새 파일로 저장하거나, 사람이 할 일로 남기세요."
)
_CHANGED: Final = (
    "요청한 뒤에 파일이 달라져 실행하지 않았습니다. 이 실행이 직접 쓰지 않은 파일은 사람의 승인을 "
    "받아야 바꿀 수 있습니다. 파일을 다시 읽고 필요하면 한 번 더 요청하세요."
)


def _merged(old: dict[str, list[str]] | None, new: dict[str, list[str]] | None) -> dict[str, Any]:
    """Both sides' contents: subagents that ran side by side each bring back their own view."""
    left, right = old or {}, new or {}
    return {path: sorted({*left.get(path, ()), *right.get(path, ())}) for path in {**left, **right}}


class Asked(TypedDict):
    """A call that asks, and the file it asks about (``None``: there is none yet)."""

    path: str | None
    digest: str | None


class FileChangeState(AgentState[Any]):
    moldy_run_files: NotRequired[Annotated[dict[str, list[str]], _merged]]
    moldy_file_asks: NotRequired[Annotated[dict[str, bool | Asked], PrivateStateAttr]]


def _path(raw: Any) -> str | None:
    """The file a call names, as the tool reads it; ``None`` for one the tool refuses."""
    try:
        return validate_path(raw)
    except (TypeError, ValueError, AttributeError):
        return None


def _asks(call: Mapping[str, Any], state: Any) -> bool | Asked:
    """What was decided for this call; one nobody decided on asks."""
    return ((state or {}).get(ASKS) or {}).get(str(call.get("id")), True)


@dataclass(frozen=True, slots=True)
class RunFiles:
    """The files one run made, as one agent of it sees them."""

    backend: Any
    made: dict[str, set[str]] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def digest(self, path: str) -> str | None:
        [found] = await self.backend.adownload_files([path])
        if found.error == "file_not_found":
            return None
        if found.error or found.content is None:
            return _UNREADABLE
        return hashlib.sha256(found.content).hexdigest()

    async def free(self, path: str, state: Any) -> bool:
        """Whether writing ``path`` changes nothing that was there before the run."""
        digest = await self.digest(path)
        if digest is None:
            return True
        saved = ((state or {}).get(FILES) or {}).get(path) or ()
        return digest in self.made.get(path, ()) or digest in saved

    async def changed(self, path: str, asked: bool | Asked) -> bool:
        """Whether the file is no longer the one a person was asked about. A path the person
        chose instead is their decision."""
        if not isinstance(asked, dict) or asked["path"] != path:
            return False
        return await self.digest(path) != asked["digest"]

    async def record(self, path: str) -> None:
        """Keep the file as this run's own, saved with the result of the call that wrote it."""
        from langgraph._internal._constants import CONFIG_KEY_SEND

        digest = await self.digest(path)
        if digest is None or digest == _UNREADABLE:
            return
        self.made.setdefault(path, set()).add(digest)
        get_config().get("configurable", {})[CONFIG_KEY_SEND]([(FILES, {path: [digest]})])


class FileApprovalStep(AgentMiddleware[Any, Any, Any]):
    """Decides which file calls of an answer ask, and saves that with the answer."""

    state_schema = FileChangeState

    def __init__(
        self, files: RunFiles, names: frozenset[str], *, root: bool, guard: Guard | None = None
    ) -> None:
        super().__init__()
        self.files = files
        self.names = names
        self.root = root
        self.guard = guard

    async def abefore_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        if not self.root:
            return None
        self.files.made.clear()
        return {FILES: Overwrite({})}

    async def _call_path(self, call: Mapping[str, Any]) -> str | None:
        raw = (call.get("args") or {}).get("file_path")
        if self.guard is not None and isinstance(raw, str):
            raw = await self.guard.restore(raw, for_tools=True)
        return _path(raw)

    async def awrap_model_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        response = await handler(request)
        asks: dict[str, bool | Asked] = {}
        new: set[str] = set()
        for message in response.result:
            for call in message.tool_calls if isinstance(message, AIMessage) else ():
                if call["name"] not in FILE_TOOLS:
                    continue
                path = await self._call_path(call)
                free = path is None or path in new or await self.files.free(path, request.state)
                if free and path is not None:
                    new.add(path)
                key = str(call.get("id"))
                if asks.get(key):
                    continue
                if free and call["name"] in self.names:
                    asks[key] = False
                    continue
                digest = None if path is None else await self.files.digest(path)
                asks[key] = {"path": path, "digest": digest}
        return ExtendedModelResponse(response, Command(update={ASKS: asks}))


class FileChangeGate(AgentMiddleware[Any, Any, Any]):
    """Keeps a file the run did not make unless a person was asked about this very call."""

    state_schema = FileChangeState

    def __init__(self, files: RunFiles, names: frozenset[str], *, waits: bool) -> None:
        super().__init__()
        self.files = files
        self.names = names
        self.waits = waits

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        call = request.tool_call
        name = call["name"]
        path = _path((call.get("args") or {}).get("file_path")) if name in FILE_TOOLS else None
        if path is None:
            return await handler(request)
        async with self.files.lock:
            free = await self.files.free(path, request.state)
            asked = self.waits and _asks(call, request.state)
            if name in self.names and not free and not asked:
                return _refused(call, _CHANGED if self.waits else _BLOCKED)
            if not free and await self.files.changed(path, asked):
                return _refused(call, _CHANGED)
            result = await handler(request)
            if free and getattr(result, "status", None) != "error":
                await self.files.record(path)
            return result


def _refused(call: Mapping[str, Any], reason: str) -> ToolMessage:
    body = {
        "status": "blocked",
        "reason": reason,
        "tool": call["name"],
        "required_approval": True,
    }
    return ToolMessage(
        content=json.dumps(body, ensure_ascii=False),
        tool_call_id=str(call.get("id") or ""),
        name=call["name"],
        status="error",
    )


def _only_changes(entry: Mapping[str, Any]) -> dict[str, Any]:
    def when(request: Any) -> bool:
        return bool(_asks(request.tool_call, request.state))

    def description(tool_call: Any, _state: Any, _runtime: Any) -> str:
        return (
            "승인이 필요합니다 (이 실행이 직접 쓰지 않은 파일을 바꿉니다).\n\n"
            f"도구: {tool_call.get('name')}\n인자: {args_text(tool_call.get('args'))}"
        )

    return {**entry, "when": when, "description": description}


def asks_only_for_changes(name: str, plan: ToolApprovalPlan) -> bool:
    """Whether an unattended run asks before this file tool only because of its risk level.

    What somebody set for the tool itself holds for new files too. The company's action for
    the level comes before those settings, so they are read again without it.
    """
    decision = plan.decide(name)
    if name not in FILE_TOOLS or decision.kind != "ask" or decision.layer not in _DEFAULT_ASKS:
        return False
    company = plan.company or ToolRiskPolicy(DEFAULT_ACTIONS)
    allowed = getattr(company.tool_policy(ref_of(name)), "allowed", None)
    if allowed is not None and "never" not in allowed:
        return False
    actions = {**company.actions, level_of(name).value: _RELAXABLE}
    own = replace(plan, company=replace(company, actions=actions)).decide(name)
    return own.kind == "auto" or own.layer in _DEFAULT_ASKS


def file_policy(
    interrupt_on: Mapping[str, Any], plan: ToolApprovalPlan
) -> tuple[dict[str, Any], frozenset[str]]:
    """The root's ``interrupt_on`` asking for a file only where the call changes one that was
    there, and the tools it did that for."""
    result = dict(interrupt_on)
    names = set()
    for name in FILE_TOOLS:
        entry = result.get(name)
        if isinstance(entry, Mapping) and entry and asks_only_for_changes(name, plan):
            result[name] = _only_changes(entry)
            names.add(name)
    return result, frozenset(names)


def _child_policy(
    own: Mapping[str, Any], root: Mapping[str, Any], plan: ToolApprovalPlan
) -> dict[str, Any]:
    """A subagent's file tools at their default ask follow the run's answer."""
    result = dict(own)
    defaults = default_deepagents_interrupt_policy()
    for name in FILE_TOOLS:
        entry = result.get(name)
        if entry != defaults[name]:
            continue
        if root.get(name):
            result[name] = root[name]
        elif plan.decide(name).kind == "auto":
            result.pop(name)
    return result


def as_the_agent(
    own: Mapping[str, Any], root: Mapping[str, Any], plan: ToolApprovalPlan
) -> dict[str, Any]:
    """The policy of ``general-purpose``, which is the agent itself in another context.

    It asks wherever the agent does, and about files exactly as the agent's settings say.
    What a person allowed for one conversation stays with the agent they talk to.
    """
    result = {name: entry for name, entry in root.items() if entry and name != "ask_user"}
    result |= {name: entry for name, entry in own.items() if entry}
    lasting = replace(plan, grants=frozenset())
    for name in FILE_TOOLS:
        if root.get(name):
            result[name] = root[name]
        elif lasting.decide(name).kind == "auto":
            result.pop(name, None)
    return result


def with_saved_asks(
    interrupt_on: Mapping[str, Any], middleware_configs: Iterable[Mapping[str, Any]] | None
) -> dict[str, Any]:
    """A subagent's policy where a file tool saved as "always ask" no longer reads as the
    default ask, whose very shape it often has."""

    def description(tool_call: Any, _state: Any, _runtime: Any) -> str:
        return (
            "승인이 필요합니다 (도구 설정: 항상 묻기).\n\n"
            f"도구: {tool_call.get('name')}\n인자: {args_text(tool_call.get('args'))}"
        )

    saved = legacy_always_from(middleware_configs)
    result = dict(interrupt_on)
    for name in FILE_TOOLS:
        entry = result.get(name)
        if {name, builtin_key(name)} & saved and isinstance(entry, Mapping):
            result[name] = {**entry, "description": description}
    return result


def _backend(middleware: Sequence[Any], default: Any) -> Any:
    found = (m.backend for m in middleware if isinstance(m, FilesystemMiddleware))
    return next(found, default)


@dataclass(frozen=True, slots=True)
class FileRule:
    """The file rule of one run: what each agent asks, and the steps that keep it."""

    files: RunFiles
    waits: bool
    names: frozenset[str]
    guard: Guard | None

    def around(self, middleware: Sequence[Any], *, root: bool) -> list[Any]:
        """The decision sees the answer as it is saved, the gate the arguments as they run."""
        files = replace(self.files, backend=_backend(middleware, self.files.backend))
        return [
            FileApprovalStep(files, self.names, root=root, guard=self.guard),
            *middleware,
            FileChangeGate(files, self.names, waits=self.waits),
        ]

    def around_children(self, subagents: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {**spec, "middleware": self.around(spec.get("middleware") or [], root=False)}
            if _declarative(spec)
            else spec
            for spec in subagents
        ]


def _declarative(spec: Mapping[str, Any]) -> bool:
    return "runnable" not in spec and "graph_id" not in spec


def apply_file_rule(
    interrupt_on: dict[str, Any] | bool | None,
    subagents: list[dict[str, Any]],
    *,
    plan: ToolApprovalPlan | None,
    company: ToolRiskPolicy | None,
    guard: Guard | None,
    backend: Any,
    waits: bool,
) -> tuple[dict[str, Any] | bool | None, list[dict[str, Any]], FileRule | None]:
    """``(interrupt_on, subagents, rule)``; no rule when no agent asks about its files."""
    if not isinstance(interrupt_on, dict):
        return interrupt_on, subagents, None
    plan = plan or ToolApprovalPlan("trigger", company=company)
    root, names = file_policy(interrupt_on, plan)
    children = [
        {**spec, "interrupt_on": _child_policy(spec["interrupt_on"], root, plan)}
        if _declarative(spec) and isinstance(spec.get("interrupt_on"), dict)
        else spec
        for spec in subagents
    ]
    asking = [root, *(spec.get("interrupt_on") for spec in children)] if waits else []
    if not names and not any(
        isinstance(asks, dict) and asks.get(name) for asks in asking for name in FILE_TOOLS
    ):
        return root, children, None
    return root, children, FileRule(RunFiles(backend), waits, names, guard)


__all__ = [
    "ASKS",
    "FILES",
    "FILE_TOOLS",
    "FileApprovalStep",
    "FileChangeGate",
    "FileRule",
    "RunFiles",
    "apply_file_rule",
    "as_the_agent",
    "asks_only_for_changes",
    "file_policy",
    "with_saved_asks",
]
