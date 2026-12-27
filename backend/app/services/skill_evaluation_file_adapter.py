from __future__ import annotations

from collections.abc import Mapping

from app.agent_runtime.skill_builder.eval_limits import MAX_SKILL_EVAL_CASES
from app.schemas.skill_builder import JsonValue
from app.services.skill_evaluation_case_limits import (
    validate_evaluation_case_sizes,
)

type JsonObject = dict[str, JsonValue]


class SkillEvaluationFileAdapterError(ValueError):
    pass


def normalize_evaluation_file_payload(payload: Mapping[str, JsonValue]) -> JsonObject:
    from app.skills.intake.evaluation import normalize_cases

    evals = _eval_cases(payload.get("evals"))
    try:
        cases = normalize_cases(evals)
        normalized_evals = [
            _file_case(case, original) for case, original in zip(cases, evals, strict=True)
        ]
        validate_evaluation_case_sizes(normalized_evals)
    except ValueError as exc:
        message = (
            "eval case must include input or prompt" if str(exc) == "invalid_input" else str(exc)
        )
        raise SkillEvaluationFileAdapterError(message) from exc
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


def _file_case(case: JsonObject, original: JsonObject) -> JsonObject:
    from app.skills.intake.evaluation import EXTENDED, strip_commands

    nested = case.pop("metadata", None)
    metadata: JsonObject = dict(nested) if isinstance(nested, dict) else {}
    result: JsonObject = {"input": case.pop("input"), "tags": case.pop("tags", [])}
    if "expected" in case:
        result["expected"] = case.pop("expected")
    metadata.update(case)
    if EXTENDED.intersection(metadata):
        metadata.setdefault("source_schema", "skill_evaluator")
        metadata.setdefault("original_fields", sorted(strip_commands(original)))
    elif "input" in original:
        metadata.setdefault("source_schema", "moldy")
    else:
        metadata.setdefault("source_schema", "claude_skill_creator")
        if "id" in metadata:
            metadata["external_id"] = metadata.pop("id")
        if metadata.get("expectations") is not None and not isinstance(
            metadata["expectations"], list
        ):
            raise SkillEvaluationFileAdapterError("files and expectations must be lists")
    result["metadata"] = metadata
    return result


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
