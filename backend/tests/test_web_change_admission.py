from dataclasses import replace
from uuid import uuid4

import pytest

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, require_admitted
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs.inbox import UserSteer, inbox_gate_value
from app.models.conversation_run_input import JsonValue
from tests.test_conversation_inbox import OWNER


async def test_checked_instruction_cannot_be_retargeted_or_extended() -> None:
    policy = GatePolicy(OWNER.tenant_id, "enforce")
    marker = "example@example.invalid"
    post = UserSteer(
        uuid4(), uuid4(), OWNER, uuid4(), marker, check_current_policy=True, change_binding="a" * 64
    )
    scope, value = inbox_gate_value(post)
    safe, proof = await admit(policy, scope, value)
    assert marker not in str(safe)
    assert proof.outcome == "redacted"
    assert require_admitted(proof, scope, safe, policy_version=policy.version) is proof
    for key, replacement in (
        ("run_id", str(uuid4())),
        ("text", marker),
        ("change_binding", "b" * 64),
    ):
        with pytest.raises(GateRejected) as failure:
            require_admitted(
                proof, scope, {**safe, key: replacement}, policy_version=policy.version
            )
        assert failure.value.reason == GateReason.INVALID_ADMISSION
    extras: list[dict[str, JsonValue]] = [
        {"resources": {}},
        {"attachment_ids": [str(uuid4())]},
        {"queued_extras": {}},
        {"note": "extra"},
        {"check_current_policy": False},
    ]
    for extra in extras:
        with pytest.raises(GateRejected) as failure:
            await admit(policy, scope, {**value, **extra})
        assert failure.value.reason == GateReason.UNSUPPORTED_FIELD
    with pytest.raises(GateRejected) as failure:
        await admit(replace(policy, action="block"), scope, value)
    assert failure.value.reason == GateReason.POLICY_BLOCKED
