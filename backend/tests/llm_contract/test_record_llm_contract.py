"""The recorder saves nothing that may not be public, and the check needs three misses to speak."""

from __future__ import annotations

import copy
import json
import socket
import sys
from collections.abc import Callable
from contextlib import suppress
from itertools import cycle
from pathlib import Path
from typing import Any

import httpx
import pytest

from scripts import record_llm_contract as recorder
from scripts.record_llm_contract import DONE
from tests.llm_contract.conftest import no_network
from tests.llm_contract.recordings import RECORDED
from tests.quarantine import today

type Run = Callable[..., int]
KEY = "sk-real-key"
FRESH = {"x-litellm-attempted-fallbacks": "0", "x-litellm-model-group": "claude-sonnet-5-5"}


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Run:
    """Run the command against a gateway that gives the answers in turn, and count the calls."""
    client = httpx.Client
    monkeypatch.setenv("LITELLM_BASE_URL", "https://llm.corp.example/v1")
    monkeypatch.setenv("LITELLM_API_KEY", KEY)
    monkeypatch.setattr(recorder, "RECORDED", tmp_path)
    monkeypatch.setattr(recorder, "AT_ONCE", 1)

    def start(*arguments: str, answers: list[Any], headers: dict[str, str] = FRESH) -> int:
        turns, calls = cycle(answers), []

        def respond(request: httpx.Request) -> httpx.Response:
            asked = json.loads(request.content)
            assert request.url == "https://llm.corp.example/v1/chat/completions"
            assert request.headers["authorization"] == f"Bearer {KEY}"
            assert asked.pop("cache") == {"no-cache": True} and asked.pop("disable_fallbacks")
            calls.append(asked)
            answer = next(turns)
            if isinstance(answer, int):
                return httpx.Response(answer, json=RECORDED["over_limit"]["response"])
            if isinstance(answer, dict):
                return httpx.Response(200, headers=headers, json=answer)
            events = [event if event == DONE else json.dumps(event) for event in answer]
            text = "".join(f"data: {event}\n\n" for event in events)
            return httpx.Response(200, headers=headers, text=text)

        wire = httpx.MockTransport(respond)
        monkeypatch.setattr(httpx, "Client", lambda **options: client(transport=wire, **options))
        monkeypatch.setattr(sys, "argv", ["record_llm_contract", *arguments])
        recorder.main()
        return len(calls)

    return start


def write(folder: Path, name: str) -> Path:
    path = folder / f"{name}.json"
    path.write_text(json.dumps(RECORDED[name]), encoding="utf-8")
    return path


def changed(name: str, event: int, *path: str | int, value: Any) -> list[Any]:
    """The recorded events with one value replaced."""
    answer = copy.deepcopy(RECORDED[name]["response"])
    place = answer[event]
    for step in path[:-1]:
        place = place[step]
    place[path[-1]] = value
    return answer


def saying(*pieces: str) -> list[Any]:
    """The recorded stream with other text in its first events."""
    answer = copy.deepcopy(RECORDED["stream"]["response"])
    for event, piece in zip(answer, pieces, strict=False):
        event["choices"][0]["delta"]["content"] = piece
    return answer


def test_a_recording_leaves_out_who_answered_and_when(run: Run, tmp_path: Path) -> None:
    path = write(tmp_path, "thinking")
    raw = copy.deepcopy(RECORDED["thinking"]["response"])
    for event in raw[:-1]:
        event |= {"id": "chatcmpl-9d790c8a", "created": 1_798_063_879}
        event["provider_specific_fields"] = {}
    signed = raw[1]["choices"][0]["delta"]
    signed["thinking_blocks"][0]["signature"] = "CAQS8gQKFQgk"
    signed["provider_specific_fields"] = {"another": {"signature": "CAQS8gQKFQgk"}}

    started = today().isoformat()
    run("thinking", answers=[raw])

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["response"] == RECORDED["thinking"]["response"]
    assert saved["request"] == RECORDED["thinking"]["request"]
    assert started <= saved["recorded_on"] <= today().isoformat()
    assert recorder.problems(saved) == []


def test_a_request_may_leave_the_tool_to_the_model(run: Run, tmp_path: Path) -> None:
    path = write(tmp_path, "ignored_settings")
    recording = RECORDED["ignored_settings"]
    assert recording["request"]["tool_choice"] == "auto"

    run("ignored_settings", answers=[recording["response"]])

    assert json.loads(path.read_text(encoding="utf-8"))["request"] == recording["request"]
    for choice in (f"auto {KEY}", {"type": "function", "function": {"name": "a", "owner": "kim"}}):
        request = recording["request"] | {"tool_choice": choice}
        assert recorder.problems(recording | {"request": request}, (KEY,))


