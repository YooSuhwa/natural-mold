"""The AG-UI acceptance harness pins the Python runtime this checkout locks.

``scripts/ag_ui_acceptance/stack_sources.py`` refuses a revision whose ``backend/uv.lock``
holds another version than its pins, so a lock bump that leaves a pin behind stops every
acceptance run of the current tree.
"""

from __future__ import annotations

import importlib.util
import tomllib
from importlib import metadata
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "ag_ui_acceptance" / "stack_sources.py"


def _load_stack_sources() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ag_ui_stack_sources", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_harness_pins_match_the_backend_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    stack_sources = _load_stack_sources()
    with (REPO_ROOT / "backend" / "uv.lock").open("rb") as source:
        locked = {row["name"]: row["version"] for row in tomllib.load(source)["package"]}
    # The harness also checks the Python it runs on; here that Python holds the lock, so
    # only the pins are compared.
    monkeypatch.setattr(
        stack_sources,
        "metadata",
        SimpleNamespace(
            version=locked.__getitem__, PackageNotFoundError=metadata.PackageNotFoundError
        ),
    )

    pins = stack_sources._python_versions(REPO_ROOT, require_protocol=True)

    assert pins == {name: locked[name] for name in ("deepagents", "langgraph", "ag-ui-protocol")}
