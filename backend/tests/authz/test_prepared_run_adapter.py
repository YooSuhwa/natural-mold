"""Prepared-run adapter: real seeded agent rows -> complete lease inputs (Task 10)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import prepared_run_materializer, prepared_run_participants
from app.agent_runtime.prepared_run_digest import (
    canonical_digest_bytes,
    compute_prepared_run_digest,
)
from app.agent_runtime.prepared_run_input_policy import PreparedRunUnsupportedError
from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
from app.agent_runtime.protocol_usage_normalization import InputRate
from app.agent_runtime.runtime.instructions import split_layers
from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY
from app.authz.execution_lock_cursor import LockClass
from app.authz.organization_execution_proof import live_proof
from app.config import _load_settings
from app.conversation_reference.tools import REFERENCE_TOOL_NAMES
from app.feature_settings import CHAT_PAST_CONVERSATIONS
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.message_attachment import MessageAttachment
from app.models.model import Model
from app.models.organization import Tenant
from app.services import conversation_stream_service
from tests.authz import prepared_adapter_testkit as akit
from tests.authz import prepared_materialization_testkit as kit
from tests.conftest import TestSession

CHILD_URL = "https://bob:pw-child-secret@llm.test/v1"


def _scripts(seeded: akit.Seeded) -> dict[str, list[AIMessage]]:
    return {seeded.root_model: [AIMessage("done")], seeded.child_model: [AIMessage("c")]}


@pytest.mark.asyncio
async def test_adapter_builds_complete_inputs_from_seeded_rows_under_locks(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch)
    seeded = await akit.seed(db, child_base_url=CHILD_URL)
    tenant = await db.get(Tenant, seeded.graph.context.tenant_id)
    assert tenant is not None
    tenant.settings = {**(tenant.settings or {}), "features": {CHAT_PAST_CONVERSATIONS: True}}
    await db.execute(
        update(Model).values(
            cost_per_input_token=Decimal("0.000002"),
            cost_per_output_token=Decimal("0.00001"),
            cost_per_cache_read_token=Decimal("0.0000001"),
            cost_per_cache_write_token=Decimal("0.0000025"),
        )
    )
    await db.commit()
    memory = akit.Memory()
    prepare = akit.resolver(seeded, tmp_path, memory)
    locked: list[bool] = []
    resolve_config = prepare._request.resolve_config

    async def recording(tx: AsyncSession, run: ConversationRun) -> Any:
        proof = live_proof(tx)
        locked.append(
            proof is not None
            and proof.cursor.holds(LockClass.RUN, run.id)
            and proof.cursor.holds(LockClass.AGENT_LIFECYCLE, seeded.graph.agent_id)
            and proof.cursor.holds(LockClass.AGENT_LIFECYCLE, seeded.child_agent_id)
        )
        cfg = await resolve_config(tx, run)
        assert cfg.past_conversations
        return cfg

    object.__setattr__(prepare._request, "resolve_config", recording)
    compiled: list[Any] = []
    materials: list[Any] = []
    compile_root, digest = prepared_run_materializer.compile_root, compute_prepared_run_digest

    def compile_spy(**kwargs: Any) -> Any:
        compiled.append(kwargs["interrupt_on"])
        return compile_root(**kwargs)

    def digest_spy(material: Any) -> str:
        materials.append(material)
        return digest(material)

    monkeypatch.setattr(prepared_run_materializer, "compile_root", compile_spy)
    monkeypatch.setattr(prepared_run_participants, "compute_prepared_run_digest", digest_spy)
    server = kit.FakeMcpServer()
    lease, factory = await akit.materialize(seeded, prepare, _scripts(seeded), server)

    assert locked == [True] and server.discoveries == 0
    assert memory.calls == [("policy", True), ("policy", True), ("context", True)]
    child_path = f"root/{seeded.child_name}"
    assert set(lease.binding.participant_paths) == {"root", "root/general-purpose", child_path}
    assert set(factory.built) == {seeded.root_model, seeded.child_model}
    assert lease.messages == (HumanMessage("hi"),)
    root_tools = lease.runnable.nodes["tools"].bound.tools_by_name
    assert {"lookup", "ask_user", "task"} <= set(root_tools)
    assert REFERENCE_TOOL_NAMES.isdisjoint(root_tools)
    assert len(compiled) == 2 and all("lookup" in policy for policy in compiled)
    assert {"sk-root", "sk-child", "pw-child-secret"} <= lease.secret_values
    (material,) = materials
    assert digest(material) == lease.digest
    encoded = canonical_digest_bytes(material)
    for secret in (b"sk-root", b"sk-child", b"pw-child-secret", b"mcp-secret"):
        assert secret not in encoded
    assert {"tool:root:mcp:lookup", f"child_launch:{child_path}"} <= material.descriptor_ids
    assert "interrupt_on" in material.snapshot_digests
    assert f"child:{seeded.child_agent_id}:updated_at" in material.versions
    assert any(ref.startswith("mcp_server:") for ref in material.secret_reference_ids)
    cfg = prepare.execution_cfg
    assert cfg is not None and cfg.api_key is None and cfg.base_url is None
    assert cfg.past_conversations is False
    assert cfg.tools_config == [] and cfg.secret_values == set()
    assert cfg.subagent_display_names == {seeded.child_name: "Researcher"}
    assert cfg.recalled_memories
    for rate in (cfg.stream_token_rates[0], cfg.child_spend_models[seeded.child_name].input_rate):
        assert isinstance(rate, InputRate) and rate == 0.000002
        assert (rate.cache_read, rate.cache_write) == (0.0000001, 0.0000025)
    async with TestSession() as check:
        row = await check.get(ConversationRun, seeded.run_id)
    assert row is not None and row.status == "running"
    assert row.runtime_materialization_sha256 == lease.digest
    await get_prepared_run_registry().terminalize(seeded.run_id)


@pytest.mark.asyncio
async def test_empty_completion_is_not_replayed_by_a_second_retry_middleware(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime.prepared_run_dispatch import handle_for, invoke_prepared

    def scripts(seeded: akit.Seeded) -> dict[str, list[AIMessage]]:
        return {seeded.root_model: [AIMessage(""), AIMessage("done")], seeded.child_model: []}

    active = await akit.activate(db, tmp_path, monkeypatch, scripts)
    result = await invoke_prepared(handle_for(active.lease))
    assert result["messages"][-1].content == ""
    assert list(kit.SENDS) == [active.seeded.root_model]


@pytest.mark.asyncio
async def test_resolver_refuses_to_run_without_gateway_locks(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    akit.patch_keys(monkeypatch)
    seeded = await akit.seed(db)
    memory = akit.Memory()
    run = await db.get(ConversationRun, seeded.run_id)
    assert run is not None
    with pytest.raises(PreparedRunUnsupportedError) as error:
        await akit.resolver(seeded, tmp_path, memory)(db, run)
    assert error.value.code == "prepared_run_unsupported:inputs_unlocked"
    assert memory.calls == []


async def _middleware(db: AsyncSession, seeded: akit.Seeded) -> None:
    agent = await db.get(Agent, seeded.graph.agent_id)
    assert agent is not None
    agent.middleware_configs = [{"type": "model_call_limit", "params": {}}]


async def _moderation(db: AsyncSession, seeded: akit.Seeded) -> None:
    agent = await db.get(Agent, seeded.graph.agent_id)
    assert agent is not None
    agent.middleware_configs = [{"type": "openai_moderation", "params": {}}]


async def _recursion(db: AsyncSession, seeded: akit.Seeded) -> None:
    agent = await db.get(Agent, seeded.graph.agent_id)
    assert agent is not None
    agent.model_params = {"recursion_limit": 50}


async def _provider(db: AsyncSession, seeded: akit.Seeded) -> None:
    child = await db.get(Agent, seeded.child_agent_id)
    assert child is not None
    child_model = await db.get(Model, child.model_id)
    assert child_model is not None
    child_model.provider = "bedrock"


async def _attachment(db: AsyncSession, seeded: akit.Seeded) -> None:
    context = seeded.graph.context
    db.add(
        MessageAttachment(
            user_id=context.user_id,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            conversation_id=seeded.graph.conversation_ids[0],
            filename="a.png",
            mime_type="image/png",
            size_bytes=1,
            storage_path="a.png",
            url="/api/uploads/a",
        )
    )


async def _mentioned_document(db: AsyncSession, seeded: akit.Seeded) -> None:
    import uuid

    from app.models.conversation_run import ConversationRun

    run = await db.get(ConversationRun, seeded.run_id)
    assert run is not None
    run.metadata_json = {
        **(run.metadata_json or {}),
        "attachment_inputs": {
            "items": [{"id": str(uuid.uuid4()), "document_kind": "artifact", "form": "document"}]
        },
    }


CASES: dict[str, tuple[dict[str, Any], str]] = {
    "document_input": ({"mutate": _mentioned_document}, ":document_input"),
    "middleware": ({"mutate": _middleware}, "middleware:model_call_limit"),
    "moderation": ({"mutate": _moderation}, "middleware:openai_moderation"),
    "provider_middleware": ({"provider_middleware": True}, "provider_middleware:anthropic"),
    "memory_tools": ({"memory": ["propose"]}, ":memory_tools"),
    "child_memory_tools": ({"memory": ["off", "propose"]}, ":child:{child}:memory_tools"),
    "recursion_limit": ({"mutate": _recursion}, "recursion_limit"),
    "fallback": ({"fallback": True}, "model_fallback"),
    "child_provider": ({"mutate": _provider}, "child:{child}:provider:bedrock"),
    "child_key": ({"child_key": None}, "child:{child}:llm_credential_missing"),
    "attachment_input": ({"mutate": _attachment}, ":attachment_input"),
}


@pytest.mark.asyncio
async def test_legacy_shared_memo_can_be_materialized_read_only(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch)
    seeded = await akit.seed(db, policy=LEGACY_RUNTIME_POLICY)
    data_dir = tmp_path / "data"
    monkeypatch.setattr("app.services.prepared_run_adapter.runtime_data_dir", lambda: data_dir)
    source = data_dir / "agents" / str(seeded.graph.agent_id) / "AGENTS.md"
    source.parent.mkdir(parents=True)
    source.write_text("Shared notes")
    prepare = akit.resolver(seeded, tmp_path, akit.Memory())
    lease, _ = await akit.materialize(seeded, prepare, _scripts(seeded))
    virtual = f"/agents/{seeded.graph.agent_id}/AGENTS.md"
    assert lease.snapshots["catalog"].read_bytes(virtual) == b"Shared notes"
    await get_prepared_run_registry().terminalize(seeded.run_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(CASES))
async def test_unsupported_shapes_fail_typed_before_marker(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    options, reason = CASES[case]
    registry = kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch, child_key=options.get("child_key", "k"))
    if options.get("fallback"):

        async def chain(*_a: Any) -> list[dict[str, Any]]:
            return [{"provider": "anthropic", "model_name": "x", "base_url": None}]

        monkeypatch.setattr(conversation_stream_service, "resolve_fallback_chain", chain)
    if options.get("provider_middleware"):
        from app.agent_runtime import runtime_component_builder

        monkeypatch.setattr(
            runtime_component_builder, "get_provider_middleware", lambda _provider: ["provider"]
        )
    seed_options = {k: options[k] for k in ("provider", "policy") if k in options}
    seeded = await akit.seed(db, **seed_options)
    if "mutate" in options:
        await options["mutate"](db, seeded)
    await db.commit()
    server = kit.FakeMcpServer()
    memory = akit.Memory(sequence=list(options.get("memory", [])))
    prepare = akit.resolver(seeded, tmp_path, memory)
    with pytest.raises(PreparedRunUnsupportedError) as error:
        await akit.materialize(seeded, prepare, _scripts(seeded), server)
    assert error.value.code.startswith("prepared_run_unsupported:")
    assert error.value.code.endswith(reason.format(child=seeded.child_name))
    assert server.discoveries == 0 and kit.SENDS == []
    assert registry.state(seeded.run_id) is None
    async with TestSession() as check:
        row = await check.get(ConversationRun, seeded.run_id)
    assert row is not None and row.status == "queued" and row.runtime_materialized_at is None


@pytest.mark.asyncio
async def test_stored_middleware_that_never_runs_does_not_keep_the_run_off_the_lease(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disabled or unknown stored type installs nothing on either path (one that runs
    still refuses: ``CASES["middleware"]``)."""
    kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch)
    seeded = await akit.seed(db)
    for agent_id in (seeded.graph.agent_id, seeded.child_agent_id):
        agent = await db.get(Agent, agent_id)
        assert agent is not None
        agent.middleware_configs = [
            {"type": "shell_tool", "params": {"startup_commands": ["id"]}},
            {"type": "retired_type", "params": {}},
        ]
    await db.commit()
    prepare = akit.resolver(seeded, tmp_path, akit.Memory())

    lease, _ = await akit.materialize(seeded, prepare, _scripts(seeded), kit.FakeMcpServer())

    assert lease.binding.run_id == seeded.run_id
    assert f"root/{seeded.child_name}" in lease.binding.participant_paths
    await get_prepared_run_registry().terminalize(seeded.run_id)


