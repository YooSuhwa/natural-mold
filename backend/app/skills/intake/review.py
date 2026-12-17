from datetime import timedelta

from sqlalchemy import select

from app.approvals import registrations
from app.authz.execution_access import utc
from app.authz.notifications import Target, notify
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest

from . import policy, workflow
from .evidence import decision, inspection, now

KIND = "skill_intake_review"


async def request_review(db, row, proof):
    if row.state not in ("ready", "awaiting_review") or utc(row.expires_at) <= now():
        raise workflow.conflict()
    item = await inspection(db, row)
    rules = await policy.current(db, row.tenant_id)
    outcome = decision(row, item, rules)
    if (
        rules.stopped
        or rules.mode != "enforce"
        or outcome["decision"] != "review"
        or proof.report_digest != item.report_digest
        or proof.decision_digest != outcome["decision_digest"]
    ):
        raise workflow.conflict()
    if row.state == "awaiting_review":
        previous = await db.get(ApprovalRequest, row.approval_id)
        if (
            previous
            and previous.status == "pending"
            and previous.args_digest == proof.decision_digest
        ):
            return
        raise workflow.conflict()
    row.state = "awaiting_review"
    row.expires_at = now() + timedelta(days=30)
    approval = ApprovalRequest(
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        subject_user_id=row.user_id,
        requester_user_id=row.user_id,
        decider_user_id=row.user_id,
        source="skill_intake",
        kind=KIND,
        skill_intake_id=row.id,
        resource_type="skill_intake",
        resource_id=row.id,
        interrupt_id=f"intake:{row.id}",
        args_digest=proof.decision_digest,
        agent_name=row.source_ref["name"][:150],
        expires_at=row.expires_at,
        actions=[
            {
                "name": KIND,
                "args": {
                    "decision_digest": proof.decision_digest,
                    "score": item.report["score"],
                    "verdict": outcome["verdict"],
                    "source": row.source,
                    "scripts": item.report["scripts"],
                    "domains": item.report["domains"][:20],
                },
                "description": row.source_ref["name"][:150],
                "allowed_decisions": ["approve", "reject"],
            }
        ],
    )
    db.add(approval)
    await db.flush()
    row.approval_id = approval.id
    await notify(
        db,
        kind="approval.requested",
        recipients=(await registrations.deciders(db, approval)) - {row.user_id},
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        target=Target("approval_request", approval.id, approval.agent_name),
        actor_id=row.user_id,
        payload={"source": "skill_intake", "action_count": 1},
        link="/approvals",
    )
    await workflow.audit(db, row, "review_requested", row.user_id)
    await db.commit()


async def decide(db, ctx, approval, decisions):
    row = await workflow.load(
        db,
        OrgContext(ctx.org_id, ctx.tenant_id, approval.subject_user_id),
        approval.skill_intake_id,
        lock=True,
    )
    approval = await db.scalar(
        select(ApprovalRequest)
        .filter_by(id=approval.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        ctx.user_id == row.user_id
        or not await registrations.can_decide(db, approval, ctx)
        or row.approval_id != approval.id
        or approval.status != "pending"
        or row.state != "awaiting_review"
        or utc(row.expires_at) <= now()
    ):
        raise workflow.conflict()
    item = await inspection(db, row)
    rules = await policy.current(db, row.tenant_id)
    result = decision(row, item, rules)
    if len(decisions) != 1 or decisions[0]["type"] not in ("approve", "reject"):
        raise AppError("invalid_decision", "승인 또는 거절을 선택해 주세요.", 422)
    if (
        rules.stopped
        or rules.mode != "enforce"
        or approval.args_digest != result["decision_digest"]
        or result["decision"] != "review"
        or decisions[0].get("decision_digest") != approval.args_digest
    ):
        raise workflow.conflict("decision_changed")
    approve = decisions[0]["type"] == "approve"
    row.state = approval.status = "approved" if approve else "rejected"
    if approve:
        row.approved_digest = approval.args_digest
        row.expires_at = min(utc(item.expires_at), now() + timedelta(days=7))
    approval.decided_at = now()
    approval.decided_by = ctx.user_id
    approval.channel = "inbox"
    approval.decision_no += 1
    approval.decisions = [decisions[0]["type"]]
    await notify(
        db,
        kind="approval.decided",
        recipients=[row.user_id],
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        target=Target("approval_request", approval.id, approval.agent_name),
        actor_id=ctx.user_id,
        payload={"source": "skill_intake", "status": row.state},
        link="/skills",
    )
    await workflow.audit(db, row, "decided", ctx.user_id)
    await db.commit()
    await db.refresh(approval)
    return approval
