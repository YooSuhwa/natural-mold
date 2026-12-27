"""Tests for ``create_chat_model_with_fallback`` + executor chain walk."""

from __future__ import annotations

import uuid
from typing import Any, cast
from unittest.mock import patch

import httpx
import pytest

from app.agent_runtime import model_factory
from app.agent_runtime.middleware_registry import build_middleware_instances
from app.agent_runtime.model_factory import (
    _is_fallback_recoverable,
    create_chat_model_with_fallback,
)
from app.agent_runtime.runtime.models import _is_retryable_model_error
from app.agent_runtime.runtime_component_builder import _build_model_with_fallback
from app.agent_runtime.runtime_config import AgentConfig
from app.credentials.service import encrypt_data
from app.llm_authz.contract import REASON, VERDICT, Refusal
from app.llm_gateway.errors import can_fallback_on_setup
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.credential_audit_log import CredentialAuditLog
from app.models.model import Model
from app.models.user import User
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession


class _FakeChatModel:
    """Stand-in for a LangChain BaseChatModel; behaviour is irrelevant here."""

    def __init__(self, marker: str) -> None:
        self.marker = marker


def _wire_create_model_failures(*, fail_count: int, recoverable: bool = True) -> Any:
    """Patch ``create_chat_model`` so the first ``fail_count`` calls raise."""

    calls: list[tuple[str, str]] = []

    def fake(provider, model_name, *args, **kwargs):
        calls.append((provider, model_name))
        if len(calls) <= fail_count:
            if recoverable:
                response = httpx.Response(
                    401, request=httpx.Request("POST", "https://example/v1/chat")
                )
                raise httpx.HTTPStatusError(
                    "unauthorized", request=response.request, response=response
                )
            raise TypeError("non-recoverable")
        return _FakeChatModel(marker=f"{provider}/{model_name}")

    return calls, fake


async def _seed_credential() -> tuple[uuid.UUID, str]:
    """Insert a User + Credential and return ``(credential_id, plaintext_key)``."""

    plaintext = "sk-fallback-test"
    blob, key_id, field_keys = encrypt_data({"api_key": plaintext})
    cred_id = uuid.uuid4()
    async with TestSession() as db:
        db.add(User(id=TEST_USER_ID, email="t@t", name="T"))
        db.add(
            Credential(
                id=cred_id,
                user_id=TEST_USER_ID,
                definition_key="openai",
                name="primary",
                data_encrypted=blob,
                key_id=key_id,
                field_keys=field_keys,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
            )
        )
        await db.commit()
    return cred_id, plaintext


def test_recoverable_classifier_accepts_documented_codes() -> None:
    for status in (401, 403, 404, 408, 409, 429, 500, 502, 503, 504):
        response = httpx.Response(status, request=httpx.Request("POST", "https://example/v1/x"))
        exc = httpx.HTTPStatusError("x", request=response.request, response=response)
        assert _is_fallback_recoverable(exc), f"{status} should be recoverable"
        assert can_fallback_on_setup(exc), f"{status} should be recoverable"


def test_recoverable_classifier_rejects_programmer_errors() -> None:
    assert not _is_fallback_recoverable(TypeError("bad arg"))
    assert not can_fallback_on_setup(TypeError("bad arg"))
    assert not _is_fallback_recoverable(ValueError("bad value"))
    assert not can_fallback_on_setup(ValueError("bad value"))


def test_recoverable_classifier_accepts_timeout_and_connection() -> None:
    assert _is_fallback_recoverable(TimeoutError("slow"))
    assert can_fallback_on_setup(TimeoutError("slow"))
    assert _is_fallback_recoverable(ConnectionError("network"))
    assert can_fallback_on_setup(ConnectionError("network"))


@pytest.mark.parametrize(
    ("reason", "may_switch"),
    [(Refusal.CREDENTIAL, True), (Refusal.ROUTE, False), (Refusal.RUN_ENDED, False)],
)
def test_setup_keeps_the_gateways_decision(reason: Refusal, may_switch: bool) -> None:
    request = httpx.Request("POST", "https://gateway.invalid/v1/messages")
    response = httpx.Response(
        403, headers={VERDICT: "denied", REASON: reason.value}, request=request
    )
    assert (
        can_fallback_on_setup(httpx.HTTPStatusError("denied", request=request, response=response))
        is may_switch
    )


