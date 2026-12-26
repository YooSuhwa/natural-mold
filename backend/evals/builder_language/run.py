"""Builder language eval: names, description and instructions follow the language of the request.

Run from ``backend/``: ``uv run python -m evals.builder_language.run``. An OpenAI-compatible
address and key are read from the environment by the shared eval gateway and are never printed
or saved. Replies are cached by request hash in ``cache/llm.json``, so a re-run costs nothing.

Each case sends one made-up request through the builder's own steps: intent analysis and name
suggestions, then the instructions, with the Korean tone and style options a person picks in
between.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

from langchain_core.messages import AIMessage, convert_to_openai_messages

from app.agent_runtime.builder.sub_agents import helpers
from app.agent_runtime.builder.sub_agents.intent_analyzer import analyze_intent
from app.agent_runtime.builder.sub_agents.prompt_generator import generate_system_prompt
from app.agent_runtime.builder_v3.nodes import phase2_intent
from evals.memory_recall.gateway import _hash, _post

HERE = Path(__file__).parent
CACHE = HERE / "cache" / "llm.json"
MODEL = "claude-sonnet-5-5"
KOREAN_FLOOR = 0.6
ENGLISH_CEILING = 0.05


@dataclass(frozen=True)
class Case:
    name: str
    request: str
    korean: bool
    given_name: str | None = None


CASES = [
    Case("ko_plain", "매일 아침 회의 일정을 정리해서 알려 주는 에이전트를 만들어 줘.", True),
    Case("ko_english_terms", "GitHub Pull Request Review 자동 요약", True),
    Case("ko_mostly_english", "AWS EC2 S3 cost report 만들어 줘", True),
    Case("en_plain", "Create an agent that summarizes my unread emails every morning.", False),
    Case("en_short", "Travel planner bot", False),
    Case(
        "en_korean_name",
        "Build an agent named 서울 that checks the weather every morning.",
        False,
        "서울",
    ),
]


class CachedModel:
    """The builder's chat model over the gateway, replying from the cache when it can."""

    def __init__(self, cache: dict[str, Any]) -> None:
        self.cache = cache
        self.used: set[str] = set()
        self.calls = 0

    async def ainvoke(self, messages: list[Any], **_: Any) -> AIMessage:
        body = {"model": MODEL, "messages": convert_to_openai_messages(messages)}
        key = _hash(json.dumps(body, ensure_ascii=False, sort_keys=True))
        self.used.add(key)
        if key not in self.cache:
            self.calls += 1
            choice = (await asyncio.to_thread(_post, "/chat/completions", body))["choices"][0]
            self.cache[key] = {
                "reply": choice["message"]["content"],
                "finish_reason": choice["finish_reason"],
            }
        entry = self.cache[key]
        return AIMessage(
            entry["reply"], response_metadata={"finish_reason": entry["finish_reason"]}
        )


@dataclass(frozen=True)
class Result:
    case: str
    korean: bool
    names: list[float]
    description: float
    instructions: float
    instructions_chars: int
    failed: list[str]


def hangul_share(text: str, given_name: str | None = None) -> float:
    """The share of Hangul among the letters, without the name the request itself gave."""
    letters = re.findall(r"[^\W\d_]", text.replace(given_name, "") if given_name else text)
    return round(sum("가" <= c <= "힣" for c in letters) / len(letters), 3) if letters else 0.0


async def run_case(case: Case) -> Result:
    intent, names = await asyncio.gather(
        analyze_intent(case.request),
        phase2_intent._suggest_name_options(case.request),  # noqa: SLF001
    )
    options = [intent.agent_name_ko, *names]
    chosen = intent.model_copy(
        update={
            "agent_name_ko": names[0],
            "response_tone": phase2_intent._TONE_OPTIONS[1]["label"],  # noqa: SLF001
            "output_style": phase2_intent._OUTPUT_STYLE_OPTIONS[0]["label"],  # noqa: SLF001
        }
    )
    instructions = await generate_system_prompt(chosen, [], [])

    def share(text: str) -> float:
        return hangul_share(text, case.given_name)

    name_shares = [share(name) for name in options]
    prose = {"description": share(intent.agent_description), "instructions": share(instructions)}
    failed = [
        part
        for part, value in prose.items()
        if (value < KOREAN_FLOOR if case.korean else value > ENGLISH_CEILING)
    ]
    if any((value > 0) is not case.korean for value in name_shares):
        failed.append("names")
    if case.given_name and names[0] != case.given_name:
        failed.append("given name")
    return Result(
        case.name,
        case.korean,
        name_shares,
        prose["description"],
        prose["instructions"],
        len(instructions),
        failed,
    )


async def main() -> None:
    model = CachedModel(json.loads(CACHE.read_text()) if CACHE.exists() else {})

    async def builder_model() -> CachedModel:
        return model

    async def no_fallback() -> None:
        return None

    with (
        patch.object(helpers, "_get_builder_model", builder_model),
        patch.object(helpers, "_get_fallback_model", no_fallback),
    ):
        results = await asyncio.gather(*(run_case(case) for case in CASES))

    CACHE.parent.mkdir(parents=True, exist_ok=True)
    kept = {key: model.cache[key] for key in sorted(model.used)}
    CACHE.write_text(json.dumps(kept, ensure_ascii=False, indent=1) + "\n")
    (HERE / "results.json").write_text(
        json.dumps({"model": MODEL, "cases": [asdict(r) for r in results]}, indent=1) + "\n"
    )
    for r in results:
        verdict = "FAIL " + ", ".join(r.failed) if r.failed else "PASS"
        print(f"{r.case:18} names {r.names} text {r.description} {r.instructions} {verdict}")
    passed = sum(not r.failed for r in results)
    print(f"{passed}/{len(results)} passed, {model.calls} gateway calls")


if __name__ == "__main__":
    asyncio.run(main())
