"""Record what the LiteLLM gateway answers, or check that it still answers in the same format.

Run from backend with LITELLM_BASE_URL (ends in /v1) and LITELLM_API_KEY set. Every call is paid.

    uv run python -m scripts.record_llm_contract             # record every case again
    uv run python -m scripts.record_llm_contract stream      # record one case
    uv run python -m scripts.record_llm_contract --check     # compare the formats, save nothing

A case is a file in tests/llm_contract/recorded. To add one, write a file with "about" and
"request", and "status": 400 when the gateway must reject it, and record it. The repository is
public: only the fields in RECORDING are saved, and nothing is saved when an answer holds an
address, the key, the name of another model or a field that is not in the list.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import defaultdict
from concurrent.futures import Executor, ThreadPoolExecutor
from datetime import datetime
from itertools import groupby
from pathlib import Path
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

import httpx

RECORDED = Path(__file__).resolve().parents[1] / "tests/llm_contract/recorded"
SAMPLES = 5
TRIES = 3
AT_ONCE = 4
DONE = "[DONE]"
FRESH = {"cache": {"no-cache": True}, "disable_fallbacks": True}
FORMAT_WORDS = {"object", "type", "role", "finish_reason", "code"}
ADDRESS = re.compile(
    r"\w+://|[\w.+-]+@\w|(?<![\w.-])(?!chat\.completion\b)(?:[a-z0-9_-]+\.)+[a-z]{2,}\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b",
    re.ASCII | re.IGNORECASE,
)

KEEP, ANYTHING, CALL_ID = object(), object(), object()
SIGNATURE = "recorded-signature"
ERROR_TEXT = "recorded error message"
CALL = {
    "id": CALL_ID,
    "index": KEEP,
    "type": KEEP,
    "function": {"name": KEEP, "arguments": KEEP},
}
MESSAGE = {
    "role": KEEP,
    "content": KEEP,
    "tool_calls": CALL,
    "reasoning_content": KEEP,
    "thinking_blocks": {"type": KEEP, "index": KEEP, "thinking": KEEP, "signature": SIGNATURE},
}
RESPONSE = {
    "id": "chatcmpl-recorded",
    "created": 1_767_225_600,
    "model": KEEP,
    "object": KEEP,
    "choices": {"index": KEEP, "finish_reason": KEEP, "delta": MESSAGE, "message": MESSAGE},
    "usage": {
        "prompt_tokens": KEEP,
        "completion_tokens": KEEP,
        "total_tokens": KEEP,
        "cost": KEEP,
        "cache_creation_input_tokens": KEEP,
        "cache_read_input_tokens": KEEP,
        "completion_tokens_details": {"reasoning_tokens": KEEP, "text_tokens": KEEP},
        "prompt_tokens_details": {
            "text_tokens": KEEP,
            "cached_tokens": KEEP,
            "cache_write_tokens": KEEP,
            "cache_creation_tokens": KEEP,
        },
    },
    "error": {"message": ERROR_TEXT, "type": KEEP, "param": KEEP, "code": KEEP},
}
TOOL_CHOICE = {"type": KEEP, "function": {"name": KEEP}}
REQUEST = {
    "model": KEEP,
    "messages": {"role": KEEP, "content": KEEP, "tool_calls": CALL, "tool_call_id": CALL_ID},
    "tools": {
        "type": KEEP,
        "function": {"name": KEEP, "description": KEEP, "parameters": ANYTHING},
    },
    "tool_choice": TOOL_CHOICE,
    "temperature": KEEP,
    "top_p": KEEP,
    "max_completion_tokens": KEEP,
    "stream": KEEP,
    "stream_options": {"include_usage": KEEP},
}


def names_in(rule: Any) -> Any:
    """Allow the same fields as the rule, with any value."""
    return {key: names_in(item) for key, item in rule.items()} if isinstance(rule, dict) else KEEP


RECORDING = {
    "about": KEEP,
    "recorded_on": KEEP,
    "request": REQUEST,
    "status": KEEP,
    "response": RESPONSE,
    "shapes": names_in(RESPONSE),
}


class Reply(NamedTuple):
    status: int
    body: Any


class Cleaner:
    """Put the fixed values in, and note every place that did not have one."""

    def __init__(self) -> None:
        self.problems: list[str] = []
        self.texts: defaultdict[str, str] = defaultdict(str)
        self._calls: dict[Any, str] = {}

    def clean(self, value: Any, rule: Any, path: str = "") -> Any:
        if rule is TOOL_CHOICE and isinstance(value, str):
            rule = KEEP
        if isinstance(rule, dict) and isinstance(value, dict):
            return {
                key: self.clean(item, rule.get(key), f"{path}.{key}".lstrip("."))
                for key, item in value.items()
            }
        if isinstance(rule, dict) and isinstance(value, list):
            return [self.clean(item, rule, f"{path}[]") for item in value]
        if isinstance(rule, dict) and value in (None, DONE):
            return value
        if rule is ANYTHING or (rule is KEEP and not isinstance(value, dict | list)):
            self.texts[path] += str(value)
            return value
        if rule is None or isinstance(rule, dict) or isinstance(value, dict | list):
            self.problems.append(f"목록에 없는 항목: {path}")
            return value
        if value in (None, ""):
            return value
        fixed = rule
        if rule is CALL_ID:
            fixed = self._calls.setdefault(value, f"call_recorded_{len(self._calls) + 1}")
        if value != fixed:
            self.problems.append(f"고정값이 아닌 항목: {path}")
        return fixed


def problems(recording: dict[str, Any], hidden: tuple[str, ...] = ()) -> list[str]:
    """Say what may not be in a public recording, by the name of the field and not its value.

    A stream can cut an address or the key in two, so the pieces of a field are read as one text.
    """
    cleaner = Cleaner()
    cleaner.clean(recording, RECORDING)
    for path, text in cleaner.texts.items():
        if ADDRESS.search(text) or any(secret.lower() in text.lower() for secret in hidden):
            cleaner.problems.append(f"주소나 키가 든 항목: {path}")
    answer, asked = recording["response"], recording["request"]["model"]
    events = answer if isinstance(answer, list) else [answer]
    if any(event.get("model", asked) != asked for event in events if event != DONE):
        cleaner.problems.append("요청한 모델과 다른 이름: response.model")
    return cleaner.problems


def shape(value: Any, name: str = "") -> Any:
    """Keep the names, the types and the words of the format. Repeated events count once."""
    if isinstance(value, dict):
        return {key: shape(value[key], key) for key in sorted(value)}
    if isinstance(value, list):
        return [item for item, _ in groupby(shape(item) for item in value)]
    if isinstance(value, str):
        return value if name in FORMAT_WORDS or value == DONE else "text"
    return value if value is None or isinstance(value, bool) else "number"


def read(text: str) -> Any:
    """Return the JSON body, or the events of a stream.

    Leave out the fields that tell of the provider behind the gateway. The product ignores them.
    """

    def without_provider(found: dict[str, Any]) -> dict[str, Any]:
        found.pop("provider_specific_fields", None)
        return found

    if not text.startswith("data: "):
        return json.loads(text, object_hook=without_provider)
    events = [event.removeprefix("data: ") for event in text.removesuffix("\n\n").split("\n\n")]
    return [
        event if event == DONE else json.loads(event, object_hook=without_provider)
        for event in events
    ]


class Gateway:
    """Ask for a new answer of the very model, and stop when the headers tell of another one."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client
        self.usd: list[float] = []

    def ask(self, request: dict[str, Any]) -> Reply:
        reply = self._client.post("/chat/completions", json=request | FRESH)
        answered = [
            reply.headers.get(f"x-litellm-{name}")
            for name in ("attempted-fallbacks", "model-group")
        ]
        if "x-litellm-cache-key" in reply.headers:
            raise SystemExit("게이트웨이가 저장해 둔 답을 돌려줘 멈췄습니다.")
        if reply.is_success and answered != ["0", request["model"]]:
            raise SystemExit("요청한 모델이 답했는지 응답 헤더로 확인할 수 없어 멈췄습니다.")
        body = read(reply.text)
        events = [event for event in body if event != DONE] if isinstance(body, list) else []
        streamed = sum((event.get("usage") or {}).get("cost", 0) for event in events)
        self.usd.append(streamed or float(reply.headers.get("x-litellm-response-cost", 0)))
        return Reply(reply.status_code, body)


