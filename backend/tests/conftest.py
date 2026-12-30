from __future__ import annotations

import atexit
import os
import secrets
import shutil
import tempfile
import uuid
from collections.abc import AsyncGenerator
from importlib import import_module

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from passlib.context import CryptContext
from sqlalchemy.ext.asyncio import AsyncSession

pytest.register_assert_rewrite("tests.authz", "tests.time_limits")

pytest_plugins = [
    "tests.agent_lifecycle_sqlite_lock_adapter",
    "tests.feature_setting_helpers",
    "tests.garbage_collection",
    "tests.quarantine",
]

os.environ.setdefault("DOCUMENT_READ_V2", "true")
os.environ.setdefault("DOCUMENT_RANGE_TOOLS", "true")
os.environ.setdefault("DOCUMENT_PARSE_FORMATS", "docx,pptx,xlsx,hwp,hwpx")
os.environ.setdefault("ARTIFACT_REVISIONS", "true")
os.environ.setdefault("MOLDY_DISABLE_ENV_FILE", "true")
os.environ.setdefault("PYTHON_DOTENV_DISABLED", "1")
os.environ.setdefault("MCP_GATEWAY_ENABLED", "false")

unit_worker = (
    "" if "INTEGRATION_DATABASE_URL" in os.environ else os.getenv("PYTEST_XDIST_WORKER", "")
)
if "PYTEST_VERSION" in os.environ and (unit_worker or "MOLDY_TEST_RUN_ROOT" not in os.environ):
    os.environ["MOLDY_TEST_RUN_ROOT"] = tempfile.mkdtemp(prefix=f".moldy-test-run.{unit_worker}")
    atexit.register(shutil.rmtree, os.environ["MOLDY_TEST_RUN_ROOT"], ignore_errors=True)

if "PYTEST_VERSION" in os.environ and "INTEGRATION_DATABASE_URL" not in os.environ:
    from tests import time_limits

    time_limits.install()
    pytest_plugins.append("tests.time_limits")

os.environ.setdefault("ENCRYPTION_KEYS", secrets.token_hex(32))

os.environ["SKILL_EVALUATION_ENABLED"] = "true"

from app.auth import password as password_module  # noqa: E402
from app.authz.org_context import OrgContext  # noqa: E402
from app.config import settings  # noqa: E402
from app.dependencies import (  # noqa: E402
    CurrentUser,
    get_current_user,
    get_current_user_optional,
    get_db,
    get_org_context,
    verify_csrf,
)
from app.rate_limit import limiter  # noqa: E402
from app.security import key_provider  # noqa: E402
from app.services import share_cache  # noqa: E402
from tests.app_sources import app_modules  # noqa: E402
from tests.shared_app import SharedApp  # noqa: E402
from tests.sqlite_test_engine import TestSession, engine, start_empty_database  # noqa: E402
from tests.sqlite_test_engine import (  # noqa: E402
    concurrent_sqlite_sessions as concurrent_sqlite_sessions,
)


def _import_every_product_module() -> None:
    """A module that a test is the first to import would keep that test's stand-ins for good."""
    for module in sorted(app_modules()):
        import_module(module)


_import_every_product_module()

limiter.enabled = False

password_module._pwd_context = CryptContext(
    schemes=["bcrypt_sha256", "bcrypt"],
    bcrypt_sha256__rounds=4,
    deprecated="auto",
    bcrypt__rounds=4,
)

if not getattr(settings, "encryption_keys", ""):
    settings.encryption_keys = os.environ["ENCRYPTION_KEYS"]
key_provider.reset_cache()

TEST_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


async def _clear_database() -> None:
    await engine.dispose()
    start_empty_database()


@pytest.fixture(autouse=True)
def _development_registration_contract(monkeypatch):
    monkeypatch.setattr(settings, "account_mail_signup_enabled", False)


@pytest.fixture(autouse=True)
async def setup_db():
    """Start from an empty database: tasks left by the last test wrote until its loop closed."""
    await _clear_database()
    share_cache.clear_all()
    yield
    share_cache.clear_all()


