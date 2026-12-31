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

from app.agent_runtime.attachment_contract import MAX_DESCRIPTION_INPUT_CHARS
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.schemas.conversation_graph_input import LEFT_OUT_FILES_CHANNEL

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


APPROVAL = "GuardedApprovalMiddleware.after_model"


def _web_chat(
    run_id: Any, action: Any = "redact"
) -> tuple[ProtectedCheckpointSaver, InMemorySaver, RunnableConfig]:
    """A run whose graph has neither the ``files`` channel nor an approval step."""
    store = InMemorySaver()
    policy = GatePolicy(
        uuid4(), "enforce", action=action, prohibit_original=True, surface="web_chat"
    )
    saver = ProtectedCheckpointSaver(store, policy, thread_id=str(uuid4()), run_id=run_id)
    saver.bind_graph(SimpleNamespace(nodes={"model"}, channels={"messages", "__start__"}))
    return saver, store, {"configurable": {"thread_id": saver.thread_id, "checkpoint_ns": ""}}


@pytest.mark.parametrize(
    ("channel", "same_run", "accepted"),
    [("files", False, True), ("files", True, False), ("unknown", False, False)],
)
async def test_only_the_dropped_state_of_an_earlier_run_loses_its_counter(
    channel: str, same_run: bool, accepted: bool
) -> None:
    run_id = str(uuid4())
    saver, store, config = _web_chat(run_id)
    saved = {
        "moldy_run_id": run_id if same_run else str(uuid4()),
        "counters_since_delta_snapshot": {"messages": (1, 2), channel: (0, 2)},
    }
    exact = await store.aput(config, empty_checkpoint(), cast(CheckpointMetadata, saved), {})
    if not accepted:
        with pytest.raises(GateRejected) as rejected:
            await saver.aget_tuple(exact)
        assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD
        return
    read = await saver.aget_tuple(exact)
    assert read is not None
    assert read.metadata.get("counters_since_delta_snapshot") == {"messages": [1, 2]}


