"""Fail on a CodeQL result of medium severity or higher that nobody has reviewed."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
REVIEWED = Path(".github/codeql/reviewed.json")
MEDIUM = 4.0
WHAT_TO_DO = f"""
코드를 고쳐 주세요. 문제가 없는 코드라면 이유와 함께 {REVIEWED}에 적습니다.
rule과 path에는 위에 나온 값을, code에는 그 줄의 내용을 앞뒤 공백 없이 그대로 적습니다."""


class Result(NamedTuple):
    rule: str
    path: str
    code: str


def severe_results(report: dict[str, Any], root: Path = ROOT) -> dict[Result, str]:
    """Named by the text of the line, so an edit above it does not ask for a new review."""
    found = {}
    for run in report["runs"]:
        tools = [run["tool"]["driver"], *run["tool"].get("extensions", [])]
        scores = {
            rule["id"]: float(rule.get("properties", {}).get("security-severity", 0))
            for tool in tools
            for rule in tool.get("rules", [])
        }
        for result in run["results"]:
            rule = result["ruleId"]
            if scores[rule] < MEDIUM:
                continue
            place = result["locations"][0]["physicalLocation"]
            path, line = place["artifactLocation"]["uri"], place["region"]["startLine"]
            code = (root / path).read_text("utf-8").split("\n")[line - 1].strip()
            message = " ".join(result["message"]["text"].split())
            found[Result(rule, path, code)] = f"{path}:{line} [{rule}] {message}"
    return found


def reviewed_results(root: Path = ROOT) -> set[Result]:
    entries = json.loads((root / REVIEWED).read_text("utf-8"))
    return {
        Result(entry["rule"], entry["path"], code) for entry in entries for code in entry["code"]
    }


def main(folder: str, root: Path = ROOT) -> int:
    reports = [json.loads(path.read_text("utf-8")) for path in Path(folder).glob("*.sarif")]
    if not reports or not all(report["runs"] for report in reports):
        print("CodeQL 결과가 없습니다. 앞 단계의 로그를 확인해 주세요.", file=sys.stderr)
        return 1
    reviewed = reviewed_results(root)
    new = sorted(
        where
        for report in reports
        for result, where in severe_results(report, root).items()
        if result not in reviewed
    )
    for where in new:
        print(where, file=sys.stderr)
    if new:
        print(WHAT_TO_DO, file=sys.stderr)
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