def dump(recording: dict[str, Any]) -> str:
    """Write one event of a stream per line, so that a person can read a recording."""

    def lines(value: Any, indent: str) -> str:
        if not isinstance(value, list):
            return json.dumps(value, ensure_ascii=False)
        rows = ",\n".join(f"{indent}  {lines(item, indent + '  ')}" for item in value)
        return f"[\n{rows}\n{indent}]"

    parts = []
    for name, value in recording.items():
        text = json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n  ")
        parts.append(f'  "{name}": {lines(value, "  ") if isinstance(value, list) else text}')
    return "{\n" + ",\n".join(parts) + "\n}\n"


def recording_of(
    name: str, case: dict[str, Any], replies: list[Reply], hidden: tuple[str, ...]
) -> dict[str, Any]:
    """Build the recording of a case, or stop when it holds something that may not be saved."""
    statuses = sorted({reply.status for reply in replies})
    if statuses != [case.get("status", 200)]:
        codes = ", ".join(map(str, statuses))
        raise SystemExit(f"{name}: 저장하지 않았습니다. 응답 코드: {codes}")
    shapes: list[Any] = []
    for reply in replies:
        if shape(reply.body) not in shapes:
            shapes.append(shape(reply.body))
    recording = {
        "about": case["about"],
        "recorded_on": datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat(),
        "request": case["request"],
        "status": statuses[0],
        "response": Cleaner().clean(replies[0].body, RESPONSE),
        "shapes": shapes,
    }
    if found := problems(recording, hidden):
        raise SystemExit("\n  ".join([f"{name}: 저장하지 않았습니다.", *found]))
    return recording


