"""The two OpenAI model endpoints for verify-moldy's isolated evaluation run."""

import asyncio
import json
import os
import runpy
import sys
import zipfile
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import select, text
from watchfiles import awatch

from app.authz.platform_scope import PlatformScope
from app.config import settings
from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.database import platform_session
from app.models.model import Model
from app.models.system_llm_setting import SystemLlmSetting
from app.outbound.client import outbound_http_client
from app.seed.e2e_scripted_model import E2E_SCRIPTED_MODEL_NAME
from app.skills.intake.evaluation import CRITERIA

RUNNER = "gpt-4o-mini"
GRADER = "gpt-4.1-mini"
MARKER = "monthly-ledger-grading-note"
KEY = "moldy-synthetic-evaluation-only"
SUCCESS = "report.csv · 180"
SCRIPT = """from pathlib import Path
import csv
import sys

with Path(sys.argv[1]).open(encoding="utf-8") as source:
    total = sum(int(row["sales"]) for row in csv.DictReader(source))
Path(sys.argv[2]).write_text(f"total\\n{total}\\n", encoding="utf-8")
print(f"total={total}")
"""


def isolated_root() -> Path:
    work = Path(os.environ["MOLDY_TEST_RUN_ROOT"]).resolve(strict=True)
    url = urlsplit(settings.database_url)
    if (
        work.name != ".moldy-test-run.verify"
        or work.parent.parent.name != "runs"
        or work.parent.parent.parent.name != ".verify-moldy"
        or url.hostname != "127.0.0.1"
        or url.path != "/moldy_skill_evaluation"
        or Path(settings.data_root).resolve() != work / "backend/data"
        or settings.app_env != "dev"
        or not settings.e2e_scripted_model_enabled
        or not settings.e2e_seed_user_enabled
        or not settings.skill_evaluation_enabled
        or not settings.skill_sandbox_enabled
        or os.environ.get("MOLDY_DISABLE_ENV_FILE") != "true"
    ):
        raise RuntimeError("Only a dedicated verify-moldy evaluation run can load this fixture")
    return work


def package(destination: Path, *, english: bool) -> None:
    cases = []
    for month in range(1, 9):
        question = (
            f"Summarize sales for month {month} in report.csv."
            if english
            else f"{month}월 매출을 report.csv 파일로 정리해 주세요."
        )
        cases.append(
            {
                "input": question,
                "expected": f"{MARKER}-{month} · 180",
                "files": [f"sales-{month}.csv"],
                "expected_script": "scripts/report.py",
                "checks": [
                    {"type": "file_exists", "path": "report.csv"},
                    {"type": "script_invoked", "script": "scripts/report.py"},
                    {"type": "command_succeeded", "script": "scripts/report.py"},
                ],
            }
        )
    report = "Monthly sales" if english else "월별 매출 정리"
    with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "SKILL.md",
            f"---\nname: {destination.stem}\ndescription: Sum sales from a monthly CSV.\n"
            "version: '1.4'\n---\n# Monthly sales\n"
            "Run scripts/report.py with the input CSV and the output file as arguments. "
            "Example output name is report.csv. Report any error to the user.\n",
        )
        archive.writestr("scripts/report.py", SCRIPT)
        for month in range(1, 9):
            archive.writestr(f"sales-{month}.csv", f"month,sales\n{month},120\n{month},60\n")
        archive.writestr(
            "evals/evals.json",
            json.dumps({"name": report, "evals": cases}, ensure_ascii=False),
        )


async def seed(work: Path) -> None:
    async with platform_session("seed.startup") as db:
        pg_data = await db.scalar(text("SHOW data_directory"))
        if pg_data != str(work.parent / "pg"):
            raise RuntimeError("Expected the PostgreSQL cluster started by this verification run")
        current = await db.scalar(
            select(SystemLlmSetting).filter_by(role="text_primary", tenant_id=None)
        )
        if current is None or current.model_name != E2E_SCRIPTED_MODEL_NAME:
            raise RuntimeError("Expected a fresh scripted catalog")
        credential = await credential_service.create(
            db,
            CredentialCreation(
                definition_key="openai",
                name="Monthly sales",
                data={"api_key": KEY},
                source="seed",
            ),
            PlatformScope(),
        )
        for name, tools, rate in ((RUNNER, True, 3), (GRADER, False, 1)):
            db.add(
                Model(
                    provider="openai",
                    model_name=name,
                    display_name=name,
                    supports_function_calling=tools,
                    input_modalities=["text"],
                    output_modalities=["text"],
                    context_window=128000,
                    max_output_tokens=4096,
                    cost_per_input_token=rate * Decimal("0.000001"),
                    cost_per_output_token=rate * Decimal("0.000005"),
                )
            )
        current.credential_id = credential.id
        current.model_name = RUNNER
        fallback = await db.scalar(
            select(SystemLlmSetting).filter_by(role="text_fallback", tenant_id=None)
        )
        if fallback is None or fallback.credential_id is not None:
            raise RuntimeError("Expected an empty fallback slot")
        fallback.credential_id = credential.id
        fallback.model_name = GRADER
        await db.commit()
    for slug in ("sales-report", "sales-review"):
        package(work / f"{slug}.zip", english=settings.e2e_fixture_locale == "en")


