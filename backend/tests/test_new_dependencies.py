"""A change fails on a dependency version it adds with a known vulnerability, and on no other."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.error import URLError

import pytest

from tests.script_modules import SCRIPTS, load_module

check = load_module("new_dependencies")
ROOT = SCRIPTS.parent
AIOHTTP = check.Package("PyPI", "aiohttp", "3.9.0")
LODASH = check.Package("npm", "lodash", "4.17.20")
GHSA = {"id": "GHSA-1", "aliases": ["CVE-1", "PYSEC-1"], "summary": "Reads any file"}
PYSEC = {"id": "PYSEC-1", "aliases": ["CVE-1", "GHSA-1"]}

UV_LOCK = """
[[package]]
name = "aiohttp"
version = "3.9.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "moldy"
version = "0.1.0"
source = { editable = "." }
"""
BUN_LOCK = """{
  "packages": {
    "lodash": ["lodash@4.17.20", "", {}, "sha512-,]=="],
    "renamed": ["lodash@4.17.20", "", { "bin": "a.js", }, "sha512-b=="],
    "@moldy/app": ["@moldy/app@workspace:frontend"],
    "xlsx": ["xlsx@vendor/xlsx-0.20.3.tgz", {}],
  },
}
"""
PACKAGE_LOCK = json.dumps(
    {
        "packages": {
            "": {"name": "worker", "version": "0.1.0"},
            "packages/own": {"name": "own", "version": "0.1.0"},
            "node_modules/own": {"resolved": "packages/own", "link": True},
            "node_modules/a/node_modules/lodash": {"version": "4.17.20"},
            "node_modules/renamed": {"name": "lodash", "version": "4.17.20"},
        }
    }
)
REQUIREMENTS = """# aiohttp==1.0.0
AioHTTP[speedups]==3.9.0 ; python_version >= "3.12" \\
    --hash=sha256:00
"""


def osv(vulnerable: dict[Any, list[dict[str, Any]]]) -> Callable[..., Any]:
    """Answer as OSV does, with one advisory a page."""

    def ask(path: str, body: dict[str, Any] | None = None) -> Any:
        if body is None:
            name = path.removeprefix("vulns/")
            return next(r for records in vulnerable.values() for r in records if r["id"] == name)
        results = []
        for query in body["queries"]:
            package = check.Package(*query["package"].values(), query["version"])
            page = int(query.get("page_token", 0))
            records = vulnerable.get(package, [])
            result: dict[str, Any] = {"vulns": [{"id": r["id"]} for r in records[page : page + 1]]}
            if page + 1 < len(records):
                result["next_page_token"] = str(page + 1)
            results.append(result if records else {})
        return {"results": results}

    return ask


def not_asked(*_: object) -> Any:
    raise AssertionError("a change that adds nothing must not depend on OSV")


@pytest.fixture
def commit(tmp_path: Path) -> Callable[..., str]:
    def git(*arguments: str) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=")
        return subprocess.run(
            ["/usr/bin/git", *who, *arguments],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q")

    def save(files: dict[str, str], after: str = "") -> str:
        if after:
            git("checkout", "-q", "--detach", after)
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text, "utf-8")
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "change")
        return git("rev-parse", "HEAD")

    return save


@pytest.mark.parametrize(
    ("path", "text", "package"),
    [
        ("backend/uv.lock", UV_LOCK, AIOHTTP),
        ("bun.lock", BUN_LOCK, LODASH),
        ("worker/package-lock.json", PACKAGE_LOCK, LODASH),
        ("tools/requirements.txt", REQUIREMENTS, AIOHTTP),
    ],
)
def test_a_version_from_a_registry_is_read_from_each_lock_file(
    commit: Callable[..., str], tmp_path: Path, path: str, text: str, package: Any
) -> None:
    before = commit({"README.md": ""})

    assert check.added(before, commit({path: text}), tmp_path) == [package]


def test_every_lock_file_of_the_repository_can_be_read() -> None:
    listed = subprocess.run(
        ["/usr/bin/git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    readers = {Path(path): check.READERS.get(Path(path).name) for path in listed}
    unread = [path for path, read in readers.items() if path.suffix == ".lock" and not read]
    empty = [path for path, read in readers.items() if read and not read((ROOT / path).read_text())]

    assert not unread, f"scripts/new_dependencies.py의 READERS에 읽는 방법을 더해 주세요: {unread}"
    assert not empty, f"scripts/new_dependencies.py가 의존성을 하나도 찾지 못했습니다: {empty}"


@pytest.mark.parametrize(
    ("records", "code"),
    [
        pytest.param([], 0, id="no advisory"),
        pytest.param([GHSA | {"database_specific": {"severity": "LOW"}}], 0, id="low"),
        pytest.param([GHSA | {"database_specific": {"severity": "MODERATE"}}], 1, id="moderate"),
        pytest.param([GHSA | {"database_specific": {"severity": "CRITICAL"}}], 1, id="critical"),
        pytest.param([PYSEC], 1, id="nobody has rated it"),
        pytest.param(
            [PYSEC, GHSA | {"database_specific": {"severity": "LOW"}}], 0, id="rated elsewhere"
        ),
        pytest.param([PYSEC | {"withdrawn": "2026-01-01T00:00:00Z"}], 0, id="withdrawn"),
        pytest.param(
            [
                {"id": "GHSA-2", "database_specific": {"severity": "LOW"}},
                GHSA | {"database_specific": {"severity": "HIGH"}},
            ],
            1,
            id="on the second page",
        ),
    ],
)
def test_only_a_problem_of_moderate_severity_or_higher_fails(
    commit: Callable[..., str], tmp_path: Path, records: list[dict[str, Any]], code: int
) -> None:
    before = commit({"README.md": ""})
    after = commit({"uv.lock": UV_LOCK, "bun.lock": BUN_LOCK})

    assert check.main(before, after, tmp_path, osv({AIOHTTP: records})) == code


def test_a_failure_names_the_package_and_the_problem(
    commit: Callable[..., str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = commit({"README.md": ""})

    check.main(before, commit({"uv.lock": UV_LOCK}), tmp_path, osv({AIOHTTP: [GHSA]}))

    assert "aiohttp 3.9.0 (PyPI): GHSA-1 Reads any file" in capsys.readouterr().err


def test_a_version_that_was_there_or_came_from_main_is_not_an_addition(
    commit: Callable[..., str], tmp_path: Path
) -> None:
    start = commit({"uv.lock": UV_LOCK, "bun.lock": BUN_LOCK})
    main = commit({"uv.lock": UV_LOCK.replace("3.9.0", "3.10.0")}, after=start)
    change = commit({"README.md": "changed"}, after=start)

    assert check.main(main, change, tmp_path, not_asked) == 0


def test_a_change_fails_when_osv_cannot_be_reached(
    commit: Callable[..., str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def offline(*_: object) -> Any:
        raise URLError("offline")

    before = commit({"README.md": ""})

    assert check.main(before, commit({"uv.lock": UV_LOCK}), tmp_path, offline) == 1
    assert "다시 실행" in capsys.readouterr().err
