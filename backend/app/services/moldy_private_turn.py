import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import SecretStr
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    resolve_llm_api_key_for_agent,
    resolved_llm_credential_id,
)
from app.agent_runtime.gateway_cost import capture_gateway_cost
from app.agent_runtime.identity import (
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.model_provider_registry import PROVIDER_MAP
from app.approvals.emergency import refuse_run
from app.authz.agent_delegations import commit_and_apply
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.moldy_private import owned_tab
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    require_execution_prefix,
)
from app.authz.organization_execution_prefix import mark_org_writer
from app.authz.service import AuthzService
from app.conversation_gate.ingress import inspect_text
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.llm_gateway.contracts import CallSpec, Route
from app.llm_gateway.credentials import auxiliary_chat, gateway_enabled, model_route
from app.models.moldy import PrivateTextSlot
from app.observability.conversation_privacy import private_text_diagnostics
from app.schemas.moldy_private import PrivateMessage, PrivateTurn, Snapshot
from app.services.ag_ui_request_digest import ag_ui_request_digest as digest
from app.services.chat.run_agents import get_run_agent_with_tools
from app.services.followup_usage import system_model_usage
from app.services.moldy_private import inactive, policy_for, seal, snapshot, tab, text_for
from app.services.moldy_sessions import _agent_model, _models, allocate_profile, profile_for
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.tenancy.attribution import attribute_run
from app.tenancy.limits import admit_run

PROMPT = (
    "이 세션의 텍스트만 사용해 답변하세요. "
    "도구, 기억, 예약, 공유, 설치, 파일 작업은 사용할 수 없습니다. "
    "지속되는 업무는 일반 대화로 돌아가 요청하도록 안내하세요."
)


async def prepare_profile(db: AsyncSession, ctx: OrgContext, authz: AuthzService, model_id: UUID):
    if not await profile_for(db, ctx):
        mark_org_writer(db)
    await require_execution_prefix(db, ctx)
    profile = await profile_for(db, ctx, lock=True)
    if profile is None:
        profile, change = await allocate_profile(db, ctx, authz, model_id)
        await commit_and_apply(db, authz, change)
    return profile.agent_id


async def authorize(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, aid: UUID, model_id: UUID
):
    await require_agent_run(ctx, aid, authz=authz)
    await refuse_run(db, tenant_id=ctx.tenant_id, agent_id=aid)
    profile = await profile_for(db, ctx)
    if not profile or profile.agent_id != aid or await _agent_model(db, ctx, profile) != model_id:
        raise conversation_not_found()
    if not any(item.id == model_id for item in await _models(db, ctx, authz)):
        raise conversation_not_found()
    agent = await get_run_agent_with_tools(db, aid, ctx)
    if (
        not agent
        or not agent.is_moldy_managed
        or agent.runtime_policy != {"version": 1}
        or not agent.model
        or agent.model_id != model_id
        or agent.model.provider not in PROVIDER_MAP
    ):
        raise inactive()
    return agent


async def invoke(spec: CallSpec, route: Route, messages: list[BaseMessage], *, enabled: bool):
    with private_text_diagnostics():
        async with auxiliary_chat(spec, route, enabled=enabled, max_tokens=2048) as client:
            private_client = client.model_copy(
                update={"cache": False, "callbacks": None, "verbose": False}
            )
            async with asyncio.timeout(90):
                return await private_client.ainvoke(messages, config={"callbacks": []})