@pytest.fixture
def automatic_web_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "conversation_gate_web_default_enabled", True)


@pytest.fixture
async def unconfigured_company(db: AsyncSession) -> None:
    """Use a tenant without a saved preference, even after a module seeded memberships."""
    from app.models.organization import Tenant
    from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY
    from tests.authz.unit_scope_fixture import TEST_TENANT_ID, ensure_unit_scope

    await ensure_unit_scope(db, await override_get_current_user())
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {
        key: value
        for key, value in tenant.settings.items()
        if key not in {SETTINGS_KEY, WEB_PUBLISHED_KEY}
    }
    await db.commit()


@pytest.fixture
def new_company(monkeypatch: pytest.MonkeyPatch) -> None:
    """Create the unit company with the settings sign-up gives, input inspection included."""
    from app.conversation_gate.policy import new_company_gate_settings
    from tests.authz import unit_scope_fixture

    monkeypatch.setattr(unit_scope_fixture, "legacy_chat_settings", new_company_gate_settings)


@pytest.fixture(params=["inspection_off", "new_company"])
def each_company(request: pytest.FixtureRequest) -> None:
    """Run the test in a company that opted out of input inspection and in a new one."""
    if request.param == "new_company":
        request.getfixturevalue("new_company")


@pytest.fixture(autouse=True)
def _stub_llm_credential_resolution(monkeypatch):
    """Bypass the per-user credential gate in chat/trigger tests.

    Production policy (ADR-016 §4.2): agent chat raises 422
    ``llm_credential_required`` when the owner hasn't registered an LLM key.
    Tests focus on routing/streaming/checkpoint logic and don't set up
    real credentials, so substitute a deterministic dummy key. Tests that
    exercise the resolver directly should override this fixture locally
    (``monkeypatch.undo()`` or per-test re-patch).
    """

    async def _fake_resolve(_db, _agent, _access):
        return "test-api-key"

    monkeypatch.setattr(
        "app.services.conversation_stream_service.resolve_llm_api_key_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "app.agent_runtime.trigger_executor.resolve_llm_api_key_for_agent",
        _fake_resolve,
    )
    monkeypatch.setattr(
        "app.services.agent_invocation_service.resolve_llm_api_key_for_agent",
        _fake_resolve,
    )


@pytest.fixture(autouse=True)
def _clear_event_broker_registry():
    """W3-out M2 — module-level ``event_broker.registry`` is process-local and
    persists across tests. Without this fixture, any test that creates a
    broker (test_chat_integration, test_conversations_router, etc.) leaks
    state to the next test, causing random-order failures.
    """
    from app.agent_runtime import event_broker

    event_broker.registry._clear()
    yield
    event_broker.registry._clear()


