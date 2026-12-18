from __future__ import annotations

from collections.abc import Mapping

from app.agent_runtime.skill_builder.eval_limits import MAX_SKILL_EVAL_CASES
from app.schemas.skill_builder import JsonValue
from app.services.skill_evaluation_case_limits import (
    SkillEvaluationCaseSizeError,
    validate_evaluation_case_sizes,
)

type JsonObject = dict[str, JsonValue]


class SkillEvaluationFileAdapterError(ValueError):
    pass


def normalize_evaluation_file_payload(payload: Mapping[str, JsonValue]) -> JsonObject:
    from app.skills.intake.evaluation import strip_commands, validate_cases

    evals = _eval_cases(strip_commands(payload.get("evals")))
    try:
        validate_cases(evals)
    except ValueError as exc:
        raise SkillEvaluationFileAdapterError(str(exc)) from exc
    normalized_evals = [_normalize_case(case, index=index) for index, case in enumerate(evals)]
    try:
        validate_evaluation_case_sizes(normalized_evals)
    except SkillEvaluationCaseSizeError as exc:
        raise SkillEvaluationFileAdapterError(str(exc)) from exc
    normalized_evals_json: list[JsonValue] = list(normalized_evals)
    return {
        "schema_version": _schema_version(payload.get("schema_version")),
        "name": _name(payload),
        "description": _optional_str(payload.get("description")),
        "evals": normalized_evals_json,
    }


def _eval_cases(value: JsonValue | None) -> list[JsonObject]:
    if not isinstance(value, list):
        raise SkillEvaluationFileAdapterError("eval file must include an evals list")
    if not value:
        raise SkillEvaluationFileAdapterError("eval file requires at least one case")
    if len(value) > MAX_SKILL_EVAL_CASES:
        raise SkillEvaluationFileAdapterError(f"eval file exceeds {MAX_SKILL_EVAL_CASES} cases")
    cases: list[JsonObject] = []
    for item in value:
        if not isinstance(item, dict):
            raise SkillEvaluationFileAdapterError("eval cases must be JSON objects")
        cases.append(dict(item))
    return cases


def _normalize_case(case: JsonObject, *, index: int) -> JsonObject:
    from app.skills.intake.evaluation import EXTENDED

    if "input" in case:
        result = _moldy_case(case)
    elif "prompt" in case or "question" in case:
        result = _claude_case({**case, "prompt": case.get("prompt", case.get("question"))})
    else:
        raise SkillEvaluationFileAdapterError(f"eval case {index} must include input or prompt")
    result["expected"] = case.get("expected", case.get("expected_output", case.get("ground_truth")))
    metadata = _metadata(result.get("metadata"))
    if "files" in case:
        metadata["files"] = case["files"]
    if "id" in case and "input" in case:
        metadata["id"] = case["id"]
    if EXTENDED.intersection(case) or EXTENDED.intersection(metadata):
        metadata.update({k: case[k] for k in EXTENDED | {"files", "id"} if k in case})
        metadata["source_schema"] = "skill_evaluator"
        original: list[JsonValue] = []
        original.extend(sorted(case))
        metadata["original_fields"] = original
    result["metadata"] = metadata
    return result


def _moldy_case(case: JsonObject) -> JsonObject:
    metadata = _metadata(case.get("metadata"))
    metadata.pop("execute_in_skill", None)
    metadata.setdefault("source_schema", "moldy")
    return {
        "input": case["input"],
        "expected": case.get("expected"),
        "tags": _tags(case.get("tags")),
        "metadata": metadata,
    }


def _claude_case(case: JsonObject) -> JsonObject:
    metadata = _metadata(case.get("metadata"))
    metadata["source_schema"] = "claude_skill_creator"
    external_id = case.get("id")
    if isinstance(external_id, str) and external_id:
        metadata["external_id"] = external_id
    files = _list_or_none(case.get("files"))
    if files is not None:
        metadata["files"] = files
    expectations = _list_or_none(case.get("expectations"))
    if expectations is not None:
        metadata["expectations"] = expectations
    return {
        "input": case["prompt"],
        "expected": case.get("expected_output"),
        "tags": _tags(case.get("tags")),
        "metadata": metadata,
    }


def _schema_version(value: JsonValue | None) -> int:
    if isinstance(value, bool):
        return 1
    if isinstance(value, int) and value >= 1:
        return value
    return 1


def _name(payload: Mapping[str, JsonValue]) -> str:
    name = payload.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    skill_name = payload.get("skill_name")
    if isinstance(skill_name, str) and skill_name.strip():
        return f"{skill_name.strip()} imported evals"
    return "Imported skill evaluation"


def _optional_str(value: JsonValue | None) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _metadata(value: JsonValue | None) -> JsonObject:
    if isinstance(value, dict):
        return dict(value)
    if value is None:
        return {}
    raise SkillEvaluationFileAdapterError("metadata must be a JSON object")


def _tags(value: JsonValue | None) -> list[JsonValue]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SkillEvaluationFileAdapterError("tags must be a list")
    return [item for item in value if isinstance(item, str)]


def _list_or_none(value: JsonValue | None) -> list[JsonValue] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise SkillEvaluationFileAdapterError("files and expectations must be lists")
    return value
