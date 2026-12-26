"""V2 evaluation metrics. The resampling unit is a complete case, never one repeat."""

import json
import math
import random
import re
from statistics import fmean
from typing import Any

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.skill_builder.eval_limits import MAX_SKILL_EVAL_CASES
from app.guardrails.detectors import mask_secret_spans
from app.skills.package_hash import PackageHashError, canonical_path

CRITERIA = {
    "ACTION_CORRECT",
    "FACTUALLY_ACCURATE",
    "TASK_ADDRESSED",
    "ACTIONABLE",
    "FORMAT_FOLLOWED",
}
EXTENDED = {
    "expected_skill",
    "acceptable_skills",
    "expected_script",
    "assertions",
    "expected_behavior",
    "checks",
}


def strip_commands(value: Any) -> Any:
    if isinstance(value, list):
        return [strip_commands(x) for x in value]
    if isinstance(value, dict):
        return {
            k: strip_commands(v)
            for k, v in value.items()
            if k.casefold() not in {"execute_in_skill", "command", "commands", "shell", "argv"}
        }
    return value


def safe_path(path):
    try:
        if not isinstance(path, str) or canonical_path(path) != path:
            raise ValueError("invalid_path")
    except PackageHashError:
        raise ValueError("invalid_path") from None


def same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            same_json(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


_ALIASES = {
    "prompt": "input",
    "question": "input",
    "expected_output": "expected",
    "ground_truth": "expected",
    "acceptable_alternates": "acceptable_skills",
}


def _canonical_fields(source: dict) -> dict:
    result = {}
    for key, value in source.items():
        name = _ALIASES.get(key, key)
        if name in result and not same_json(result[name], value):
            raise ValueError("conflicting_aliases")
        result[name] = value
    return result


def _normalize_case(raw: dict) -> dict:
    case = _canonical_fields(raw)
    metadata = case.pop("metadata", None)
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError("invalid_metadata")
    nested = _canonical_fields(metadata or {})
    for key in nested.keys() & case.keys():
        if not same_json(case[key], nested.pop(key)):
            raise ValueError("conflicting_metadata")
    for key in ("input", "expected", "tags"):
        if key in nested:
            case[key] = nested.pop(key)
    if "input" not in case:
        raise ValueError("invalid_input")
    if "tags" in case and (
        not isinstance(case["tags"], list) or not all(isinstance(tag, str) for tag in case["tags"])
    ):
        raise ValueError("invalid_tags")
    fields = {**nested, **case}
    if "external_id" in fields and "id" in fields:
        if not same_json(fields["external_id"], fields["id"]):
            raise ValueError("invalid_case_id")
        case.pop("external_id", None)
        nested.pop("external_id", None)
    elif "external_id" in case:
        nested["external_id"] = case.pop("external_id")
    for source in (case, nested):
        for key in ("expected_behavior", "expected_script"):
            if key not in source:
                continue
            value = source[key]
            if key == "expected_script" and value is None:
                del source[key]
            elif isinstance(value, list):
                if not value or not all(isinstance(v, str) and v.strip() for v in value):
                    raise ValueError("invalid_text")
                source[key] = "\n".join(value)
    if metadata is not None or nested:
        case["metadata"] = nested
    return strip_commands(case)


def normalize_cases(cases: list, *, slug: str | None = None) -> list[dict]:
    """Normalize only incoming writes. Signed cases must be verified as stored."""
    from app.services.skill_evaluation_case_limits import validate_evaluation_case_sizes

    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_SKILL_EVAL_CASES:
        raise ValueError("case_count")
    if not all(isinstance(case, dict) for case in cases):
        raise ValueError("invalid_case")
    validate_evaluation_case_sizes(cases)
    normalized = [_normalize_case(case) for case in cases]
    validate_evaluation_case_sizes(normalized)
    validate_cases(normalized, slug=slug)
    return normalized


def validate_cases(cases: list, *, slug: str | None = None):
    if not 1 <= len(cases) <= MAX_SKILL_EVAL_CASES:
        raise ValueError("case_count")
    seen = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("invalid_case")
        if slug is not None and "input" not in case:
            raise ValueError("invalid_input")
        for key in ("input", "expected"):
            names = (
                ("input", "prompt", "question")
                if key == "input"
                else ("expected", "expected_output", "ground_truth")
            )
            values = [case[n] for n in names if n in case]
            if values and any(not same_json(value, values[0]) for value in values):
                raise ValueError("conflicting_aliases")
            if key == "input" and values:
                value = values[0]
                if not (
                    (isinstance(value, str) and value.strip())
                    or (isinstance(value, dict) and value)
                ):
                    raise ValueError("invalid_input")
        meta = case.get("metadata", {})
        if meta is None:
            meta = {}
        if not isinstance(meta, dict):
            raise ValueError("invalid_metadata")
        if any(not same_json(meta[key], case[key]) for key in meta.keys() & case.keys()):
            raise ValueError("conflicting_metadata")
        fields = {**meta, **case}
        if "id" in fields or "external_id" in meta:
            key = fields.get("id", meta.get("external_id"))
            if (
                type(key) not in (str, int)
                or not str(key).strip()
                or str(key) in seen
                or "external_id" in meta
                and not same_json(meta["external_id"], key)
            ):
                raise ValueError("invalid_case_id")
            seen.add(str(key))
        expected = fields.get("expected_skill")
        if (
            expected is not None
            and expected != ""
            and (not isinstance(expected, str) or not expected.strip() or slug and slug != expected)
        ):
            raise ValueError("invalid_expected_skill")
        for field in ("files", "acceptable_skills", "assertions"):
            values = fields.get(field, [])
            if not isinstance(values, list) or not all(
                isinstance(value, str) and value.strip() for value in values
            ):
                raise ValueError("invalid_list")
        alternatives = fields.get("acceptable_skills", [])
        if alternatives and (
            not expected
            or len(set(alternatives)) != len(alternatives)
            or len(set(alternatives) - {expected}) > 9
            or any(s != s.strip() for s in alternatives)
        ):
            raise ValueError("invalid_acceptable_skills")
        for path in fields.get("files", []):
            safe_path(path)
        for key in ("expected_behavior", "description"):
            if key in fields and not isinstance(fields[key], str):
                raise ValueError("invalid_text")
        if "expected_script" in fields:
            script = fields["expected_script"]
            if not isinstance(script, str):
                raise ValueError("invalid_path")
            for path in script.split("\n"):
                safe_path(path)
        checks = fields.get("checks", [])
        if not isinstance(checks, list):
            raise ValueError("invalid_checks")
        for check in checks:
            if not isinstance(check, dict) or not isinstance(check.get("type"), str):
                raise ValueError("invalid_check")
            required = {
                "output_contains": "text",
                "output_matches": "pattern",
                "file_exists": "path",
                "script_invoked": "script",
                "command_succeeded": "script",
            }.get(check["type"])
            if (
                not required
                or set(check) != {"type", required}
                or not isinstance(check[required], str)
                or not check[required]
            ):
                raise ValueError("invalid_check")
            if required in {"path", "script"}:
                safe_path(check[required])


def quality(body: str, files: list[str]) -> dict:
    reasons = {}

    def subtract(group, reason, points):
        reasons.setdefault(group, {})[reason] = points

    if not body.startswith("---"):
        subtract("structure", "frontmatter", 40)
    if not re.search(r"(?m)^description:\s*\S", body):
        subtract("discovery", "description", 40)
    if not re.search(r"할 때|하면|요청하면|\bwhen\b", body, re.I):
        subtract("discovery", "trigger", 30)
    if not re.search(r"예시|예제|example|\x60{3}", body, re.I):
        subtract("reliability", "example", 30)
    if not re.search(r"오류|실패|error|fail", body, re.I):
        subtract("reliability", "failure", 20)
    if not re.search(r"(?m)^#{1,4} ", body):
        subtract("structure", "headings", 20)
    if len(body.splitlines()) > 500:
        subtract("efficiency", "length", 40)
    if len(files) > 100:
        subtract("efficiency", "file_count", 20)
    weights = {"structure": 35, "discovery": 25, "reliability": 25, "efficiency": 15}
    parts = {k: max(0, 100 - sum(reasons.get(k, {}).values())) for k in weights}
    score = round(sum(parts[k] * w for k, w in weights.items()) / 100, 1)
    return {
        "version": "moldy-1",
        "score": score,
        "grade": "ABCDF"[sum(score < n for n in (90, 80, 70, 60))],
        "parts": parts,
        "deductions": reasons,
    }


def calls(
    positive: int, repeats: int, triggers: int, comparison: bool, *, graded: int | None = None
) -> tuple[int, int]:
    graded = positive if graded is None else graded
    if (
        not 1 <= repeats <= 5
        or not 0 <= graded <= positive
        or min(positive, triggers) < 0
        or not 1 <= max(positive, triggers) <= 50
    ):
        raise ValueError("invalid_sample")
    arms = repeats * (2 if comparison else 1)
    answers = positive * arms + 3 * triggers
    return answers + graded * arms, answers + 2 * graded * arms


def grade(raw: str, *, with_reason: bool = False) -> dict:
    def unique_fields(entries):
        result = dict(entries)
        if len(result) != len(entries):
            raise ValueError("invalid_grade")
        return result

    def invalid_constant(_):
        raise ValueError("invalid_grade")

    obj = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=invalid_constant)
    reason = obj.pop("reason", None) if with_reason and isinstance(obj, dict) else None
    if (
        not isinstance(obj, dict)
        or set(obj) != {"criteria", "goal_met"}
        or type(obj["goal_met"]) is not int
        or obj["goal_met"] not in (0, 1)
    ):
        raise ValueError("invalid_grade")
    flags = obj["criteria"]
    if (
        not isinstance(flags, dict)
        or set(flags) != CRITERIA
        or any(type(v) is not bool for v in flags.values())
    ):
        raise ValueError("invalid_criteria")
    result = {**obj, "criteria_rate": sum(flags.values()) / 5}
    if isinstance(reason, str) and 0 < len(reason.strip()) <= 300:
        clean = reason.strip()
        if "\x00" not in clean and not re.search(r"[\ud800-\udfff]", clean):
            masked = mask_secret_spans(redact_protocol_data("skill_evaluation", clean))
            if len(masked) <= 300:
                result["reason"] = masked
    return result


