"""A protected Room resume must consume exactly its reviewed clock decision."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_clock_approval import bind_run_clock
from app.agent_runtime.streaming import _interrupt_to_standard_chunk  # noqa: PLC2701
from app.approvals import room_product_tool_resume, service
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_scope import room_context_for_approval
from app.authz.service import AuthzService
from app.config import settings
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink, Tool
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.schemas.conversation_resume import InputRespondParams
from app.services.tenants.versioning import bump_timestamp
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, Unavailable, allow
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_execution_scope import enforced

_SLOT = "1" * 32
_OTHER = "2" * 32
_CLOCK = {
    "action_requests": [
        {
            "name": "current_datetime",
            "args": {},
            "description": "Tool execution requires approval\n\nTool: current_datetime\nArgs: {}",
        },
    ],
    "review_configs": [
        {"action_name": "current_datetime", "allowed_decisions": ["approve", "reject"]}
    ],
}


def _approval(status: str) -> ApprovalRequest:
    actor = uuid4()
    decision = "approve" if status == "approved" else "reject"
    return ApprovalRequest(
        id=uuid4(),
        source="room",
        kind="tool",
        interrupt_id=_SLOT,
        namespace=[],
        subject_user_id=actor,
        requester_user_id=actor,
        decider_user_id=actor,
        decided_by=None if status == "expired" else actor,
        channel="expiry" if status == "expired" else "inbox",
        actions=service.room_action_display(_CLOCK),
        args_digest=service.args_digest(_CLOCK),
        decision_no=1,
        decided_at=service.now(),
        status=status,
        decisions=[decision],
    )


def _entry(value: object) -> dict[str, object]:
    return {"interrupt_id": _SLOT, "namespace": [], "response": value}


@pytest.mark.parametrize(
    ("status", "decision"),
    [
        ("approved", "approve"),
        ("rejected", "reject"),
        ("expired", "reject"),
    ],
)
def test_worker_can_consume_only_the_recorded_decision(status: str, decision: str) -> None:
    slot = service.PendingInterrupt(_SLOT, _CLOCK)
    row = _approval(status)
    params = InputRespondParams.model_validate(
        {"responses": [_entry({"decisions": [{"type": decision}]})]}
    )
    room_product_tool_resume._checked_decision(row, slot, params)


_APPROVE = {"decisions": [{"type": "approve"}]}
_REJECT = {"decisions": [{"type": "reject"}]}
_FEEDBACK = {"decisions": [{"type": "reject", "message": "extra feedback"}]}
_EDIT = {"decisions": [{"type": "approve", "edited_action": {"name": "unreviewed", "args": {}}}]}


def _responses(*entries: dict[str, object], **extra: object) -> dict[str, object]:
    return {"responses": list(entries), **extra}


@pytest.mark.parametrize(
    ("status", "params"),
    [
        pytest.param(
            "approved", _responses({**_entry(_APPROVE), "interrupt_id": _OTHER}), id="cell"
        ),
        pytest.param(
            "approved", _responses({**_entry(_APPROVE), "namespace": ["other"]}), id="namespace"
        ),
        pytest.param("approved", _responses(_entry(_REJECT)), id="other-decision"),
        pytest.param("pending", _responses(_entry(_REJECT)), id="pending"),
        pytest.param("expired", _responses(_entry(_APPROVE)), id="expired-approve"),
        pytest.param(
            "approved",
            _responses(_entry(_APPROVE), {**_entry(_APPROVE), "interrupt_id": _OTHER}),
            id="multiple-cells",
        ),
        pytest.param(
            "approved",
            _responses(_entry({"decisions": [{"type": "approve"}] * 2})),
            id="multiple-decisions",
        ),
        pytest.param("rejected", _responses(_entry(_FEEDBACK)), id="feedback"),
        pytest.param("approved", _responses(_entry(_EDIT)), id="edits"),
        pytest.param(
            "approved",
            _responses(_entry(_APPROVE), interrupt_id=_OTHER, response=_APPROVE),
            id="shadow-response",
        ),
        pytest.param(
            "approved",
            _responses(_entry(_APPROVE), metadata="additional input"),
            id="extra-top-level",
        ),
        pytest.param(
            "approved",
            _responses({**_entry(_APPROVE), "metadata": "additional input"}),
            id="extra-entry-field",
        ),
    ],
)
def test_worker_refuses_ambiguous_or_unreviewed_decision(
    status: str, params: dict[str, object]
) -> None:
    with pytest.raises(AppError):
        room_product_tool_resume._checked_decision(
            _approval(status),
            service.PendingInterrupt(_SLOT, _CLOCK),
            InputRespondParams.model_validate(params),
        )


@pytest.mark.parametrize(
    ("attribute", "changed"),
    [
        ("interrupt_id", _OTHER),
        ("namespace", ["another"]),
        ("args_digest", "0" * 64),
        ("actions", [{"name": "another", "allowed_decisions": ["approve", "reject"]}]),
        ("decisions", ["reject"]),
        ("decided_by", uuid4()),
        ("channel", "expiry"),
    ],
)
def test_record_and_checkpoint_must_still_agree(attribute: str, changed: object) -> None:
    approved = _approval("approved")
    setattr(approved, attribute, changed)
    params = InputRespondParams.model_validate({"responses": [_entry(_APPROVE)]})
    with pytest.raises(AppError):
        room_product_tool_resume._checked_decision(
            approved, service.PendingInterrupt(_SLOT, _CLOCK), params
        )


async def _attach_reviewed_clock(
    db: AsyncSession, rows: ExecutionRows, clock: Tool
) -> AgentToolLink:
    approval = rows.approval
    assert approval is not None
    approval.interrupt_id = rows.run.interrupt_id = _SLOT
    approval.args_digest = service.args_digest(_CLOCK)
    approval.actions = service.room_action_display(_CLOCK)
    db.add(clock)
    await db.flush()
    link = AgentToolLink(agent_id=rows.agent.id, tool_id=clock.id, delegated_by=rows.agent.user_id)
    db.add(link)
    bind_run_clock(rows.run, clock.id)
    rows.agent.middleware_configs = [
        {
            "type": "human_in_the_loop",
            "params": {
                "interrupt_on": {"current_datetime": {"allowed_decisions": ["approve", "reject"]}}
            },
        }
    ]
    await db.commit()
    return link


async def _verify(
    db: AsyncSession,
    rows: ExecutionRows,
    policy: GatePolicy,
    *,
    recorded_id: str = _SLOT,
    namespace: tuple[str, ...] = (),
) -> None:
    approval = rows.approval
    assert approval is not None
    await lock_room_command(db, rows.actor, rows.room.id)
    context = await room_context_for_approval(
        db, approval.id, actor=rows.actor, authz=enforced(rows)
    )
    native = _interrupt_to_standard_chunk(recorded_id, _CLOCK)
    assert native is not None
    await room_product_tool_resume.verify_product_tool_slot(
        db, context, approval, service.PendingInterrupt(_SLOT, native, namespace), policy
    )


async def test_recheck_live_attachment_and_policy_for_the_same_slot(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    clock = Tool(name="Clock", is_system=True, definition_key="builtin:current_datetime")
    link = await _attach_reviewed_clock(db, rows, clock)
    original_policy = await read_room_text_policy(db, rows.actor.tenant_id)
    tool_right = AuthzService(
        FakeAuthz(allow(("can_use", f"tool:{clock.id}"))),
        mode="enforce",
        enforce_types=frozenset({"tool"}),
    )
    await bind_request_authz(tool_right)
    await _verify(db, rows, original_policy)
    await db.commit()
    disabled = ResourcePolicy(
        tenant_id=rows.actor.tenant_id, resource_key="builtin:current_datetime", enabled=False
    )
    db.add(disabled)
    await db.commit()
    with pytest.raises(AppError) as switched_off:
        await _verify(db, rows, original_policy)
    assert switched_off.value.code == "CONVERSATION_GATE_POLICY_BLOCKED"
    await db.delete(disabled)
    await db.commit()
    with pytest.raises(AppError):
        await _verify(db, rows, original_policy, recorded_id=_OTHER)
    assert rows.approval is not None
    rows.approval.namespace = ["child"]
    await db.commit()
    with pytest.raises(AppError):
        await _verify(db, rows, original_policy, namespace=("child",))
    rows.approval.namespace = []
    await db.commit()
    for obj, field, value in (
        (link, "link_status", "broken"),
        (clock, "enabled", False),
        (clock, "registration_state", "pending"),
        (clock, "parameters", {"timezone": "override"}),
        (rows.agent, "middleware_configs", []),
    ):
        original = getattr(obj, field)
        setattr(obj, field, value)
        await db.commit()
        with pytest.raises(AppError):
            await _verify(db, rows, original_policy)
        setattr(obj, field, original)
        await db.commit()
    await _verify(db, rows, original_policy)
    await db.commit()
    await bind_request_authz(
        AuthzService(FakeAuthz(), mode="enforce", enforce_types=frozenset({"tool"}))
    )
    with pytest.raises(AppError) as denied:
        await _verify(db, rows, original_policy)
    assert denied.value.status == 404
    await db.commit()
    await bind_request_authz(
        AuthzService(Unavailable(), mode="enforce", enforce_types=frozenset({"tool"}))
    )
    with pytest.raises(AppError) as unavailable:
        await _verify(db, rows, original_policy)
    assert unavailable.value.status == 503
    await bind_request_authz(tool_right)
    await db.commit()
    replacement = Tool(
        name="Second clock", is_system=True, definition_key="builtin:current_datetime"
    )
    db.add(replacement)
    await db.flush()
    second_link = AgentToolLink(agent_id=rows.agent.id, tool_id=replacement.id)
    db.add(second_link)
    link.link_status = "broken"
    await db.commit()
    await bind_request_authz(
        AuthzService(
            FakeAuthz(allow(("can_use", f"tool:{replacement.id}"))),
            mode="enforce",
            enforce_types=frozenset({"tool"}),
        )
    )
    with pytest.raises(AppError):
        await _verify(db, rows, original_policy)
    await db.delete(second_link)
    link.link_status = "active"
    await db.commit()
    await bind_request_authz(tool_right)
    await _verify(db, rows, original_policy)
    await db.commit()
    tenant = await db.get_one(Tenant, rows.actor.tenant_id)
    tenant.settings = {
        **tenant.settings,
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce", prohibit_original=True).model_dump(
            mode="json"
        ),
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    with pytest.raises(AppError):
        await _verify(db, rows, original_policy)


async def test_clock_pin_cannot_be_used_from_another_requesters_physical_run(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    assert rows.approval is not None
    clock = Tool(name="Clock", is_system=True, definition_key="builtin:current_datetime")
    await _attach_reviewed_clock(db, rows, clock)
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    await lock_room_command(db, rows.actor, rows.room.id)
    context = await room_context_for_approval(db, rows.approval.id, actor=rows.actor)
    policy = await read_room_text_policy(db, rows.actor.tenant_id)
    native = _interrupt_to_standard_chunk(_SLOT, _CLOCK)
    assert native is not None
    slot = service.PendingInterrupt(_SLOT, native)
    await room_product_tool_resume.verify_product_tool_slot(
        db, context, rows.approval, slot, policy
    )

    # Keep the agent, room, conversation and signed-in requester unchanged. Only the
    # physical run carrying the resource pin now belongs to a different person.
    rows.run.user_id = OTHER_USER_ID
    await db.flush()
    with pytest.raises(AppError) as denied:
        await room_product_tool_resume.verify_product_tool_slot(
            db, context, rows.approval, slot, policy
        )
    assert denied.value.code == "CONVERSATION_GATE_INVALID_ADMISSION"


@pytest.mark.parametrize("mode", ["fixed", "per_user"])
async def test_org_clock_requires_the_correct_delegated_identity(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from app.dependencies import CurrentUser
    from tests.authz.unit_scope_fixture import ensure_unit_scope
    from tests.rooms.test_room_execution_scope import grant_agent_to_requester

    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(
        db, waiting_approval=True, agent_owner_id=OTHER_USER_ID, identity_mode=mode
    )
    await grant_agent_to_requester(db, rows)
    clock_owner = uuid4()
    await ensure_unit_scope(db, CurrentUser(clock_owner, "catalog@example.test", "Catalog"))
    clock = Tool(
        name="Organization clock",
        user_id=clock_owner,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        definition_key="builtin:current_datetime",
    )
    await _attach_reviewed_clock(db, rows, clock)
    policy = await read_room_text_policy(db, rows.actor.tenant_id)
    user, agent = f"user:{rows.actor.user_id}", f"agent:{rows.agent.id}"
    expected, other = (agent, user) if mode == "fixed" else (user, agent)
    room_rights = allow(("can_run", agent))

    async def grant(principal: str) -> None:
        await bind_request_authz(
            AuthzService(
                FakeAuthz(room_rights | {(principal, "can_use", f"tool:{clock.id}")}),
                mode="enforce",
                enforce_types=frozenset({"agent", "tool"}),
            )
        )

    await grant(other)
    with pytest.raises(AppError):
        await _verify(db, rows, policy)
    await db.commit()
    await grant(expected)
    await _verify(db, rows, policy)
    await db.commit()
    clock.org_id = OTHER_ORG_ID
    await db.commit()
    await grant(expected)
    with pytest.raises(AppError):
        await _verify(db, rows, policy)


async def test_child_authority_requires_audit_of_its_actual_parent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from app.approvals import room_waits
    from app.authz.room_execution_scope import room_context_for_run
    from app.authz.room_execution_wait import room_approval_decision_audited
    from app.conversation_gate.policy import read_admission_policy
    from app.conversation_runs import site
    from app.guardrails.pinning import ADMISSION_METADATA_KEY, RUN_METADATA_KEY
    from app.models.audit_event import AuditEvent
    from app.models.conversation_run import ConversationRun
    from app.services.room_work import dispatch_room_assignment
    from tests.rooms.test_room_approval_decision import _pause  # noqa: PLC2701

    rows, _, _ = await _pause(db, monkeypatch)
    approval = rows.approval
    assert approval is not None
    policy = await read_admission_policy(db, rows.actor.tenant_id)
    rows.input.admission_policy_version = policy.version
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_inspection_status = "not_required"
    assert isinstance(rows.run.metadata_json, dict)
    rows.run.metadata_json = {
        **rows.run.metadata_json,
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
        RUN_METADATA_KEY: {
            "rules": None,
            "tool_risk": None,
            "conversation_gate": policy.to_snapshot(),
        },
    }
    rows.run.runtime_policy_source = rows.conversation.runtime_policy_source = "stored"
    rows.request.run_count = 1
    await db.commit()
    await room_waits.decide_room_approval(
        db, approval, decisions=[{"type": "reject"}], actor=rows.actor
    )
    await db.commit()
    monkeypatch.setattr(site, "runs_on_worker", AsyncMock(return_value=False))
    await dispatch_room_assignment(db, rows.assignment.id)
    await db.commit()
    await db.refresh(approval)
    assert approval.resumed_run_id is not None
    child = await db.get_one(ConversationRun, approval.resumed_run_id)
    assert child.parent_run_id == approval.run_id == rows.run.id
    from tests.rooms.room_result_grade_fixture import assert_run_output_grade

    await assert_run_output_grade(db, child.id, at_claim=False, current=False)
    context = await room_context_for_run(db, child.id, actor=rows.actor)
    assert await room_approval_decision_audited(db, context, resumed=approval)

    audit = (
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.target_id == str(approval.id),
                AuditEvent.action == "approval.decided",
            )
        )
    ).one()
    assert isinstance(audit.event_metadata, dict)
    audit.event_metadata = {**audit.event_metadata, "status": "approved"}
    await db.flush()
    assert not await room_approval_decision_audited(db, context, resumed=approval)
