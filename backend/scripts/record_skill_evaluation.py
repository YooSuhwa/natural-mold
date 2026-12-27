"""Prepare public replay files from an approved synthetic run. This module never sends a request."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from contextlib import suppress
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from app.agent_runtime.runtime.tool_result_boundary import marks
from app.execution_digest import digest
from app.skills.intake.agent_transport import _rerouted
from scripts import record_llm_contract as contract
from tests.llm_contract.skill_cases import JOBS

RECORDED = contract.RECORDED / "skill_evaluation"
MODEL = "gpt-4o-mini"
SCENARIOS = ("with_skill", "without_skill", "wrong")
FILES = {job.slug: {"SKILL.md", job.script, job.path, job.destination} for job in JOBS}


def _only(rule: dict, *fields: str) -> dict:
    return {field: rule[field] for field in fields}


_RESPONSE = _only(contract.RESPONSE, "id", "created", "model", "object") | {
    "choices": _only(contract.RESPONSE["choices"], "index", "finish_reason")
    | {"message": _only(contract.MESSAGE, "role", "content", "tool_calls")},
    "usage": _only(
        contract.RESPONSE["usage"],
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_tokens_details",
        "completion_tokens_details",
    ),
}


def request_sha256(body: dict) -> str:
    """Keep the complete request comparable after replacing provider IDs in the recorded replies."""
    copied = deepcopy(body)
    ids: dict[str, str] = {}
    for message in copied["messages"]:
        for call in message.get("tool_calls") or ():
            call["id"] = ids.setdefault(call["id"], f"call_recorded_{len(ids) + 1}")
        if message["role"] == "tool":
            original = message["tool_call_id"]
            fixed = ids[original]
            message["tool_call_id"] = fixed
            content = message["content"]
            opening, closing = marks(original)
            if content.startswith(opening) and content.endswith(closing):
                before, after = marks(fixed)
                message["content"] = before + content[len(opening) : -len(closing)] + after
    return digest(copied)


def _private(text: str, files: set[str], hidden: tuple[str, ...]) -> bool:
    if text.lstrip().startswith(("{", "[")):
        with suppress(json.JSONDecodeError):
            text += "\n" + json.dumps(json.loads(text), ensure_ascii=False)
    if any(word and word.casefold() in text.casefold() for word in hidden):
        return True
    return any(hit.group() not in files for hit in contract.ADDRESS.finditer(text))


def problems(recording: dict, hidden: tuple[str, ...] = ()) -> list[str]:
    """Check the public file independently of the recorder, without echoing rejected data."""
    if set(recording) != {"skill", "scenario", "model", "recorded_on", "turns"}:
        return ["허용한 녹화 정보만 저장하세요."]
    skill = recording["skill"]
    files = FILES.get(skill) if isinstance(skill, str) else None
    if not files or recording["scenario"] not in SCENARIOS or recording["model"] != MODEL:
        return ["등록된 가상 과제, 시행 조건과 모델을 사용하세요."]
    try:
        if date.fromisoformat(recording["recorded_on"]).isoformat() != recording["recorded_on"]:
            raise ValueError
    except (TypeError, ValueError):
        return ["녹화 날짜를 연-월-일 형식으로 적으세요."]
    turns = recording["turns"]
    if not isinstance(turns, list) or not turns:
        return ["작업과 채점 응답이 없습니다."]
    cleaner = contract.Cleaner()
    for index, turn in enumerate(turns, start=1):
        if not isinstance(turn, dict) or set(turn) != {
            "purpose",
            "request_sha256",
            "response",
            "shapes",
        }:
            return [f"{index}번째 요청의 저장 항목을 확인하세요."]
        token = turn["request_sha256"]
        if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token):
            return [f"{index}번째 요청은 원문 대신 지문만 저장하세요."]
        if turn["purpose"] not in ("agent", "grade"):
            return [f"{index}번째 요청의 역할을 확인하세요."]
        response = turn["response"]
        if not isinstance(response, dict) or response.get("model") != MODEL:
            return [f"{index}번째 응답의 모델이 다릅니다."]
        cleaner.texts.clear()
        cleaner.clean(response, _RESPONSE)
        if cleaner.problems:
            return [f"{index}번째 응답에 허용하지 않은 항목이나 실제 식별값이 있습니다."]
        if any(_private(text, files, hidden) for text in cleaner.texts.values()):
            return [f"{index}번째 응답에 주소나 비공개 값이 있습니다."]
        if turn["shapes"] != [contract.shape(response)]:
            return [f"{index}번째 응답과 저장한 형식이 일치하지 않습니다."]
    if (
        len(turns) < 2
        or turns[-1]["purpose"] != "grade"
        or any(turn["purpose"] != "agent" for turn in turns[:-1])
    ):
        return ["작업에서 시작해 채점까지 마친 시행만 저장하세요."]
    return []


def _omit_defaults(fields: dict, **expected: object) -> None:
    for key, value in expected.items():
        if key in fields and type(fields[key]) is type(value) and fields[key] == value:
            del fields[key]


def _answer(raw: dict) -> dict:
    """Drop only the unused, empty LiteLLM fields seen on these non-streamed replies."""
    answer = contract.read(json.dumps(raw, ensure_ascii=False, allow_nan=False))
    answer.pop("system_fingerprint", None)
    answer.pop("service_tier", None)
    for choice in answer["choices"]:
        _omit_defaults(choice, logprobs=None)
        _omit_defaults(choice["message"], annotations=[], refusal=None)
    usage = answer.get("usage", {})
    _omit_defaults(usage.get("prompt_tokens_details", {}), audio_tokens=0)
    _omit_defaults(
        usage.get("completion_tokens_details", {}),
        audio_tokens=0,
        accepted_prediction_tokens=0,
        rejected_prediction_tokens=0,
    )
    return answer


def from_responses(
    skill: str,
    scenario: str,
    replies: Iterable[tuple[str, bytes, httpx.Response]],
    hidden: tuple[str, ...],
) -> dict:
    """Use the request body and buffered responses of a single approved trial, in order."""
    route = {"provider": "openai_compatible", "model_name": MODEL}
    turns = []
    for purpose, body, reply in replies:
        request = json.loads(body)
        if (
            request.get("cache") != {"no-cache": True}
            or request.get("disable_fallbacks") is not True
            or request.get("num_retries") != 0
            or reply.headers.get("x-litellm-model-group") != MODEL
            or reply.headers.get("x-litellm-attempted-fallbacks") != "0"
            or _rerouted(reply.headers, route)
        ):
            raise ValueError("요청한 모델에서 새로 받은 응답인지 확인할 수 없습니다.")
        turns.append(
            {
                "purpose": purpose,
                "status": reply.status_code,
                "request": request,
                "response": reply.json(),
            }
        )
    return recording_of(skill, scenario, turns, hidden)


def recording_of(
    skill: str,
    scenario: str,
    turns: list[dict],
    hidden: tuple[str, ...],
    *,
    recorded_on: str | None = None,
) -> dict:
    """Retain only cleaned response bodies and digests of the requests sent by one trial."""
    cleaner = contract.Cleaner()
    replay = []
    for turn in turns:
        request = turn["request"]
        if turn["status"] != 200 or request["model"] != MODEL:
            raise ValueError("요청 모델과 응답 코드를 확인하세요.")
        raw = _answer(turn["response"])
        response = cleaner.clean(raw, contract.RESPONSE)
        replay.append(
            {
                "purpose": turn["purpose"],
                "request_sha256": request_sha256(request),
                "response": response,
                "shapes": [contract.shape(response)],
            }
        )
    recording = {
        "skill": skill,
        "scenario": scenario,
        "model": MODEL,
        "recorded_on": recorded_on or datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat(),
        "turns": replay,
    }
    if found := problems(recording, hidden):
        raise ValueError("\n".join(found))
    return recording


def save(recording: dict, hidden: tuple[str, ...], *, folder: Path = RECORDED) -> Path:
    if found := problems(recording, hidden):
        raise ValueError("\n".join(found))
    text = json.dumps(recording, ensure_ascii=False, indent=2, allow_nan=False)
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{recording['skill']}-{recording['scenario']}.json"
    file.write_text(text + "\n", encoding="utf-8")
    return file
