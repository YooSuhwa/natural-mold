"""Source crosswalk completeness is a schema draft gate, not runtime coverage."""

import re
from pathlib import Path

from schema_drafts.org_authz.event_contract import DELETE_ORDER, WRITE_ORDER, event_contracts
from schema_drafts.org_authz.plan_source import source_rows

PLAN = Path(__file__).parents[3] / "docs/exec-plans/active/org-authz-plan.html"


def test_every_original_event_cell_has_one_exact_contract() -> None:
    original = source_rows(PLAN, "7.2.1")
    contracts = event_contracts()
    assert len(original) == 19
    assert len({event.source_cells[0] for event in contracts}) == 19
    assert tuple(event.source_cells for event in contracts) == original


def test_projection_ordering_is_explicit_for_all_source_events() -> None:
    contracts = event_contracts()
    errors: list[str] = []
    for event in contracts:
        if event.writes and event.write_order != WRITE_ORDER:
            errors.append(event.source_cells[0] + ": writes")
        if event.deletes and event.scopes and event.delete_order != DELETE_ORDER:
            errors.append(event.source_cells[0] + ": revocation")
        if event.deletes and not event.scopes and event.resolution != "R7":
            errors.append(event.source_cells[0] + ": missing marker")
    # Then: only the documented gated tenant purge is exempt from per-resource markers.
    assert errors == []


def test_each_original_tuple_effect_and_marker_is_mapped() -> None:
    contracts = event_contracts()
    scopes = r"grant|membership|group_member|role|capability|ownership|resource"
    errors: list[str] = []
    for event in contracts:
        label, _, additions, removals, markers = event.source_cells
        expected_scopes = tuple(re.findall(scopes, markers))
        if tuple(event.scopes) != expected_scopes:
            errors.append(label + ": marker scope")
        if bool(event.writes) != (additions != "-"):
            errors.append(label + ": write effect")
        if bool(event.deletes) != (removals != "-" and not removals.startswith("-(")):
            errors.append(label + ": delete effect")
    assert errors == []