def fields(format_: Any, path: str = "") -> set[str]:
    """Write a format as one line per field, to show what is new or gone."""
    if isinstance(format_, dict) and format_:
        return set().union(*(fields(item, f"{path}.{key}") for key, item in format_.items()))
    if isinstance(format_, list) and format_:
        return set().union(*(fields(item, f"{path}[]") for item in format_))
    return {f"{path.lstrip('.')}: {format_}"}


def difference(gateway: Gateway, case: dict[str, Any]) -> list[str]:
    """Return nothing, or how the last of three answers in a row differs from every known format."""
    shapes = case.get("shapes", [])
    known = [fields(one) for one in shapes] or [set()]
    changes: list[str] = []
    for _ in range(TRIES):
        try:
            reply = gateway.ask(case["request"])
        except (httpx.HTTPError, ValueError) as error:
            changes = [f"읽을 수 없는 응답: {type(error).__name__}"]
            continue
        seen = shape(reply.body)
        if reply.status == case.get("status") and seen in shapes:
            return []
        added = sorted(fields(seen) - set().union(*known))
        gone = sorted(set.intersection(*known) - fields(seen))
        changes = [
            f"HTTP {reply.status}",
            *(f"+ {one}" for one in added),
            *(f"- {one}" for one in gone),
        ]
        if not (added or gone):
            changes.append("항목은 같고 조각의 순서가 다릅니다")
    return changes


def check(gateway: Gateway, pool: Executor, cases: dict[Path, dict[str, Any]]) -> bool:
    found = list(pool.map(lambda case: difference(gateway, case), cases.values()))
    for path, changes in zip(cases, found, strict=True):
        told = [f"{path.stem}: 세 번 모두 녹화한 형식과 달랐습니다.", *changes]
        print("\n  ".join(told) if changes else f"{path.stem}: 같습니다")
    return not any(found)


def record(
    gateway: Gateway, pool: Executor, path: Path, case: dict[str, Any], hidden: tuple[str, ...]
) -> None:
    try:
        replies = list(pool.map(gateway.ask, [case["request"]] * SAMPLES))
    except (httpx.HTTPError, ValueError) as error:
        raise SystemExit(f"{path.stem}: 읽을 수 없는 응답({type(error).__name__})") from None
    recording = recording_of(path.stem, case, replies, hidden)
    path.write_text(dump(recording), encoding="utf-8")
    print(f"{path.stem}: 저장했습니다. 형식 {len(recording['shapes'])}가지")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("cases", nargs="*", help="녹화본 이름. 적지 않으면 모두")
    parser.add_argument("--check", action="store_true", help="저장하지 않고 형식만 비교")
    args = parser.parse_args()
    url, key = os.environ.get("LITELLM_BASE_URL"), os.environ.get("LITELLM_API_KEY")
    if not (url and key):
        parser.error("LITELLM_BASE_URL과 LITELLM_API_KEY를 함께 지정하세요.")
    paths = [RECORDED / f"{name}.json" for name in args.cases] or sorted(RECORDED.glob("*.json"))
    if missing := [path.stem for path in paths if not path.is_file()]:
        parser.error(f"{RECORDED}에 없는 이름입니다: {', '.join(missing)}")
    cases = {path: json.loads(path.read_text(encoding="utf-8")) for path in paths}
    headers, same = {"Authorization": f"Bearer {key}"}, True
    with (
        httpx.Client(base_url=url, headers=headers, timeout=120) as client,
        ThreadPoolExecutor(AT_ONCE) as pool,
    ):
        gateway = Gateway(client)
        if args.check:
            same = check(gateway, pool, cases)
        else:
            for path, case in cases.items():
                record(gateway, pool, path, case, (key, client.base_url.host))
    print(f"호출 {len(gateway.usd)}번, {sum(gateway.usd):.4f}달러")
    if not same:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
