import json
from copy import deepcopy
from unittest.mock import patch

import pytest

from app.agent_runtime.skill_builder.eval_limits import MAX_SKILL_EVAL_CASE_BYTES
from app.agent_runtime.skill_builder.eval_schema import SkillEvalSchemaError, parse_evals_json
from app.schemas.skill_builder import JsonValue, SkillDraftPackage
from app.services.skill_builder_errors import SkillBuilderValidationError
from app.services.skill_builder_evaluations import (
    extract_builder_evaluation_payload,
    persist_builder_evaluation_records,
)
from app.services.skill_evaluation_file_adapter import (
    SkillEvaluationFileAdapterError,
    normalize_evaluation_file_payload,
)
from app.services.skill_evaluation_set_preparation import (
    SkillEvaluationPreparationStatus,
    prepare_skill_evaluation_set,
)
from app.skills.intake import evaluation, paid
from tests.test_skill_evaluation_set_preparation import (
    _DATA_ROOT_PATCH,
    _evaluation_set,
    _fake_builder_model,
    _package_skill,
)

CASES = [
    {
        "id": 7,
        "question": {"text": "표를 작성해 줘", "preferences": [False, 4, "4"]},
        "ground_truth": {"cells": [0, 1.0, True]},
        "expected_behavior": ["원문을 읽는다", "표를 만든다"],
        "expected_script": ["scripts/read.py", "scripts/write.py"],
        "tags": ["표", "요약"],
        "files": ["inputs/data.txt"],
        "checks": [{"type": "output_contains", "text": "담당자"}],
        "assertions": ["담당자 이름은 두 글자 이상이다."],
        "metadata": {
            "files": ["inputs/data.txt"],
            "extension": [{"label": False, "sHeLl": ["ignored"]}],
        },
        "extra": {"version": 1, "nested": [{"argv": [], "commands": [], "safe": 0}]},
        "execute_in_skill": {"command": "ignored"},
    },
    {"prompt": "시를 써 줘", "expected_skill": None, "expected_script": None},
    {
        "input": "산책을 가자",
        "metadata": {
            "expected_skill": "",
            "external_id": 9_007_199_254_740_993,
            "measurements": [False, 1, 1.0, 9_007_199_254_740_995],
        },
    },
]


def assert_case_roundtrip(rows):
    first, second, third = rows
    values = paid.fields(first)
    assert evaluation.same_json(values["input"], CASES[0]["question"])
    assert evaluation.same_json(values["expected"], CASES[0]["ground_truth"])
    assert values.get("id", values.get("external_id")) == 7
    for key in ("tags", "files", "checks", "assertions"):
        assert values[key] == CASES[0][key]
    assert values["extension"] == [{"label": False}]
    assert values["extra"] == {"version": 1, "nested": [{"safe": 0}]}
    assert values["expected_behavior"] == "원문을 읽는다\n표를 만든다"
    assert values["expected_script"] == "scripts/read.py\nscripts/write.py"
    assert not (set(first) & set(first.get("metadata", {})))
    assert not (values.keys() & {"execute_in_skill", "question", "ground_truth"})
    assert "expected_skill" not in values and paid.positive(first)
    assert second["input"] == "시를 써 줘" and not paid.positive(second)
    assert "expected_script" not in paid.fields(second)
    assert "expected" not in second
    assert not paid.positive(third)
    assert paid.fields(third)["expected_skill"] == ""
    assert evaluation.same_json(paid.fields(third)["external_id"], 9_007_199_254_740_993)
    assert evaluation.same_json(
        paid.fields(third)["measurements"], [False, 1, 1.0, 9_007_199_254_740_995]
    )
    assert evaluation.same_json(evaluation.normalize_cases(rows), rows)


def test_file_and_editor_preserve_extensions_without_changing_the_original():
    original: list[JsonValue] = list(deepcopy(CASES))
    imported = normalize_evaluation_file_payload({"evals": original})
    assert_case_roundtrip(imported["evals"])
    assert_case_roundtrip(evaluation.normalize_cases(original, slug="notes"))
    assert original == CASES


@pytest.mark.parametrize("source", ["builder", "embedded", "generated"])
async def test_prepared_and_builder_sets_survive_editing(db, tmp_path, source):
    saved = await prepare_case_set(db, tmp_path, source)
    assert_case_roundtrip(saved.evals)


