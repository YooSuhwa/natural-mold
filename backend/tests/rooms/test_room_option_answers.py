"""Submit and resume a single-choice Room ask_user tool through its public command."""

from uuid import uuid4

import pytest
from httpx import AsyncClient, Response

from app.conversation_gate.policy import GatePolicy
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.model import Model
from app.services import room_answer_options
from app.services.room_answer_source import RoomAnswerSlot, read_room_answer_slot
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.test_room_answer_commands import (
    _answer_form,
    _assert_current_question_resume,
    _count,
    _pause,
    _receipt,
)
from tests.rooms.test_room_message_commands import send
from tests.rooms.test_room_retry_versions import scene

__all__ = ["scene"]

CHOICES = ("MondayMorning", "FridayAfternoon")


async def test_selected_label_reaches_native_tool_from_the_worker(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _assert_current_question_resume(scene, client, monkeypatch, choices=CHOICES)


async def test_custom_text_on_choice_question_reaches_native_tool_from_the_worker(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _assert_current_question_resume(
        scene, client, monkeypatch, choices=CHOICES, custom_option_text=True
    )


async def test_selected_ordinal_requires_unchanged_display_and_its_exact_receipt(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = await _pause(client, scene, monkeypatch, choices=CHOICES)
    key, room = str(uuid4()), str(scene.room.id)

    async def submit(choice: dict[str, object], *, token: str = target.answer_token) -> Response:
        return await send(
            client,
            room,
            "room_answer",
            key=key,
            assignmentId=str(target.assignment_id),
            waitId=str(target.wait_id),
            answerToken=token,
            answer=choice,
        )

    selected = {"kind": "option", "optionIndex": 1}
    assert (await submit(selected, token="0" * 64)).status_code == 409
    for bad in (True, "1", 2, -1):
        assert (await submit({"kind": "option", "optionIndex": bad})).status_code == 422
    assert (await submit({**selected, "text": CHOICES[1]})).status_code == 422
    assert await _count() == 0

    # The requester saw both labels before a credential change. Even selecting the
    # other label must not consume an option form whose available choices changed.
    async with TestSession() as db:
        model = await db.get_one(Model, scene.agents[0].model_id)
        old_url = model.base_url
        model.base_url = f"https://fixture:{CHOICES[0]}@example.invalid/v1"
        await db.commit()
    denied = await submit(selected)
    assert denied.status_code == 422 and CHOICES[0] not in denied.text
    assert (await submit({"kind": "text", "text": "A different time"})).status_code == 422
    assert await _answer_form(scene, target.assignment_id, target.wait_id, choices=CHOICES) is None
    assert await _count() == 0
    async with TestSession() as db:
        model = await db.get_one(Model, scene.agents[0].model_id)
        model.base_url = old_url
        agent = await db.get_one(Agent, scene.agents[0].id)
        old_models = agent.model_fallback_list
        agent.model_fallback_list = [str(uuid4())]
        await db.commit()
    assert (await submit(selected)).status_code == 422
    assert await _answer_form(scene, target.assignment_id, target.wait_id, choices=CHOICES) is None
    assert await _count() == 0
    async with TestSession() as db:
        agent = await db.get_one(Agent, scene.agents[0].id)
        agent.model_fallback_list = old_models
        await db.commit()

    receipt = _receipt(await submit(selected), target, CHOICES[1])
    assert _receipt(await submit(selected), target, CHOICES[1]) == receipt
    assert (await submit({"kind": "option", "optionIndex": 0})).status_code == 409
    assert await _count() == 1


async def test_credential_changed_during_display_withholds_previously_checked_labels(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = await _pause(client, scene, monkeypatch, choices=CHOICES)
    check = room_answer_options.check_option_display

    async def rotate_after_display(
        slot: RoomAnswerSlot, policy: GatePolicy, secrets: tuple[str, ...]
    ) -> None:
        await check(slot, policy, secrets)
        async with TestSession() as db:
            model = await db.get_one(Model, scene.agents[0].model_id)
            model.base_url = f"https://fixture:{CHOICES[1]}@example.invalid/v1"
            await db.commit()

    monkeypatch.setattr(room_answer_options, "check_option_display", rotate_after_display)
    async with TestSession() as db:
        with pytest.raises(ConflictError) as changed:
            await read_room_answer_slot(
                db,
                scene.actor,
                room_id=scene.room.id,
                assignment_id=target.assignment_id,
                wait_id=target.wait_id,
                authz=scene.authz,
            )
    assert changed.value.code == "ROOM_ANSWER_CHANGED"
    assert await _count() == 0
