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
            ANCHOR: {"proof": head.proof, "seed": seed},
        }
        await db.commit()
