"""The five tools a root chat agent gets for its background subagents.

Names, arguments and the words for a task's state follow the async subagent tools of
deepagents, so an agent written for one reads the other. The tasks themselves are Moldy's:
who is asking comes from the run, never from the model's arguments.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Final, Literal

from langchain_core.tools import BaseTool, InjectedToolCallId
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AsyncSubagentTarget
from app.async_tasks import AsyncTaskTool, service
from app.async_tasks.service import TaskRefused, TaskScope, TaskView
from app.database import async_session, tenant_session
from app.tools.keys import agent_ref, attach_parts
from app.tools.risk import RISK_METADATA_KEY, ToolRiskLevel, risk_metadata_dict

START_ASYNC_TASK: Final = "start_async_task"
CHECK_ASYNC_TASK: Final = "check_async_task"
UPDATE_ASYNC_TASK: Final = "update_async_task"
CANCEL_ASYNC_TASK: Final = "cancel_async_task"
LIST_ASYNC_TASKS: Final = "list_async_tasks"
ASYNC_TASK_TOOL_NAMES: Final = frozenset(
    {START_ASYNC_TASK, CHECK_ASYNC_TASK, UPDATE_ASYNC_TASK, CANCEL_ASYNC_TASK, LIST_ASYNC_TASKS}
)

_APPROVAL_GUIDANCE: Final = (
    "The user is shown the request in this conversation's work panel and can approve or "
    "reject it there, in the subagent's conversation or in the approval inbox. Only the "
    "user can decide it."
)

_START_DESCRIPTION: Final = """Start an async subagent. The subagent runs in the background and returns a task ID immediately.

Available async agent types:
{available_agents}