def tool(name: str, **args) -> dict:
    return {
        "content": None,
        "tool_calls": [
            {
                "id": "call_" + uuid4().hex,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def next_message(body: dict) -> dict:
    messages = body["messages"]
    prompt = json.dumps(messages, ensure_ascii=False)
    tools = {t["function"]["name"] for t in body.get("tools", [])}
    if body["model"] == GRADER:
        assert not tools
        assert any(f"{MARKER}-{month}" in prompt for month in (3, 8))
        assert "/skills/" not in prompt and "scripts/report.py" not in prompt
        assert "with_skill" not in prompt and "without_skill" not in prompt
        passed = SUCCESS in prompt
        reasons = (
            ("The file and total match.", "The sales file is missing.")
            if settings.e2e_fixture_locale == "en"
            else ("매출 합계와 파일 이름이 맞습니다.", "매출 파일이 없습니다.")
        )
        return {
            "content": json.dumps(
                {
                    "criteria": dict.fromkeys(CRITERIA, passed),
                    "goal_met": int(passed),
                    "reason": reasons[0 if passed else 1],
                },
                ensure_ascii=False,
            )
        }
    assert body["model"] == RUNNER
    assert MARKER not in prompt
    assert "read_file" in tools
    results = [m for m in messages if m["role"] == "tool"]
    (month,) = [
        n
        for n in (3, 8)
        if f"sales-{n}.csv" in prompt or f"{n}월" in prompt or f"month {n}" in prompt
    ]
    if "execute_in_skill" in tools:
        if not results:
            return tool("read_file", file_path="/skills/sales-report/SKILL.md")
        assert "scripts/report.py" in results[0]["content"]
        if month == 3:
            if len(results) == 1:
                return tool(
                    "execute_in_skill",
                    argv=[
                        "python",
                        "scripts/report.py",
                        "/workspace/inputs/sales-3.csv",
                        "/workspace/outputs/report.csv",
                    ],
                )
            assert "total=180" in results[-1]["content"]
            return {"content": SUCCESS}
    elif not results:
        assert "scripts/report.py" not in prompt
        return tool("read_file", file_path=f"/inputs/sales-{month}.csv")
    else:
        assert f"{month},120" in results[-1]["content"]
    return {
        "content": "No file created."
        if settings.e2e_fixture_locale == "en"
        else "매출 파일을 만들지 못했습니다."
    }


def record(work: Path, **entry) -> None:
    with (work / "model-calls.jsonl").open("a") as file:
        file.write(json.dumps(entry) + "\n")


async def wire(request: httpx.Request) -> httpx.Response:
    work = isolated_root()
    assert request.method == "POST" and request.url == "https://api.openai.com/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    body = json.loads(request.content)
    model = body["model"]
    role = "agent" if body.get("tools") else "grade" if model == GRADER else "answer"
    marked = MARKER in json.dumps(body)
    blocked = (work / "pause").exists()
    record(work, role=role, model=model, marked=marked, blocked=blocked)
    if marked != (role == "grade"):
        raise AssertionError("Only the grading model should receive the expected answer")
    reload_pending = work / "reload-pending"
    if reload_pending.exists():
        async with asyncio.timeout(120):
            async for _ in awatch(work, recursive=False, yield_on_timeout=True):
                if not reload_pending.exists():
                    break
    if blocked:
        try:
            async with asyncio.timeout(120):
                async for _ in awatch(work, recursive=False, yield_on_timeout=True):
                    if (work / f"release-{role}").exists():
                        break
        except asyncio.CancelledError:
            record(work, interrupted=role)
            raise
        message = {"content": "Cancelled"}
    else:
        message = next_message(body)
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-" + uuid4().hex,
            "object": "chat.completion",
            "model": model,
            "created": 1798243200,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", **message},
                    "finish_reason": "tool_calls" if "tool_calls" in message else "stop",
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        },
    )


def local_client(**options):
    return outbound_http_client(transport=httpx.MockTransport(wire), **options)


if __name__ == "__main__":
    root = isolated_root()
    if sys.argv[1:] == ["seed"]:
        asyncio.run(seed(root))
    elif sys.argv[1:3] in (["-m", "uvicorn"], ["-m", "app.jobs.worker"]):
        from app.agent_runtime import lease_owned_model_client
        from app.llm_gateway import adapters

        lease_owned_model_client._new_async_transport = lambda lib: lib.MockTransport(wire)
        adapters.outbound_http_client = local_client
        sys.argv = sys.argv[2:]
        runpy.run_module(sys.argv[0], run_name="__main__")
    else:
        raise SystemExit(64)
