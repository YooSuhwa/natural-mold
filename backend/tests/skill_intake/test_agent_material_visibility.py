import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import PurePosixPath

import httpx
import pytest

from app.agent_runtime.skill_evaluation_agent import run_trial
from app.exceptions import AppError
from app.llm_gateway import adapters
from app.models.skill_builder_session import JsonValue
from app.models.skill_evaluation import SkillEvaluationSet
from app.skills.intake import agent_budget
from app.skills.intake.agent_caller import AgentCaller
from app.skills.intake.agent_grade import grade_goal
from app.skills.intake.agent_record import AgentRecord
from app.skills.intake.evaluation_trials import add_trial
from tests.skill_intake import agent_plan_fixture
from tests.skill_intake.test_agent_caller import provider_reply
from tests.skill_intake.test_agent_grade import GOOD
from tests.skill_intake.test_evaluation_routes import CHOICE, register

HIDDEN = "synthetic-hidden-"
GOAL = "synthetic-judge-only"
VISIBLE = "sales-visible-data"
INPUT = "inputs/public.txt"
IMPORTED = f"inputs/{HIDDEN}embedded.txt"
ARCHIVED = f"inputs/{HIDDEN}history.txt"
UNSELECTED = f"inputs/{HIDDEN}manual.txt"
PACKAGE = {
    "scripts/sum.py": b'print("done")',
    INPUT: VISIBLE,
    IMPORTED: f"sales {HIDDEN}embedded-data",
    ARCHIVED: f"sales {HIDDEN}history-data",
    UNSELECTED: f"sales {HIDDEN}manual-data",
    f"evals/{HIDDEN}answers.txt": f"sales {HIDDEN}answers-data",
    "evals/evals.json": json.dumps(
        {"evals": [{"input": "반입 과제", "files": [IMPORTED], "expected": HIDDEN + "answer"}]}
    ),
}


class FileReader:
    def __init__(self):
        self.requests = []
        self.grades = []
        self.pending = []
        self.tools = {}

    def respond(self, request):
        body = json.loads(request.content)
        if body["model"] == "example-grader":
            self.grades.append(body)
            return provider_reply(json.dumps(GOOD))
        self.requests.append(body)
        if len(self.requests) == 1:
            self.pending = [("glob", {"pattern": "**/*.txt"}), ("grep", {"pattern": "sales"})]
        elif len(self.requests) == 2:
            found = self.results("glob")
            paths = sorted(set(re.findall(r"/(?:skills|inputs)/[\w./-]+\.txt", found)))
            folders = sorted({str(PurePosixPath(path).parent) for path in paths})
            self.pending = [("ls", {"path": path}) for path in folders]
            self.pending.extend(("read_file", {"file_path": path}) for path in paths)
        if not self.pending:
            return provider_reply("작업 완료")
        calls = []
        for name, args in self.pending[:4]:
            key = f"tool-{len(self.tools)}"
            self.tools[key] = name
            calls.append(
                {
                    "type": "function",
                    "id": key,
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            )
        del self.pending[:4]
        data = provider_reply("", finish="tool_calls").json()
        data["choices"][0]["message"]["tool_calls"] = calls
        return httpx.Response(200, json=data)

    def results(self, name):
        return "\n".join(
            message["content"]
            for message in self.requests[-1]["messages"]
            if message["role"] == "tool" and self.tools[message["tool_call_id"]] == name
        )


async def no_commands(argv):
    raise AssertionError("파일 도구만 사용하는 시험에서 명령이 요청됐습니다.")


async def inspect_arm(db, context, trial, space, started_at, folder, monkeypatch):
    model = FileReader()
    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(model.respond)),
    )
    case = context.evals[0]
    record = AgentRecord(session_id=str(trial.id), skill=space.slug, user_input=case["input"])
    caller = AgentCaller(
        db,
        context,
        started_at=started_at,
        deadline=asyncio.get_running_loop().time() + 600,
        workspace=space,
    )
    result = await run_trial(
        caller=caller,
        workspace=space,
        record=record,
        case_index=0,
        repeat_index=0,
        execute=no_commands if space.has_skill else None,
    )
    assert result.answer and result.reason_code is None
    verdict, reason = await grade_goal(
        caller,
        case=case,
        answer=result.answer,
        case_index=0,
        repeat_index=0,
        arm=trial.arm,
    )
    assert verdict and verdict["goal_met"] == 1 and reason is None
    [judge] = model.grades
    assert not judge.get("tools")
    assert json.loads(judge["messages"][-1]["content"]) == {
        "task": case["input"],
        "expected": GOAL,
        "answer": result.answer,
        "files": [],
    }
    assert HIDDEN not in str(judge)
    files = {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }
    assert files[f"inputs/{INPUT}"] == VISIBLE.encode()
    results = {name: model.results(name) for name in ("ls", "glob", "grep", "read_file")}
    assert all(f"/inputs/{INPUT}" in results[k] for k in ("ls", "glob", "grep"))
    assert all(VISIBLE in results[k] for k in ("grep", "read_file"))
    assert case["input"] in str(model.requests[0]["messages"])
    return {
        "request": model.requests,
        "files": files,
        **results,
        "observations": record.accesses,
        "trace": record.record,
        "stored_trace": record.for_storage(),
        "events": caller.events,
    }