async def prepare_case_set(db, tmp_path, source):
    payload: dict[str, JsonValue] = {"evals": list(deepcopy(CASES))}
    skill = await _package_skill(
        db, tmp_path, eval_payload=payload if source == "embedded" else None
    )
    if source == "builder":
        draft = SkillDraftPackage(
            name="Notes", slug=skill.slug, description="테스트용 표 작성", evals=payload
        )
        inputs = extract_builder_evaluation_payload(draft, None)
        saved = await persist_builder_evaluation_records(
            db, skill=skill, user_id=skill.user_id, payload=inputs
        )
    else:
        with patch(_DATA_ROOT_PATCH, str(tmp_path)):
            result = await prepare_skill_evaluation_set(
                db=db,
                skill=skill,
                user_id=skill.user_id,
                source_kind="package_import",
                allow_llm_generation=source == "generated",
                model_builder=_fake_builder_model(payload),
            )
        assert result.status == SkillEvaluationPreparationStatus.CREATED, result.reason
        saved = await _evaluation_set(db, result.evaluation_set_id)
    assert saved is not None
    await db.refresh(saved)
    return saved


@pytest.mark.parametrize(
    "extra",
    [
        {"input": {"value": 0}, "question": {"value": False}},
        {"expected": True, "metadata": {"ground_truth": 1}},
        {"expected_output": [2], "ground_truth": [2.0]},
        {"tags": ["a"], "metadata": {"tags": []}},
        {"id": "4", "metadata": {"external_id": 4}},
        {"extra": {"data": [0]}, "metadata": {"extra": {"data": [False]}}},
        {"acceptable_skills": ["a"], "acceptable_alternates": ["b"], "expected_skill": "notes"},
        {"expected_skill": None, "acceptable_alternates": ["a"]},
        {"expected_skill": "notes", "acceptable_alternates": ["a", "a"]},
        {"expected_behavior": ["first", "  "]},
        {"expected_script": ["scripts/a.py", "../b.py"]},
        {"expected_script": [None]},
        {"expected_script": []},
        {"command": "x" * 33000},
        {"input": {"command": "x" * 17000, "safe": 0}},
        {"metadata": {"expected_output": "x" * 17000}},
    ],
)
def test_bad_imports_are_rejected_before_losing_information(extra):
    rows: list[JsonValue] = [{"input": "작업", **extra}]
    payload: dict[str, JsonValue] = {"evals": rows}
    with pytest.raises(SkillEvaluationFileAdapterError):
        normalize_evaluation_file_payload(payload)
    with pytest.raises(SkillEvalSchemaError):
        parse_evals_json(json.dumps(payload))
    with pytest.raises(ValueError, match="invalid|conflicting|maximum"):
        evaluation.normalize_cases(rows, slug="notes")


def test_distinct_aliases_collapse_without_manufacturing_a_goal():
    row = {
        "input": "요약해 줘",
        "metadata": {"prompt": "요약해 줘", "acceptable_alternates": ["minutes"]},
        "acceptable_skills": ["minutes"],
        "expected_skill": "notes",
        "expected_behavior": ["두 줄로 요약한다"],
        "expected_script": None,
    }
    case = evaluation.normalize_cases([row], slug="notes")[0]
    assert paid.fields(case)["acceptable_skills"] == ["minutes"]
    assert not (paid.fields(case).keys() & {"expected", "prompt", "acceptable_alternates"})
    assert not paid.has_goal(case)
    with pytest.raises(ValueError, match="expected_skill"):
        evaluation.normalize_cases([row], slug="minutes")


@pytest.mark.parametrize(
    "case",
    [
        {"expected_skill": "another-skill"},
        {"acceptable_alternates": ["missing-skill"]},
    ],
)
async def test_preparation_and_builder_enforce_target_and_alternative_access(db, tmp_path, case):
    skill = await _package_skill(db, tmp_path, eval_payload=None)
    payload: dict[str, JsonValue] = {
        "evals": [{"input": "작업", "expected_skill": skill.slug, **case}]
    }
    draft = SkillDraftPackage(name="Notes", slug=skill.slug, description="테스트", evals=payload)
    if "expected_skill" in case:
        with pytest.raises(SkillBuilderValidationError):
            extract_builder_evaluation_payload(draft, None)
    else:
        inputs = extract_builder_evaluation_payload(draft, None)
        with pytest.raises(SkillBuilderValidationError):
            await persist_builder_evaluation_records(
                db, skill=skill, user_id=skill.user_id, payload=inputs
            )
    with patch(_DATA_ROOT_PATCH, str(tmp_path)):
        result = await prepare_skill_evaluation_set(
            db=db,
            skill=skill,
            user_id=skill.user_id,
            source_kind="package_import",
            allow_llm_generation=True,
            model_builder=_fake_builder_model(payload),
        )
    assert result.status == SkillEvaluationPreparationStatus.FAILED
    assert result.evaluation_set_id is None


def test_adapter_rechecks_case_limit_after_adding_metadata():
    case: dict[str, JsonValue] = {"input": "작업", "extension": ""}
    size = len(json.dumps(case, ensure_ascii=False, separators=(",", ":")).encode())
    case["extension"] = "x" * (MAX_SKILL_EVAL_CASE_BYTES - size)
    assert evaluation.normalize_cases([case]) == [case]
    with pytest.raises(SkillEvaluationFileAdapterError, match="maximum"):
        normalize_evaluation_file_payload({"evals": [case]})
