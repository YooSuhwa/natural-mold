"""Preview a company policy against a fixed synthetic sample, without publishing it."""

from typing import Final, get_args

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.error_codes import authorization_error
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, product_path_integrated, read_admission_policy
from app.schemas.conversation_gate import ConversationGateUpdate
from app.schemas.conversation_gate_preview import (
    ConversationGatePreview,
    PreviewChange,
    PreviewDecision,
    PreviewPath,
)
from app.services import conversation_gate_admin
from app.tenancy.admin_context import TenantAdminContext

_SAMPLE: Final = (
    "합성 예시입니다. 이름: 홍길동, 이메일: preview@example.invalid, 전화: 010-0000-0000."
)


async def _result(policy: GatePolicy, path: PreviewPath, *, paused: bool) -> PreviewDecision:
    status = policy.path_status(path, required_detector_ready=None)
    if status in {"not_applied", "pending"}:
        return PreviewDecision(decision="not_applied")
    if status == "paused" or paused:
        return PreviewDecision(decision="paused")
    try:
        text, observed = await ingress.inspect_with_observations(
            policy, _SAMPLE, direction="ingress" if path == "web_ingress" else "egress"
        )
    except GateRejected as exc:
        if exc.reason == GateReason.POLICY_BLOCKED:
            return PreviewDecision(decision="blocked")
        if exc.status == 503:
            return PreviewDecision(decision="paused")
        raise
    if text != _SAMPLE:
        return PreviewDecision(decision="redacted", text=text)
    return PreviewDecision(decision="observed" if observed else "allowed", text=text)


async def preview(
    db: AsyncSession, context: TenantAdminContext, changes: ConversationGateUpdate
) -> ConversationGatePreview:
    if "can_manage_tenant" not in context.permissions:
        raise authorization_error("permission_required")
    before = await read_admission_policy(db, context.tenant.id)
    try:
        changes = changes.with_existing_options(before.config)
    except ValidationError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    publish = changes.web_mode != "off" and product_path_integrated("web_ingress")
    after = await before.with_config(db, changes, published=publish)
    await db.rollback()

    fleet_paused = False
    if (before.mode != "off" or publish) and product_path_integrated("web_ingress"):
        try:
            await conversation_gate_admin.require_gate_capable_workers(
                conversation_gate_admin.queue_sessions()
            )
        except GateRejected as exc:
            if exc.reason != GateReason.WORKER_INCOMPATIBLE:
                raise
            fleet_paused = True

    cannot_publish = changes.web_mode != "off" and before.mode != "off" and not publish
    activation_paused = cannot_publish or (publish and fleet_paused)
    if publish and not activation_paused and product_path_integrated("room_ingress"):
        try:
            await conversation_gate_admin.require_room_control_capable_workers(
                conversation_gate_admin.queue_sessions()
            )
        except GateRejected as exc:
            if exc.reason != GateReason.WORKER_INCOMPATIBLE:
                raise
            activation_paused = True
    paths: dict[PreviewPath, PreviewChange] = {}
    for path in get_args(PreviewPath):
        before_paused = fleet_paused and before.mode != "off" and path == "web_ingress"
        current = await _result(before, path, paused=before_paused)
        if path in {"web_ingress", "web_output"} and activation_paused:
            proposed = PreviewDecision(decision="paused")
        elif before == after:
            proposed = current
        else:
            proposed = await _result(after, path, paused=False)
        paths[path] = PreviewChange(before=current, after=proposed)
    return ConversationGatePreview(sample=_SAMPLE, paths=paths)
