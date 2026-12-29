"""Pin a chat run's guardrail rule set on its run row (plan §3.4, ADR-024 §4).

A new turn resolves the company policy once and stores the result as
``conversation_runs.metadata_json["guardrails"]``; a resume (an approval answered, a stream
re-attached) reuses the conversation's latest pinned snapshot, so a policy change applies
from the next turn and never to a run already in progress. ``{"rules": null}`` pins "off".
The company's tool risk actions are pinned with them (``"tool_risk"``, null = defaults),
and so are its per-tool policies (``"tool_policies"``). One thing is not held to the pin: a
tool the company switched off since is off for a resumed run too (tool-governance-plan 3.11).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import Admitted, validate_proof
from app.conversation_gate.policy import (
    GatePolicy,
    compatibility_version,
    current_web_ingress_policy,
)
from app.conversation_runs.sources import web_input_path
from app.guardrails.policy import disabled_tools, resolve, resolve_tool_risk
from app.guardrails.rules import RuleSet
from app.guardrails.templates import rules_to_json, snapshot_from_json
from app.guardrails.tool_risk import (
    DEFAULT_ACTIONS,
    LEVELS,
    InvalidToolRiskError,
    RiskAction,
    ToolPolicy,
    ToolRiskPolicy,
    policy_from_actions,
    tool_policies_from_json,
)
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput

RUN_METADATA_KEY: Final = "guardrails"
ADMISSION_METADATA_KEY: Final = "conversation_gate_admission"
_RECENT_RUNS: Final = 20


@dataclass(frozen=True, slots=True)
class PinnedGuardrails:
    rules: RuleSet | None
    tool_risk: ToolRiskPolicy | None
    conversation_gate: GatePolicy | None = None
    legacy_document_approval: bool = False


def pin_admission_guardrails(row: ConversationRunInput, admitted: Admitted) -> None:
    """Pin the checked input in its caller's transaction, before a run exists."""
    validate_proof(admitted)
    scope = admitted.scope
    if (
        scope.purpose != "inbox"
        or scope.conversation_id != row.conversation_id
        or scope.user_id != row.user_id
        or scope.source != row.source
        or row.admission_policy_version is not None
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    row.admission_policy_version = admitted.policy_version
    row.admission_inspection_status = admitted.inspection_status
    row.admission_detector_version = admitted.detector_version
    row.admission_policy_snapshot = admitted.policy.to_snapshot() if admitted.policy else None


def mark_unpinned_input(row: ConversationRunInput, tenant_id: uuid.UUID) -> None:
    row.admission_policy_version = compatibility_version(tenant_id)
    row.admission_inspection_status = "not_required"


def admission_policy_for_input(row: ConversationRunInput, context: OrgContext) -> GatePolicy | None:
    """Restore an owned queued input's original policy, including after a company update."""
    if row.user_id != context.user_id:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return restore_admission_policy(
        context.tenant_id,
        version=row.admission_policy_version,
        inspection=row.admission_inspection_status,
        detector=row.admission_detector_version,
        snapshot=row.admission_policy_snapshot,
    )


def restore_admission_policy(
    tenant_id: uuid.UUID,
    *,
    version: str | None,
    inspection: str | None,
    detector: str | None,
    snapshot: Mapping[str, object] | None,
) -> GatePolicy | None:
    """Validate the admission fields of an input that is already scoped to its owner."""
    if snapshot is None:
        pin = (version, inspection, detector)
        if pin == (None, None, None) or pin == (
            compatibility_version(tenant_id),
            "not_required",
            None,
        ):
            return None
        raise GateRejected(GateReason.INVALID_ADMISSION)
    policy = GatePolicy.from_snapshot(tenant_id, snapshot)
    expected_inspection = (
        ("not_required", None) if policy.mode == "off" else ("complete", policy.detector_version)
    )
    if policy.version != version or expected_inspection != (inspection, detector):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


def admission_policy_for_run(
    metadata: dict[str, Any] | None, tenant_id: uuid.UUID
) -> GatePolicy | None:
    if metadata is None or ADMISSION_METADATA_KEY not in metadata:
        return None
    return GatePolicy.from_snapshot(tenant_id, metadata[ADMISSION_METADATA_KEY])


async def queue_admission_policy(
    db: AsyncSession, row: ConversationRunInput, context: OrgContext, *, conversation_source: str
) -> GatePolicy | None:
    """Restore the checked turn or hold an unchecked one accepted before publication."""
    from app.authz.room_execution_context import RoomExecutionContext

    if conversation_source == "room" or isinstance(context, RoomExecutionContext):
        if conversation_source != "room" or not isinstance(context, RoomExecutionContext):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        if row.source == "resume" and row.status == "claimed":
            from app.services.room_work_resume import verify_room_resume_input

            return await verify_room_resume_input(db, context, row)
        from app.conversation_gate.room_delivery import verify_room_input

        return await verify_room_input(db, context, row)
    if row.status == "claimed":
        from app.services.queue_result_access import hidden_results, result_origins

        if await hidden_results(db, context, result_origins([row])):
            raise GateRejected(GateReason.INVALID_ADMISSION)
    admitted = admission_policy_for_input(row, context)
    if row.web_change_id:
        from app.conversation_gate.web_delivery import verify_queue_delivery

        await verify_queue_delivery(db, context, row, admitted)
    if admitted is not None and admitted.mode != "off":
        return admitted
    if row.source in {"chat", "steer"} and conversation_source in {"draft", "ui"}:
        profile = await db.scalar(select(Agent.runtime_profile).where(Agent.id == row.agent_id))
        if profile is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        if (
            web_input_path(conversation_source, profile) == "web_ingress"
            and (await current_web_ingress_policy(db, context.tenant_id)).mode != "off"
        ):
            raise GateRejected(GateReason.ROLLOUT_PAUSED)
    return None


def _snapshot(
    rules: RuleSet | None, tool_risk: ToolRiskPolicy | None, gate: GatePolicy | None = None
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "rules": rules_to_json(rules) if rules is not None else None,
        "tool_risk": dict(tool_risk.actions) if tool_risk is not None else None,
    }
    if tool_risk is not None and tool_risk.always_ask:
        snapshot["always_ask_tools"] = sorted(tool_risk.always_ask)
    if tool_risk is not None and tool_risk.tools:
        snapshot["tool_policies"] = {
            key: value.to_json() for key, value in sorted(tool_risk.tools.items())
        }
    if gate is not None:
        snapshot["conversation_gate"] = gate.to_snapshot()
    return snapshot


def _from_snapshot(record: dict[str, Any], tenant_id: uuid.UUID | None = None) -> PinnedGuardrails:
    rules = record.get("rules")
    tool_risk = record.get("tool_risk")
    always = record.get("always_ask_tools")
    always_ask = (
        frozenset(str(name) for name in always) if isinstance(always, list) else frozenset()
    )
    try:
        tools = tool_policies_from_json(record.get("tool_policies"))
    except InvalidToolRiskError:
        raw = record.get("tool_policies")
        tools = {str(key): _OFF for key in raw} if isinstance(raw, dict) else {}
    gate = None
    if "conversation_gate" in record:
        if tenant_id is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        gate = GatePolicy.from_snapshot(tenant_id, record["conversation_gate"])
    return PinnedGuardrails(
        snapshot_from_json(rules) if isinstance(rules, dict) else None,
        policy_from_actions(tool_risk, always_ask, tools) if isinstance(tool_risk, dict) else None,
        gate,
        legacy_document_approval=record.get("document_edits") != "versioned",
    )


_OFF: Final = ToolPolicy(False, None, None, None)


def _with_off(pinned: PinnedGuardrails, off: frozenset[str]) -> PinnedGuardrails:
    """The pinned policy with the tools the company has switched off since."""
    if not off:
        return pinned
    current = pinned.tool_risk
    tools = dict(current.tools) if current else {}
    for key in off:
        found = tools.get(key)
        tools[key] = replace(found, enabled=False) if found else _OFF
    return replace(
        pinned,
        tool_risk=ToolRiskPolicy(
            dict(current.actions) if current else dict(DEFAULT_ACTIONS),
            current.always_ask if current else frozenset(),
            tools,
        ),
    )


def _with_blocked_levels(pinned: PinnedGuardrails, now: ToolRiskPolicy | None) -> PinnedGuardrails:
    """The pinned policy with the risk levels the company blocks now (a block applies at once)."""
    blocked: dict[str, RiskAction] = {
        level: "block" for level in LEVELS if now and now.action(level) == "block"
    }
    if not blocked:
        return pinned
    current = pinned.tool_risk
    return replace(
        pinned,
        tool_risk=ToolRiskPolicy(
            {**(current.actions if current else DEFAULT_ACTIONS), **blocked},
            current.always_ask if current else frozenset(),
            dict(current.tools) if current else {},
        ),
    )


async def _revoked_since(
    db: AsyncSession, pinned: PinnedGuardrails, tenant_id: uuid.UUID
) -> PinnedGuardrails:
    """What the company took away since the run was pinned: tools it switched off and risk
    levels it blocks. Everything else keeps the pinned policy."""
    pinned = _with_off(pinned, await disabled_tools(db, tenant_id))
    now = await resolve_tool_risk(db, tenant_id, "standard")
    pinned = _with_blocked_levels(pinned, now)
    current = pinned.tool_risk or ToolRiskPolicy(dict(DEFAULT_ACTIONS))
    tools = dict(current.tools)
    for key, value in now.tools.items() if now else ():
        if value.preapprove_tier3:
            tools[key] = replace(
                tools.get(key, ToolPolicy()),
                preapprove_tier3=True,
                preapproved_fingerprint=value.preapproved_fingerprint,
            )
    return replace(pinned, tool_risk=replace(current, tools=tools)) if tools else pinned


async def _latest_pinned(
    db: AsyncSession,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    context: OrgContext,
    parent_run_id: uuid.UUID | None,
) -> dict[str, Any] | None:
    from app.authz.room_execution_context import RoomExecutionContext

    if isinstance(context, RoomExecutionContext):
        from app.authz.room_execution_scope import recheck_room_execution
        from app.models.room_work_execution import RoomAssignmentRun

        if (
            parent_run_id is None
            or context.run_id != run_id
            or context.conversation_id != conversation_id
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        await recheck_room_execution(db, context)
        parent_metadata = await db.scalar(
            select(ConversationRun.metadata_json)
            .join(RoomAssignmentRun, RoomAssignmentRun.parent_run_id == ConversationRun.id)
            .where(
                ConversationRun.id == parent_run_id,
                ConversationRun.conversation_id == conversation_id,
                ConversationRun.status == "interrupted",
                RoomAssignmentRun.run_id == run_id,
                RoomAssignmentRun.assignment_id == context.assignment_id,
                RoomAssignmentRun.binding_id == context.binding_id,
            )
        )
        record = (parent_metadata or {}).get(RUN_METADATA_KEY)
        if not isinstance(record, dict):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        pinned = _from_snapshot(record, context.tenant_id)
        admitted = admission_policy_for_run(parent_metadata, context.tenant_id)
        if admitted is None or admitted != pinned.conversation_gate:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return record
    parent_gate = None
    parent_record = None
    if parent_run_id is not None:
        parent = await db.scalar(
            select(ConversationRun).where(
                ConversationRun.id == parent_run_id,
                ConversationRun.conversation_id == conversation_id,
                private_run_predicate(context),
            )
        )
        if parent is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        record = (parent.metadata_json or {}).get(RUN_METADATA_KEY)
        if isinstance(record, dict):
            parent_record = record
            parent_gate = _verified_run_guardrails(
                parent, record, context.tenant_id
            ).conversation_gate
        elif admission_policy_for_run(parent.metadata_json, context.tenant_id) is not None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
    runs = await db.scalars(
        select(ConversationRun)
        .where(
            ConversationRun.conversation_id == conversation_id,
            ConversationRun.id != run_id,
            private_run_predicate(context),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(_RECENT_RUNS)
    )
    for run in runs:
        record = (run.metadata_json or {}).get(RUN_METADATA_KEY)
        if isinstance(record, dict):
            if parent_run_id is not None:
                record = dict(record)
                record.pop("conversation_gate", None)
                if parent_gate is not None:
                    record["conversation_gate"] = parent_gate.to_snapshot()
            return record
    return parent_record


async def pin_run_guardrails(
    db: AsyncSession,
    *,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    context: OrgContext,
    agent_id: uuid.UUID | None,
    runtime_profile: str,
    resume: bool,
    admission_policy: GatePolicy | None = None,
) -> PinnedGuardrails:
    if admission_policy is not None and admission_policy.tenant_id != context.tenant_id:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    run = await db.scalar(
        select(ConversationRun).where(
            ConversationRun.id == run_id,
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
        )
    )
    admitted = admission_policy_for_run(run.metadata_json, context.tenant_id) if run else None
    if admitted is not None and admission_policy is not None and admitted != admission_policy:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    record = (
        await _latest_pinned(
            db, run_id, conversation_id, context, run.parent_run_id if run else None
        )
        if resume
        else None
    )
    reused = record is not None
    fresh = None
    if record is None:
        fresh = await resolve_tool_risk(db, context.tenant_id, runtime_profile)
        record = _snapshot(
            await resolve(db, context.tenant_id, agent_id, runtime_profile),
            fresh,
            admitted or admission_policy,
        )
        if not resume and runtime_profile == "standard":
            record["document_edits"] = "versioned"
    elif (
        admitted is not None
        and _from_snapshot(record, context.tenant_id).conversation_gate != admitted
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if run is not None:
        run.metadata_json = {**(run.metadata_json or {}), RUN_METADATA_KEY: record}
        await db.commit()
    pinned = _from_snapshot(record, context.tenant_id)
    if reused and runtime_profile == "standard":
        return await _revoked_since(db, pinned, context.tenant_id)
    return replace(pinned, tool_risk=fresh) if not reused else pinned


async def guardrails_for_takeover(
    db: AsyncSession, run: ConversationRun, *, tenant_id: uuid.UUID
) -> PinnedGuardrails | None:
    """Load this exact turn's pinned policy and reapply current tool revocations."""
    record = (run.metadata_json or {}).get(RUN_METADATA_KEY)
    if not isinstance(record, dict):
        return None
    pinned = _verified_run_guardrails(run, record, tenant_id)
    return await _revoked_since(db, pinned, tenant_id)


def _verified_run_guardrails(
    run: ConversationRun, record: dict[str, Any], tenant_id: uuid.UUID
) -> PinnedGuardrails:
    pinned = _from_snapshot(record, tenant_id)
    admitted = admission_policy_for_run(run.metadata_json, tenant_id)
    if admitted is not None and pinned.conversation_gate != admitted:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return pinned


async def run_guardrails(
    db: AsyncSession,
    run: ConversationRun,
    *,
    tenant_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    runtime_profile: str,
) -> PinnedGuardrails:
    """What this run was pinned to, else the company policy now (nothing is written).

    The prepared lease reads it inside its own locked transaction: a chat turn was pinned
    before the lease started; a scheduled or Agent API run resolves here.
    """
    record = (run.metadata_json or {}).get(RUN_METADATA_KEY)
    if isinstance(record, dict):
        pinned = _verified_run_guardrails(run, record, tenant_id)
        if runtime_profile != "standard":
            return pinned
        return await _revoked_since(db, pinned, tenant_id)
    if admission_policy_for_run(run.metadata_json, tenant_id) is not None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return PinnedGuardrails(
        await resolve(db, tenant_id, agent_id, runtime_profile),
        await resolve_tool_risk(db, tenant_id, runtime_profile),
    )
