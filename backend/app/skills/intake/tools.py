"""Private assistant and builder only. A review is never an installation grant."""

from typing import Literal
from uuid import UUID

from langchain_core.tools import StructuredTool

from app.authz.resource_lifecycle import apply_lifecycle
from app.authz.runtime import runtime_authz
from app.authz.skill_access import require_create_skill
from app.config import settings
from app.exceptions import AppError
from app.services.skill_builder_finalize import _actor_for
from app.tools.risk import ToolRiskLevel, attach_tool_risk, risk_metadata_dict

from . import attachments, policy, review, workflow


def build(ctx, maker, authorize, *, builder=None, conversation=None):
    async def check(db):
        await authorize(db)
        await require_create_skill(runtime_authz(), ctx)
        rules = await policy.current(db, ctx.tenant_id)
        if not settings.skill_intake_chat_enabled or rules.mode != "enforce" or rules.stopped:
            raise workflow.conflict()

    async def inspect_skill_source(
        intake_id: UUID | None = None,
        attachment_id: UUID | None = None,
        github_url: str | None = None,
        purpose: Literal["draft", "install"] = "install",
    ):
        """Check a private import or attachment. Request GitHub consent in Skills."""
        if sum(x is not None for x in (intake_id, attachment_id, github_url)) != 1:
            return {"error": "one_source_required"}
        async with maker() as db:
            try:
                await check(db)
                if github_url:
                    return {"state": "external_consent_required", "url": "/skills"}
                if attachment_id:
                    data = attachments.Attachment(
                        upload_id=attachment_id, conversation_id=conversation, purpose=purpose
                    )
                    row = await attachments.receive(
                        db, ctx, f"attachment/{attachment_id}/{purpose}", data
                    )
                elif intake_id:
                    row = await workflow.load(db, ctx, intake_id)
                else:
                    return {"error": "one_source_required"}
                view = await workflow.view(db, row)
                report = view.get("inspection", {})
                return {
                    **{
                        k: view.get(k)
                        for k in (
                            "id",
                            "state",
                            "progress",
                            "allowed_actions",
                            "decision_digest",
                            "report_digest",
                            "decision",
                        )
                    },
                    **({"market": view["source"]} if row.source == "marketplace" else {}),
                    "top_rules": [f["rule_id"] for f in report.get("findings", [])[:3]],
                }
            except AppError as exc:
                return {"error": exc.code}

    async def install_inspected_skill(
        intake_id: UUID,
        operation: Literal["review-request", "commit", "confirm_and_commit"],
        report_digest: str,
        decision_digest: str,
        overwrite_installation_id: UUID | None = None,
    ):
        """Request review or install one inspected version after approval."""
        from app.routers.skill_intakes import Proof

        async with maker() as db:
            try:
                await check(db)
                row = await workflow.load(db, ctx, intake_id, lock=True)
                if (
                    operation not in (await workflow.view(db, row))["allowed_actions"]
                    or row.target_id
                    or (
                        operation != "review-request"
                        and workflow.overwrites_installation(row)
                        and str(overwrite_installation_id) != row.source_ref.get("installed_id")
                    )
                ):
                    raise workflow.conflict()
                proof = Proof(
                    report_digest=report_digest,
                    decision_digest=decision_digest,
                    confirmed=operation == "confirm_and_commit",
                )
                if operation == "review-request":
                    await review.request_review(db, row, proof)
                    return {"state": row.state}
                authz = runtime_authz()
                result, change = await workflow.confirm(
                    db, ctx, row, proof, authz, await _actor_for(db, ctx.user_id)
                )
                if change:
                    await apply_lifecycle(change, authz)
                return {"skill_id": result["skill_id"], "state": "committed"}
            except AppError as exc:
                return {"error": exc.code}

    async def unpack_attachment_to_draft(
        intake_id: UUID, report_digest: str, decision_digest: str, version: str
    ):
        """Create a separate draft after one approval. Never replaces or installs a skill."""
        from app.routers.skill_intakes import DraftProof

        if not builder:
            return {"error": "builder_required"}

        async with maker() as db:
            try:
                await check(db)
                row = await workflow.load(db, ctx, intake_id, lock=True)
                proof = DraftProof(
                    session_id=builder,
                    version=version,
                    consent=True,
                    confirmed=True,
                    report_digest=report_digest,
                    decision_digest=decision_digest,
                )
                result, _ = await workflow.confirm(
                    db,
                    ctx,
                    row,
                    proof,
                    runtime_authz(),
                    await _actor_for(db, ctx.user_id),
                    unpack=True,
                )
                return {"draft_id": result["draft_id"]}
            except AppError as exc:
                return {"error": exc.code}

    read = StructuredTool.from_function(coroutine=inspect_skill_source)
    writes = [StructuredTool.from_function(coroutine=install_inspected_skill)]
    if builder:
        writes.append(StructuredTool.from_function(coroutine=unpack_attachment_to_draft))
    for tool in writes:
        attach_tool_risk(
            tool,
            risk_metadata_dict(
                ToolRiskLevel.WRITE_INTERNAL,
                requires_approval=True,
                allowed_decisions=("approve", "reject"),
                trigger_safe=False,
                reason="Changes a private skill or requests review",
            ),
        )
    return read, writes
