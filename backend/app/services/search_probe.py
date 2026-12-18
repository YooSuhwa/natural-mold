"""Manager-only, fixed-query paid probes. No organization allowance or fallback."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import monotonic
from uuid import UUID

from sqlalchemy import func, select

from app.authz import audit_actions
from app.config import settings
from app.credentials.boundary import open_values
from app.credentials.registry import registry
from app.credentials.tester import CredentialTester
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.organization import Tenant
from app.models.research_dispatch import ResearchProbe
from app.schemas.search_settings import Probe, ProbeResult
from app.services.execution_contract.budget import Quote, reserve
from app.services.execution_contract.effects import Intent, ProbePins, _claim_locked, plan_effect
from app.services.execution_contract.identity import (
    ContractError,
    Origin,
    Scope,
    digest,
    fingerprints,
)
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.search_credentials import resolve_company_key, selection
from app.services.tenants.catalog_common import TenantCatalogMutation, record
from app.services.tenants.versioning import utc_timestamp
from app.tenancy.company_charges import accounting
from app.tenancy.limit_usage import company_timezone


def _result(row: ResearchProbe) -> ProbeResult:
    return ProbeResult(
        outcome=row.outcome, latency_ms=row.latency_ms, tested_at=utc_timestamp(row.created_at)
    )


async def _claim(
    change: TenantCatalogMutation, tenant: Tenant, row: ResearchProbe, price: Decimal
) -> tuple[UUID, UUID]:
    db = change.db
    scope = Scope(tenant.id, None)
    origin = Origin(scope, "search_probe", row.actor_id, tenant.id, str(row.id))
    version, value = next(iter(fingerprints(row.plan_digest).items()))
    req = ExecutionRequest(
        **scope.columns(),
        source_kind=origin.kind,
        source_id=origin.source_id,
        target_id=tenant.id,
        revision=1,
        caller_user_id=row.actor_id,
        accept_key=origin.key(),
        input_digest=value,
        digest_key_version=version,
        config_digest=row.plan_digest,
        deadline=datetime.now(UTC) + timedelta(minutes=1),
        timezone=company_timezone(tenant.settings).key,
        state="running",
    )
    db.add(req)
    await db.flush()
    actor = Participant(
        **scope.columns(),
        request_id=req.request_id,
        job_id=row.id,
        path_id=row.id,
        run_source=origin.kind,
        invoker_type="user",
        caller_user_id=row.actor_id,
        resource_owner_user_id=row.actor_id,
        on_behalf_of_user_id=row.actor_id,
        credential_subject_user_id=row.actor_id,
        billing_scope="company",
        policy_version=row.plan_digest,
    )
    db.add(actor)
    await db.flush()
    intent = Intent(str(row.id), "probe", "search_probe", value, row.plan_digest, "none")
    effect = await plan_effect(db, actor, intent)
    await reserve(db, effect, Quote(price, row.plan_digest, "tavily", billing="company"))
    claim = await _claim_locked(
        db, actor, effect.effect_id, None, row.plan_digest, ProbePins(row.plan_digest), None, True
    )
    if not claim.send:
        raise ContractError("stale")
    return claim.attempt_id, req.request_id


async def run_probe(
    change: TenantCatalogMutation, tenant: Tenant, payload: Probe, token: str
) -> ProbeResult:
    db = change.db
    key = await resolve_company_key(db, tenant, payload.credential_id, lock=True)
    revision = key.connection_revision
    config = selection(tenant)
    unit = config.unit_price if config else None
    if payload.expected_revision is not None and (
        payload.expected_revision != key.updated_at or payload.expected_price != unit
    ):
        raise AppError(
            code="request_conflict",
            status=409,
            message="시험할 키나 단가가 변경되었습니다. 다시 확인해 주세요.",
        )
    plan = digest(["tavily.basic", str(key.id), revision, unit.model_dump() if unit else None])
    identity = {"tenant_id": tenant.id, "actor_id": change.actor.id, "key_digest": digest(token)}
    previous = await db.scalar(select(ResearchProbe).filter_by(**identity))
    if previous:
        if previous.plan_digest != plan:
            raise AppError(
                code="request_conflict",
                status=409,
                message="이전에 시험한 키나 단가가 변경되었습니다.",
            )
        return _result(previous)
    if (
        not settings.research_company_keys
        or not settings.research_tavily_enabled
        or not unit
        or Decimal(unit.amount) <= 0
    ):
        raise ContractError("unsupported")
    Scope(tenant.id, None).require_effect("search_probe")
    count = await db.scalar(
        select(func.count())
        .select_from(ResearchProbe)
        .where(
            ResearchProbe.tenant_id == tenant.id,
            ResearchProbe.created_at >= datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    if count and count >= 3:
        raise AppError(
            code="probe_limit", status=429, message="1분에 세 번까지 시험할 수 있습니다."
        )
    try:
        values = await open_values(key, "probe")
    except Exception:
        raise ContractError("denied") from None
    if not values.get("api_key"):
        raise ContractError("denied")
    row = ResearchProbe(**identity, plan_digest=plan, outcome="unknown")
    db.add(row)
    await db.flush()
    async with accounting(db):
        attempt, request_id = await _claim(change, tenant, row, Decimal(unit.amount))
    await record(
        change,
        tenant,
        audit_actions.TENANT_SEARCH_PROBE,
        ("tenant", tenant.id, tenant.name),
        {"provider": "tavily"},
    )
    if not settings.research_company_keys or not settings.research_tavily_enabled:
        raise ContractError("unsupported")
    await db.commit()
    start = monotonic()
    try:
        result = await CredentialTester().run(registry.require("tavily"), values)
        success = result.success
        outcome = "success" if success else ("failed" if result.http_status else "unknown")
    except Exception:
        success = False
        outcome = "unknown"
    row.latency_ms = int((monotonic() - start) * 1000)
    row.outcome = outcome
    async with accounting(db):
        if success:
            await reconcile(
                db,
                attempt,
                Evidence("charged", str(attempt)),
                (Line(attempt, Decimal(unit.amount), utc_timestamp(row.created_at).date()),),
            )
        else:
            await reconcile(db, attempt, Evidence("unknown", ""))
        await db.flush()
    request = await db.get_one(
        ExecutionRequest, request_id, with_for_update=True, populate_existing=True
    )
    if request.state == "running":
        request.state = "succeeded" if success else ("failed" if outcome == "failed" else "waiting")
    current = await db.get(
        Credential, payload.credential_id, with_for_update=True, populate_existing=True
    )
    if (
        current
        and current.tenant_id == row.tenant_id
        and current.connection_revision == revision
        and current.status == "active"
    ):
        key = current
        key.last_test_result = {"success": success, "outcome": outcome}
        key.last_tested_at = datetime.now(UTC).replace(tzinfo=None)
        key.keep_connection_revision(key.updated_at)
    response = _result(row)
    await db.commit()
    return response