def answer_performance(events: list[dict], *, comparison: bool) -> tuple[dict, dict]:
    durations, tokens = {}, {}
    for event in events:
        slot = event["slot"]
        if not slot.startswith("answer/"):
            continue
        trial, _, arm = slot.rpartition("/")
        durations.setdefault(trial, {})
        tokens.setdefault(trial, {})
        duration = event.get("duration_ms")
        if duration is not None:
            durations[trial][arm] = duration
        incoming, outgoing = event.get("tokens_in"), event.get("tokens_out")
        if incoming is not None and outgoing is not None:
            tokens[trial][arm] = incoming + outgoing

    summary, benchmark = {}, {}
    for data, name, average, delta in (
        (durations, "duration", "average_duration_ms", "duration_delta_ms"),
        (tokens, "token", "average_tokens", "token_delta"),
    ):
        for group in ("with", "without"):
            arm = group + "_skill"
            values = [pair[arm] for pair in data.values() if arm in pair]
            if values:
                benchmark[group + "_" + average] = fmean(values)
                if group == "with":
                    summary[average] = fmean(values)
        if comparison and data:
            differences = [
                pair["with_skill"] - pair["without_skill"]
                for pair in data.values()
                if "with_skill" in pair and "without_skill" in pair
            ]
            benchmark[name + "_pairs"] = len(differences)
            benchmark[name + "_missing_pairs"] = len(data) - len(differences)
            if differences:
                summary[delta] = benchmark[delta] = fmean(differences)
    return summary, benchmark


