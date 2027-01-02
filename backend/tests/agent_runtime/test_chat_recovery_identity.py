from __future__ import annotations

import json
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import fields, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from deepagents.middleware.filesystem import FilesystemPermission
from langchain_core.tools import tool

from app.agent_runtime import temporal
from app.agent_runtime.attachment_inputs import AttachmentInputs
from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.instructions import run_instructions
from app.agent_runtime.runtime.placed_context import PlacedRecall
from app.agent_runtime.runtime.prompts import (
    _system_prompt_with_temporal_context,
    recovery_prompt_time,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.tool_factory import create_builtin_tool
from app.authz.org_context import OrgContext
from app.chat_recovery import identity
from app.chat_recovery.identity import (
    PREPARATION_DIGEST,
    RecoveryPolicyChanged,
    recovery_runtime_digest,
    verify_prepared_recovery_inputs,
)
from app.config import settings
from app.guardrails.tool_risk import ToolRiskPolicy
from app.services.conversation_run_fence import RunFence, run_fence_scope
from app.services.conversation_run_steers import ConversationSteerStore


def _config() -> AgentConfig:
    context = OrgContext(tenant_id=uuid.uuid4(), org_id=uuid.uuid4(), user_id=uuid.uuid4())
    return AgentConfig(
        provider="openai",
        model_name="example",
        model_id=str(uuid.uuid4()),
        api_key="test-only",
        base_url=None,
        system_prompt="test",
        tools_config=[
            {
                "tool_id": str(uuid.uuid4()),
                "definition_key": "test_read",
                "parameters": {"count": 1},
                "credentials": {"token": "test-only"},
            }
        ],
        org_context=context,
        thread_id=str(uuid.uuid4()),
        agent_id=str(uuid.uuid4()),
        user_id=str(context.user_id),
        resolved_model_credential_id=str(uuid.uuid4()),
        guardrail_resolved=True,
    )


def test_recovery_pin_survives_steer_store_rebinding(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _config()
    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    legacy = recovery_runtime_digest(cfg)
    assert legacy is not None
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    original = replace(cfg, steer_store=ConversationSteerStore())
    replacement = replace(original, steer_store=ConversationSteerStore())
    assert recovery_runtime_digest(original) == recovery_runtime_digest(replacement) == legacy
    assert recovery_runtime_digest(cfg) != legacy


def test_room_control_fields_preserve_existing_chat_recovery_pins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config()
    with monkeypatch.context() as legacy:
        legacy.setattr(
            identity,
            "fields",
            lambda config: [
                item
                for item in fields(config)
                if item.name not in {"room_instructions", "room_resume_signature"}
            ],
        )
        old_pin = recovery_runtime_digest(cfg)
    assert old_pin is not None and recovery_runtime_digest(cfg) == old_pin
    assert recovery_runtime_digest(replace(cfg, room_instructions="Use the agreed units")) not in (
        old_pin,
        None,
    )
    assert recovery_runtime_digest(replace(cfg, room_resume_signature=b"worker receipt")) is None


def test_the_api_conversation_run_field_preserves_existing_chat_recovery_pins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run pinned before ``conversation_run_id`` existed keeps its pin, whatever the
    field holds (the Agent API path sets it for its tool information block)."""
    cfg = _config()
    with monkeypatch.context() as legacy:
        legacy.setattr(
            identity,
            "fields",
            lambda config: [item for item in fields(config) if item.name != "conversation_run_id"],
        )
        old_pin = recovery_runtime_digest(cfg)
    assert old_pin is not None and recovery_runtime_digest(cfg) == old_pin
    assert recovery_runtime_digest(replace(cfg, conversation_run_id=str(uuid.uuid4()))) == old_pin


def test_a_taken_over_run_keeps_its_pin_once_its_question_is_recorded() -> None:
    cfg = _config()
    told = replace(
        cfg,
        goal_context="goal",
        goal_placed=(("q1", "earlier goal"),),
        goal_keep_question=AsyncMock(),
        memory_recalls_placed=(PlacedRecall("q1", "2026-12-28", ()),),
        room_instructions_placed=(("q1", "earlier instructions"),),
        regeneration_note="again",
        regenerated_question="q1",
        unplanned_skills=True,
    )

    assert recovery_runtime_digest(told) == recovery_runtime_digest(
        replace(cfg, goal_context="goal")
    )


def test_config_pin_tracks_effective_authority_and_ignores_the_resume_cursor() -> None:
    cfg = _config()
    original = recovery_runtime_digest(cfg)
    assert original and re.fullmatch(r"[0-9a-f]{64}", original)
    assert recovery_runtime_digest(replace(cfg, checkpoint_id="new-cursor")) == original
    for changed in (
        replace(cfg, org_context=replace(cfg.org_context, tenant_id=uuid.uuid4())),
        replace(cfg, tools_config=[{**cfg.tools_config[0], "parameters": {"count": 2}}]),
        replace(cfg, tools_config=[{**cfg.tools_config[0], "credentials": {"token": "rotated"}}]),
        replace(cfg, api_key="rotated"),
        replace(cfg, resolved_model_credential_id=str(uuid.uuid4())),
        replace(cfg, tool_grants=frozenset({"test_read"})),
        replace(cfg, tool_risk=ToolRiskPolicy({"low": "approval"})),
        replace(cfg, system_prompt="different instructions"),
    ):
        assert recovery_runtime_digest(changed) not in (original, None)


def _oauth(cfg: AgentConfig, token: str, revision: str | None) -> AgentConfig:
    """``cfg`` whose tool uses an OAuth token; ``revision`` is its connection revision."""
    entry = {**cfg.tools_config[0], "credentials": {"access_token": token}}
    if revision is not None:
        entry[identity.CONNECTION_REVISION] = revision
    return replace(cfg, tools_config=[entry], secret_values={token, "test-only"})


def test_a_stored_pin_ignores_the_connection_revision_and_still_tracks_tokens() -> None:
    """Stored work: runs pinned before version 2 have no version mark; their digest of the
    same configuration is unchanged by the new tool config key."""
    cfg = _config()
    stored = recovery_runtime_digest(_oauth(cfg, "token-before", None))
    assert stored is not None
    assert recovery_runtime_digest(_oauth(cfg, "token-before", "rev-1")) == stored
    run = SimpleNamespace(recovery_runtime_digest=stored, metadata_json={})
    assert identity.recovery_pin_matches(run, _oauth(cfg, "token-before", "rev-1"))  # type: ignore[arg-type]
    assert not identity.recovery_pin_matches(run, _oauth(cfg, "refreshed", "rev-1"))  # type: ignore[arg-type]


def test_a_version_2_pin_follows_the_connection_not_its_refreshed_tokens() -> None:
    """3-A16: another run's refresh changes the tokens, not the connection revision; a
    reconnect or key change moves the revision and still stops the takeover."""
    cfg = _config()
    run = SimpleNamespace(recovery_runtime_digest=None, metadata_json={"other": 1})
    assert identity.pin_recovery_digest(run, _oauth(cfg, "token-before", "rev-1"))  # type: ignore[arg-type]
    assert run.metadata_json == {"other": 1, identity.RUNTIME_DIGEST_VERSION: 2}

    assert identity.recovery_pin_matches(run, _oauth(cfg, "refreshed", "rev-1"))  # type: ignore[arg-type]
    assert not identity.recovery_pin_matches(run, _oauth(cfg, "refreshed", "rev-2"))  # type: ignore[arg-type]
    assert not identity.recovery_pin_matches(run, _oauth(cfg, "refreshed", None))  # type: ignore[arg-type]
    plain = replace(cfg, tools_config=[{**cfg.tools_config[0], "credentials": {"token": "new"}}])
    assert identity.pin_recovery_digest(run, cfg)  # type: ignore[arg-type]
    assert not identity.recovery_pin_matches(run, plain)  # type: ignore[arg-type]


async def test_takeover_crossing_seoul_midnight_keeps_the_prompt_but_the_clock_tool_is_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config()
    start = datetime(2026, 11, 27, 14, 59)
    wall = start.replace(tzinfo=UTC)
    coerce = temporal._coerce_now

    def clock(now: datetime | None, *, timezone: str) -> datetime:
        return coerce(now or wall, timezone=timezone)

    monkeypatch.setattr(temporal, "_coerce_now", clock)
    fence = RunFence(
        uuid.uuid4(),
        "worker-a",
        1,
        uuid.uuid4(),
        cfg.org_context,
        uuid.UUID(cfg.thread_id),
        start,
    )
    with run_fence_scope(fence):
        original = run_instructions(cfg.system_prompt, thread_id=cfg.thread_id, files=True)
        built_by_date = _system_prompt_with_temporal_context(cfg.system_prompt)
    wall = datetime(2026, 11, 27, 15, 3, tzinfo=UTC)
    with recovery_prompt_time(start):
        assert _system_prompt_with_temporal_context(cfg.system_prompt) == built_by_date
    with run_fence_scope(replace(fence, generation=2, worker_instance_id="worker-b")):
        again = run_instructions(cfg.system_prompt, thread_id=cfg.thread_id, files=True)
        assert again == original and "2026" not in original and "23시" not in original
        assert _system_prompt_with_temporal_context(cfg.system_prompt) == built_by_date
        assert "현재: 2026-11-27 금요일 23시대" in built_by_date
        clock_tool = create_builtin_tool("builtin:current_datetime")
        assert clock_tool is not None
        live = json.loads(await clock_tool.ainvoke({}))
        assert (live["date"], live["time"]) == ("2026-11-28", "00:03:00")
    assert "현재: 2026-11-28 토요일 00시대" in _system_prompt_with_temporal_context(
        cfg.system_prompt
    )


def test_unpinned_resources_are_not_reconstructed() -> None:
    cfg = _config()
    for changed in (
        replace(cfg, agent_skills=[{"version": "1"}]),
        replace(cfg, subagents_config=[{"name": "child"}]),
        replace(cfg, tools_config=[{"definition_key": "mcp"}]),
        replace(cfg, workflow_tools=[object()]),
        replace(cfg, model_params={"unknown": object()}),
        replace(cfg, api_key=None),
        replace(cfg, guardrail_resolved=False),
        replace(cfg, resolved_model_credential_id=None),
    ):
        assert recovery_runtime_digest(changed) is None


def test_stored_middleware_that_never_runs_keeps_the_run_recoverable() -> None:
    cfg = _config()
    never = [
        {"type": "shell_tool", "params": {}},
        {"type": "model_fallback", "params": {}},
        {"type": "retired_type", "params": {}},
    ]
    pinned = recovery_runtime_digest(replace(cfg, middleware_configs=never))
    assert pinned is not None and pinned != recovery_runtime_digest(cfg)
    for running in (
        {"type": "tool_retry", "params": {}},
        {"type": "human_in_the_loop", "params": {"interrupt_on": {"test_read": True}}},
        {"type": "summarization", "params": {}},
    ):
        assert recovery_runtime_digest(replace(cfg, middleware_configs=[*never, running])) is None


def test_recovery_pin_accepts_an_empty_steer_loader_but_binds_vision() -> None:
    async def load(_ids):
        return {}

    cfg = _config()
    original = recovery_runtime_digest(cfg)
    with_steer = replace(cfg, attachment_inputs=AttachmentInputs({}, False, load=load))
    pinned = recovery_runtime_digest(with_steer)
    assert pinned not in (None, original)
    assert recovery_runtime_digest(
        replace(with_steer, attachment_inputs=AttachmentInputs({}, True, load=load))
    ) not in (None, pinned)


@tool
def _lookup(query: str) -> str:
    """Look up an example value."""
    return query


async def test_replacement_compares_actual_prepared_memory_and_tools_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cfg = _config()
    fence = RunFence(
        uuid.uuid4(), "worker-a", 1, uuid.uuid4(), cfg.org_context, uuid.UUID(cfg.thread_id)
    )
    run = SimpleNamespace(metadata_json={"keep": 1})
    db = AsyncMock()

    @asynccontextmanager
    async def sessions(_fence: RunFence):
        yield db

    monkeypatch.setattr(identity, "open_run_session", sessions)
    monkeypatch.setattr(identity, "lock_run_fence", AsyncMock(return_value=run))
    kwargs = {
        "system_prompt": "actual prompt",
        "tools": [_lookup],
        "middleware": [],
        "interrupts": None,
        "permissions": [FilesystemPermission(operations=["read"], paths=["/x"], mode="allow")],
        "write_policy": "ask",
        "memory_sources": ["/memo.md"],
        "data_dir": tmp_path,
    }
    memo = tmp_path / "memo.md"
    memo.write_text("Old reference", encoding="utf-8")
    with run_fence_scope(fence):
        await verify_prepared_recovery_inputs(cfg, **kwargs)
    assert run.metadata_json["keep"] == 1
    assert re.fullmatch(r"[0-9a-f]{64}", run.metadata_json[PREPARATION_DIGEST])
    db.commit.assert_awaited_once()
    with run_fence_scope(replace(fence, generation=2, worker_instance_id="worker-b")):
        await verify_prepared_recovery_inputs(cfg, **kwargs)
        for changes in (
            {"system_prompt": "new actual prompt"},
            {"tools": []},
            {"write_policy": "off"},
        ):
            with pytest.raises(RecoveryPolicyChanged):
                await verify_prepared_recovery_inputs(cfg, **{**kwargs, **changes})
        with pytest.raises(RecoveryPolicyChanged):
            await verify_prepared_recovery_inputs(replace(cfg, shared_memo="New note"), **kwargs)
        memo.write_text("Changed reference", encoding="utf-8")
        with pytest.raises(RecoveryPolicyChanged) as exc:
            await verify_prepared_recovery_inputs(cfg, **kwargs)
        assert run_error_code(exc.value, "runtime_error") == "recovery_policy_changed"
        run.metadata_json = {}
        with pytest.raises(RecoveryPolicyChanged):
            await verify_prepared_recovery_inputs(cfg, **kwargs)
    db.commit.assert_awaited_once()


@pytest.mark.parametrize("version", [1, 2])
def test_profiles_preserve_existing_connection_digest(version: int) -> None:
    cfg = _config()
    tool = {**cfg.tools_config[0], "credential_id": str(uuid.uuid4())}
    original = recovery_runtime_digest(replace(cfg, tools_config=[tool]), version=version)
    assert original is not None
    upgraded = {**tool, "profile_id": str(uuid.uuid4())}
    assert (
        recovery_runtime_digest(replace(cfg, tools_config=[upgraded]), version=version) == original
    )
    replaced = {**upgraded, "credential_id": str(uuid.uuid4())}
    assert recovery_runtime_digest(replace(cfg, tools_config=[replaced]), version=version) not in (
        original,
        None,
    )


@pytest.mark.parametrize("version", [1, 2, None])
def test_the_lent_key_mark_preserves_existing_recovery_pins(version: int | None) -> None:
    """A run or a subagent pinned before tool configs named a key someone else lent is still
    taken over."""

    def pin(cfg: AgentConfig) -> str | None:
        if version is not None:
            return recovery_runtime_digest(cfg, version=version)
        child = replace(cfg, run_path="subagent")
        return identity.child_runtime_pin(child, {"tools": [], "system_prompt": "요약"})

    cfg = _config()
    stored = pin(cfg)
    marked = {**cfg.tools_config[0], identity.BORROWED_KEY: "http_bearer"}
    assert stored is not None
    assert pin(replace(cfg, tools_config=[marked])) == stored


@pytest.mark.parametrize("managed_child", [False, True])
def test_authorized_gateway_recovery_requires_the_same_credential_revision(
    managed_child: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    cfg = replace(
        _config(),
        api_key="",
        resolved_model_credential_version="2026-10-10T00:00:00+00:00",
    )

    def pin(config: AgentConfig) -> str | None:
        if managed_child:
            return identity.child_runtime_pin(
                replace(config, run_path="subagent"), {"tools": [], "system_prompt": "요약"}
            )
        return recovery_runtime_digest(config, version=2)

    original = pin(cfg)
    assert original and pin(replace(cfg)) == original
    rotated = replace(cfg, resolved_model_credential_version="2026-10-11T00:00:00+00:00")
    assert pin(rotated) not in (None, original)
    rebound = replace(cfg, resolved_model_credential_id=str(uuid.uuid4()))
    assert pin(rebound) not in (None, original)
    assert pin(replace(cfg, api_key=None)) is None
    assert pin(replace(cfg, base_url="https://registered.example.test/v1")) is None
    assert pin(replace(cfg, resolved_model_credential_version=None)) is None
    assert pin(replace(cfg, resolved_model_credential_id=None)) is None
    assert pin(replace(cfg, resolved_model_credential_id="incomplete")) is None
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    assert pin(cfg) is None