async def send(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    login_id: UUID | None,
    uid: UUID,
    token: SecretStr,
    data: PrivateTurn,
) -> Snapshot:
    row = await tab(db, ctx, login_id, uid, token)
    state = text_for(row)
    request = str(data.request_id)
    raw = data.text.get_secret_value()
    fingerprint = digest([data.revision, raw])
    if request in state.receipts:
        if state.receipts[request] != fingerprint or request in state.failed:
            raise inactive()
        return snapshot(row)
    if data.revision != row.revision or row.pending:
        raise inactive()
    if (
        not raw.strip()
        or len(state.receipts) >= 64
        or len(state.messages) >= 64
        or sum(len(m.text) for m in state.messages) + len(raw) > 64000
    ):
        raise ConflictError("MOLDY_PRIVATE_LIMIT", "시크릿 대화의 길이 한도에 도달했어요.")
    model_id = row.model_id
    policy = await policy_for(db, ctx)
    safe = await inspect_text(policy, raw)
    await db.commit()
    aid = await prepare_profile(db, ctx, authz, model_id)
    await acquire_execution_proof(db, ctx, root_agent_id=aid)
    row = await tab(db, ctx, login_id, uid, token)
    state = text_for(row)
    if request in state.receipts:
        if state.receipts[request] != fingerprint or request in state.failed:
            raise inactive()
        return snapshot(row)
    if row.revision != data.revision or row.pending or row.policy_version != policy.version:
        raise inactive()
    agent = await authorize(db, ctx, authz, aid, model_id)
    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode=agent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=ctx.user_id,
    )
    key = await resolve_llm_api_key_for_agent(db, agent, AgentCredentialAccess(ctx, identity))
    model = agent.model
    if not model or (not key and model.provider != "e2e_scripted"):
        raise inactive()
    selected = resolved_llm_credential_id()
    route = model_route(model, key or "", credential_id=UUID(selected) if selected else None)
    spec = CallSpec(
        "private_chat", ctx.tenant_id, ctx.org_id, ctx.user_id, aid, max_output_tokens=2048
    )
    gateway = gateway_enabled(spec.purpose) and model.provider != "e2e_scripted"
    await admit_run(db, attribute_run("chat", ctx, agent), enforce=True)
    if (await policy_for(db, ctx)).version != policy.version:
        raise inactive()
    ticket = uuid4()
    db.add(
        PrivateTextSlot(
            id=ticket, tenant_id=ctx.tenant_id, expires_at=datetime.now(UTC) + timedelta(minutes=2)
        )
    )
    row.pending = ticket
    state.receipts[request] = fingerprint
    seal(row, state)
    await db.commit()
    messages: list[BaseMessage] = [SystemMessage(content=PROMPT)]
    for msg in state.messages:
        messages.append(
            HumanMessage(content=msg.text) if msg.role == "user" else AIMessage(content=msg.text)
        )
    messages.append(HumanMessage(content=safe))
    result = None
    with capture_gateway_cost() as cost:
        try:
            result = await invoke(spec, route, messages, enabled=gateway)
        except Exception:
            result = None
    if not gateway:
        usage = system_model_usage(result, model)
        entry = SpendEntry(
            event_id=ticket,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            org_id=ctx.org_id,
            agent_id=aid,
            model_id=model_id,
            date=datetime.now(UTC).date(),
            tokens_in=usage["prompt_tokens"] if usage else 0,
            tokens_out=usage["completion_tokens"] if usage else 0,
            cost_usd=Decimal(
                str(
                    usage["estimated_cost"] if usage and usage["estimated_cost"] else cost.cost or 0
                )
            ),
        )
        await write_daily_spend(db, [entry])
    await db.execute(
        delete(PrivateTextSlot).where(
            PrivateTextSlot.id == ticket, PrivateTextSlot.tenant_id == ctx.tenant_id
        )
    )
    await db.commit()
    row = await owned_tab(db, ctx, login_id, uid)
    if row.pending != ticket:
        raise inactive()
    row.pending = None
    row.revision += 1
    try:
        current = await policy_for(db, ctx)
        if current.version != policy.version:
            raise inactive()
        await authorize(db, ctx, authz, aid, model_id)
        if (
            not isinstance(result, AIMessage)
            or result.tool_calls
            or not result.text.strip()
            or len(result.text) > 32000
        ):
            raise inactive()
        answer = await inspect_text(current, result.text, direction="egress")
    except Exception:
        state.failed.add(request)
        seal(row, state)
        await db.commit()
        raise
    state.messages.extend(
        [PrivateMessage(role="user", text=safe), PrivateMessage(role="assistant", text=answer)]
    )
    seal(row, state)
    await db.commit()
    return snapshot(await tab(db, ctx, login_id, uid, token))
