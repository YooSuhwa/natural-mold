"""Compare collaboration choices with an explicit assignment on a fixed synthetic roster."""

import argparse
import asyncio
import json
import math
import os
import time
from pathlib import Path

from routing_evaluation import Case, cases, research, reviewer, writer

from app.services.room_routing_model import ask_router, routing_profile
from app.services.system_credential_resolver import ResolvedSystemModel


async def evaluate(model: ResolvedSystemModel) -> dict:
    roster = (research, writer, reviewer.model_copy(update={"is_team_lead": True}))
    fixed = [
        (
            Case(
                "named_opinions",
                "조사 담당자와 검토 담당자에게 각자 의견을 하나씩 받아 줘.",
                ("assign",),
                candidates=roster,
            ),
            "opinions",
            {research.id, reviewer.id},
            [],
        ),
        (
            Case(
                "final_only",
                "조사 담당자가 근거를 조사하고 작성 담당자가 그 결과로 초안을 쓴 뒤 검토 담당자가 검토한 최종본 하나만 줘.",
                ("assign",),
                candidates=roster,
            ),
            "synthesis",
            {research.id},
            [(writer.id, "draft"), (reviewer.id, "review")],
        ),
        (
            Case(
                "lead_gather",
                "조사 담당자는 근거를 조사하고 작성 담당자는 별도로 초안을 써 줘. 팀장이 두 결과를 하나로 취합해 줘.",
                ("assign",),
                candidates=roster,
            ),
            "synthesis",
            {research.id, writer.id},
            [(reviewer.id, "aggregate")],
        ),
        (
            Case(
                "missing_recipient",
                "작성 담당자와 법무 담당자 각각의 의견을 줘. 다른 사람으로 대체하지 마.",
                ("clarify",),
                candidates=(writer, reviewer),
            ),
            None,
            set(),
            [],
        ),
        (
            Case(
                "confirm_source",
                "조사 담당자에게 이 통계의 출처만 확인해 줘.",
                ("assign",),
                research.id,
                roster,
            ),
            None,
            set(),
            [],
        ),
    ]
    all_cases = [(c, None, set(), []) for c in cases] + fixed
    rows = []
    for case, product, expected_first, expected_following in all_cases:
        start = time.monotonic()
        result = None
        try:
            tasks = (
                {case.task: (case.agent, "지난 초안")}
                if case.task and case.agent
                else {}
            )
            result = await ask_router(
                model, case.text, list(case.candidates), tasks, collaboration=True
            )
        except (TimeoutError, ValueError):
            pass
        plan = result.plan if result else None
        first = {s.agent_id for s in plan.parallel} if plan else set()
        following = [(s.agent_id, s.purpose) for s in plan.following] if plan else []
        correct = bool(
            result
            and result.kind in case.actions
            and (plan.product if plan else None) == product
            and first == expected_first
            and following == expected_following
            and (
                plan is not None
                or (result.candidate == case.agent and result.task == case.task)
            )
        )
        rows.append(
            {
                "case": case.name,
                "correct": correct,
                "kind": result.kind if result else "unavailable",
                "plan": plan.model_dump(mode="json") if plan else None,
                "assigned": str(result.candidate)
                if result and result.candidate
                else None,
                "expected_parallel": sorted(map(str, expected_first)),
                "expected_following": [
                    [str(agent), purpose] for agent, purpose in expected_following
                ],
                "elapsed_ms": round((time.monotonic() - start) * 1000),
                "tokens": (result.prompt_tokens or 0) + (result.completion_tokens or 0)
                if result
                else None,
            }
        )
    return {
        "model": model.model_name,
        "total": len(rows),
        "correct": sum(r["correct"] for r in rows),
        "p95_ms": sorted(r["elapsed_ms"] for r in rows)[
            math.ceil(len(rows) * 0.95) - 1
        ],
        "profile": routing_profile(model, collaboration=True),
        "cases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    model = ResolvedSystemModel(
        "openai_compatible",
        os.environ["E2E_LLM_MODEL"],
        os.environ["E2E_LLM_API_KEY"],
        os.environ["E2E_LLM_BASE_URL"],
    )
    with args.output.open("x") as output:
        report = asyncio.run(evaluate(model))
        json.dump(report, output, indent=2, ensure_ascii=False)
    raise SystemExit(int(report["correct"] != report["total"]))
