"""Live A3 tool calls under PostgreSQL RLS, including changes after the tools were bound."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from openfga_sdk.client import OpenFgaClient
from openfga_sdk.models.create_store_request import CreateStoreRequest
from pydantic import SecretStr
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.authz import conversation_agent_checks
from app.authz.client import FgaClient, RelationTuple, open_client, sdk_configuration
from app.authz.config import AuthzSettings
from app.authz.model_document import sdk_model
from app.authz.org_context import OrgContext
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_reference.queries import ReferenceScope
from app.conversation_reference.tools import build_reference_tools
from app.database import ShieldedAsyncSession, tenant_session
from app.feature_settings import CHAT_PAST_CONVERSATIONS
from app.guardrails.history import REFUSED_INPUTS
from app.models import Agent, Conversation, ConversationRun, Model, Organization, User
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.organization import OrganizationMember, Tenant, TenantMember
from app.services.artifact_storage import artifact_object_key
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.openfga_fixture import openfga_url as openfga_url

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as lab:
        yield lab


@dataclass(frozen=True)
class Room:
    id: UUID
    file: UUID
    version: UUID
    label: str


def _org(db: Connection, tenant: UUID) -> UUID:
    org = uuid4()
    db.execute(sa.insert(Organization).values(id=org, tenant_id=tenant, slug=org.hex, name="Org"))
    return org


def _agent(db: Connection, ctx: OrgContext, model: UUID) -> UUID:
    agent = uuid4()
    db.execute(
        sa.insert(Agent).values(
            id=agent,
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            name="Agent",
            runtime_name=agent.hex,
            model_id=model,
            system_prompt="Test",
        )
    )
    return agent


def _room(
    db: Connection, scope: ReferenceScope, label: str, storage: Path, *, source: str = "ui"
) -> Room:
    room = Room(uuid4(), uuid4(), uuid4(), label)
    actor = {
        "org_id": scope.context.org_id,
        "tenant_id": scope.context.tenant_id,
        "user_id": scope.context.user_id,
        "agent_id": scope.agent_id,
    }
    db.execute(
        sa.insert(Conversation).values(
            id=room.id,
            **actor,
            title=label,
            source=source,
            last_activity_at=datetime.now(UTC),
            agent_name_snapshot="Agent",
        )
    )
    name = f"{label}.html"
    data = f"<main>{label}</main>".encode()
    digest = sha256(data).hexdigest()
    key = artifact_object_key(
        conversation_id=room.id,
        artifact_id=room.file,
        version_number=1,
        display_name=name,
        tenant_id=scope.context.tenant_id,
    )
    path = storage / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    db.execute(
        sa.insert(ConversationArtifact).values(
            id=room.file,
            conversation_id=room.id,
            **actor,
            logical_path=name,
            display_name=name,
            assistant_msg_id="model",
            mime_type="text/html",
            size_bytes=len(data),
            sha256=digest,
            current_version_id=room.version,
        )
    )
    db.execute(
        sa.insert(ArtifactVersion).values(
            id=room.version,
            artifact_id=room.file,
            object_key=key,
            version_number=1,
            original_filename=name,
            size_bytes=len(data),
            sha256=digest,
        )
    )
    return room


@asynccontextmanager
async def _live_agent_permission(
    url: str,
    scope: ReferenceScope,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[FgaClient, RelationTuple]]:
    config = AuthzSettings(
        authz_mode="enforce",
        authz_enforce_types="agent",
        openfga_api_url=url,
        openfga_api_token=SecretStr("p0-sdk-local-dummy"),
        openfga_timeout_ms=5000,
    )
    async with OpenFgaClient(sdk_configuration(config)) as sdk:
        store = await sdk.create_store(CreateStoreRequest(name="a3-reference"))
        sdk.set_store_id(store.id)
        config.openfga_store_id = store.id
        try:
            config.openfga_model_id = (
                await sdk.write_authorization_model(sdk_model())
            ).authorization_model_id
            u, org, tenant = (
                f"user:{scope.context.user_id}",
                f"organization:{scope.context.org_id}",
                f"tenant:{scope.context.tenant_id}",
            )
            agent = f"agent:{scope.agent_id}"
            owner = RelationTuple(user=u, relation="owner", object=agent)
            async with open_client(config) as fga:
                await fga.write(
                    [
                        RelationTuple(user=tenant, relation="tenant", object=org),
                        RelationTuple(user=u, relation="member", object=tenant),
                        RelationTuple(user=u, relation="member", object=org),
                        RelationTuple(user=org, relation="org", object=agent),
                        owner,
                    ]
                )
                authz = AuthzService.from_settings(fga, config)
                monkeypatch.setattr(conversation_agent_checks, "runtime_authz", lambda: authz)
                # Seed the outer run's memo as a chat request would before giving out tools.
                with fresh_run_decision_scope():
                    await conversation_agent_checks.require_agent_run(scope.context, scope.agent_id)
                    yield fga, owner
        finally:
            await sdk.delete_store()


async def test_only_the_live_runner_can_use_its_earlier_rooms_and_versions(
    lab: RlsLab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, openfga_url: str
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path))
    with lab.admin.begin() as db:
        model, owner, stranger = uuid4(), uuid4(), uuid4()
        for user in (owner, stranger):
            db.execute(sa.insert(User).values(id=user, email=f"{user}@example.test", name="User"))
        db.execute(
            sa.insert(Model).values(
                id=model, provider="test", model_name="test", display_name="Test"
            )
        )
        ctx = OrgContext(_org(db, lab.tenant_a), lab.tenant_a, owner)
        scope = ReferenceScope(ctx, _agent(db, ctx, model), uuid4())
        member = {"tenant_id": ctx.tenant_id, "user_id": ctx.user_id}
        db.execute(sa.insert(TenantMember).values(**member))
        db.execute(sa.insert(OrganizationMember).values(**member, org_id=ctx.org_id))
        db.execute(
            sa.update(Tenant)
            .where(Tenant.id == ctx.tenant_id)
            .values(
                settings={"features": {CHAT_PAST_CONVERSATIONS: True}},
            )
        )
        current = _room(db, scope, "current", tmp_path)
        scope = replace(scope, conversation_id=current.id)
        own = _room(db, scope, "ordinary", tmp_path)
        other_org = replace(ctx, org_id=_org(db, ctx.tenant_id))
        foreign = OrgContext(_org(db, lab.tenant_b), lab.tenant_b, owner)
        hidden = [
            current,
            _room(db, scope, "side", tmp_path, source="side_chat"),
            _room(db, scope, "job", tmp_path, source="independent_job"),
            _room(db, replace(scope, context=replace(ctx, user_id=stranger)), "user", tmp_path),
            _room(db, replace(scope, context=other_org), "org", tmp_path),
            _room(
                db,
                replace(scope, context=foreign, agent_id=_agent(db, foreign, model)),
                "tenant",
                tmp_path,
            ),
            _room(db, replace(scope, agent_id=_agent(db, ctx, model)), "agent", tmp_path),
        ]
    engine = create_async_engine(async_url(lab.app_url))
    factory = async_sessionmaker(engine, class_=ShieldedAsyncSession, expire_on_commit=False)
    tools = {tool.name: tool for tool in build_reference_tools(scope, session_factory=factory)}
    try:
        async with tenant_session(ctx, maker=factory) as db:
            bypass, superuser = (
                await db.execute(
                    sa.text(
                        "SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()
            assert (bypass, superuser) == (False, False)
            assert await db.scalar(sa.text("SELECT row_security_active('conversations')"))
        # Every count, path and label has the same scope as direct reads.
        titles = await tools["search_conversations"].ainvoke({})
        files = await tools["list_artifacts"].ainvoke({})
        assert titles.count("\n- ") == files.count("\n- ") == 1
        assert own.label in titles and str(own.id) in titles
        assert "ordinary.html" in files and str(own.file) in files
        assert "<main>ordinary</main>" in await tools["read_artifact"].ainvoke(
            {"artifact_id": str(own.file)}
        )
        missing = await tools["read_artifact"].ainvoke({"artifact_id": str(uuid4())})
        for other in hidden:
            assert (
                await tools["search_conversations"].ainvoke({"query": other.label})
                == "찾은 항목 없음"
            )
            assert (
                await tools["list_artifacts"].ainvoke({"conversation_id": str(other.id)})
                == "찾은 항목 없음"
            )
            assert (
                await tools["read_conversation"].ainvoke({"conversation_id": str(other.id)})
                == missing
            )
            assert await tools["read_artifact"].ainvoke({"artifact_id": str(other.file)}) == missing
        with monkeypatch.context() as patch:
            async with _live_agent_permission(openfga_url, scope, patch) as (fga, owner_grant):
                assert own.label in await tools["search_conversations"].ainvoke({})
                await fga.delete([owner_grant])
                assert await tools["search_conversations"].ainvoke({}) == missing
                assert (
                    await tools["read_artifact"].ainvoke({"artifact_id": str(own.file)}) == missing
                )
        with lab.admin.begin() as db:
            db.execute(
                sa.update(ConversationArtifact)
                .where(ConversationArtifact.id == own.file)
                .values(current_version_id=hidden[-1].version)
            )
        assert await tools["list_artifacts"].ainvoke({}) == "찾은 항목 없음"
        assert await tools["read_artifact"].ainvoke({"artifact_id": str(own.file)}) == missing
        with lab.admin.begin() as db:
            db.execute(
                sa.update(User)
                .where(User.id == owner)
                .values(preferences={CHAT_PAST_CONVERSATIONS: False})
            )
        assert await tools["search_conversations"].ainvoke({}) == missing
        with lab.admin.begin() as db:
            db.execute(sa.update(User).where(User.id == owner).values(preferences={}))
        assert own.label in await tools["search_conversations"].ainvoke({})
        # The actual checkpointer and its app-role gate cooperate on a mixed history.
        with lab.admin.begin() as db:
            db.execute(
                sa.insert(ConversationRun).values(
                    user_id=owner,
                    org_id=ctx.org_id,
                    tenant_id=ctx.tenant_id,
                    conversation_id=own.id,
                    agent_id=scope.agent_id,
                    source="chat",
                    status="completed",
                    is_active=False,
                    error_code="model_refused",
                )
            )
        conninfo = lab.admin_url.set(drivername="postgresql").render_as_string(hide_password=False)
        async with AsyncPostgresSaver.from_conn_string(conninfo) as saver:
            await saver.setup()
            cp = empty_checkpoint()
            cp["channel_values"] = {
                "messages": [
                    HumanMessage(content="earlier accepted question", id="good"),
                    HumanMessage(content="refused fixture", id="private"),
                    AIMessage(
                        content="refusal notice", response_metadata={REFUSED_INPUTS: ["private"]}
                    ),
                ]
            }
            cp["channel_versions"] = {"messages": "1"}
            await saver.aput(
                {"configurable": {"thread_id": str(own.id), "checkpoint_ns": ""}},
                cp,
                {"source": "loop", "step": 1},
                {"messages": "1"},
            )
            monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
            read = await tools["read_conversation"].ainvoke({"conversation_id": str(own.id)})
            assert "earlier accepted question" in read and "refused fixture" not in read
            assert own.label not in read and own.label not in await tools[
                "search_conversations"
            ].ainvoke({})
            assert (
                await tools["search_conversations"].ainvoke({"query": own.label})
                == "찾은 항목 없음"
            )
        with lab.admin.begin() as db:
            db.execute(
                sa.update(OrganizationMember)
                .where(OrganizationMember.org_id == ctx.org_id, OrganizationMember.user_id == owner)
                .values(status="removed")
            )
        for name, args in (
            ("search_conversations", {}),
            ("list_artifacts", {}),
            ("read_conversation", {"conversation_id": str(own.id)}),
            ("read_artifact", {"artifact_id": str(own.file)}),
        ):
            assert await tools[name].ainvoke(args) == missing
    finally:
        await engine.dispose()
