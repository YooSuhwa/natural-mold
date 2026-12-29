import csv
import re
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import StringIO
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.identity import AGENT_IDENTITY_FIXED
from app.authz.agent_register_scope import (
    Selection,
    expired_key,
    local_selections,
    mcp_caller_available,
    provider_selections,
)
from app.authz.company_catalog import MODEL_ORGS_KEY, Designations, designations, model_scope
from app.authz.registration_state import registered
from app.guardrails.policy import tool_risk_from_settings
from app.guardrails.tool_risk import ToolRiskPolicy
from app.mcp.apps import normalize_tool_ui_meta, tool_allows_visibility
from app.mcp.review import is_usable
from app.models.agent import Agent
from app.models.agent_workflow import AgentWorkflowLink
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.model import Model
from app.models.organization import Tenant
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.models.workflow import Workflow
from app.services.model_service import model_version
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require_tenant_permission
from app.tool_gateway.provider_catalog import ProviderEntry, catalog_tools
from app.tools.keys import ToolRef
from app.tools.risk import risk_from_tool_config
from app.tools.tiers import builtin_tier, mcp_level, mcp_tier, skill_tier, tool_tier, visible
from app.workflows.chat_tool import tool_name

_HEADER = (
    "에이전트 ID",
    "에이전트 이름",
    "조직 ID",
    "소유자 ID",
    "연결 계정",
    "권한",
    "최고 위험 등급",
    "마지막 실행 (UTC)",
    "모델 (출처·버전)",
    "도구 (출처·버전·등급)",
    "스킬 (출처·버전)",
)
_BATCH = 128
_FORMULA_START = re.compile(r"(^|;|\r\n?|\n)(?=(?:[^\S\r\n]|\")*[=+\-@＝＋－＠])")


def _cell(text: str) -> str:
    """Keep a formula from starting here or where a spreadsheet may split the text."""
    return _FORMULA_START.sub(r"\1'", text)


def _lines(values: Iterable[str]) -> str:
    return "\n".join(sorted(values))


def _ids(values: object) -> Iterable[UUID]:
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str):
                try:
                    yield UUID(value)
                except ValueError:
                    continue


_SELECTION = {
    Selection.CHOOSE: "계정 선택 필요",
    Selection.EXPIRED: "키 만료",
    Selection.SIGN_IN: "재로그인 필요",
    Selection.ACTIVE: "기본 계정 · 실행 시 고정",
}


def _pin(pinned: bool) -> str:
    return "항상 표시" if pinned else "고정 안 함"


@dataclass(frozen=True, slots=True)
class _Attachment:
    source: str
    tier: int
    name: str
    kind: str
    key: UUID
    mode: str
    credential: UUID | None
    account_type: str | None


@dataclass(slots=True)
class _Entry:
    agent_id: UUID
    name: str
    org_id: UUID
    owner_id: UUID
    identity: str
    model_ids: list[UUID]
    model_key: UUID | None
    models: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    attached: list[_Attachment] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    accounts: set[str] = field(default_factory=set)
    linked: set[tuple[str, UUID]] = field(default_factory=set)
    risk: int = 0
    last_run: str = ""

    def shared(self, resource: str, key: UUID | None) -> None:
        if key is not None:
            self.linked.add((resource, key))

    def add_tool(self, source: str, tier: int) -> None:
        self.tools.append(f"{source} · {tier}등급")
        self.risk = max(tier, self.risk)

    def connect(self, resource: str, state: Selection, *, external: bool = False) -> None:
        if self.identity == AGENT_IDENTITY_FIXED:
            actor = "소유자 본인 대화" if external else "에이전트 소유자"
        else:
            actor = "호출자별 일반 대화" if external else "호출자별"
        self.accounts.add(f"{resource} · 사용자별 연결 · {actor} · {_SELECTION[state]}")

    def fields(self) -> tuple[str, ...]:
        return (
            str(self.agent_id),
            self.name,
            str(self.org_id),
            str(self.owner_id),
            _lines(self.accounts),
            _lines(self.permissions),
            str(self.risk),
            self.last_run,
            "\n".join(self.models),
            _lines(self.tools),
            _lines(self.skills),
        )


type _Entries = dict[UUID, _Entry]