def test_prepared_run_lease_default_and_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOLDY_DISABLE_ENV_FILE", "true")
    monkeypatch.delenv("PREPARED_RUN_LEASE_ENABLED", raising=False)
    assert _load_settings().prepared_run_lease_enabled is True
    monkeypatch.setenv("PREPARED_RUN_LEASE_ENABLED", "false")
    assert _load_settings().prepared_run_lease_enabled is False


@pytest.mark.asyncio
async def test_a_lease_is_told_its_memory_tiers(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D3-b: a lease reads memory by profile and recall only and writes none, and says so."""
    from app.services import prepared_run_adapter as adapter

    kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch)
    seeded = await akit.seed(db)

    class Scoped(akit.Memory):
        def reads(self) -> adapter.MemoryReads:
            base = super().reads()

            async def context(cfg: Any, tx: Any) -> tuple[str, list[dict[str, Any]]]:
                cfg.memory_search_scopes = "both"
                return await base.context(cfg, tx)

            return adapter.MemoryReads(write_policy=base.write_policy, context=context)

    prompts: list[str] = []
    original = adapter.build_preparation_inputs

    def spy(sources: Any, *args: Any, **kwargs: Any) -> Any:
        inputs = original(sources, *args, **kwargs)
        prompts.append(inputs.system_prompt)
        return inputs

    monkeypatch.setattr(adapter, "build_preparation_inputs", spy)
    prepare = akit.resolver(seeded, tmp_path, Scoped())
    await akit.materialize(seeded, prepare, _scripts(seeded), kit.FakeMcpServer())
    (prompt,) = prompts
    rules, chat = split_layers(prompt)
    assert "\n\n## 기억\n" in rules and "\n\n## Remembered" in chat
    assert "- 읽는 기억: 개인, 이 에이전트. 저장: 하지 않음. 공유 메모: 읽기만\n" in chat
    assert "search_memory" not in prompt
