"""Fail when a change adds a dependency version with a known vulnerability of moderate severity.

Only the lock files are compared and only what the change adds is looked up at OSV, so a
change that adds nothing passes without a request.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import tomllib
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
OSV = "https://api.osv.dev/v1"
LEVELS = {"LOW": 1, "MODERATE": 2, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
FAILS_FROM = LEVELS["MODERATE"]
BATCH = 500
ATTEMPTS = 3
OWN_PROJECT = {"editable", "virtual", "directory"}
STRING_OR_LAST_COMMA = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])')
PINNED = re.compile(r"^([\w.-]+)(?:\[[^\]]*\])?==([^\s;,\\]+)", re.MULTILINE)

Ask = Callable[..., Any]


class Package(NamedTuple):
    ecosystem: str
    name: str
    version: str


def uv_lock(text: str) -> set[Package]:
    return {
        Package("PyPI", package["name"], package["version"])
        for package in tomllib.loads(text).get("package", [])
        if "version" in package and not OWN_PROJECT & package.get("source", {}).keys()
    }


def bun_lock(text: str) -> set[Package]:
    lock = json.loads(STRING_OR_LAST_COMMA.sub(lambda found: found[1] or "", text))
    named = [entry[0].rpartition("@") for entry in lock.get("packages", {}).values()]
    return {Package("npm", name, version) for name, _, version in named if version[:1].isdigit()}


def package_lock(text: str) -> set[Package]:
    return {
        Package("npm", package.get("name") or path.rpartition("node_modules/")[2], version)
        for path, package in json.loads(text).get("packages", {}).items()
        if "node_modules/" in path and (version := package.get("version"))
    }


def requirements(text: str) -> set[Package]:
    return {
        Package("PyPI", re.sub(r"[-_.]+", "-", name).lower(), version)
        for name, version in PINNED.findall(text)
    }


READERS = {
    "uv.lock": uv_lock,
    "bun.lock": bun_lock,
    "package-lock.json": package_lock,
    "requirements.txt": requirements,
}


def _git(root: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def locked(revision: str, root: Path = ROOT) -> set[Package]:
    return {
        package
        for path in _git(root, "ls-tree", "-r", "-z", "--name-only", revision).split("\0")
        if (read := READERS.get(PurePosixPath(path).name))
        for package in read(_git(root, "show", f"{revision}:{path}"))
    }


def added(base: str, head: str, root: Path = ROOT) -> list[Package]:
    """Compare with where the change started, so a version main dropped since then is not added."""
    start = _git(root, "merge-base", base, head).strip()
    return sorted(locked(head, root) - locked(start, root))


def ask_osv(path: str, body: object = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"{OSV}/{path}", data, {"Content-Type": "application/json"})
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                return json.load(answer)
        except OSError:
            if attempt == ATTEMPTS:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def advisories(packages: Iterable[Package], ask: Ask) -> dict[Package, set[str]]:
    found: dict[Package, set[str]] = {}
    waiting: list[tuple[Package, str | None]] = [(package, None) for package in packages]
    while waiting:
        batch, waiting = waiting[:BATCH], waiting[BATCH:]
        queries = [
            {
                "package": {"ecosystem": package.ecosystem, "name": package.name},
                "version": package.version,
                **({"page_token": page} if page else {}),
            }
            for package, page in batch
        ]
        answers = ask("querybatch", {"queries": queries})["results"]
        for (package, _), answer in zip(batch, answers, strict=True):
            found.setdefault(package, set()).update(item["id"] for item in answer.get("vulns", []))
            if page := answer.get("next_page_token"):
                waiting.append((package, page))
    return {package: ids for package, ids in found.items() if ids}


def _names(record: dict[str, Any]) -> set[str]:
    return {record["id"], *record.get("aliases", [])}


def severe(ids: Iterable[str], ask: Ask) -> list[str]:
    """The same problem has a record per database, and often only one of them has a severity.

    A problem nobody has rated counts, as a malicious package has no rating.
    """
    records = [ask(f"vulns/{name}") for name in sorted(ids)]
    records = [record for record in records if not record.get("withdrawn")]
    found = []
    for record in records:
        levels = [
            LEVELS[level]
            for other in records
            if _names(record) & _names(other)
            and (level := str(other.get("database_specific", {}).get("severity"))) in LEVELS
        ]
        if max(levels, default=FAILS_FROM) >= FAILS_FROM:
            found.append(f"{record['id']} {record.get('summary', '')}".strip())
    return found


def main(base: str, head: str, root: Path = ROOT, ask: Ask = ask_osv) -> int:
    packages = added(base, head, root)
    print(f"이 변경이 더한 의존성은 {len(packages)}개입니다.")
    try:
        problems = [
            f"{package.name} {package.version} ({package.ecosystem}): {problem}"
            for package, ids in advisories(packages, ask).items()
            for problem in severe(ids, ask)
        ]
    except OSError as error:
        print(f"취약점 정보를 받지 못했습니다. 작업을 다시 실행해 주세요. {error}", file=sys.stderr)
        return 1
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print("알려진 취약점이 없는 버전으로 바꿔 주세요.", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