def test_a_recording_keeps_every_format_it_saw(run: Run, tmp_path: Path) -> None:
    path = write(tmp_path, "stream")
    known, other = RECORDED["stream"]["response"], RECORDED["thinking"]["response"]

    run("stream", answers=[known, other])

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["shapes"] == [recorder.shape(known), recorder.shape(other)]


@pytest.mark.parametrize(
    "answers",
    [
        [saying(f"열쇠는 {KEY.upper()}")],
        [saying(f"열쇠는 {KEY[:6]}", KEY[6:])],
        [saying("주소는 llm.corp.example")],
        [changed("stream", 0, "choices", 0, "delta", "team", value="kim")],
        [saying(), changed("stream", 0, "choices", 0, "delta", "team", value="kim")],
    ],
    ids=["the key", "the key in two pieces", "the address", "a new field", "a later new field"],
)
def test_nothing_is_saved_when_an_answer_may_not_be_public(
    run: Run, tmp_path: Path, answers: list[Any]
) -> None:
    path = write(tmp_path, "stream")
    before = path.read_text(encoding="utf-8")

    with pytest.raises(SystemExit, match="^stream: 저장하지 않았습니다") as stopped:
        run("stream", answers=answers)

    assert path.read_text(encoding="utf-8") == before
    assert not any(value in str(stopped.value).lower() for value in (KEY, "corp", "kim"))


@pytest.mark.parametrize(
    ("answers", "told"),
    [([401], "401"), ([RECORDED["stream"]["response"], 429], "200, 429"), ([400], "400")],
    ids=["a wrong key", "a busy gateway", "a spent budget"],
)
def test_a_failed_call_is_not_a_recording(
    run: Run, tmp_path: Path, answers: list[Any], told: str
) -> None:
    before = write(tmp_path, "stream").read_text(encoding="utf-8")

    with pytest.raises(SystemExit, match=f"^stream: 저장하지 않았습니다. 응답 코드: {told}$"):
        run("stream", answers=answers)

    assert (tmp_path / "stream.json").read_text(encoding="utf-8") == before


def test_a_rejection_is_recorded_where_the_file_expects_one(run: Run, tmp_path: Path) -> None:
    path = write(tmp_path, "over_limit")

    run("over_limit", answers=[400])

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved | {"recorded_on": ""} == RECORDED["over_limit"] | {"recorded_on": ""}


@pytest.mark.parametrize(
    "headers",
    [
        FRESH | {"x-litellm-cache-key": "4f2a"},
        FRESH | {"x-litellm-attempted-fallbacks": "1"},
        FRESH | {"x-litellm-model-group": "another-model"},
        {},
    ],
    ids=["a stored answer", "a fallback", "another model", "no headers"],
)
@pytest.mark.parametrize("arguments", [["stream"], ["--check", "stream"]], ids=["record", "check"])
def test_an_answer_from_elsewhere_stops_the_command(
    run: Run, tmp_path: Path, arguments: list[str], headers: dict[str, str]
) -> None:
    before = write(tmp_path, "stream").read_text(encoding="utf-8")

    with pytest.raises(SystemExit, match="멈췄습니다"):
        run(*arguments, answers=[RECORDED["stream"]["response"]], headers=headers)

    assert (tmp_path / "stream.json").read_text(encoding="utf-8") == before


def test_the_check_forgives_two_misses(run: Run, tmp_path: Path) -> None:
    before = write(tmp_path, "stream").read_text(encoding="utf-8")
    known, other = RECORDED["stream"]["response"], RECORDED["one_tool_call"]["response"]

    assert run("--check", answers=[other, other, known]) == 3
    assert run("--check", answers=[known]) == 1
    assert (tmp_path / "stream.json").read_text(encoding="utf-8") == before


def test_the_check_names_what_changed_after_three_misses(
    run: Run, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path, "stream")
    answer = changed("stream", 0, "choices", 0, "delta", "mood", value="calm")
    del answer[-2]["usage"]["cost"]

    with pytest.raises(SystemExit) as stopped:
        run("--check", answers=[answer])

    assert stopped.value.code == 1
    told = capsys.readouterr().out
    assert "stream: 세 번 모두 녹화한 형식과 달랐습니다." in told
    assert "  + [].choices[].delta.mood: text\n" in told
    assert "  - [].usage.cost: number\n" in told


def test_a_connection_that_the_caller_hid_still_fails() -> None:
    with pytest.raises(AssertionError, match="네트워크"), no_network(), suppress(OSError):
        socket.create_connection(("gateway.example.test", 443))
