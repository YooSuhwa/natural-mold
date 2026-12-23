"""New schema changes require an intentional review of the checked-in API contract."""

import json
from pathlib import Path

from tests.authz.new_route_contract import new_route_contract


def test_new_navigation_api_matches_reviewed_openapi_snapshot() -> None:
    reviewed = json.loads(Path(__file__).with_name("openapi_new_routes.json").read_text())
    current = new_route_contract()
    assert current.keys() == reviewed.keys()
    changed = [
        f"{part}: {name}"
        for part in reviewed
        for name in sorted(reviewed[part].keys() | current[part].keys())
        if reviewed[part].get(name) != current[part].get(name)
    ]
    assert not changed, "Run `cd backend && uv run python ../scripts/contracts.py update`."