@pytest.mark.parametrize(
    "reassigned", [None, IMPORTED, ARCHIVED], ids=["filtered", "embedded", "archived"]
)
async def test_private_material_never_reaches_the_working_model(
    db, client, tmp_path, monkeypatch, caplog, reassigned
):
    monkeypatch.setattr(agent_plan_fixture, "START", datetime.now(UTC))
    monkeypatch.setattr(agent_plan_fixture, "BUNDLE", PACKAGE)
    ctx, skill, cases = await agent_plan_fixture.scenario(db, client, monkeypatch, tmp_path)
    await register(db, name="example-grader", role="text_fallback", supports_tools=False)
    db.add(
        SkillEvaluationSet(
            skill_id=skill.id,
            user_id=ctx.user_id,
            name="기존 반입",
            source_kind="builder",
            generation_strategy={"hidden": True},
            evals=[{"input": "이전 과제", "files": [ARCHIVED]}],
        )
    )
    files: list[JsonValue] = [INPUT] if not reassigned else [INPUT, reassigned]
    cases.evals = [
        {"input": "매출 자료를 읽어 줘", "expected": GOAL, "files": files},
        {"input": "선택하지 않은 과제", "expected": HIDDEN + "expected", "files": [UNSELECTED]},
    ]
    await db.commit()
    try:
        run, context = await agent_plan_fixture.running(
            db, ctx, skill, cases, case_indexes=[0], **CHOICE
        )
    except AppError as exc:
        assert reassigned and exc.code == "invalid_material"
        assert HIDDEN not in caplog.text and GOAL not in caplog.text
        return
    assert run.started_at
    materials = await agent_budget.reserve_run(db, context, started_at=run.started_at)
    exposed = []
    for arm in ("with_skill", "without_skill"):
        trial = await add_trial(db, ctx, run.id, case_index=0, repeat_index=0, arm=arm)
        assert trial
        await db.commit()
        space = materials.open_trial(
            run_id=run.id,
            trial_id=trial.id,
            case_index=0,
            has_skill=arm == "with_skill",
        )
        try:
            folder = tmp_path / "skill-evaluation-runs" / str(run.id) / str(trial.id)
            surfaces = await inspect_arm(
                db, context, trial, space, run.started_at, folder, monkeypatch
            )
            for label, items in surfaces.items():
                if HIDDEN in str(items) or GOAL in str(items):
                    exposed.append(f"{arm}/{label}")
        finally:
            space.close()
    if HIDDEN in caplog.text or GOAL in caplog.text:
        exposed.append("application_log")
    assert not exposed, "평가 표식 노출 " + ", ".join(exposed)
    assert reassigned is None, "다른 과제의 입력 재지정을 견적 전에 거절해야 합니다."