@pytest.mark.parametrize(
    ("status", "delay", "retry"),
    [(400, "1", False), (404, "1", False), (429, "35", False), (503, "1", True)],
)
def test_switching_candidate_does_not_retry_the_same_request(
    status: int, delay: str, retry: bool
) -> None:
    request = httpx.Request("POST", "https://provider.invalid/v1/messages")
    response = httpx.Response(status, headers={"Retry-After": delay}, request=request)
    error = httpx.HTTPStatusError("rejected", request=request, response=response)
    (configured,) = build_middleware_instances([{"type": "model_retry", "params": {}}])
    assert can_fallback_on_setup(error)
    assert _is_retryable_model_error(error) is retry
    assert configured.retry_on(error) is retry


def test_executor_chain_uses_fallback_when_primary_fails() -> None:
    calls, fake = _wire_create_model_failures(fail_count=1)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            }
        ],
    )
    with patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=fake):
        result = _build_model_with_fallback(cfg)
    assert isinstance(result, _FakeChatModel)
    assert result.marker == "anthropic/claude-sonnet"
    assert calls == [("openai", "gpt-4o"), ("anthropic", "claude-sonnet")]


def test_context_window_forwarded_to_create_chat_model() -> None:
    """AgentConfig.context_window → create_chat_model(context_window=...) 배선 (Phase 0)."""
    captured: dict[str, Any] = {}

    def _fake(provider: str, model_name: str, *args: Any, **kwargs: Any) -> _FakeChatModel:
        captured.update(kwargs)
        return _FakeChatModel(f"{provider}/{model_name}")

    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai_compatible",
        model_name="gw-model",
        api_key=None,
        base_url="https://gw/v1",
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        context_window=1500,
    )
    with patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=_fake):
        _build_model_with_fallback(cfg)
    assert captured.get("context_window") == 1500


def test_context_window_absent_when_unset() -> None:
    """context_window 미설정이면 kwarg 자체를 넘기지 않는다 (내부 sub-agent 등 하위호환)."""
    captured: dict[str, Any] = {}

    def _fake(provider: str, model_name: str, *args: Any, **kwargs: Any) -> _FakeChatModel:
        captured.update(kwargs)
        return _FakeChatModel(f"{provider}/{model_name}")

    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
    )
    with patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=_fake):
        _build_model_with_fallback(cfg)
    assert "context_window" not in captured


def test_executor_chain_re_raises_when_all_fail() -> None:
    calls, fake = _wire_create_model_failures(fail_count=3)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
            {
                "provider": "google",
                "model_name": "gemini-pro",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
        ],
    )
    with (
        patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=fake),
        pytest.raises(httpx.HTTPStatusError),
    ):
        _build_model_with_fallback(cfg)
    assert calls == [
        ("openai", "gpt-4o"),
        ("anthropic", "claude-sonnet"),
        ("google", "gemini-pro"),
    ]


def test_executor_chain_skips_fallback_for_unrecoverable_errors() -> None:
    calls, fake = _wire_create_model_failures(fail_count=1, recoverable=False)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            }
        ],
    )
    with (
        patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=fake),
        pytest.raises(TypeError),
    ):
        _build_model_with_fallback(cfg)
    assert calls == [("openai", "gpt-4o")]


def test_executor_chain_no_fallback_keeps_legacy_behaviour() -> None:
    calls, fake = _wire_create_model_failures(fail_count=0)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=None,
    )
    with patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=fake):
        result = _build_model_with_fallback(cfg)
    assert isinstance(result, _FakeChatModel)
    assert result.marker == "openai/gpt-4o"
    assert calls == [("openai", "gpt-4o")]


