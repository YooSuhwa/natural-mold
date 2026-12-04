"""A room binding keeps summaries in its checkpoint without a raw history copy."""

import itertools
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from deepagents.backends import StateBackend
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import runtime_agent_preparation, runtime_component_builder
from app.agent_runtime.identity import make_agent_runtime_name
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.offload_storage import OffloadIdentity, ScopedOffloadBackend
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    build_preparation_inputs,
)
from app.agent_runtime.private_chat_summarization import NoArchiveSummarizer
from app.agent_runtime.runtime_config import RuntimeComponents
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from app.agent_runtime.runtime_subagent_normalization import _with_actor_summarization
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.config import settings
from tests.agent_runtime.test_archive_summarization import _input, _Model
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.test_executor import _cfg


async def test_room_compaction_without_a_private_archive_owner(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    context = await room_context_for_run(
        db, rows.run.id, actor=rows.actor, authz=AuthzService(FakeAuthz(), mode="legacy")
    )
    thread_id = str(rows.conversation.id)
    cfg = replace(
        _cfg(),
        org_context=context,
        thread_id=thread_id,
        user_id=str(context.user_id),
        caller_user_id=str(context.user_id),
        agent_id=str(context.agent_id),
        agent_runtime_name=make_agent_runtime_name(context.agent_id),
        agent_owner_user_id=str(context.agent_owner_user_id),
        identity_mode=context.identity_mode,
        credential_subject_user_id=str(context.credential_subject_user_id),
        model_id=str(rows.agent.model_id),
    )
    assert cfg.archive_owner_user_id is None
    sources = PreparedRunSources(
        cfg=cfg,
        model=LeaseModelSpec(provider="openai", model_name="synthetic", api_key="fixture"),
        messages_history=[],
        data_dir=tmp_path / "data",
        run_root=tmp_path / "lease",
        run_id=str(rows.run.id),
    )
    prepared = build_preparation_inputs(sources, bindings=_runtime_preparation_bindings())
    assert prepared.private_summary_history

    backend = ScopedOffloadBackend(
        tmp_path,
        OffloadIdentity(str(rows.actor.user_id), thread_id, str(rows.run.id)),
        rows.agent.id,
    )
    model = _Model(messages=itertools.cycle(["short summary"]))
    model.profile = {"max_input_tokens": 12_000}
    components = RuntimeComponents(
        model_candidates=[model],
        model=model,
        tools=[],
        middleware=[],
        system_prompt="test",
        skills_sources=None,
        backend=backend,
        memory_sources=None,
        permissions=[],
        interrupt_on=None,
    )
    monkeypatch.setattr(settings, "chat_archive_writes_enabled", True)
    monkeypatch.setattr(runtime_agent_preparation, "_fenced_saver", InMemorySaver)
    monkeypatch.setattr(
        runtime_component_builder, "_prepare_runtime_components", AsyncMock(return_value=components)
    )
    graph, _, config = await runtime_component_builder._prepare_agent(
        cfg, messages_history=[], run_id=str(rows.run.id)
    )
    await graph.ainvoke(_input(1), config)
    await graph.ainvoke(_input(2), config)
    state = (await graph.aget_state(config)).values
    assert state["_summarization_event"]["file_path"] == ""
    assert not list(tmp_path.rglob("session_*.md"))  # noqa: ASYNC240
    assert not list(tmp_path.rglob("manifests"))  # noqa: ASYNC240
    child = backend.for_actor(rows.agent.id)
    assert child.archive_days == 0
    [summarizer] = _with_actor_summarization([], model=model, backend=child)
    assert isinstance(summarizer, NoArchiveSummarizer)

    monkeypatch.setattr(
        runtime_component_builder,
        "_prepare_runtime_components",
        AsyncMock(return_value=replace(components, backend=StateBackend())),
    )
    with pytest.raises(ValueError, match="room_scoped_backend_required"):
        await runtime_component_builder._prepare_agent(
            cfg, messages_history=[], run_id=str(rows.run.id)
        )
