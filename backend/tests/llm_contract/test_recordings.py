"""The repository is public: a recording holds nothing but the listed fields and fixed values."""

from __future__ import annotations

import copy
from datetime import date, timedelta
from typing import Any

import pytest

from scripts.record_llm_contract import problems, shape
from tests.llm_contract.conftest import RECORD_AGAIN, old_recordings
from tests.llm_contract.recordings import EVERY, HANDWRITTEN, RECORDED


@pytest.mark.parametrize("name", EVERY)
def test_a_recording_holds_nothing_that_may_not_be_public(name: str) -> None:
    assert problems(EVERY[name]) == [], (
        f"지어낸 값으로 바꾸거나 다시 녹화하세요: {RECORD_AGAIN} {name}\n"
        "게이트웨이가 새로 보내는 항목이면 공개해도 되는지 본 뒤 "
        "scripts/record_llm_contract.py의 목록에 더하세요."
    )


def test_no_recorded_answer_hides_behind_a_handwritten_one() -> None:
    assert not RECORDED.keys() & HANDWRITTEN.keys()


@pytest.mark.parametrize("name", RECORDED)
def test_the_known_formats_include_the_recorded_answer(name: str) -> None:
    recording = RECORDED[name]

    assert shape(recording["response"]) in recording["shapes"]


NEW_FIELDS = {
    "a name": ("server", "gateway-7"),
    "an empty one": ("server", None),
    "the provider's own": ("provider_specific_fields", {}),
    "text that became an object": ("content", {"text": "안녕"}),
    "text that became a list": ("content", ["안녕"]),
}
ADDRESSES = {
    "a web address": ["https://llm.corp.example/v1"],
    "a host name": ["주소는llm.corp.example입니다"],
    "a short host name": ["corp.example에 물어보세요"],
    "a host name with an underscore": ["llm_gateway.corp.example"],
    "an IP address": ["주소는10.20.30.40입니다"],
    "an email address": ["me@localhost"],
    "a host name cut by the stream": ["주소는 llm.co", "rp.example"],
}


@pytest.mark.parametrize(("field", "value"), NEW_FIELDS.values(), ids=NEW_FIELDS)
def test_a_field_that_is_not_in_the_list_is_found(field: str, value: Any) -> None:
    recording = copy.deepcopy(RECORDED["stream"])
    recording["response"][1]["choices"][0]["delta"][field] = value

    assert problems(recording) == [f"목록에 없는 항목: response[].choices[].delta.{field}"]


def test_a_new_name_in_the_known_formats_is_found() -> None:
    recording = copy.deepcopy(RECORDED["stream"])
    recording["shapes"][-1][0]["choices"][0]["delta"]["server"] = "text"

    assert problems(recording) == ["목록에 없는 항목: shapes[][].choices[].delta.server"]


@pytest.mark.parametrize("pieces", ADDRESSES.values(), ids=ADDRESSES)
def test_an_address_in_an_answer_is_found(pieces: list[str]) -> None:
    recording = copy.deepcopy(RECORDED["stream"])
    for event, piece in zip(recording["response"], pieces, strict=False):
        event["choices"][0]["delta"]["content"] = piece

    assert problems(recording) == ["주소나 키가 든 항목: response[].choices[].delta.content"]


def test_the_name_of_another_model_is_found() -> None:
    recording = copy.deepcopy(RECORDED["stream"])
    recording["response"][0]["model"] = "team-a/claude-sonnet-5-5"

    assert problems(recording) == ["요청한 모델과 다른 이름: response.model"]


@pytest.mark.parametrize("field", ["id", "created"])
def test_a_real_id_or_time_is_found(field: str) -> None:
    recording = copy.deepcopy(RECORDED["stream"])
    recording["response"][1][field] = "chatcmpl-9d790c8a" if field == "id" else 1_798_063_879

    assert problems(recording) == [f"고정값이 아닌 항목: response[].{field}"]


def test_a_real_signature_call_id_or_error_text_is_found() -> None:
    thinking = copy.deepcopy(RECORDED["thinking"])
    signed = thinking["response"][1]["choices"][0]["delta"]["thinking_blocks"][0]
    signed["signature"] = "CAQS8gQKFQgk"
    call = copy.deepcopy(RECORDED["one_tool_call"])
    call["response"][0]["choices"][0]["delta"]["tool_calls"][0]["id"] = "tooluse_kRt0hIip"
    rejected = copy.deepcopy(RECORDED["over_limit"])
    rejected["response"]["error"]["message"] = "team budget of kim"

    fixed = "고정값이 아닌 항목: response"
    assert problems(thinking) == [f"{fixed}[].choices[].delta.thinking_blocks[].signature"]
    assert problems(call) == [f"{fixed}[].choices[].delta.tool_calls[].id"]
    assert problems(rejected) == [f"{fixed}.error.message"]


def test_the_question_and_the_file_itself_are_checked_too() -> None:
    recording = copy.deepcopy(RECORDED["one_tool_call"])
    recording["request"]["user"] = "kim"
    recording["request"]["messages"][0]["content"] = "llm.corp.example을 열어 주세요."
    recording["request"]["tools"][0]["function"]["parameters"]["$id"] = "https://corp.example"
    recording["headers"] = {"server": "nginx"}

    assert sorted(problems(recording)) == [
        "목록에 없는 항목: headers",
        "목록에 없는 항목: request.user",
        "주소나 키가 든 항목: request.messages[].content",
        "주소나 키가 든 항목: request.tools[].function.parameters",
    ]


def test_recordings_are_old_after_sixty_days() -> None:
    newest = max(date.fromisoformat(one["recorded_on"]) for one in RECORDED.values())

    assert old_recordings(newest + timedelta(days=61)) == list(RECORDED)
    oldest = min(date.fromisoformat(one["recorded_on"]) for one in RECORDED.values())
    assert old_recordings(oldest + timedelta(days=60)) == []
