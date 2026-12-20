"""Only the current web run may restore its opaque skill plan references."""

from types import SimpleNamespace
from typing import Literal
from uuid import uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import ChannelVersions, empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver

from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy


def _graph(tool: str, node: str) -> SimpleNamespace:
    return SimpleNamespace(
        nodes={
            "tools": SimpleNamespace(bound=SimpleNamespace(tools_by_name={tool: object()})),
            node: object(),
        },
        channels={"messages", "skill_plans"},
    )


def _saver(
    tool: str = "execute_in_skill",
    node: str = "PrepareSkills.after_model",
    surface: Literal["web_chat", "room_text"] = "web_chat",
) -> tuple[ProtectedCheckpointSaver, InMemorySaver, RunnableConfig]:
    store = InMemorySaver()
    policy = GatePolicy(uuid4(), "enforce", prohibit_original=True, surface=surface)
    saver = ProtectedCheckpointSaver(store, policy, thread_id=str(uuid4()), run_id=str(uuid4()))
    saver.bind_graph(_graph(tool, node))
    return saver, store, {"configurable": {"thread_id": saver.thread_id, "checkpoint_ns": ""}}


@pytest.mark.parametrize(
    ("tool", "node"),
    [
        ("execute_in_skill", "PrepareSkills.after_model"),
        ("export_saved_pdf", "GuardedApprovalMiddleware.after_model"),
    ],
)
async def test_current_web_skill_refs_survive_checkpoint_and_pending_writes_only_for_this_run(
    tool: str, node: str
) -> None:
    saver, store, config = _saver(tool, node)
    cid = "call_test_2026"
    pair = [str(uuid4()), "a5" * 32]
    refs = {cid: list(pair)}
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"skill_plans": refs}
    versions: ChannelVersions = {"skill_plans": store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    stored = await saver.aput(config, checkpoint, {}, versions)
    task = str(uuid4())
    await saver.aput_writes(stored, [("skill_plans", refs)], task)
    refs[cid].append("ignored after write")
    recovered = await saver.aget_tuple(stored)
    assert recovered and recovered.checkpoint["channel_values"] == {"skill_plans": {cid: pair}}
    assert recovered.pending_writes == [(task, "skill_plans", {cid: pair})]
    next_run = ProtectedCheckpointSaver(
        store, saver.policy, thread_id=saver.thread_id, run_id=str(uuid4())
    )
    next_run.bind_graph(_graph(tool, node))
    fresh = await next_run.aget_tuple(stored)
    assert fresh and not fresh.pending_writes
    assert "skill_plans" not in fresh.checkpoint["channel_values"]
    assert "skill_plans" not in fresh.checkpoint["channel_versions"]


@pytest.mark.parametrize(
    "value",
    [
        [],
        {"call": {}},
        {"call": ["bad", "a" * 64]},
        {"call": [str(uuid4()), "z" * 64]},
        {"call": [str(uuid4()), "a" * 64, "arbitrary"]},
        {"call": [str(uuid4()), {"args": "not allowed"}]},
        {"call": (str(uuid4()), "a" * 64)},
        {"call": ["00000000-0000-0000-0000-000000000000", "a" * 64]},
        {"fixture@example.invalid": [str(uuid4()), "a" * 64]},
        {7: [str(uuid4()), "a" * 64]},
        {f"call_{i}": [str(uuid4()), "a" * 64] for i in range(257)},
    ],
)
async def test_invalid_plan_references_never_persist(value: object) -> None:
    saver, store, config = _saver()
    stored = await saver.aput(config, empty_checkpoint(), {}, {})
    with pytest.raises(GateRejected):
        await saver.aput_writes(stored, [("skill_plans", value)], str(uuid4()))
    assert not store.writes


@pytest.mark.parametrize(
    ("tool", "node", "surface"),
    [
        ("web_search", "PrepareSkills.after_model", "web_chat"),
        ("execute_in_skill", "model", "web_chat"),
        ("execute_in_skill", "PrepareSkills.after_model", "room_text"),
    ],
)
async def test_other_graphs_reject_references(
    tool: str, node: str, surface: Literal["web_chat", "room_text"]
) -> None:
    saver, store, config = _saver(tool, node, surface)
    stored = await saver.aput(config, empty_checkpoint(), {}, {})
    with pytest.raises(GateRejected):
        await saver.aput_writes(
            stored, [("skill_plans", {"id": [str(uuid4()), "a" * 64]})], str(uuid4())
        )
    assert not store.writes


async def test_approved_resume_only_inherits_validated_plan_refs_from_its_parent() -> None:
    from dataclasses import replace
    from uuid import UUID

    from app.authz.org_context import OrgContext
    from app.chat_recovery.fence import RunFence, run_fence_scope

    parent, store, config = _saver()
    checkpoint = empty_checkpoint()
    refs = {"call_deck": [str(uuid4()), "e" * 64]}
    checkpoint["channel_values"] = {"skill_plans": refs}
    versions: ChannelVersions = {"skill_plans": store.get_next_version(None, None)}
    checkpoint["channel_versions"] = versions
    stored = await parent.aput(config, checkpoint, {}, versions)
    assert parent.run_id
    fence = RunFence(
        run_id=uuid4(),
        worker_instance_id="test",
        generation=2,
        owner_token=uuid4(),
        tenant=OrgContext(org_id=uuid4(), tenant_id=parent.policy.tenant_id, user_id=uuid4()),
        conversation_id=UUID(parent.thread_id),
        contract_version=1,
        skill_policy_mode="enforce",
        chat_resume=True,
        resume_parent=UUID(parent.run_id),
    )
    resume = ProtectedCheckpointSaver(
        store, parent.policy, thread_id=parent.thread_id, run_id=str(fence.run_id)
    )
    resume.bind_graph(_graph("execute_in_skill", "PrepareSkills.after_model"))
    for other in (
        replace(fence, run_id=uuid4()),
        replace(fence, chat_resume=False),
        replace(fence, contract_version=0),
        replace(fence, skill_policy_mode="legacy"),
        replace(fence, tenant=replace(fence.tenant, tenant_id=uuid4())),
        replace(fence, conversation_id=uuid4()),
        replace(fence, resume_parent=uuid4()),
    ):
        with run_fence_scope(other):
            result = await resume.aget_tuple(stored)
            assert result and not result.checkpoint["channel_values"]
    with run_fence_scope(fence):
        allowed = await resume.aget_tuple(stored)
        assert allowed and allowed.checkpoint["channel_values"] == {"skill_plans": refs}
        assert allowed.checkpoint["channel_versions"] == versions
