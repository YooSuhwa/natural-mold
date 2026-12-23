"""The approval checks that the migrations leave in the database match the model."""

import pytest

from app.models.approval_request import KIND_CHECK, SHAPE_CHECK, SOURCE_CHECK
from tests.authz.migration_checks import latest_check


@pytest.mark.parametrize(
    ("name", "expression"),
    [
        ("ck_approval_requests_source", SOURCE_CHECK),
        ("ck_approval_requests_kind", KIND_CHECK),
        ("ck_approval_requests_shape", SHAPE_CHECK),
    ],
)
def test_latest_migration_allows_exactly_what_the_model_does(name: str, expression: str) -> None:
    assert latest_check(name) == expression
