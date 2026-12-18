"""Bind a single outstanding wait to the exact parent history and materialization."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage

from app.agent_runtime.checkpoint_messages import checkpoint_messages
from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
from app.chat_recovery.fence import RunFence, open_run_session
from app.chat_recovery.identity import recovery_digest
from app.team.access import deny
from app.team.split import START, WAIT, Launch, locked
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

ANCHOR = "team_wait_head"


@dataclass(frozen=True)
class Head:
    checkpoint: str
    call_id: str
    target: UUID
    starts: dict[str, dict[str, Any]]
    proof: str


async def read(saver, fence: RunFence, marker: str, seed: str | None) -> Head:
    config = {
        "thread_id": str(fence.conversation_id),
        "checkpoint_ns": "",
        "moldy_run_id": str(fence.run_id),
        CHECKPOINT_TENANT_KEY: str(fence.tenant.tenant_id),
    }
    saved = await saver.aget_tuple({"configurable": config})
    if not saved:
        raise deny()
    stored = saved.config.get("configurable") or {}
    key = stored.get("checkpoint_id")
    if (
        not key
        or key != saved.checkpoint["id"]
        or stored.get("thread_id") != config["thread_id"]
        or stored.get("checkpoint_ns") != ""
        or saved.metadata.get("moldy_run_id") != config["moldy_run_id"]
        or saved.metadata.get(CHECKPOINT_TENANT_KEY) != config[CHECKPOINT_TENANT_KEY]
        or saved.metadata.get("source") != "loop"
        or saved.metadata.get("parents")
        or saved.pending_writes
    ):
        raise deny()
    messages = await checkpoint_messages(saver, saved)
    if not messages or not isinstance(last := messages[-1], AIMessage) or len(last.tool_calls) != 1:
        raise deny()
    call = last.tool_calls[0]
    if call["name"] != WAIT or not call["id"]:
        raise deny()
    starts = {}
    for message in messages:
        if isinstance(message, AIMessage):
            for c in message.tool_calls:
                if c["name"] == START and c["id"]:
                    if c["id"] in starts:
                        raise deny()
                    starts[c["id"]] = dict(c["args"])
    proof = recovery_digest(
        fence.tenant.tenant_id,
        ANCHOR,
        [
            str(fence.run_id),
            str(fence.conversation_id),
            fence.generation,
            marker,
            seed,
            key,
            [m.model_dump(mode="json") for m in messages],
        ],
    )
    return Head(key, call["id"], UUID(call["args"]["task_id"]), starts, proof)


def anchor_proof(head: Head, tenant_id: UUID, metadata: dict | None) -> str:
    from app.agent_runtime.tool_manifest import stored_manifest

    return recovery_digest(tenant_id, ANCHOR, [head.proof, stored_manifest(metadata)])


async def remember(item: Launch, call_id: str) -> None:
    from app.services.execution_contract.identity import ContractError

    lease = get_prepared_run_registry().acquire(
        item.lease.binding, token=item.lease.token, digest=item.lease.digest
    )
    seed = lease.checkpoint_seed.checkpoint_id
    try:
        head = await read(lease.checkpointer, item.fence, lease.digest, seed)
    except (ContractError, KeyError, TypeError, ValueError):
        return
    if head.call_id != call_id or head.target != item.key or item.tool_call_id not in head.starts:
        return
    async with open_run_session(item.fence) as db:
        try:
            _, root, _, _ = await locked(db, item.fence, item.team_id, item.key, lease)
        except ContractError:
            return
        root.run.metadata_json = {
            **(root.run.metadata_json or {}),
            ANCHOR: {
                "proof": anchor_proof(head, item.fence.tenant.tenant_id, root.run.metadata_json),
                "seed": seed,
            },
        }
        await db.commit()


async def paused_proof(saver, item: Launch, qid: UUID | None) -> str:
    from app.agent_runtime.delegated_child_checkpoint import checked_child_id

    fence = item.fence
    saved = await saver.aget_tuple(
        {
            "configurable": {
                "thread_id": str(fence.conversation_id),
                "checkpoint_ns": item.namespace,
                "moldy_run_id": str(fence.run_id),
                CHECKPOINT_TENANT_KEY: str(fence.tenant.tenant_id),
            }
        }
    )
    if (
        not saved
        or saved.pending_writes
        or not (
            cp := checked_child_id(
                saved,
                fence.conversation_id,
                fence.run_id,
                fence.tenant.tenant_id,
                item.namespace,
                item.tool_call_id,
            )
        )
    ):
        raise deny()
    messages = await checkpoint_messages(saver, saved)
    if qid is None:
        from langchain_core.messages import HumanMessage

        if len(messages) != 1 or not isinstance(messages[0], HumanMessage):
            raise deny()
        return recovery_digest(
            fence.tenant.tenant_id,
            "team-listening",
            [str(item.key), cp, messages[0].model_dump(mode="json")],
        )
    verify_question_step(messages, qid)
    return recovery_digest(
        fence.tenant.tenant_id,
        "team-paused",
        [str(item.key), str(qid), cp, [m.model_dump(mode="json") for m in messages]],
    )


async def remember_pause(item: Launch, qid: UUID) -> None:
    from app.team.split_proof import seal

    lease = get_prepared_run_registry().acquire(
        item.lease.binding, token=item.lease.token, digest=item.lease.digest
    )
    proof = await paused_proof(lease.checkpointer, item, qid)
    async with open_run_session(item.fence) as db:
        _, _, row, attempt = await locked(db, item.fence, item.team_id, item.key, lease)
        if row.state != "waiting" or attempt.state != "waiting" or attempt.checkpoint:
            raise deny()
        attempt.checkpoint = proof
        attempt.authority_digest = seal(row, attempt, lease.digest)
        await db.commit()


def verify_question_step(messages, qid: UUID) -> None:
    """Bind a single accepted wait to the final tool batch, including denied siblings."""
    import json

    from langchain_core.messages import ToolMessage

    index = len(messages)
    while index and isinstance(messages[index - 1], ToolMessage):
        index -= 1
    if not index or not isinstance(request := messages[index - 1], AIMessage):
        raise deny()
    calls = {call["id"]: call for call in request.tool_calls}
    if len(calls) != len(request.tool_calls) or len(calls) != len(messages) - index:
        raise deny()
    found = False
    for output in messages[index:]:
        if not isinstance(output, ToolMessage) or not isinstance(output.content, str):
            raise deny()
        call = calls.pop(output.tool_call_id, None)
        if not call or call["name"] != "send_team_message" or output.name != call["name"]:
            raise deny()
        try:
            result = json.loads(output.content)
        except ValueError as exc:
            raise deny() from exc
        if result == {"error": "team_unavailable"}:
            continue
        if (
            found
            or not isinstance(result, dict)
            or result.get("question_id") != str(qid)
            or result.get("message_id") != str(qid)
            or call["args"].get("kind") != "question"
            or call["args"].get("required") is not True
        ):
            raise deny()
        found = True
    if not found or calls:
        raise deny()