def test_executor_builds_primary_and_runtime_fallback_candidates() -> None:
    from app.agent_runtime.runtime_component_builder import _build_model_candidates

    calls, fake = _wire_create_model_failures(fail_count=0)
    cfg = AgentConfig(
        org_context=unit_context(TEST_USER_ID),
        provider="openai",
        model_name="gpt-4o",
        api_key=None,
        base_url=None,
        system_prompt="hi",
        tools_config=[],
        thread_id="t",
        model_fallback_chain=[
            {
                "provider": "anthropic",
                "model_name": "claude-sonnet",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
            {
                "provider": "google",
                "model_name": "gemini-pro",
                "base_url": None,
                "api_key": "test-fallback-only",
            },
        ],
    )

    with patch("app.agent_runtime.runtime_component_builder.create_chat_model", side_effect=fake):
        candidates = _build_model_candidates(cfg)

    assert [cast(Any, candidate).marker for candidate in candidates] == [
        "openai/gpt-4o",
        "anthropic/claude-sonnet",
        "google/gemini-pro",
    ]
    assert calls == [
        ("openai", "gpt-4o"),
        ("anthropic", "claude-sonnet"),
        ("google", "gemini-pro"),
    ]


def test_default_reliability_middleware_adds_runtime_fallback_and_retry() -> None:
    from langchain.agents.middleware import ModelFallbackMiddleware, ModelRetryMiddleware
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from app.agent_runtime.runtime_component_builder import _build_default_reliability_middleware

    primary = FakeListChatModel(responses=["primary"])
    fallback = FakeListChatModel(responses=["fallback"])

    middleware = _build_default_reliability_middleware([primary, fallback], configured_types=set())

    assert any(isinstance(item, ModelFallbackMiddleware) for item in middleware)
    assert any(isinstance(item, ModelRetryMiddleware) for item in middleware)
    fallback_mw = next(item for item in middleware if isinstance(item, ModelFallbackMiddleware))
    assert fallback_mw.models[0] is fallback


@pytest.mark.asyncio
async def test_with_fallback_records_audit_on_each_attempt() -> None:
    cred_id, _ = await _seed_credential()
    primary_id = uuid.uuid4()
    fallback_id = uuid.uuid4()

    async with TestSession() as db:
        primary = Model(
            id=primary_id, provider="openai", model_name="gpt-4o", display_name="GPT-4o"
        )
        fallback = Model(
            id=fallback_id,
            provider="anthropic",
            model_name="claude-sonnet",
            display_name="Claude",
        )
        agent = Agent(
            user_id=TEST_USER_ID,
            name="A",
            system_prompt="hi",
            model_id=primary_id,
            llm_credential_id=cred_id,
            model_fallback_list=[str(fallback_id)],
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        agent.model = primary
        db.add_all([primary, fallback, agent])
        await db.commit()
        from sqlalchemy.orm import selectinload

        agent_loaded = (
            await db.execute(
                __import__("sqlalchemy", fromlist=["select"])
                .select(Agent)
                .where(Agent.id == agent.id)
                .options(selectinload(Agent.model))
            )
        ).scalar_one()

        _, fake = _wire_create_model_failures(fail_count=1)
        with patch.object(model_factory, "create_chat_model", side_effect=fake):
            chat = await create_chat_model_with_fallback(agent_loaded, db, api_key="sk-test")
        assert isinstance(chat, _FakeChatModel)

    async with TestSession() as db:
        from sqlalchemy import select

        rows = (
            (
                await db.execute(
                    select(CredentialAuditLog).where(
                        CredentialAuditLog.credential_id == cred_id,
                        CredentialAuditLog.action == "fallback",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 2
        successes = [r for r in rows if (r.log_metadata or {}).get("success") is True]
        failures = [r for r in rows if (r.log_metadata or {}).get("success") is False]
        assert len(successes) == 1
        assert len(failures) == 1
        assert successes[0].log_metadata is not None
        assert successes[0].log_metadata["model_name"] == "claude-sonnet"
        assert failures[0].error == "http_401"


@pytest.mark.asyncio
async def test_with_fallback_no_chain_returns_primary() -> None:
    cred_id, _ = await _seed_credential()
    primary_id = uuid.uuid4()
    async with TestSession() as db:
        primary = Model(
            id=primary_id, provider="openai", model_name="gpt-4o", display_name="GPT-4o"
        )
        agent = Agent(
            user_id=TEST_USER_ID,
            name="A",
            system_prompt="hi",
            model_id=primary_id,
            llm_credential_id=cred_id,
            model_fallback_list=None,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
        agent.model = primary
        db.add_all([primary, agent])
        await db.commit()

        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        agent_loaded = (
            await db.execute(
                select(Agent).where(Agent.id == agent.id).options(selectinload(Agent.model))
            )
        ).scalar_one()

        _, fake = _wire_create_model_failures(fail_count=0)
        with patch.object(model_factory, "create_chat_model", side_effect=fake):
            result = await create_chat_model_with_fallback(agent_loaded, db, api_key="sk-test")
        assert isinstance(result, _FakeChatModel)

    async with TestSession() as db:
        from sqlalchemy import select

        rows = (
            (
                await db.execute(
                    select(CredentialAuditLog).where(
                        CredentialAuditLog.credential_id == cred_id,
                        CredentialAuditLog.action == "fallback",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 0