async def _models(
    db: AsyncSession, tenant: UUID, batch: _Entries, designated: Designations
) -> None:
    ids = {model_id for entry in batch.values() for model_id in entry.model_ids}
    models = await db.scalars(select(Model).where(Model.id.in_(ids), model_scope(tenant)))
    catalog = {
        model.id: (model, model_version(model, designated.get(model.id))) for model in models
    }
    for entry in batch.values():
        for index, model_id in enumerate(entry.model_ids):
            record = catalog.get(model_id)
            if record is None:
                continue
            model, version = record
            purpose = "기본" if index == 0 else "예비"
            source = f"{model.provider} ({model.source})" if model.source else model.provider
            origin = "플랫폼" if model.tenant_id is None else "회사"
            entry.models.append(
                f"{purpose} · {origin} · {source} · {model.model_name} · {model.id}"
                f" · 버전 {version}"
            )
            assigned = entry.model_key if index == 0 else None
            selection = "에이전트 지정" if assigned else "모델 기본"
            entry.shared(
                f"{purpose} 모델 · {model.model_name} · {selection}",
                assigned or model.default_credential_id,
            )


async def _tools(
    db: AsyncSession, tenant: UUID, batch: _Entries, policy: ToolRiskPolicy | None
) -> None:
    tools = await db.execute(
        select(AgentToolLink.agent_id, AgentToolLink.pinned, Tool)
        .select_from(AgentToolLink)
        .join(Tool, Tool.id == AgentToolLink.tool_id)
        .options(
            load_only(
                Tool.id,
                Tool.definition_key,
                Tool.name,
                Tool.registration_state,
                Tool.description,
                Tool.parameters,
                Tool.credential_mode,
                Tool.credential_id,
                Tool.credential_definition_key,
                Tool.org_id,
                Tool.is_system,
                Tool.risk_tier,
                Tool.risk_tier_fingerprint,
                raiseload=True,
            )
        )
        .where(
            AgentToolLink.agent_id.in_(batch),
            AgentToolLink.link_status == "active",
            visible(Tool, tenant),
            Tool.enabled.is_(True),
        )
    )
    for agent_id, pinned, tool in tools:
        if not registered(tool) or tool.org_id not in (None, batch[agent_id].org_id):
            continue
        tier = tool_tier(tool)
        key = (
            tool.definition_key if tool.definition_key.startswith("builtin:") else f"tool:{tool.id}"
        )
        ref = ToolRef(key, tool.name, **tier.config())
        level = risk_from_tool_config({"definition_key": tool.definition_key}).risk_level
        if policy and policy.blocks(ref, level):
            continue
        origin = "플랫폼" if tool.is_system else "회사"
        source = (
            f"{tool.name} · {origin} · {tool.definition_key} · {ref.key} · {_pin(pinned)}"
            f" · {tier.tool_fingerprint}"
        )
        batch[agent_id].attached.append(
            _Attachment(
                source,
                tier.effective_tier,
                f"{tool.name} · {ref.key}",
                "tool",
                tool.id,
                tool.credential_mode,
                tool.credential_id,
                tool.credential_definition_key,
            )
        )


async def _mcps(
    db: AsyncSession, tenant: UUID, batch: _Entries, policy: ToolRiskPolicy | None
) -> None:
    mcps = await db.execute(
        select(AgentMcpToolLink.agent_id, AgentMcpToolLink.pinned, McpTool, McpServer)
        .select_from(AgentMcpToolLink)
        .join(Agent, Agent.id == AgentMcpToolLink.agent_id)
        .join(McpTool, McpTool.id == AgentMcpToolLink.mcp_tool_id)
        .join(McpServer, McpServer.id == McpTool.server_id)
        .options(
            load_only(
                McpTool.name,
                McpTool.enabled,
                McpTool.review_state,
                McpTool.description,
                McpTool.input_schema,
                McpTool.metadata_json,
                McpTool.annotations_json,
                McpTool.risk_tier,
                McpTool.risk_tier_fingerprint,
                McpTool.approved_fingerprint,
                McpTool.pending_fingerprint,
                raiseload=True,
            ),
            load_only(
                McpServer.name,
                McpServer.registration_state,
                McpServer.registration_fingerprint,
                McpServer.command,
                McpServer.args,
                McpServer.headers,
                McpServer.env_vars,
                McpServer.url,
                McpServer.transport,
                McpServer.credential_mode,
                McpServer.credential_id,
                McpServer.credential_definition_key,
                McpServer.org_id,
                McpServer.is_system,
                raiseload=True,
            ),
        )
        .where(
            AgentMcpToolLink.agent_id.in_(batch),
            AgentMcpToolLink.link_status == "active",
            visible(McpServer, tenant),
            mcp_caller_available(),
        )
    )
    for agent_id, pinned, mcp, server in mcps:
        if (
            not is_usable(mcp)
            or not registered(server)
            or server.org_id not in (None, batch[agent_id].org_id)
        ):
            continue
        meta = normalize_tool_ui_meta(mcp.metadata_json)
        if meta is not None and not tool_allows_visibility(meta, "model"):
            continue
        tier = mcp_tier(mcp, server)
        ref = ToolRef(f"mcp:{mcp.id}", mcp.name, f"mcp_server:{server.id}", **tier.config())
        if policy and policy.blocks(ref, mcp_level(mcp, server)):
            continue
        approved = f" · 승인 {mcp.approved_fingerprint}" if mcp.approved_fingerprint else ""
        name = f"{mcp.name} · MCP {server.name} · {ref.key}"
        source = f"{name} · {_pin(pinned)}{approved} · {tier.tool_fingerprint}"
        batch[agent_id].attached.append(
            _Attachment(
                source,
                tier.effective_tier,
                name,
                "mcp_server",
                server.id,
                server.credential_mode,
                server.credential_id,
                server.credential_definition_key,
            )
        )