def wilson(bits):
    n = len(bits)
    z = 1.95996398454
    p = fmean(bits)
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0, mid - half), min(1, mid + half)]


def summarize(pairs: list, negative: int, repeats: int, *, complete=True) -> dict[str, Any]:
    valid = [
        (a, b)
        for a, b in pairs
        if len(a) == len(b) == repeats and all(v in (0, 1) for v in [*a, *b])
    ]
    result = {
        "requested": len(pairs),
        "valid": len(valid),
        "status": "insufficient" if valid else "unavailable",
    }
    if not valid:
        return result
    diffs = [fmean(a) - fmean(b) for a, b in valid]
    lift = fmean(diffs)
    intervals = [wilson([pair[i][0] for pair in valid]) for i in (0, 1)]
    result.update(
        lift=lift,
        wilson=intervals,
        with_rate=fmean(fmean(a) for a, _ in valid),
        without_rate=fmean(fmean(b) for _, b in valid),
    )
    if len(valid) < 5:
        return result
    rng = random.Random(0)  # noqa: S311 - reproducible bootstrap
    samples = sorted(fmean(rng.choices(diffs, k=len(valid))) for _ in range(2000))
    low, high = samples[50], samples[1949]
    result.update(interval=[low, high], uncertain=low <= 0 <= high)
    if (
        complete
        and len(valid) == len(pairs)
        and len(valid) >= 10
        and negative >= 1
        and all(b - a <= 0.4 for a, b in [*intervals, [low, high]])
    ):
        result["status"] = "improved" if lift >= 0.05 else "worse" if lift <= -0.10 else "similar"
    return result


async def measure_checks(checks, answer):
    import asyncio
    import sys

    if not isinstance(answer, str):
        return [None] * len(checks)
    result = []
    until = asyncio.get_running_loop().time() + 5
    for check in checks:
        if check["type"] == "output_contains":
            result.append(check["text"] in answer)
            continue
        remaining = until - asyncio.get_running_loop().time()
        if check["type"] != "output_matches" or remaining <= 0 or len(check["pattern"]) > 2048:
            result.append(None)
            continue
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-S",
            "-c",
            "import re,json,sys,resource;resource.setrlimit(resource.RLIMIT_CPU,(1,1));"
            "sys.platform=='linux' and resource.setrlimit(resource.RLIMIT_AS,(2**28,2**28));"
            "print(int(bool(re.search(*json.load(sys.stdin)))))",
            env={},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            raw, _ = await asyncio.wait_for(
                proc.communicate(json.dumps([check["pattern"], answer]).encode()), min(1, remaining)
            )
            result.append(
                {b"1": True, b"0": False}.get(raw.strip()) if proc.returncode == 0 else None
            )
        except TimeoutError:
            result.append(None)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return result
