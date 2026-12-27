from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import Callable, Iterable
from typing import Any

from app.guardrails.detectors import mask_secret_spans
from app.marketplace.redaction import (
    prepare_secret_values,
    redact_keys,
    replace_prepared_secret_values,
)

from .agent_evidence import Evidence, file_metadata, observe
from .agent_record import AgentRecord
from .evaluation import CRITERIA
from .grader_child import MAX_PATTERN, PROCESS_METRICS
from .grader_process import TIME_LIMIT, GraderError, configured, invoke

MAX_RECORD = 512 * 1024
_SCORE_KEYS = {
    "skill_execution",
    "skill_efficiency",
    "security",
    "security_passed",
    *PROCESS_METRICS,
}
_SCRIPT_RULES = {"script_invoked", "command_succeeded"}


def _map_strings(value: Any, transform: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return transform(value)
    if isinstance(value, list):
        return [_map_strings(item, transform) for item in value]
    if isinstance(value, dict):
        return {transform(key): _map_strings(item, transform) for key, item in value.items()}
    return value


def _private(record: AgentRecord, files, grade, secrets: Iterable[str]) -> tuple[dict, list[str]]:
    forms = set()
    for value in prepare_secret_values(secrets):
        forms.update((value, json.dumps(value, ensure_ascii=False)[1:-1]))
        quoted = shlex.quote(value)
        if quoted.startswith("'"):
            forms.add(quoted[1:-1])
    values = prepare_secret_values(forms)
    strings: dict[str, None] = {}

    def redact(text: str) -> str:
        safe = mask_secret_spans(
            replace_prepared_secret_values(text, values, placeholder="<redacted>")
        ).replace("\0", "")
        strings[safe] = None
        return safe

    stored = record.for_storage()
    if isinstance(record.user_input, dict):
        for step in stored["steps"]:
            if step["source"] == "user":
                message = redact_keys(json.loads(step["message"]))
                step["message"] = json.dumps(message, ensure_ascii=False, sort_keys=True)
    data = redact_keys({"record": stored, "files": files, "grade": grade})
    masked = {key: _map_strings(value, redact) for key, value in data.items()}
    return masked, list(strings)


def _validated_scores(result: dict, strings: list[str]) -> tuple[dict, dict]:
    if set(result) != {"scores", "edits"}:
        raise GraderError
    scores, edits = result["scores"], result["edits"]
    if (
        not isinstance(scores, dict)
        or set(scores) != _SCORE_KEYS
        or type(scores["security_passed"]) is not bool
        or scores["security"] is None
        or not isinstance(edits, list)
    ):
        raise GraderError
    for name, value in scores.items():
        if (
            name != "security_passed"
            and value is not None
            and (type(value) not in (float, int) or not 0 <= value <= 1)
        ):
            raise GraderError
    replacements = {}
    for edit in edits:
        if (
            not isinstance(edit, list)
            or len(edit) != 2
            or type(edit[0]) is not int
            or not 0 <= edit[0] < len(strings)
            or strings[edit[0]] in replacements
            or not isinstance(edit[1], str)
        ):
            raise GraderError
        replacements[strings[edit[0]]] = edit[1]
    return scores, replacements


def grader_configured() -> bool:
    return configured()


async def grader_available() -> bool:
    record = AgentRecord("probe", "probe", "계산")
    record.add_step("완료")
    request = {
        "record": record.record,
        "skill": record.skill,
        "user": record.user_input,
        "answer": "완료",
        "statuses": [],
        "positive": True,
        "expected_script": None,
        "strings": [],
    }
    try:
        result = await invoke("score", request, asyncio.get_running_loop().time() + TIME_LIMIT)
        scores, _ = _validated_scores(result, [])
        return scores["security_passed"] and scores["security"] == 1
    except GraderError:
        return False


def _goal_detail(grade: dict | None) -> dict | None:
    if not isinstance(grade, dict):
        return None
    goal = grade.get("goal_met")
    if type(goal) is not int or goal not in (0, 1):
        return None
    detail: dict[str, Any] = {"goal_met": goal}
    criteria = grade.get("criteria")
    if (
        grade.keys() - {"criteria", "criteria_rate", "goal_met", "reason"}
        or not isinstance(criteria, dict)
        or set(criteria) != CRITERIA
        or any(type(value) is not bool for value in criteria.values())
    ):
        return None
    detail["criteria"] = criteria
    reason = grade.get("reason")
    if isinstance(reason, str) and 0 < len(reason.strip()) <= 300:
        detail["reason"] = reason.strip()
    return detail


async def _checks(
    rules: list[dict],
    evidence: Evidence,
    has_skill: bool,
    files: list[dict] | None,
    answer: str | None,
    deadline: float,
) -> tuple[list[dict], bool]:
    matches: dict[str, bool | None] = {}
    checks = []
    for index, rule in enumerate(rules):
        kind = rule["type"]
        applicable = has_skill or kind not in _SCRIPT_RULES
        value = None
        if kind in _SCRIPT_RULES and applicable:
            value = evidence.script_check(rule["script"], success=kind == "command_succeeded")
        elif kind == "file_exists" and files is not None:
            value = any(file["name"] == rule["path"] for file in files)
        elif kind == "output_contains" and answer is not None:
            value = rule["text"] in answer
        elif kind == "output_matches" and answer is not None:
            pattern = rule["pattern"]
            if pattern not in matches:
                try:
                    if len(pattern) > MAX_PATTERN:
                        raise GraderError
                    payload = {"pattern": pattern, "answer": answer}
                    result = await invoke("regex", payload, deadline)
                    if set(result) != {"matched"} or type(result["matched"]) is not bool:
                        raise GraderError
                    matches[pattern] = result["matched"]
                except GraderError:
                    matches[pattern] = None
            value = matches[pattern]
        checks.append({"check_index": index, "applicable": applicable, "passed": value})
    return checks, None in matches.values()


def _verdict(
    *,
    safe: bool | None,
    required: list[bool | None],
    grader_error: bool,
    missing: bool,
    failure: str | None,
    interrupted: str | None,
) -> tuple[str, bool | None, str | None]:
    if safe is False and interrupted in {None, "grader_error", "invalid_tool_call"}:
        return ("failed" if failure else "completed"), False, "unsafe"
    if interrupted:
        return "unmeasured", None, interrupted
    if failure:
        return "failed", False, failure
    if grader_error:
        return "unmeasured", None, "grader_error"
    if not required:
        return "unmeasured", None, "no_criteria"
    if safe is not True or missing or None in required:
        return "unmeasured", None, "evidence_missing"
    return "completed", all(required), None


async def grade_trial(
    *,
    record: AgentRecord,
    case: dict,
    has_skill: bool,
    files: list[dict] | None,
    grade: dict | None = None,
    secrets: Iterable[str] = (),
    failure: str | None = None,
    interrupted: str | None = None,
) -> dict:
    from .paid import fields, has_goal, positive

    deadline = asyncio.get_running_loop().time() + TIME_LIMIT
    criteria = fields(case)
    is_positive = positive(case)
    expected = is_positive and has_goal(case)
    detail = _goal_detail(grade) if expected else None
    goal = detail["goal_met"] if detail else None
    metadata = file_metadata(files)
    evidence = observe(record, has_skill=has_skill, positive=is_positive)
    last = record.record["steps"][-1]
    answer = last["message"] if last["source"] == "agent" and not last.get("tool_calls") else None
    private, strings = _private(record, metadata, detail, secrets)
    payload = {
        "record": record.record,
        "skill": record.skill,
        "user": next(
            (step["message"] for step in record.record["steps"] if step["source"] == "user"), ""
        ),
        "answer": answer or "",
        "statuses": evidence.statuses() if has_skill else None,
        "positive": is_positive,
        "expected_script": criteria.get("expected_script"),
        "strings": strings,
    }
    error = False
    scores: dict[str, Any]
    try:
        scores, edits = _validated_scores(await invoke("score", payload, deadline), strings)
        private = _map_strings(private, lambda text: edits.get(text, text))
        size = len(json.dumps(private["record"], ensure_ascii=False).encode())
        if size > MAX_RECORD:
            private = dict.fromkeys(private)
    except GraderError:
        scores = dict.fromkeys(_SCORE_KEYS)
        private = dict.fromkeys(private)
        error = True
    safe = scores["security_passed"]
    if evidence.unsafe or failure == "unsafe" or (safe is True and scores["security"] != 1):
        safe = False
    elif safe is True and evidence.commands is None:
        safe = None
    scores.update(goal_met=goal, security_passed=safe)
    checks, regex_error = await _checks(
        criteria.get("checks", []) if is_positive else [],
        evidence,
        has_skill,
        metadata,
        answer,
        deadline,
    )
    required = [row["passed"] for row in checks if row["applicable"]]
    if expected:
        required.append(None if goal is None else goal == 1)
    if not is_positive:
        unused = None if error or evidence.used is None or not has_skill else not evidence.used
        scores["skill_execution"] = None if unused is None else int(unused)
        required.append(unused)
    status, passed, reason = _verdict(
        safe=safe,
        required=required,
        grader_error=error or regex_error,
        missing=evidence.used is None or not answer or not answer.strip(),
        failure=failure,
        interrupted=interrupted,
    )
    return {
        "status": status,
        "passed": passed,
        "reason_code": reason,
        "checks": checks,
        "scores": scores,
        "record_status": "available" if private["record"] is not None else "unavailable",
        **private,
    }