async def _providers(
    db: AsyncSession, tenant: UUID, batch: _Entries, providers: list[ProviderEntry]
) -> None:
    states = await provider_selections(db, tenant, batch, {item.service for item in providers})
    for item in providers:
        tier = item.info
        for entry in batch.values():
            state = states.get((entry.agent_id, item.service, item.definition))
            if state is None:
                continue
            entry.connect(f"{item.source} · {item.key}", state, external=True)
            if state == Selection.ACTIVE:
                entry.add_tool(
                    f"{item.action.name} · {item.source} · {item.key}"
                    f" · 일반 대화 · 고정 안 함 · {tier.tool_fingerprint}",
                    tier.effective_tier,
                )


async def _workflows(db: AsyncSession, tenant: UUID, batch: _Entries) -> None:
    workflows = await db.execute(
        select(
            AgentWorkflowLink.agent_id, Workflow.id, Workflow.name, Workflow.published_version_no
        )
        .join(Workflow, Workflow.id == AgentWorkflowLink.workflow_id)
        .where(
            AgentWorkflowLink.agent_id.in_(batch),
            AgentWorkflowLink.link_status == "active",
            Workflow.tenant_id == tenant,
            Workflow.archived_at.is_(None),
            Workflow.published_version_no.is_not(None),
        )
    )
    for workflow in workflows:
        batch[workflow.agent_id].add_tool(
            f"{workflow.name} · 워크플로 · v{workflow.published_version_no}",
            builtin_tier(tool_name(workflow.id)).effective_tier,
        )


async def _skills(db: AsyncSession, tenant: UUID, batch: _Entries) -> None:
    skills = await db.execute(
        select(AgentSkillLink.agent_id, AgentSkillLink.config, Skill)
        .select_from(AgentSkillLink)
        .join(Skill, Skill.id == AgentSkillLink.skill_id)
        .options(
            load_only(
                Skill.id,
                Skill.tenant_id,
                Skill.name,
                Skill.slug,
                Skill.kind,
                Skill.storage_path,
                Skill.source_kind,
                Skill.origin_kind,
                Skill.version,
                Skill.current_revision_id,
                Skill.source_marketplace_version_id,
                Skill.source_commit,
                Skill.content_hash,
                raiseload=True,
            )
        )
        .where(
            AgentSkillLink.agent_id.in_(batch),
            AgentSkillLink.link_status == "active",
            visible(Skill, tenant),
        )
    )
    for agent_id, config, skill in skills:
        entry = batch[agent_id]
        tier = skill_tier(skill, verify_files=False)
        version = (
            skill.version
            or skill.current_revision_id
            or skill.source_marketplace_version_id
            or skill.source_commit
            or skill.content_hash
            or tier.tool_fingerprint
        )
        entry.skills.append(f"{skill.name} · {skill.source_kind or skill.origin_kind} · {version}")
        entry.risk = max(entry.risk, tier.effective_tier)
        bindings = config.get("credential_bindings") if isinstance(config, dict) else None
        if isinstance(bindings, dict):
            for key in _ids(list(bindings.values())):
                entry.shared(skill.name, key)


