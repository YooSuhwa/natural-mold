"""The Room control parser keeps public targets in their reviewed operation and room."""

import sys
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from ag_ui.core import RunAgentInput

from app.exceptions import ValidationError
from app.services.room_commands import _COMMAND, _parse

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from rooms_contract.entry_controls import COMMAND_FIELDS, command_fields  # noqa: E402


def test_every_room_control_reviews_its_actual_wire_fields() -> None:
    schema = _COMMAND.json_schema()
    assert command_fields(schema) == COMMAND_FIELDS
    # Widening one operation is a contract change even when a sibling accepts that field.
    widened = deepcopy(schema)
    changes = widened["$defs"]["RoomDelete"]
    changes["properties"]["text"] = {"type": "string"}
    assert command_fields(widened)["room_delete"] - COMMAND_FIELDS["room_delete"] == {"text"}
    changes["additionalProperties"] = True
    assert ".*" in command_fields(widened)["room_delete"]
    recipient = deepcopy(schema)
    recipient["$defs"]["RoomRecipient"]["properties"]["bindingId"] = {"type": "string"}
    assert command_fields(recipient)["room_post"] - COMMAND_FIELDS["room_post"] == {
        "recipientIds[].bindingId"
    }
    answer = deepcopy(schema)
    answer["$defs"]["RoomOptionAnswer"]["properties"]["text"] = {"type": "string"}
    assert command_fields(answer)["room_answer"] - COMMAND_FIELDS["room_answer"] == {
        "answer[kind=option].text"
    }


def test_control_thread_operation_and_client_nonce_belong_to_the_same_room_command() -> None:
    room = uuid4()
    nonce = uuid4()
    control = {"operation": "room_post", "clientRequestId": str(nonce), "text": "hello"}
    value = {
        "threadId": str(room),
        "runId": f"mctl1:room_post:{nonce}",
        "protocolVersion": "1.0",
        "messages": [],
        "state": {},
        "tools": [],
        "context": [],
        "forwardedProps": {"moldy": control},
    }
    assert _parse(room, RunAgentInput.model_validate(value)).client_request_id == nonce
    for substitution in (
        {"threadId": str(uuid4())},
        {"runId": str(uuid4())},
        {"runId": f"mctl1:room_edit:{nonce}"},
        {"runId": f"mctl1:room_post:{uuid4()}"},
        {"parentRunId": str(uuid4())},
        {"messages": [{"id": str(uuid4()), "role": "user", "content": "unchecked"}]},
        {"forwardedProps": {"moldy": {**control, "conversationId": str(uuid4())}}},
    ):
        with pytest.raises(ValidationError) as denied:
            _parse(room, RunAgentInput.model_validate({**value, **substitution}))
        assert denied.value.code == "ROOM_COMMAND_INVALID"
