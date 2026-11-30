"""Run fast checks on the committed changes being pushed. Full suites run in CI."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def main(remote: str) -> None:
    head = git("rev-parse", "HEAD")
    paths: set[str] = set()
    for update in sys.stdin:
        _, tip, destination, old = update.split()
        if not destination.startswith("refs/heads/") or not tip.strip("0"):
            continue
        if not old.strip("0"):
            main_ref = f"refs/remotes/{remote}/main"
            base = subprocess.run(["git", "merge-base", main_ref, tip], capture_output=True)
            old = (
                base.stdout.decode().strip()
                if base.returncode == 0
                else git("hash-object", "-t", "tree", os.devnull)
            )
        subprocess.run(["git", "diff", "--check", old, tip], check=True)
        if tip != head:
            # A different checkout is required to run its tests.
            continue
        changed = subprocess.check_output(
            ["git", "diff", "--name-only", "--diff-filter=ACMR", "-z", old, tip]
        )
        paths.update(os.fsdecode(name) for name in changed.split(b"\0") if name)

    backend = Path("backend")
    unit = backend / "tests"
    tests: set[str] = set()
    stems: set[str] = set()
    for path in map(Path, paths):
        if path.suffix != ".py" or not path.is_file():
            continue
        if path.is_relative_to(unit):
            if path.name.startswith("test_") and not path.is_relative_to(unit / "integration"):
                tests.add(str(path.relative_to(backend)))
        elif path.is_relative_to(backend / "app") or path.is_relative_to("scripts"):
            stems.add("test_" + path.stem + ".py")
    tests.update(
        str(test.relative_to(backend))
        for test in unit.rglob("test_*.py")
        if test.name in stems and not test.is_relative_to(unit / "integration")
    )
    python_files = sorted(
        str(path.relative_to(backend))
        for path in map(Path, paths)
        if path.is_relative_to(backend) and path.suffix == ".py" and path.is_file()
    )
    if python_files:
        subprocess.run(
            ["uv", "run", "--locked", "--extra", "dev", "ruff", "check", "--", *python_files],
            cwd=backend,
            check=True,
        )
    if tests:
        subprocess.run(
            ["uv", "run", "--locked", "--extra", "dev", "pytest", "-q", *sorted(tests)],
            cwd=backend,
            check=True,
        )
    frontend = Path("frontend")
    sources = sorted(
        str(path.relative_to(frontend))
        for path in map(Path, paths)
        if path.is_relative_to(frontend)
        and path.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs"}
        and path.is_file()
    )
    if sources:
        subprocess.run(["pnpm", "exec", "eslint", "--", *sources], cwd=frontend, check=True)
        subprocess.run(
            [
                "pnpm",
                "exec",
                "vitest",
                "related",
                "--run",
                "--passWithNoTests",
                *sources,
            ],
            cwd=frontend,
            check=True,
        )


if __name__ == "__main__":
    main(sys.argv[1])
