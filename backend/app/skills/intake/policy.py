from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.exceptions import AppError
from app.models.organization import Tenant
from app.services.execution_contract.identity import digest


class ExceptionRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    org_id: UUID
    source: str
    content_hash: str = Field(pattern="^[0-9a-f]{64}$")
    profile_digest: str = Field(pattern="^[0-9a-f]{64}$")
    fingerprint: str = Field(pattern="^[0-9a-f]{64}$")
    rule: str
    reason: str = Field(min_length=1, max_length=500)
    expires_at: AwareDatetime


class PolicyFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(default=1, ge=1)
    mode: Literal["off", "observe", "enforce"] = "enforce"
    sources: list[str] = [
        "text",
        "upload",
        "builder",
        "marketplace",
        "existing",
        "attachment",
        "github",
    ]
    stopped: bool = False
    execution_stopped: bool = False
    evaluation_enabled: bool = True
    review_all: bool = False
    caution: Literal["confirm", "review", "block"] = "confirm"
    do_not_install: Literal["review", "block"] = "review"
    scripts: Literal["allow", "review", "block"] = "allow"
    network: Literal["allow", "listed", "block"] = "allow"
    domains: list[str] = []
    repositories: list[str] = []
    github_scope: Literal["listed", "any_public"] = "any_public"
    always_block_rules: list[str] = []
    rescan_auto_hold: bool = True


class PolicyView(PolicyFields):
    invalid: bool = False


class Policy(PolicyFields):
    exceptions: list[ExceptionRule] = Field(default_factory=list, max_length=200)

    @model_validator(mode="before")
    @classmethod
    def preserve_repository_list(cls, values):
        if isinstance(values, dict) and "repositories" in values and "github_scope" not in values:
            return {**values, "github_scope": "listed"}
        return values

    def accepts(self, source: str) -> bool:
        return not self.stopped and self.mode != "off" and source in self.sources

    def can_evaluate(self, tenant_id: UUID, org_id: UUID) -> bool:
        from app.authz.execution_mode import available

        return (
            self.mode == "enforce"
            and self.evaluation_enabled
            and not self.stopped
            and not self.execution_stopped
            and settings.skill_evaluation_enabled
            and available(tenant_id, org_id)
        )


async def require_company_org(db, tenant_id, org_id):
    from app.models.organization import Organization

    org = await db.get(Organization, org_id)
    if not org or org.tenant_id != tenant_id or org.status != "active":
        raise AppError("not_found", "조직을 찾을 수 없습니다.", 404)


async def current(db: AsyncSession, tenant_id: UUID) -> Policy:
    tenant = await db.get(Tenant, tenant_id, populate_existing=True)
    if not tenant or tenant.status != "active":
        raise AppError("tenant_unavailable", "현재 회사에서 사용할 수 없습니다.", 403)
    try:
        return Policy.model_validate((tenant.settings or {}).get("skill_intake", {}))
    except ValueError:
        raise AppError(
            "invalid_policy", "관리자에게 스킬 반입 정책 확인을 요청하세요.", 403
        ) from None


def decide(
    policy: Policy,
    report: dict,
    scope: dict,
    *,
    personal: bool = False,
    approved: str | None = None,
    confirmed: str | None = None,
) -> dict:
    findings = report["findings"]
    mandatory = {"YR1", "YR2", "TT3", "SECRET", *policy.always_block_rules}
    rules = {item["rule_id"] for item in findings}
    reasons = {level: [] for level in ("block", "retry", "review", "confirm", "allow")}
    origin = scope.get("source_ref", {}).get("origin", scope["source"])
    if scope["source"] not in policy.sources or origin not in policy.sources:
        reasons["block"].append("source_disabled")
    if origin == "github" and policy.github_scope == "listed":
        repo = scope.get("source_ref", {}).get("repo", "").lower()
        if not repo or not {repo, repo.split("/")[0] + "/*"}.intersection(
            v.lower() for v in policy.repositories
        ):
            reasons["block"].append("repository_disabled")
    if rules & mandatory:
        reasons["block"].extend(sorted(rules & mandatory))
    if not report["complete"] or not report["execution_successful"]:
        reasons["retry"].append("incomplete")
    exceptions = [
        r
        for r in policy.exceptions
        if not personal
        and r.expires_at > datetime.now(UTC)
        and r.rule not in mandatory
        and r.rule in rules
        and r.source == scope["source"]
        and str(r.org_id) == scope["org_id"]
        and r.content_hash == scope["content_hash"]
        and r.profile_digest == scope["profile_digest"]
        and r.fingerprint == scope["fingerprint"]
    ]
    exempt = {r.rule for r in exceptions}
    score = report["score"] or 0
    if not report["complete"]:
        verdict = "unknown"
    elif (
        score >= 51
        or report["recommendation"] == "DO_NOT_INSTALL"
        or any(f["severity"] == "CRITICAL" for f in findings)
    ):
        verdict = "do_not_install"
        reasons["block" if personal else policy.do_not_install].append(verdict)
    elif (
        score > 20
        or report["recommendation"] == "CAUTION"
        or any(f["severity"] == "HIGH" and f["rule_id"] not in exempt for f in findings)
    ):
        verdict = "caution"
        reasons[policy.caution].append(verdict)
    else:
        verdict = "safe"
    if report["scripts"] or report["shell"]:
        if policy.scripts != "allow":
            reasons[policy.scripts].append("scripts")
        if not settings.skill_sandbox_enabled:
            reasons["block" if settings.app_env == "production" else "confirm"].append(
                "sandbox_unavailable"
            )
    if report["network"] and (
        policy.network == "block"
        or policy.network == "listed"
        and (not report["domains"] or set(report["domains"]) - set(policy.domains))
    ):
        reasons["block"].append("network")
    if scope.get("source_ref", {}).get("owner_check"):
        reasons["confirm"].append("owner_check")
    if policy.review_all:
        reasons["review"].append("review_all")
    if personal and reasons["review"]:
        reasons["block"].append("review_unavailable")
    exception_ids = [str(r.id) for r in exceptions]
    decision_digest = digest(
        [scope, digest(report), policy.model_dump(mode="json"), exception_ids, reasons]
    )
    if approved == decision_digest:
        reasons["review"] = []
    if confirmed == decision_digest:
        reasons["confirm"] = []
    decision = next((level for level, values in reasons.items() if values), "allow")
    return {
        "decision": decision,
        "verdict": verdict,
        "decision_digest": decision_digest,
        "policy_version": policy.version,
        "exceptions": exception_ids,
        "decision_reasons": [item for values in reasons.values() for item in values],
    }