@pytest.mark.parametrize(
    ("node", "waiting", "accepted"),
    [
        (APPROVAL, False, True),
        (APPROVAL, True, False),
        ("FileApprovalStep.before_agent", False, True),
        ("FileApprovalStep.before_agent", True, False),
        ("Unknown.after_model", False, False),
    ],
)
async def test_an_earlier_run_step_is_left_out_only_when_known_and_finished(
    node: str, waiting: bool, accepted: bool
) -> None:
    saver, store, config = _web_chat(str(uuid4()))
    trigger = f"branch:to:{node}"
    checkpoint = empty_checkpoint()
    versions: ChannelVersions = {trigger: store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    checkpoint["channel_values"] = {trigger: None} if waiting else {}
    checkpoint["versions_seen"] = {node: {} if waiting else dict(versions)}
    saved = cast(CheckpointMetadata, {"moldy_run_id": str(uuid4())})
    exact = await store.aput(config, checkpoint, saved, versions)
    if not accepted:
        with pytest.raises(GateRejected) as rejected:
            await saver.aget_tuple(exact)
        assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD
        return
    read = await saver.aget_tuple(exact)
    assert read is not None
    assert node not in read.checkpoint["versions_seen"]
    assert trigger not in read.checkpoint["channel_versions"]


MESSAGE, FILE = str(uuid4()), str(uuid4())


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ({}, True),
        ({f"{MESSAGE}:{FILE}": [130_000, 0], f"{MESSAGE}:": "unread"}, True),
        ({f"{MESSAGE}:": [130_000, 0], f"lc_run--{MESSAGE}:{FILE}": [8_000, 1_200]}, True),
        ({f"{MESSAGE}:{FILE}": [130_000, MAX_DESCRIPTION_INPUT_CHARS - 1]}, True),
        ({f"{MESSAGE}:{FILE}": [130_000, MAX_DESCRIPTION_INPUT_CHARS]}, False),
        ({f"{MESSAGE}:{FILE}": "unread"}, False),
        ({f"{MESSAGE}:{FILE}": "space"}, False),
        ({f"{MESSAGE}:": SENSITIVE}, False),
        ({f"{MESSAGE}:{FILE}": [130_000]}, False),
        ({f"{MESSAGE}:{FILE}": [130_000, SENSITIVE]}, False),
        ({f"{MESSAGE}:{FILE}": [130_000, 0, 0]}, False),
        ({f"{MESSAGE}:{FILE}": [True, 0]}, False),
        ({f"{MESSAGE}:{FILE}": [130_000, -1]}, False),
        ({f"{MESSAGE}:{FILE}": [2**31, 0]}, False),
        ({f"{MESSAGE}:{FILE}": {"why": "unread"}}, False),
        ({f"{MESSAGE}:report.txt": [130_000, 0]}, False),
        ({f"{SENSITIVE}:{FILE}": [130_000, 0]}, False),
        ({f":{FILE}": [130_000, 0]}, False),
        ({MESSAGE: "unread"}, False),
        ({7: "unread"}, False),
        ([f"{MESSAGE}:{FILE}"], False),
        ({f"{MESSAGE}:{uuid4()}": [130_000, 0] for _ in range(513)}, False),
    ],
)
async def test_only_the_places_of_files_are_kept_of_what_a_chat_leaves_out(
    action: Any, value: Any, accepted: bool
) -> None:
    saver, store, config = _web_chat(str(uuid4()), action)
    saver.bind_graph(SimpleNamespace(nodes={"model"}, channels={LEFT_OUT_FILES_CHANNEL}))
    checkpoint = empty_checkpoint()
    versions: ChannelVersions = {LEFT_OUT_FILES_CHANNEL: store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    checkpoint["channel_values"] = {LEFT_OUT_FILES_CHANNEL: value}
    if not accepted:
        with pytest.raises(GateRejected):
            await saver.aput(config, checkpoint, {}, versions)
        assert not store.storage and not store.blobs
        return
    stored = await saver.aput(config, checkpoint, {}, versions)
    await saver.aput_writes(stored, [(LEFT_OUT_FILES_CHANNEL, value)], str(uuid4()))
    read = await saver.aget_tuple(stored)
    assert read and read.checkpoint["channel_values"] == {LEFT_OUT_FILES_CHANNEL: value}
    assert [row[1:] for row in read.pending_writes or []] == [(LEFT_OUT_FILES_CHANNEL, value)]


@pytest.mark.parametrize(
    ("bound", "same_run", "kept"), [(True, False, True), (False, False, False), (False, True, None)]
)
async def test_places_of_files_are_dropped_with_the_step_that_reads_them(
    bound: bool, same_run: bool, kept: bool | None
) -> None:
    run_id = str(uuid4())
    saver, store, config = _web_chat(run_id)
    if bound:
        saver.bind_graph(SimpleNamespace(nodes={"model"}, channels={LEFT_OUT_FILES_CHANNEL}))
    checkpoint = empty_checkpoint()
    versions: ChannelVersions = {LEFT_OUT_FILES_CHANNEL: store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    checkpoint["channel_values"] = {LEFT_OUT_FILES_CHANNEL: {f"{MESSAGE}:{FILE}": [130_000, 0]}}
    checkpoint["versions_seen"] = {"model": dict(versions)}
    checkpoint["updated_channels"] = [LEFT_OUT_FILES_CHANNEL]
    saved = cast(CheckpointMetadata, {"moldy_run_id": run_id if same_run else str(uuid4())})
    exact = await store.aput(config, checkpoint, saved, versions)
    await store.aput_writes(exact, [(LEFT_OUT_FILES_CHANNEL, {})], str(uuid4()))
    if kept is None:
        with pytest.raises(GateRejected):
            await saver.aget_tuple(exact)
        return
    read = await saver.aget_tuple(exact)
    assert read
    assert (LEFT_OUT_FILES_CHANNEL in str(read.checkpoint)) is kept
    assert bool(read.pending_writes) is kept


async def test_sensitive_model_message_id_blocks_pending_write_even_in_redact_mode() -> None:
    saver, store, config = protected()
    stored = await saver.aput(config, empty_checkpoint(), {}, {})
    message = AIMessage(content="safe", id="lc_run--deadcafe-abcd-7bad-8fac-a01012345678-0")
    with pytest.raises(GateRejected) as rejected:
        await saver.aput_writes(stored, [("messages", [message])], str(uuid4()))
    assert rejected.value.reason is GateReason.POLICY_BLOCKED
    assert not store.writes
