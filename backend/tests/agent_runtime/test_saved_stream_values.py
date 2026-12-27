from __future__ import annotations

import hashlib
import json

import pytest

from app.agent_runtime.protocol_events import format_protocol_sse, stored_protocol_event
from app.agent_runtime.recovery_stream import state_fingerprint
from app.services.room_timeline_observation import encode_frame


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (-(2**63) - 1, "-9223372036854775809"),
        (-(2**63), -(2**63)),
        (2**64 - 1, 2**64 - 1),
        (2**64, "18446744073709551616"),
    ],
)
def test_resumed_answer_stays_in_one_event_without_losing_large_values(
    value: int, shown: str | int
) -> None:
    answer = "두 지점의 결과\n다음 줄도 같은 답변입니다."
    event = stored_protocol_event(
        run_id="saved-run",
        thread_id="saved-thread",
        seq=4,
        method="values",
        data={"answer": answer, "details": [{"number": value, "pending": False}]},
    )

    id_line, method, data, end = format_protocol_sse(event, cursor="after-edit").splitlines()

    assert id_line == "id: after-edit"
    assert method == "event: message" and end == ""
    assert data.startswith("data: ")
    parsed = json.loads(data.removeprefix("data: "))
    assert parsed["params"]["data"] == {
        "details": [{"number": shown, "pending": False}],
        "answer": answer,
    }
    assert parsed["params"]["data"]["details"][0]["pending"] is False


def test_saved_answer_matches_the_previous_checkpoint_after_reordering() -> None:
    saved = '{"args":{"amount":5,"unit":"원"},"reply":"수정 승인","seen":true}'
    state = {"seen": True, "reply": "수정 승인", "args": {"unit": "원", "amount": 5}}
    previous = hashlib.sha256(saved.encode()).digest()

    assert state_fingerprint(state) == previous
    assert state_fingerprint({**state, "reply": "거절"}) != previous


def test_room_answer_remains_a_single_utf8_frame() -> None:
    reply = "승인했습니다.\r\n다음 단계도 확인해 주세요."
    frame = encode_frame({"reply": reply, "pending": False})

    assert frame.startswith(b"data: ") and frame.endswith(b"\n\n")
    assert frame.count(b"\n") == 2
    assert json.loads(frame.removeprefix(b"data: ")) == {"reply": reply, "pending": False}
