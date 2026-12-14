"""Exercise root state, delta snapshots and pending/error writes at the actual saver API."""

from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, CheckpointMetadata, empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.types import TASKS, _DeltaSnapshot

from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy

SENSITIVE = "checkpoint.fixture@example.invalid"


def protected(
    *, action: Any = "redact"
) -> tuple[ProtectedCheckpointSaver, InMemorySaver, RunnableConfig]:
    store = InMemorySaver()
    policy = GatePolicy(uuid4(), "enforce", action=action, prohibit_original=True)
    saver = ProtectedCheckpointSaver(store, policy, thread_id=str(uuid4()), run_id=str(uuid4()))
    saver.bind_graph(
        SimpleNamespace(
            nodes={"model"}, channels={"messages", "__start__", "files", "memory_contents"}
        )
    )
    return (
        saver,
        store,
        {
            "configurable": {
                "thread_id": saver.thread_id,
                "checkpoint_ns": "",
                "unreviewed": SENSITIVE,
            },
            "metadata": {"custom": SENSITIVE},
        },
    )


async def test_every_copy_is_checked_before_first_put_including_delta_and_errors() -> None:
    saver, store, config = protected()
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {
        "__start__": {"messages": [{"role": "user", "content": SENSITIVE}]},
        "messages": _DeltaSnapshot([AIMessage(content=SENSITIVE)]),
    }
    versions: ChannelVersions = {
        name: store.get_next_version(None, None) for name in checkpoint["channel_values"]
    }
    checkpoint["channel_versions"] = versions
    stored = await saver.aput(
        config, checkpoint, cast(CheckpointMetadata, {"extra": SENSITIVE}), versions
    )
    task = str(uuid4())
    await saver.aput_writes(stored, [("__error__", ValueError(SENSITIVE))], task)
    saved = await store.aget_tuple(stored)
    assert saved
    assert saved.checkpoint["channel_values"]["__start__"]["messages"][0].content == "[이메일]"
    assert saved.checkpoint["channel_values"]["messages"].value[0].content == "[이메일]"
    assert saved.pending_writes == [(task, "__error__", "conversation_gate_run_interrupted")]
    assert saved.metadata.get("moldy_tenant_id") == str(saver.policy.tenant_id)
    assert saved.metadata.get("moldy_run_id") == saver.run_id
    assert SENSITIVE not in repr((store.storage, store.blobs, store.writes))


async def test_registered_credential_is_absent_from_stored_and_reused_message() -> None:
    saver, store, config = protected()
    secret = "silent-forest-opaque-fixture"
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {
        "messages": _DeltaSnapshot(
            [
                AIMessage(
                    content=["Answer silent-forest-", {"type": "text", "text": "opaque-fixture."}]
                )
            ]
        )
    }
    versions: ChannelVersions = {"messages": store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    token = set_run_secrets({secret})
    try:
        stored = await saver.aput(config, checkpoint, {}, versions)
    finally:
        reset_run_secrets(token)
    for reader in (store, saver):
        saved = await reader.aget_tuple(stored)
        assert saved
        assert (
            saved.checkpoint["channel_values"]["messages"].value[0].content == "Answer <redacted>."
        )
    assert secret not in repr((store.storage, store.blobs, store.writes))


async def test_overlapping_credential_and_pii_refuses_saver_write_without_a_partial_copy() -> None:
    saver, store, config = protected()
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {
        "messages": _DeltaSnapshot([AIMessage(content="overlapping@example.invalid")])
    }
    versions: ChannelVersions = {"messages": store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    token = set_run_secrets({"overlapping@example"})
    try:
        with pytest.raises(GateRejected):
            await saver.aput(config, checkpoint, {}, versions)
    finally:
        reset_run_secrets(token)
    assert not store.storage and not store.blobs and not store.writes


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("messages", [AIMessage(content=SENSITIVE)]),
        ("files", {"file.txt": {"content": [SENSITIVE]}}),
        ("memory_contents", {"/AGENTS.md": SENSITIVE}),
        ("memory_contents", []),
        ("__start__", {"messages": [], "opaque": SENSITIVE}),
        ("__interrupt__", {"unreviewed": SENSITIVE}),
    ],
)
async def test_rejected_checkpoints_and_pending_writes_leave_no_partial_record(
    key: str, value: Any
) -> None:
    saver, store, config = protected(action="block")
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {key: value}
    with pytest.raises(GateRejected):
        await saver.aput(config, checkpoint, {}, {})
    with pytest.raises(GateRejected):
        await saver.aput_writes(config, [("__error__", SENSITIVE), (key, value)], str(uuid4()))
    exact: RunnableConfig = {
        "configurable": {"thread_id": saver.thread_id, "checkpoint_id": checkpoint["id"]}
    }
    with pytest.raises(GateRejected):
        await saver.aput_writes(exact, [("__error__", "already safe")], str(uuid4()))
    orphan: RunnableConfig = {
        "configurable": {"thread_id": saver.thread_id, "checkpoint_id": str(uuid4())}
    }
    with pytest.raises(GateRejected):
        await saver.aput_writes(orphan, [("__error__", "already safe")], str(uuid4()))
    assert not store.storage and not store.blobs and not store.writes


async def test_checkpoint_reads_refuse_foreign_identity_before_projection() -> None:
    saver, store, config = protected()
    exact = await store.aput(
        config, empty_checkpoint(), cast(CheckpointMetadata, {"moldy_tenant_id": str(uuid4())}), {}
    )
    with pytest.raises(GateRejected) as rejection:
        await saver.aget_tuple(exact)
    assert rejection.value.reason == GateReason.UNSUPPORTED_FIELD


def test_retaining_modes_preserve_original_saver() -> None:
    saver = InMemorySaver()
    for policy in (None, GatePolicy(uuid4(), "observe"), GatePolicy(uuid4(), "enforce")):
        assert protect_checkpointer(saver, policy, thread_id=str(uuid4()), run_id=None) is saver


async def test_pending_legacy_tool_task_cannot_resume_on_a_text_turn() -> None:
    saver, store, config = protected()
    saver.bind_graph(SimpleNamespace(nodes={"tools"}, channels={TASKS}))
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {TASKS: [{"name": "tools", "arg": SENSITIVE}]}
    versions: ChannelVersions = {TASKS: store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    exact = await store.aput(config, checkpoint, {}, versions)
    with pytest.raises(GateRejected) as rejected:
        await saver.aget_tuple(exact)
    assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD


async def test_sensitive_model_message_id_blocks_pending_write_even_in_redact_mode() -> None:
    saver, store, config = protected()
    stored = await saver.aput(config, empty_checkpoint(), {}, {})
    message = AIMessage(content="safe", id="lc_run--deadcafe-abcd-7bad-8fac-a01012345678-0")
    with pytest.raises(GateRejected) as rejected:
        await saver.aput_writes(stored, [("messages", [message])], str(uuid4()))
    assert rejected.value.reason is GateReason.POLICY_BLOCKED
    assert not store.writes
