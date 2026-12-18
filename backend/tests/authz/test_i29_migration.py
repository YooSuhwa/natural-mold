"""``i29_workflow_approvals`` and ``i38_registration_review``: chain and checks vs the model."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from app.models.approval_request import (
    APPROVAL_KINDS,
    APPROVAL_SOURCES,
    KIND_CHECK,
    SHAPE_CHECK,
    SOURCE_CHECK,
    _in,
)

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"{name}_test", VERSIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_chain_and_checks_match_the_model() -> None:
    i29, i38 = _load("i29_workflow_approvals"), _load("i38_registration_review")
    assert (i29.revision, i29.down_revision) == ("i29_workflow_approvals", "i28_workflow_runs")
    assert (i38.revision, i38.down_revision) == ("i38_registration_review", "i37_resource_policies")
    assert i38._SOURCES_BEFORE == i29._SOURCES_AFTER
    assert i38._SHAPE_BEFORE == i29._SHAPE
    assert (*i29._SOURCES_AFTER, "registration") == i38._SOURCES_AFTER
    assert (*i38._SOURCES_AFTER, "room", "skill_intake") == APPROVAL_SOURCES
    intake_clause = (
        " OR (kind='skill_intake_review' AND source='skill_intake' AND resource_id IS NOT NULL "
        "AND org_id IS NOT NULL AND run_id IS NULL)"
    )
    assert SHAPE_CHECK.count(intake_clause) == 1
    assert SHAPE_CHECK.replace(intake_clause, "") == i38._SHAPE_AFTER
    assert i38._in("source", i38._SOURCES_AFTER) == _in("source", i38._SOURCES_AFTER)
    assert APPROVAL_KINDS == ("tool", "business", "registration", "skill_intake_review")
    assert KIND_CHECK == "kind IN ('tool','business','registration','skill_intake_review')"

    migration = _load("i119d_skill_intake")
    operations = Mock()
    with patch.object(migration, "op", operations):
        migration.upgrade()
    constraints = {
        name: " ".join(expression.split())
        for entry in operations.create_check_constraint.call_args_list
        for name, table, expression in [entry.args]
        if table == "approval_requests"
    }
    assert constraints["ck_approval_requests_source"] == SOURCE_CHECK
    assert constraints["ck_approval_requests_kind"] == KIND_CHECK
    assert constraints["ck_approval_requests_shape"] == SHAPE_CHECK
