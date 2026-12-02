"""Company observation and per-entity controls use the production detector and receipt path."""

import hashlib
import json
from dataclasses import replace
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, inspect_with_observations, validate_proof
from app.conversation_gate.policy import CompanyMinimum, Direction, GatePolicy
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.schemas.conversation_gate import ConversationGateConfig, ConversationGateUpdate
from tests.authz.g03_support import ag_ui_run_input
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_contract import _body, _scope
from tests.test_conversation_gate_web_input_shapes import _endpoint, _publish_policy
from tests.test_conversation_gate_web_input_shapes import draft as draft

EMAIL = "sample-contact@example.invalid"


@pytest.mark.usefixtures("detached_reader")
@pytest.mark.parametrize(("text", "count"), [(EMAIL, 1), ("All done.", 0)])
async def test_observed_send_has_one_atomic_body_free_audit_after_retry(
    db: AsyncSession, client: AsyncClient, draft: Conversation, text: str, count: int
) -> None:
    await _publish_policy(db, ConversationGateConfig(web_mode="observe"))
    command = ag_ui_run_input(
        draft.id,
        runId="observed-run",
        messages=[{"id": "message", "role": "user", "content": text}],
    )
    for _ in range(2):
        response = await client.post(_endpoint(draft.id), json=command)
        assert response.status_code == 200, response.text
    (audit,) = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == "conversation.message_send"))
    ).all()
    assert audit.event_metadata is not None
    assert audit.event_metadata["observed_counts"] == ({"EMAIL": count} if count else {})
    assert audit.event_metadata["decision"] == "allowed"
    assert text not in json.dumps(audit.event_metadata)
    assert set(audit.event_metadata) == {"decision", "policy_version", "observed_counts"}


@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_type_override_observes_only_selected_entity_and_preserves_company_minimum(
    direction: Direction,
) -> None:
    text = f"Reply to {EMAIL} or call 010-1234-5678."
    p = GatePolicy(uuid4(), "enforce", entity_actions=(("EMAIL", "observe"),))
    projected, observations = await inspect_with_observations(p, text, direction=direction)
    assert EMAIL in projected
    assert "010-1234-5678" not in projected
    assert observations == (("EMAIL", 1),)
    locked = replace(p, minimums=(CompanyMinimum(direction, ("common",), ("EMAIL",), "redact"),))
    projected, observations = await inspect_with_observations(locked, text, direction=direction)
    assert EMAIL not in projected and observations == ()
    for blocked in (
        replace(p, entity_actions=(("EMAIL", "block"),)),
        replace(p, minimums=(CompanyMinimum(direction, ("common",), ("EMAIL",), "block"),)),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_with_observations(blocked, text, direction=direction)
        assert denied.value.reason == GateReason.POLICY_BLOCKED


async def test_observation_counts_bound_to_admission_proof() -> None:
    scope = _scope()
    _, proof = await admit(GatePolicy(scope.tenant_id, "observe"), scope, _body(EMAIL))
    assert proof.observed_counts == (("EMAIL", 1),)
    with pytest.raises(GateRejected) as invalid:
        validate_proof(replace(proof, observed_counts=(("PERSON", 8),)))
    assert invalid.value.reason == GateReason.INVALID_ADMISSION


def test_original_pins_restore_with_same_version_and_extensions_cannot_be_dropped() -> None:
    p = GatePolicy(uuid4(), "enforce")
    old = p.to_snapshot()
    assert "output_hold" not in old and "entity_actions" not in old
    fields = {k: v for k, v in old.items() if k != "version"}
    encoded = json.dumps(["conversation-gate-v1", fields], sort_keys=True, separators=(",", ":"))
    assert hashlib.sha256(encoded.encode()).hexdigest() == old["version"]
    assert GatePolicy.from_snapshot(p.tenant_id, old) == p
    extended = replace(p, output_hold="complete", entity_actions=(("PERSON", "observe"),))
    snap = extended.to_snapshot()
    assert GatePolicy.from_snapshot(p.tenant_id, snap) == extended
    for key in ("entity_actions", "output_hold"):
        weakened = dict(snap)
        del weakened[key]
        with pytest.raises(GateRejected):
            GatePolicy.from_snapshot(p.tenant_id, weakened)


def test_older_company_client_preserves_explicit_options_and_clear_is_intentional() -> None:
    config = ConversationGateConfig(
        web_mode="enforce", entity_actions={"PERSON": "observe"}, output_hold="complete"
    )
    old = config.model_dump(exclude={"entity_actions", "output_hold"})
    update = ConversationGateUpdate.model_validate(old)
    assert update.with_existing_options(config).model_dump() == config.model_dump()
    cleared = ConversationGateUpdate.model_validate(
        {**old, "entity_actions": {}, "output_hold": "progressive"}
    )
    assert cleared.with_existing_options(config).entity_actions == {}
    assert cleared.with_existing_options(config).output_hold == "progressive"
