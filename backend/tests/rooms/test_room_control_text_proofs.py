"""A text answer or supplement belongs to one native wait/attempt and dispatch boundary."""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    RoomTextScope,
    admitted_room_text_digest,
    inspect_room_text,
    read_room_text_policy,
    verify_room_text_digest,
)
from tests.rooms.direct_work_fixture import make_direct_work


async def test_native_answer_and_held_followup_proofs_cannot_be_readdressed(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    scene = await make_direct_work(db)
    policy = await read_room_text_policy(db, scene.actor.tenant_id)
    answer = RoomTextScope(
        tenant_id=scene.actor.tenant_id,
        org_id=scene.actor.org_id,
        room_id=scene.room.id,
        actor_user_id=scene.actor.user_id,
        member_period_id=scene.period.id,
        command_id=uuid4(),
        command_digest="f" * 64,
        operation="answer",
        target_id=uuid4(),
        target_version=1,
        audience="requester",
        request_id=uuid4(),
        assignment_id=uuid4(),
        interrupt_id=uuid4().hex,
    )
    held = replace(
        answer,
        operation="followup",
        target_id=uuid4(),
        command_id=uuid4(),
        interrupt_id=None,
        task_id=uuid4(),
        attempt_no=2,
        thread_id=scene.message.thread_id,
        target_agent_ids=(scene.agents[0].id,),
        followup_placement="held",
        followup_target_digest="c" * 64,
        followup_sequence=2,
    )
    for scope, changed in (
        (
            answer,
            [
                replace(answer, interrupt_id=uuid4().hex),
                replace(answer, target_version=2),
                replace(answer, target_id=uuid4()),
            ],
        ),
        (
            held,
            [
                replace(held, task_id=uuid4()),
                replace(held, followup_sequence=1),
                replace(held, attempt_no=3),
                replace(held, followup_target_digest="b" * 64),
                replace(held, followup_placement="running"),
            ],
        ),
    ):
        proof = await inspect_room_text(scope, policy, "Continue.")
        digest = admitted_room_text_digest(scope, proof)
        for claim in (
            scope,
            *changed,
            replace(scope, assignment_id=uuid4()),
            replace(scope, request_id=uuid4()),
        ):
            if claim != scope:
                with pytest.raises(GateRejected):
                    verify_room_text_digest(
                        claim,
                        text=proof.text,
                        policy_version=policy.version,
                        semantic_digest=room_policy_semantic_digest(policy),
                        detector=policy.detector_version,
                        digest=digest,
                    )
                continue
            verify_room_text_digest(
                scope,
                text=proof.text,
                policy_version=policy.version,
                semantic_digest=room_policy_semantic_digest(policy),
                detector=policy.detector_version,
                digest=digest,
            )
    for invalid in (
        {"audience": "room"},
        {"interrupt_id": "line\nbreak"},
        {"task_id": uuid4()},
        {"followup_sequence": 1},
        {"request_id": None},
    ):
        with pytest.raises(GateRejected):
            replace(answer, **invalid)
    with pytest.raises(GateRejected):
        replace(held, followup_placement="queued")