async def _accounts(db: AsyncSession, tenant: UUID, batch: _Entries) -> None:
    targets: set[UUID] = set()
    for entry in batch.values():
        for tool in entry.attached:
            if tool.mode == "per_user":
                targets.add(tool.key)
            elif tool.mode == "shared":
                entry.shared(tool.name, tool.credential)
    today = datetime.now(UTC).date()
    selections = await local_selections(db, tenant, batch, targets, today=today)
    keys = {key for entry in batch.values() for _, key in entry.linked}
    records = await db.execute(
        select(
            Credential.id,
            Credential.definition_key,
            Credential.status,
            Credential.updated_at,
            expired_key(today).label("expired"),
        ).where(Credential.tenant_id == tenant, Credential.id.in_(keys))
    )
    linked = {row.id: row for row in records}
    for entry in batch.values():
        for resource, key in entry.linked:
            credential = linked.get(key)
            if credential is not None:
                shared_status = "사용 중" if credential.status == "active" else "연결 확인 필요"
                if credential.expired:
                    shared_status = "키 만료"
                entry.accounts.add(
                    f"{resource} · 공유 연결 · {credential.definition_key} · {key}"
                    f" · {shared_status} · 버전 {credential.updated_at.isoformat()}"
                )
        for tool in entry.attached:
            ready = True
            if tool.mode == "per_user":
                state = selections.get(
                    (entry.agent_id, tool.kind, tool.key, tool.account_type or ""), Selection.CHOOSE
                )
                entry.connect(tool.name, state)
                ready = state == Selection.ACTIVE
            elif tool.mode == "shared":
                current = linked.get(tool.credential) if tool.credential else None
                ready = current is not None and current.status == "active" and not current.expired
            if ready:
                entry.add_tool(tool.source, tool.tier)
            else:
                entry.tools.append(f"연결 대기 · {tool.source}")


async def _permissions(db: AsyncSession, tenant: UUID, batch: _Entries) -> None:
    grants = await db.execute(
        select(
            ResourceGrant.resource_type,
            ResourceGrant.resource_id,
            ResourceGrant.principal_type,
            ResourceGrant.principal_id,
            ResourceGrant.relation,
        ).where(
            ResourceGrant.tenant_id == tenant,
            ResourceGrant.state == "active",
            or_(ResourceGrant.expires_at.is_(None), ResourceGrant.expires_at > datetime.now(UTC)),
            or_(
                and_(ResourceGrant.resource_type == "agent", ResourceGrant.resource_id.in_(batch)),
                and_(
                    ResourceGrant.principal_type == "agent", ResourceGrant.principal_id.in_(batch)
                ),
            ),
        )
    )
    for grant in grants:
        if grant.resource_type == "agent" and grant.resource_id in batch:
            batch[grant.resource_id].permissions.append(
                f"공유 · {grant.principal_type}:{grant.principal_id} · {grant.relation}"
            )
        if grant.principal_type == "agent" and grant.principal_id in batch:
            batch[grant.principal_id].permissions.append(
                f"위임 · {grant.resource_type}:{grant.resource_id} · {grant.relation}"
            )


async def _last_runs(db: AsyncSession, tenant: UUID, batch: _Entries) -> None:
    runs = await db.execute(
        select(ConversationRun.agent_id, func.max(ConversationRun.started_at))
        .where(ConversationRun.tenant_id == tenant, ConversationRun.agent_id.in_(batch))
        .group_by(ConversationRun.agent_id)
    )
    for agent_id, started in runs:
        if agent_id and started:
            batch[agent_id].last_run = started.replace(tzinfo=UTC).isoformat()


async def register_csv(db: AsyncSession, context: TenantContext) -> AsyncIterator[bytes]:
    require_tenant_permission(context, "can_view_tenant_audit")
    tenant = context.tenant_id
    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == tenant))
    designated = designations(settings, MODEL_ORGS_KEY)
    policy = await tool_risk_from_settings(db, tenant, settings)
    providers = [
        item
        for item in await catalog_tools(db, tenant)
        if not policy or not policy.blocks(item.ref, item.level)
    ]
    query = (
        select(
            Agent.id,
            Agent.name,
            Agent.org_id,
            Agent.user_id,
            Agent.identity_mode,
            Agent.model_id,
            Agent.model_fallback_list,
            Agent.llm_credential_id,
        )
        .where(Agent.tenant_id == tenant, Agent.archived_at.is_(None), Agent.status == "active")
        .order_by(Agent.id)
        .limit(_BATCH)
    )
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_HEADER)
    yield output.getvalue().encode("utf-8-sig")
    after: UUID | None = None
    while True:
        page = await db.execute(query if after is None else query.where(Agent.id > after))
        batch = {
            row.id: _Entry(
                row.id,
                row.name,
                row.org_id,
                row.user_id,
                row.identity_mode,
                [row.model_id, *_ids(row.model_fallback_list)],
                row.llm_credential_id,
            )
            for row in page
        }
        if not batch:
            return
        await _models(db, tenant, batch, designated)
        await _tools(db, tenant, batch, policy)
        await _mcps(db, tenant, batch, policy)
        await _providers(db, tenant, batch, providers)
        await _workflows(db, tenant, batch)
        await _skills(db, tenant, batch)
        await _accounts(db, tenant, batch)
        await _permissions(db, tenant, batch)
        await _last_runs(db, tenant, batch)
        output.seek(0)
        output.truncate()
        for entry in batch.values():
            writer.writerow(map(_cell, entry.fields()))
        yield output.getvalue().encode()
        if len(batch) < _BATCH:
            return
        after = next(reversed(batch))