## Usage notes:
1. This tool launches a background task and returns immediately with a task ID for internal coordination. Briefly describe the delegated work and whether you are continuing other work or waiting for results. Omit task IDs from user-facing replies unless explicitly requested. Do NOT immediately check status.
2. You'll usually be told when a task finishes or fails, so don't check just to see if it's done; use `check_async_task` when the user asks or a notification says to.
3. Use `update_async_task` to send new instructions to a running task.
4. Multiple async subagents can run concurrently — launch several and let them run in the background. Every accepted task gets a task ID at once; only some work at the same time and the others wait their turn with status `pending`. Do NOT start a pending task again: it starts by itself.
5. The subagent has its own tools and does not see this conversation: put everything it needs in the description.
6. A task with status `waiting` is waiting for the user's approval. {approval_guidance} The other tasks keep working meanwhile. Keep working, and tell the user it's waiting if they ask."""  # noqa: E501

SessionFactory = Callable[[], AsyncSession]


class _Start(BaseModel):
    description: str = Field(
        min_length=1,
        max_length=16000,
        description="A detailed description of the task for the async subagent to perform.",
    )
    subagent_type: str = Field(
        description="The type of async subagent to use. Must be one of the available types "
        "listed in the tool description."
    )
    tool_call_id: Annotated[str, InjectedToolCallId]


class _Check(BaseModel):
    task_id: str = Field(
        description="The exact task_id string returned by start_async_task. Pass it verbatim."
    )


class _Update(BaseModel):
    task_id: str = Field(
        description="The exact task_id string returned by start_async_task. Pass it verbatim."
    )
    message: str = Field(
        min_length=1,
        max_length=8000,
        description="Follow-up instructions or context to send to the subagent.",
    )
    tool_call_id: Annotated[str, InjectedToolCallId]


class _Cancel(BaseModel):
    task_id: str = Field(
        description="The exact task_id string returned by start_async_task. Pass it verbatim."
    )


class _List(BaseModel):
    status_filter: (
        Literal[
            "running",
            "pending",
            "waiting",
            "waiting_for_reply",
            "waiting_for_decision",
            "success",
            "error",
            "cancelled",
            "all",
        ]
        | None
    ) = Field(
        default=None,
        description="Filter tasks by status. One of: 'running', 'pending', 'waiting', "
        "'waiting_for_reply', 'waiting_for_decision', "
        "'success', 'error', 'cancelled', 'all'. Defaults to 'all'.",
    )


def _task_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value).strip())
    except ValueError as invalid:
        raise TaskRefused(
            "That is not a task id. Pass the task_id start_async_task returned, verbatim."
        ) from invalid


def _summary(view: TaskView) -> dict[str, str]:
    return {
        "task_id": str(view.job.id),
        "agent_name": view.out.child_agent_name,
        "status": view.status,
    }


def build_async_task_tools(
    scope: TaskScope,
    targets: tuple[AsyncSubagentTarget, ...],
    *,
    session_factory: SessionFactory | None = None,
) -> list[BaseTool]:
    by_name = {target.name: target for target in targets}

    async def within(work: Callable[[AsyncSession], Awaitable[str]]) -> str:
        try:
            async with tenant_session(scope.context, maker=session_factory or async_session) as db:
                return await work(db)
        except TaskRefused as refused:
            return str(refused)
        except ValueError:
            return "That could not be done as written. Send plain text."

    async def start_async_task(description: str, subagent_type: str, tool_call_id: str) -> str:
        target = by_name.get(subagent_type)
        if target is None:
            return (
                f"Unknown async subagent type `{subagent_type}`. "
                f"Available types: {', '.join(f'`{name}`' for name in by_name)}"
            )

        async def work(db: AsyncSession) -> str:
            view, _created = await service.start_task(db, scope, target, description, tool_call_id)
            waits = await service.waits_for_turn(db, scope, view)
            await db.commit()
            if waits:
                return (
                    "Accepted async subagent. It starts by itself when a task that is "
                    f"working now finishes. task_id: {view.job.id}"
                )
            return f"Launched async subagent. task_id: {view.job.id}"

        return await within(work)

    async def check_async_task(task_id: str) -> str:
        async def work(db: AsyncSession) -> str:
            from app.async_tasks.results import task_answer

            view = await service.get_task(db, scope, _task_id(task_id))
            result: dict[str, Any] = _summary(view)
            if view.status == "success":
                result["result"] = await task_answer(
                    db, view.job, scope.context, run_id=view.out.child_run_id
                )
            elif view.status == "waiting_for_reply":
                result["note"] = "Waiting for a teammate reply. Do not submit an approval."
            elif view.status == "waiting_for_decision":
                result["note"] = "Waiting for the user to answer a team question."
            elif view.status == "waiting":
                result["note"] = f"The subagent is waiting for approval. {_APPROVAL_GUIDANCE}"
            elif view.status in ("error", "timeout"):
                result["error"] = view.out.reason_code or "The subagent's run did not finish."
            return json.dumps(result, ensure_ascii=False)

        return await within(work)

    async def update_async_task(task_id: str, message: str, tool_call_id: str) -> str:
        async def work(db: AsyncSession) -> str:
            view, receipt, stopped = await service.update_task(
                db, scope, _task_id(task_id), message, tool_call_id
            )
            await db.commit()
            await service.after_update(view.job.child_conversation_id, receipt, stopped)
            how = {
                "running": "The subagent takes it at its next step.",
                "held": "The subagent is waiting for the user's approval and takes it after "
                "that decision.",
                "next_run": "The subagent starts again with it.",
            }[receipt.placement]
            if stopped is not None:
                how = "The subagent's current work is stopped and it starts again with it."
            return f"Updated async subagent. task_id: {view.job.id}. {how}"

        return await within(work)

    async def cancel_async_task(task_id: str) -> str:
        async def work(db: AsyncSession) -> str:
            view, stopped = await service.cancel_task(db, scope, _task_id(task_id))
            await db.commit()
            await service.after_cancel(stopped)
            return f"Cancelled async subagent task: {view.job.id}"

        return await within(work)

    async def list_async_tasks(status_filter: str | None = None) -> str:
        async def work(db: AsyncSession) -> str:
            views = await service.list_tasks(db, scope)
            if status_filter and status_filter != "all":
                views = [view for view in views if view.status == status_filter]
            if not views:
                return "No async subagent tasks tracked"
            lines = [
                f"- task_id: {view.job.id} agent: {view.out.child_agent_name} status: {view.status}"
                for view in views
            ]
            return f"{len(views)} tracked task(s):\n" + "\n".join(lines)

        return await within(work)

    def tool(
        name: str, run: Any, schema: type[BaseModel], description: str, risk: ToolRiskLevel
    ) -> BaseTool:
        built = AsyncTaskTool.from_function(
            coroutine=run,
            name=name,
            description=description,
            args_schema=schema,
            metadata={RISK_METADATA_KEY: risk_metadata_dict(risk, requires_approval=False)},
        )
        if name == START_ASYNC_TASK:
            attach_parts(
                built,
                {target.name: agent_ref(target.agent_id, target.name) for target in targets},
            )
        return built

    available = "\n".join(f"- {target.name}: {target.description}" for target in targets)
    return [
        tool(
            START_ASYNC_TASK,
            start_async_task,
            _Start,
            _START_DESCRIPTION.format(
                available_agents=available, approval_guidance=_APPROVAL_GUIDANCE
            ),
            ToolRiskLevel.WRITE_INTERNAL,
        ),
        tool(
            CHECK_ASYNC_TASK,
            check_async_task,
            _Check,
            "Check the status of an async subagent task. Returns the current status and, if "
            "complete, the result.",
            ToolRiskLevel.READ_ONLY,
        ),
        tool(
            UPDATE_ASYNC_TASK,
            update_async_task,
            _Update,
            "Send follow-up instructions to an async subagent task. The subagent keeps what "
            "it has done and continues with the new instructions.",
            ToolRiskLevel.WRITE_INTERNAL,
        ),
        tool(
            CANCEL_ASYNC_TASK,
            cancel_async_task,
            _Cancel,
            "Cancel a running async subagent task. Use this when a task is no longer needed.",
            ToolRiskLevel.WRITE_INTERNAL,
        ),
        tool(
            LIST_ASYNC_TASKS,
            list_async_tasks,
            _List,
            "List the async subagent tasks started in this conversation with their current status.",
            ToolRiskLevel.READ_ONLY,
        ),
    ]


def async_task_tools_for_run(cfg: Any, run_id: str | None) -> list[BaseTool]:
    """The tools for a root chat run whose configuration allows them (``AgentConfig``)."""
    try:
        conversation_id, run = uuid.UUID(str(cfg.thread_id)), uuid.UUID(str(run_id))
    except ValueError:
        return []
    if not cfg.async_subagents or cfg.run_path != "chat":
        return []
    return build_async_task_tools(
        TaskScope(cfg.org_context, conversation_id, run), cfg.async_subagents
    )