@pytest.fixture(autouse=True)
def _patch_conversation_run_worker_session(monkeypatch):
    """Detached chat run workers must use the same database as router tests."""

    monkeypatch.setattr("app.services.conversation_run_worker.async_session", TestSession)
    monkeypatch.setattr("app.chat_recovery.fence.async_session", TestSession)
    monkeypatch.setattr("app.approvals.recording.async_session", TestSession)
    monkeypatch.setattr("app.approvals.inbox.async_session", TestSession)
    monkeypatch.setattr("app.approvals.triggers.async_session", TestSession)
    monkeypatch.setattr("app.conversation_runs.triggers.async_session", TestSession)
    monkeypatch.setattr("app.agent_api.run_jobs.async_session", TestSession)
    monkeypatch.setattr("app.async_tasks.service.async_session", TestSession)
    monkeypatch.setattr("app.async_tasks.results.async_session", TestSession)
    monkeypatch.setattr("app.async_tasks.slots.async_session", TestSession)
    monkeypatch.setattr("app.services.chat.attachment_inputs.async_session", TestSession)
    monkeypatch.setattr("app.conversation_messages.service.async_session", TestSession)
    monkeypatch.setattr("app.conversation_messages.tools.async_session", TestSession)
    monkeypatch.setattr("app.async_tasks.tools.async_session", TestSession)
    monkeypatch.setattr("app.approvals.emergency.async_session", TestSession)
    monkeypatch.setattr("app.approvals.api_runs.async_session", TestSession)
    monkeypatch.setattr("app.workflows.tool_waits.async_session", TestSession)
    monkeypatch.setattr("app.services.agent_execution_runtime.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_run_queue_worker.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr("app.services.skill_builder_finalize.async_session", TestSession)
    monkeypatch.setattr("app.credentials.oauth_refresh.async_session", TestSession)
    monkeypatch.setattr("app.services.tool_connection_wait_worker.async_session", TestSession)
    monkeypatch.setattr("app.scheduler_tool_connection_waits.async_session", TestSession)
    monkeypatch.setattr("app.services.tool_connection_wait_cleanup.async_session", TestSession)
    monkeypatch.setattr("app.services.tool_connection_wait_open.async_session", TestSession)
    from app.database import platform_session
    from app.guardrails import model_settings
    from app.llm_gateway import health, registry, reserved

    monkeypatch.setattr(
        health,
        "platform_session",
        lambda reason, *, maker=None: platform_session(reason, maker=maker or TestSession),
    )
    monkeypatch.setattr(
        model_settings,
        "platform_session",
        lambda reason: platform_session(reason, maker=TestSession),
    )
    from app.agent_runtime import chat_steer_middleware
    from app.conversation_gate import observations as gate_observations
    from app.database import tenant_session
    from app.guardrails import events as guardrail_events
    from app.guardrails import pseudonyms as guardrail_pseudonyms
    from app.mcp import decisions as mcp_decisions
    from app.routers import jobs as jobs_router
    from app.services import conversation_run_steer_events

    for module in (
        registry,
        reserved,
        guardrail_events,
        gate_observations,
        guardrail_pseudonyms,
        jobs_router,
        mcp_decisions,
        chat_steer_middleware,
        conversation_run_steer_events,
    ):
        monkeypatch.setattr(
            module, "tenant_session", lambda ctx: tenant_session(ctx, maker=TestSession)
        )
    model_settings.invalidate()
    from app.agent_runtime.runtime import memory_context as runtime_memory_context
    from app.services import memory_embedder

    monkeypatch.setattr(memory_embedder, "async_session", TestSession)

    monkeypatch.setattr(
        runtime_memory_context,
        "recall_session",
        lambda context: tenant_session(context, maker=TestSession),
    )


async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSession() as session:
        yield session


async def override_get_current_user() -> CurrentUser:
    return CurrentUser(
        id=TEST_USER_ID,
        email="test@test.com",
        name="Test User",
        is_super_user=True,
    )


async def _bypass_verify_csrf() -> None:
    """Test-only CSRF bypass.

    The S3 multi-user work added ``verify_csrf`` to mutating routes — the
    legacy ``client`` fixture didn't carry the cookie/header pair, so
    every legacy test would 403. We override the dependency to a no-op
    here so existing assertions keep their original semantics. New
    cookie-flow tests should use the unmodified app via ``raw_client``
    (see below) to exercise the real CSRF + JWT path.
    """

    return


async def override_get_org_context(
    user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> OrgContext:
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    return await ensure_unit_scope(db, user)


@pytest.fixture
def test_app() -> FastAPI:
    app = SharedApp()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_get_current_user
    app.dependency_overrides[get_current_user_optional] = override_get_current_user
    app.dependency_overrides[verify_csrf] = _bypass_verify_csrf
    app.dependency_overrides[get_org_context] = override_get_org_context
    return app


@pytest.fixture
def raw_test_app() -> FastAPI:
    """App without auth/CSRF overrides — exercises real cookie + JWT flow."""

    app = SharedApp()
    app.dependency_overrides[get_db] = override_get_db
    return app


@pytest.fixture
def _client_audit_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Denial audits open their own session outside the client's get_db override."""
    monkeypatch.setattr("app.services.audit_service.async_session", TestSession)


@pytest.fixture
async def client(
    test_app: FastAPI, _client_audit_session: None
) -> AsyncGenerator[AsyncClient, None]:
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def raw_client(
    raw_test_app: FastAPI, _client_audit_session: None
) -> AsyncGenerator[AsyncClient, None]:
    """App without auth/CSRF overrides — exercises real cookie + JWT flow.

    Used by /api/auth tests and the multi-user isolation matrix.
    """

    from tests.authz.registration_fixture import seed_registration_default

    async with TestSession() as db:
        await seed_registration_default(db)
    transport = ASGITransport(app=raw_test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSession() as session:
        yield session


def make_user(db: AsyncSession, *, email: str | None = None, **kwargs):
    """Persist a minimal active ``User`` and flush. Returns the row."""

    from app.models.user import User

    user = User(
        id=uuid.uuid4(),
        email=email or f"u-{uuid.uuid4().hex[:8]}@test.com",
        name=kwargs.pop("name", "U"),
        hashed_password=kwargs.pop("hashed_password", "h"),
        is_active=kwargs.pop("is_active", True),
        is_super_user=kwargs.pop("is_super_user", False),
        **kwargs,
    )
    db.add(user)

    async def _flush_and_return():
        await db.flush()
        return user

    return _flush_and_return()


def make_refresh_token(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    expires_at=None,
    revoked: bool = False,
):
    """Persist a minimal ``RefreshToken`` row and flush. Returns the row.

    Defaults to a 14-day-future ``expires_at`` matching pre-existing test
    fixtures. Tests for GC pass an explicit (often backdated) value.
    """

    from datetime import UTC, datetime, timedelta

    from app.models.refresh_token import RefreshToken

    row = RefreshToken(
        id=uuid.uuid4(),
        user_id=user_id,
        token_hash=uuid.uuid4().hex * 2,
        issued_at=datetime.now(UTC),
        expires_at=expires_at or datetime.now(UTC) + timedelta(days=14),
        revoked_at=datetime.now(UTC) if revoked else None,
    )
    db.add(row)

    async def _flush_and_return():
        await db.flush()
        return row

    return _flush_and_return()


def make_model(
    db: AsyncSession,
    *,
    provider: str = "openai",
    model_name: str = "gpt-4o",
    display_name: str = "GPT-4o",
    **kwargs,
):
    """Persist a minimal ``Model`` row and flush. Returns the row."""

    from app.models.model import Model

    model = Model(
        provider=provider,
        model_name=model_name,
        display_name=display_name,
        **kwargs,
    )
    db.add(model)

    async def _flush_and_return():
        await db.flush()
        return model

    return _flush_and_return()


def make_agent(
    db: AsyncSession,
    *,
    user_id: uuid.UUID = TEST_USER_ID,
    model_id: uuid.UUID | None = None,
    name: str = "Test Agent",
    system_prompt: str = "You are helpful.",
    **kwargs,
):
    """Persist a minimal ``Agent`` row and flush. Returns the row."""

    from app.models.agent import Agent
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID

    kwargs.setdefault("org_id", TEST_ORG_ID)
    kwargs.setdefault("tenant_id", TEST_TENANT_ID)

    agent = Agent(
        user_id=user_id,
        name=name,
        system_prompt=system_prompt,
        model_id=model_id,
        **kwargs,
    )
    db.add(agent)

    async def _flush_and_return():
        await db.flush()
        return agent

    return _flush_and_return()


async def seed_agent(
    db: AsyncSession,
    *,
    user_id: uuid.UUID = TEST_USER_ID,
    name: str = "Test Agent",
    system_prompt: str = "You are helpful.",
    **agent_kwargs,
):
    """Seed the User(get-or-create) + Model + Agent trio most router tests need.

    Returns ``(user, model, agent)``. For ``TEST_USER_ID`` the user row mirrors
    the ``override_get_current_user`` identity (``test@test.com``) so email
    assertions stay consistent.
    """

    from app.models.user import User

    user = await db.get(User, user_id)
    if user is None:
        if user_id == TEST_USER_ID:
            email, user_name = "test@test.com", "Test User"
        else:
            email, user_name = f"u-{uuid.uuid4().hex[:8]}@test.com", "Test User"
        user = User(id=user_id, email=email, name=user_name)
        db.add(user)
    from tests.authz.unit_scope_fixture import ensure_unit_scope

    await ensure_unit_scope(
        db,
        CurrentUser(id=user.id, email=user.email, name=user.name, is_super_user=user.is_super_user),
    )
    model = await make_model(db)
    agent = await make_agent(
        db,
        user_id=user_id,
        model_id=model.id,
        name=name,
        system_prompt=system_prompt,
        **agent_kwargs,
    )
    return user, model, agent


class AuthSession:
    """Cookie/CSRF bundle returned by ``register_session``."""

    def __init__(self, csrf: str, cookies: dict[str, str], body: dict):
        self.csrf = csrf
        self.cookies = cookies
        self.body = body

    def headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf}

    def apply(self, client) -> None:
        """Replace the client's cookies with this session's. Idempotent."""

        client.cookies.clear()
        for k, v in self.cookies.items():
            client.cookies.set(k, v)


async def register_session(
    client,
    *,
    email: str,
    password: str = "correct horse",
    name: str | None = None,
    display_name: str | None = None,
    super_first: bool = False,
    user_agent: str | None = None,
    clear_cookies: bool = False,
) -> AuthSession:
    """Register a fresh user via ``POST /api/auth/register`` (raw_client flow).

    ``super_first=True`` lets the first registered user become admin
    (``allow_first_user_as_admin``); the setting is restored afterwards.
    ``clear_cookies=True`` drops the cookies register set on the client so
    the next request starts clean (login-flow tests).
    """

    payload: dict[str, str] = {"email": email, "password": password}
    if name is not None:
        payload["name"] = name
    if display_name is not None:
        payload["display_name"] = display_name
    headers = {"user-agent": user_agent} if user_agent else None

    saved = settings.allow_first_user_as_admin
    settings.allow_first_user_as_admin = super_first
    try:
        resp = await client.post("/api/auth/register", json=payload, headers=headers)
    finally:
        settings.allow_first_user_as_admin = saved
    assert resp.status_code == 201, resp.text

    body = resp.json()
    cookies = {
        cookie_name: resp.cookies[cookie_name]
        for cookie_name in (
            settings.cookie_name_access,
            settings.cookie_name_refresh,
            settings.cookie_name_csrf,
        )
        if cookie_name in resp.cookies
    }
    if clear_cookies:
        client.cookies.clear()
    return AuthSession(csrf=body["csrf_token"], cookies=cookies, body=body)


@pytest.fixture
def quoted_team_budget(monkeypatch):
    from decimal import Decimal

    from app.config import settings

    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100"))


@pytest.fixture
def enable_team_messaging(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "team_messaging_enabled", True)


@pytest.fixture
async def legacy_skill_policy(request: pytest.FixtureRequest) -> bool:
    """Seed explicit opt-out only for tests exercising pre-inspection APIs."""
    from tests.authz.unit_scope_fixture import ensure_unit_tenant

    if not getattr(request, "param", True):
        return False
    async with TestSession() as session:
        tenant = await ensure_unit_tenant(session)
        assert "skill_intake" not in (tenant.settings or {})
        tenant.settings = {
            **(tenant.settings or {}),
            "skill_intake": {"mode": "off", "evaluation_enabled": False},
        }
        await session.commit()
    return True


@pytest.fixture
def share_saver(monkeypatch: pytest.MonkeyPatch) -> InMemorySaver:
    """A share link pins a saved state, and the app of a unit test has nowhere to save one."""
    from app.agent_runtime import checkpointer

    saver = InMemorySaver()
    monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: saver)
    return saver
