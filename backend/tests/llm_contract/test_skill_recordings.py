"""Published cases contain measured replies. The recorder itself only gets invented data here."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import create_autospec

import httpx
import pytest

from app.agent_runtime.runtime.tool_result_boundary import marks
from scripts import record_skill_evaluation as recorder
from tests.llm_contract import conftest, recordings
from tests.llm_contract.skill_cases import JOBS

PRIVATE = "invented_private_value"


def test_all_measured_scenarios_are_present_and_expire_independently_of_chat() -> None:
    trials = recordings.SKILL_RECORDED
    for job in JOBS:
        for variant in ("without_skill", "with_skill", "wrong"):
            name = f"{job.slug}-{variant}"
            assert name in trials, f"실측 녹화본이 없습니다. {name}"
            recorded = date.fromisoformat(trials[name]["recorded_on"])
            assert name not in conftest.old_recordings(recorded + timedelta(days=60), trials)
            assert name in conftest.old_recordings(recorded + timedelta(days=61), trials)


def test_only_old_skill_recordings_report_the_skill_renewal_process(monkeypatch) -> None:
    monkeypatch.setattr(conftest, "today", lambda: date(2027, 4, 7))
    monkeypatch.setattr(conftest, "RECORDED", {"chat": {"recorded_on": "2027-04-01"}})
    monkeypatch.setattr(conftest, "SKILL_RECORDED", {"sales": {"recorded_on": "2026-12-26"}})
    monkeypatch.setenv("GITHUB_JOB", "guards")
    reporter = create_autospec(pytest.TerminalReporter, instance=True)
    conftest.pytest_terminal_summary(reporter)
    [warning] = reporter.write_line.call_args_list
    [line] = warning.args
    assert "::warning::" in line and "sales" in line and "동의" in line
    assert "docs/e2e-coverage.md" in line and conftest.RECORD_AGAIN not in line


@pytest.mark.parametrize("path", sorted(recorder.RECORDED.glob("*.json")), ids=lambda p: p.stem)
def test_public_trial(path: Path) -> None:
    recording = json.loads(path.read_bytes())
    found = recorder.problems(recording)
    assert not found, (
        f"{path.name}에 공개할 수 없는 값이 있습니다. 승인된 가상 과제로 다시 녹화하세요."
    )
    assert path.stem == f"{recording['skill']}-{recording['scenario']}"


def _request(identifier: str, text: str) -> dict:
    before, after = marks(identifier)
    return {
        "model": recorder.MODEL,
        "messages": [
            {"role": "assistant", "tool_calls": [{"id": identifier}]},
            {"role": "tool", "tool_call_id": identifier, "content": f"{before}\n{text}\n{after}"},
        ],
    }


def test_replacing_provider_ids_preserves_the_request_but_altering_the_result_does_not() -> None:
    request = _request("original", "orders.csv")
    original = deepcopy(request)
    value = recorder.request_sha256(request)
    assert request == original
    assert value == recorder.request_sha256(_request("call_recorded_1", "orders.csv"))
    assert value != recorder.request_sha256(_request("original", "summary.csv"))
    request["messages"][-1]["content"] = "orders.csv"
    assert value != recorder.request_sha256(request)


def _turn(purpose: str, content: str) -> dict:
    return {
        "purpose": purpose,
        "status": 200,
        "request": {"model": recorder.MODEL, "messages": [{"role": "user", "content": PRIVATE}]},
        "response": {
            "model": recorder.MODEL,
            "id": PRIVATE,
            "created": 1_800_000_000,
            "provider_specific_fields": {"name": PRIVATE},
            "choices": [{"message": {"role": "assistant", "content": content}}],
        },
    }


def _record(turns: list[dict]) -> dict:
    return recorder.recording_of("sales-rollup", "with_skill", turns, (PRIVATE,))


def test_rejects_a_second_grade_or_work_after_grading() -> None:
    start = [_turn("agent", "summary.csv"), _turn("grade", '{"goal_met":1}')]
    for tail in (start, start[1:]):
        with pytest.raises(ValueError, match="채점"):
            _record(start + tail)


def _exchange(purpose: str, **headers: str) -> tuple[str, bytes, httpx.Response]:
    turn = _turn(purpose, "orders.csv" if purpose == "agent" else '{"goal_met":1}')
    body = turn["request"] | {
        "cache": {"no-cache": True},
        "disable_fallbacks": True,
        "num_retries": 0,
    }
    response = turn["response"] | {"service_tier": PRIVATE, "system_fingerprint": PRIVATE}
    metadata = {
        "x-litellm-attempted-fallbacks": "0",
        "x-litellm-model-group": recorder.MODEL,
        "x-litellm-call-id": PRIVATE,
    }
    return (
        purpose,
        json.dumps(body).encode(),
        httpx.Response(200, json=response, headers=metadata | headers),
    )


def test_prepare_from_captured_responses_without_persisting_metadata() -> None:
    captured = [_exchange("agent"), _exchange("grade")]
    trial = recorder.from_responses("sales-rollup", "without_skill", captured, (PRIVATE,))
    assert PRIVATE not in json.dumps(trial)
    for turn, (purpose, request, _) in zip(trial["turns"], captured, strict=True):
        assert turn["purpose"] == purpose
        assert turn["request_sha256"] == recorder.request_sha256(json.loads(request))
        assert turn["response"]["choices"][0]["message"]["content"] == (
            "orders.csv" if purpose == "agent" else '{"goal_met":1}'
        )


@pytest.mark.parametrize(
    "header", ["cache-key", "cache-hit", "attempted-fallbacks", "attempted-retries", "model-group"]
)
def test_uncertain_provenance_is_not_saved_as_a_direct_reply(header: str) -> None:
    supplied = "true" if header == "cache-hit" else "1"
    replies = [_exchange("agent", **{f"x-litellm-{header}": supplied}), _exchange("grade")]
    with pytest.raises(ValueError, match="모델"):
        recorder.from_responses("sales-rollup", "without_skill", replies, (PRIVATE,))


def test_two_tool_calls_keep_distinct_public_ids_and_only_the_answers_are_saved(
    tmp_path: Path,
) -> None:
    turns = []
    for index, path in enumerate(("/skills/sales-rollup/SKILL.md", "/outputs/summary.csv")):
        turn = _turn("agent", "")
        turn["response"]["choices"][0]["message"]["tool_calls"] = [
            {
                "id": f"{PRIVATE}_{index}",
                "function": {"name": "read_file", "arguments": json.dumps({"file_path": path})},
            }
        ]
        turns.append(turn)
    turns.extend([_turn("agent", "summary.csv\nmug,870"), _turn("grade", '{"goal_met":1}')])
    saved = recorder.save(_record(turns), (PRIVATE,), folder=tmp_path).read_text()
    assert PRIVATE not in saved
    assert "1800000000" not in saved
    trial = json.loads(saved)
    for index, turn in enumerate(trial["turns"][:2], start=1):
        message = turn["response"]["choices"][0]["message"]
        assert message["tool_calls"][0]["id"] == f"call_recorded_{index}"
        assert message["tool_calls"][0]["function"]["name"] == "read_file"
    assert trial["turns"][-1]["response"]["choices"][0]["message"]["content"] == '{"goal_met":1}'


@pytest.mark.parametrize(
    "text",
    [
        PRIVATE,
        "local@host",
        "corp.orders.csv",
        "summary.csv.corp",
        "https://summary.csv",
        "other.py",
        "colors.tsv",
        "CLEAN.PY",
    ],
)
def test_rejected_text_is_not_written_or_repeated_in_errors(text: str) -> None:
    with pytest.raises(ValueError, match="비공개") as error:
        _record([_turn("agent", "orders.csv"), _turn("grade", text)])
    assert text not in str(error.value)


@pytest.mark.parametrize(
    ("section", "name", "value"),
    [
        ("trial", "headers", {"x-example": PRIVATE}),
        ("trial", "skill", PRIVATE),
        ("trial", "recorded_on", "2026-12-27T01:02:03"),
        ("turn", "request_sha256", "user message"),
        ("turn", "purpose", PRIVATE),
        ("turn", "shapes", [{"unknown": PRIVATE}]),
        ("response", "model", "department/model"),
        ("response", "id", PRIVATE),
        ("response", "provider_specific_fields", {}),
        ("response", "server", PRIVATE),
        ("response", "created", 1_800_000_000),
    ],
)
def test_save_rechecks_even_a_prepared_trial(
    tmp_path: Path, section: str, name: str, value: object
) -> None:
    recording = _record([_turn("agent", "summary.csv"), _turn("grade", '{"goal_met":1}')])
    turn = recording["turns"][0]
    {"trial": recording, "turn": turn, "response": turn["response"]}[section][name] = value
    with pytest.raises(ValueError, match=".+") as error:
        recorder.save(recording, (), folder=tmp_path)
    assert PRIVATE not in str(error.value)
    assert not any(tmp_path.iterdir())


def test_an_unknown_field_is_rejected_before_reducing_the_recording() -> None:
    turn = _turn("agent", "orders.csv")
    turn["response"]["choices"][0]["unexpected"] = True
    with pytest.raises(ValueError, match="허용하지 않은"):
        _record([turn, _turn("grade", '{"goal_met":1}')])


def test_failed_calls_and_trials_with_no_grade_are_not_recorded() -> None:
    with pytest.raises(ValueError, match="채점"):
        _record([_turn("agent", "summary.csv")])
    turn = _turn("grade", "summary.csv")
    turn["status"] = 500
    with pytest.raises(ValueError, match="응답 코드"):
        _record([_turn("agent", "summary.csv"), turn])


def _reply_with_empty_provider_fields() -> dict:
    turn = _turn("agent", "orders.csv")
    choice = turn["response"]["choices"][0]
    choice["logprobs"] = None
    choice["message"].update(annotations=[], refusal=None)
    turn["response"]["usage"] = {
        "prompt_tokens": 81,
        "completion_tokens": 15,
        "completion_tokens_details": {
            "accepted_prediction_tokens": 0,
            "audio_tokens": 0,
            "rejected_prediction_tokens": 0,
        },
        "prompt_tokens_details": {"audio_tokens": 0},
    }
    return turn


def test_empty_gateway_details_are_omitted_without_changing_tool_or_token_values() -> None:
    turn = _reply_with_empty_provider_fields()
    response = _record([turn, _turn("grade", '{"goal_met":1}')])["turns"][0]["response"]
    message = response["choices"][0]["message"]
    assert message["content"] == "orders.csv"
    assert "annotations" not in message and "refusal" not in message
    assert "logprobs" not in response["choices"][0]
    assert response["usage"]["completion_tokens"] == 15
    assert "audio_tokens" not in response["usage"]["prompt_tokens_details"]


@pytest.mark.parametrize(
    ("key", "field", "value"),
    [
        ("choice", "logprobs", {}),
        ("message", "refusal", "explained"),
        ("message", "annotations", [PRIVATE]),
        ("completion", "accepted_prediction_tokens", 1),
        ("completion", "audio_tokens", False),
        ("completion", "rejected_prediction_tokens", 0.0),
        ("prompt", "audio_tokens", "0"),
    ],
)
def test_unexpected_detail_is_not_silently_discarded(key: str, field: str, value: object) -> None:
    turn = _reply_with_empty_provider_fields()
    choice = turn["response"]["choices"][0]
    usage = turn["response"]["usage"]
    {
        "choice": choice,
        "message": choice["message"],
        "completion": usage["completion_tokens_details"],
        "prompt": usage["prompt_tokens_details"],
    }[key][field] = value
    with pytest.raises(ValueError, match="허용하지 않은"):
        _record([turn, _turn("grade", '{"goal_met":1}')])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("reasoning_content", "reasoning"),
        ("thinking_blocks", [{"thinking": "reasoning"}]),
    ],
)
def test_only_the_public_assistant_response_and_tool_calls_are_recorded(
    field: str, value: object
) -> None:
    turn = _turn("agent", "orders.csv")
    turn["response"]["choices"][0]["message"][field] = value
    with pytest.raises(ValueError, match="허용하지 않은"):
        _record([turn, _turn("grade", '{"goal_met":1}')])


def test_tool_argument_text_is_checked_after_reading_its_json() -> None:
    turn = _turn("agent", "")
    turn["response"]["choices"][0]["message"]["tool_calls"] = [
        {
            "id": "original",
            "function": {"name": "read_file", "arguments": r'{"file_path":"team\u002eexample"}'},
        }
    ]
    with pytest.raises(ValueError, match="비공개"):
        _record([turn, _turn("grade", '{"goal_met":1}')])
