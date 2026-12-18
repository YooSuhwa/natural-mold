import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.agent_runtime.delegated_child_control import active_child, current_delegation_id
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.chat_recovery.receipts import ToolDispatch, ToolRecoveryBlocked, confirm_locked
from app.conversation_gate.decisions import GateRejected
from app.services.execution_contract.effects import complete_tool
from app.services.execution_contract.identity import ContractError
from app.team.access import deny
from app.team.messages import request_user_decision, send, teammates
from app.team.runtime import runtime_session


class Members(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Send(Members):
    to: UUID = Field(description="Exact id from your own list_teammates result.")
    kind: Literal["question", "share", "report"]
    text: str
    required: StrictBool = False


class StartTask(Members):
    subagent_type: str
    description: str = Field(description="The work and relevant roles. Omit catalog and task IDs.")
    await_question: StrictBool = Field(
        default=False,
        description=(
            "True only for a specialist who already HAS the information a peer needs. "
            "This specialist cannot act until asked. False for whoever NEEDS information "
            "and for anyone consulting the parent."
        ),
    )


class WaitTask(Members):
    task_id: UUID


class Wait(Members):
    question_id: UUID


class Answer(Members):
    question_id: UUID
    text: str


class Decision(Members):
    question_id: UUID
    reason: str


class TeamTool(StructuredTool):
    def valid_arguments(self, args: object) -> bool:
        schema = self.get_input_schema()
        if not issubclass(schema, Members):
            raise ToolRecoveryBlocked("tool_receipt_conflict")
        try:
            schema.model_validate(args)
        except ValidationError:
            return False
        return True


@dataclass
class Invocation:
    call: ToolDispatch
    stored: bool = False


_scope: ContextVar[Invocation | None] = ContextVar("team_tool", default=None)


@contextmanager
def team_call(call: ToolDispatch) -> Iterator[Invocation]:
    invocation = Invocation(call)
    token = _scope.set(invocation)
    try:
        yield invocation
    finally:
        _scope.reset(token)


def local_recovery_call(fence, call) -> bool:
    from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
    from app.team.lease import current_lease
    from app.team.split_restart import pending

    active = _scope.get()
    lease = current_lease.get()
    restart = pending.get()
    if (
        not active
        or active.call is not call
        or active.stored
        or not lease
        or not restart
        or fence != current_run_fence()
        or fence.contract_version != 1
        or lease.binding.run_id != fence.run_id
        or restart.fence != fence
        or restart.token != lease.token
        or call.tool_name
        not in (
            "wait_team_task",
            "send_team_message",
            "list_teammates",
            "reply_team_message",
            "request_user_decision",
        )
        or call.invocation_id != current_delegation_id()
    ):
        return False
    get_prepared_run_registry().acquire(lease.binding, token=lease.token, digest=lease.digest)
    return True


async def _execute(name: str, **args: Any) -> str:
    fence = current_run_fence()
    active = _scope.get()
    child = active_child()
    if (
        not active
        or active.stored
        or not fence
        or fence.contract_version != 1
        or active.call.tool_name != name
        or active.call.invocation_id != current_delegation_id()
        or active.call.child_id != (child.child_id if child else None)
    ):
        raise ToolRecoveryBlocked("tool_receipt_conflict")
    call = active.call
    if name == "reply_team_message":
        from app.team.e2e_reply import before_reply

        await before_reply(fence, args["question_id"])
    async with open_run_session(fence) as db:
        reference_task = None
        wake = None
        parked = None
        notify_parent = False
        try:
            s = await runtime_session(db, fence, create=name == "start_team_task")
            if not s:
                raise deny()
            result: object
            if name == "start_team_task":
                from app.team.split import begin

                result = await begin(db, s, call.call_id, **args)
            elif name == "wait_team_task":
                from app.team.split import collect

                result = await collect(db, s, call.call_id, **args)
            elif name == "list_teammates":
                result = await teammates(db, s)
            elif name == "wait_for_reply":
                from app.team.messages import register_wait

                state = await register_wait(db, s, args["question_id"])
                result = {"question_id": str(args["question_id"]), "status": state}
            elif name == "request_user_decision":
                q = await request_user_decision(db, s, args["question_id"], args["reason"])
                result = {"question_id": str(q.id), "status": "user_decision"}
                if q.required:
                    from sqlalchemy import select

                    from app.models.team import Split, Task

                    key = await db.scalar(
                        select(Split.id)
                        .join(
                            Task,
                            (Task.team_id == Split.team_id)
                            & (Task.delegation_id == Split.delegation_id),
                        )
                        .where(
                            Split.team_id == s.team_id,
                            Task.id == q.sender_id,
                            Task.waiting_for == q.id,
                            Split.state == "waiting",
                            select(Task.id)
                            .filter_by(team_id=s.team_id, id=s.task_id, mode="root")
                            .correlate(None)
                            .exists(),
                        )
                    )
                    if key:
                        result.update(
                            task_id=str(key),
                            next_tool="wait_team_task",
                            instruction=(
                                "Call wait_team_task now. It waits for the user and the "
                                "final result. Do not end the turn."
                            ),
                        )
            else:
                if name == "send_team_message":
                    if args.get("required"):
                        from app.team.parking import price

                        team, source = await s.begin(db)
                        from app.team.split import child_scope

                        parked = child_scope.get()
                        if source.task.mode != "independent" and not parked:
                            raise ContractError("wait_unavailable")
                        await price(
                            db,
                            team,
                            source.run,
                            delegated_agent=source.participant.actor_agent_id if parked else None,
                        )
                    row = await send(db, s, call.call_id, **args)
                    if parked:
                        from app.team.split_wait import park

                        notify_parent = await park(db, s, parked, row)
                elif name == "reply_team_message":
                    row = await send(db, s, call.call_id, "reply", **args)
                else:
                    raise deny()
                if (row.question_id and row.state in ("resume", "hold")) or (
                    row.kind == "question" and row.state in ("start", "hold")
                ):
                    wake = row.id
                result = {
                    "message_id": str(row.id),
                    "status": row.state,
                    "expires_at": row.expires_at.isoformat(),
                }
                if row.kind == "question":
                    result["question_id"] = str(row.id)
                    if parked:
                        result["on_answer"] = (
                            "A reply or decision automatically resumes this assignment. "
                            "Your final text is delivered to the parent as your report. "
                            "Do not send the same result separately with send_team_message."
                        )
            reference_task = s.task_id
        except (ContractError, GateRejected, ValueError) as exc:
            await db.rollback()
            from app.chat_recovery.fence import lock_run_fence

            await lock_run_fence(db, fence)
            result = {
                "error": "wait_unavailable"
                if isinstance(exc, ContractError) and exc.code == "wait_unavailable"
                else "team_unavailable"
            }
        content = json.dumps(result, ensure_ascii=False)
        reference = {"name": name, "tool_call_id": call.call_id, "content": content}
        if reference_task:
            from app.team.replay import signature

            reference["team_proof"] = signature(
                fence, call, reference_task, content, fence.generation
            )
        await confirm_locked(db, fence, call, reference, "completed")
        await complete_tool(db, fence, call, "completed")
        if parked and reference_task:
            from app.async_tasks.slots import release

            await release(db, fence.tenant, fence.conversation_id)
        await db.commit()
        active.stored = True
        if parked and reference_task:
            parked.question = row.id
            if notify_parent:
                parked.notify.set()
                parked.ready.set()
        if wake:
            from app.team.wakeup import try_queue

            await try_queue(db, fence.tenant, wake)
        return content


def tools(*, child: bool, independent: bool = False, split: bool = False) -> list[TeamTool]:
    def make(name: str, description: str, schema: type[BaseModel]) -> TeamTool:
        async def invoke(**args: Any) -> str:
            return await _execute(name, **args)

        return TeamTool(name=name, description=description, args_schema=schema, coroutine=invoke)

    common = [
        make(
            "reply_team_message",
            "Reply once only to an incoming question addressed to you. "
            "Copy its exact question_id. If you have the answer, reply directly before "
            "other tools. Never invent IDs, use placeholders or reply to a reply, "
            "decision or skip. Use those to finish your task. "
            "This cannot approve a tool.",
            Answer,
        ),
        make(
            "request_user_decision",
            "Refer an incoming open question to the owner only if you cannot decide. "
            "Do not refer a reply or a decision.",
            Decision,
        ),
    ]
    if split and not child:
        common.extend(
            [
                make(
                    "start_team_task",
                    "Start a collaborative task by subagent_type and description. "
                    "Describe peers by role and scope only. Never put agent_* labels or "
                    "task IDs in the brief. They cannot be used to address messages. "
                    "Only for questions between two distinct subagents, start the answering "
                    "source with await_question=true first, then start the asker immediately. "
                    "The source waits for a question before doing any work. "
                    "Omit for askers and standalone work. Never delegate your own role. "
                    "Use wait_team_task with the returned task_id. "
                    "Answer questions before waiting again.",
                    StartTask,
                ),
                make(
                    "wait_team_task",
                    "Wait for the task result or a question. "
                    "Call alone. Copy the complete task_id from the accepted result exactly. "
                    "After answering, wait again with the same task_id. "
                    "If the tool returns team_unavailable, do not retry the same ID. "
                    "Report the missing result without guessing. "
                    "Report the returned findings, including relevant totals, units and "
                    "scope, even when the task is already marked complete. "
                    "When the result includes a user decision, it is no longer pending. "
                    "Report its actual findings instead of asking for that decision again.",
                    WaitTask,
                ),
            ]
        )
    if child:
        common.extend(
            [
                make(
                    "list_teammates",
                    "List current recipients. Call alone and read the result before sending. "
                    "Catalog labels like agent_* and task_id values are never recipient IDs. "
                    "Identify the requested role by name and public scope. If the match is "
                    "unique, copy its exact ID. Never guess between multiple matches.",
                    Members,
                ),
                make(
                    "send_team_message",
                    "Send a report, context or optional question to a listed ID. Keep working.",
                    Send,
                ),
            ]
        )
    if child and split:
        common[-1].description = (
            "Send a report, share or question to an ID from a prior list_teammates "
            "result. A listed data source may be waiting silently for your question. "
            "If your work needs facts from a teammate, ask them directly using "
            "kind=question and required=true. This pauses your work until answered. "
            "Never guess an ID or substitute hypothetical data. "
            "Call a required question alone. Select only the requested recipient, never "
            "contact another teammate to confirm a scope listed in the directory. "
            "A received reply or decision resolves the question immediately. "
            "Use it to return your final answer directly. "
            "Do not send a duplicate report."
        )
    if independent:
        common[-1].description = (
            "Send a report, share or question. For a required answer use required=true "
            "and call wait_for_reply with the returned question_id before finishing."
        )
        common.append(
            make(
                "wait_for_reply",
                "Wait for a required answer by question_id. Call alone when no other work remains.",
                Wait,
            )
        )
    return common
