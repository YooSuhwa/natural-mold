"""The scripts that CI, the hooks and `bun run` start do not use the tools of finished plans.

Those tools (final attempts, operation ledger, project gates, plan history, task10 reviews) are
gone. A script that imports one of them again would stop at its first line in CI.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_FOLDERS = (ROOT / "scripts", ROOT / "backend/scripts", ROOT / "frontend/scripts")
STARTED_FROM = (
    *(ROOT / ".github/workflows").glob("*.yml"),
    *(path for path in (ROOT / ".husky").iterdir() if path.is_file()),
    ROOT / "package.json",
    ROOT / "frontend/package.json",
)
SCRIPT_NAME = re.compile(r"[\w-]+\.(?:py|sh|mjs|json)\b")
MODULE_RUN = re.compile(r"-m[\"',\s]+(?:\w+\.)*(\w+)")
FINISHED = re.compile(
    r"final_attempt_|operation_ledger_|append[-_]operation|(run[-_])?project[-_](gate|restart[-_]plan)"
    r"|check_project_facts|(check_)?plan_history|postgres_company_suite|postgres_task7_receipt|task10_"
)


def _named_in(path: Path) -> set[str]:
    """The names of the scripts that this file starts or imports."""
    text = path.read_text(encoding="utf-8")
    names = {match.group() for match in SCRIPT_NAME.finditer(text)}
    names |= {f"{match[1]}.py" for match in MODULE_RUN.finditer(text)}
    if path.suffix == ".py":
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[-1] + ".py" for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or "", *(alias.name for alias in node.names)]
                names |= {module.split(".")[-1] + ".py" for module in modules}
    return names


def _scripts() -> dict[str, list[Path]]:
    """The scripts in the three folders and their subfolders, by file name."""
    scripts: dict[str, list[Path]] = {}
    for folder in SCRIPT_FOLDERS:
        for path in folder.rglob("*"):
            if SCRIPT_NAME.fullmatch(path.name):
                scripts.setdefault(path.name, []).append(path)
    return scripts


def _reached() -> dict[str, str]:
    """Every script that a live command can reach, with the file that names it."""
    scripts = _scripts()
    reached: dict[str, str] = {}
    waiting = [*STARTED_FROM]
    while waiting:
        source = waiting.pop()
        for name in sorted(_named_in(source) - reached.keys()):
            files = scripts.get(name, [])
            if files or FINISHED.match(name):
                reached[name] = source.relative_to(ROOT).as_posix()
                waiting += [file for file in files if file.suffix != ".json"]
    return reached


def test_live_scripts_do_not_use_the_tools_of_finished_plans() -> None:
    reached = _reached()

    assert {
        "postgres_manifest_io.py",
        "e2e_test_runner.py",
        "combine_backend_coverage.py",
        "portless_dev.py",
        "lint.py",
        "check_browser_routes.py",
        "source_inventory.py",
    } <= set(reached)
    finished = [f"{by} uses {name}" for name, by in reached.items() if FINISHED.match(name)]
    assert not finished, "Remove these uses; the tools were deleted:\n" + "\n".join(finished)
