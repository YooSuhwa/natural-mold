"""The ownership ratchet detects syntax variants and equal-count replacements."""

from tests.project_gate_wave_support import load_module


def test_multiline_and_reversed_predicates_are_detected_when_scanned():
    scanner = load_module("check_authz_predicates")
    source = """
query.where(Agent.user_id == caller.id)
query.where(caller.id == Skill.user_id)
query.where(
    MarketplaceItem.owner_user_id
    == caller.id
)
Tool.visible_to(caller.id)
def visible_to(user): pass
# Agent.user_id == ignored.id
message = "Agent.user_id == ignored.id"
"""
    found = scanner.scan_source(source)
    assert len(found) == 5


def test_new_predicate_is_rejected_when_a_different_old_one_is_removed():
    scanner = load_module("check_authz_predicates")
    old = scanner.PredicateRecord(
        file="service.py", expression="Agent.user_id == caller.id", count=1
    )
    new = scanner.PredicateRecord(
        file="service.py", expression="Skill.user_id == caller.id", count=1
    )
    added = scanner.additions((new,), (old,))
    assert added == (new,)


def test_duplicate_predicate_is_rejected_when_added_at_a_second_site():
    scanner = load_module("check_authz_predicates")
    old = scanner.PredicateRecord(
        file="service.py", expression="Agent.user_id == caller.id", count=1
    )
    repeated = old.model_copy(update={"count": 2})
    added = scanner.additions((repeated,), (old,))
    assert len(added) == 1
    assert added[0].count == 1


def test_baseline_rows_that_the_code_outgrew_are_reported():
    scanner = load_module("check_authz_predicates")
    kept = scanner.PredicateRecord(
        file="service.py", expression="Agent.user_id == caller.id", count=1
    )
    gone = kept.model_copy(update={"expression": "Skill.user_id == caller.id"})
    twice = kept.model_copy(update={"count": 2})
    assert scanner.problems((kept,), (kept,)) == []
    assert scanner.problems((kept,), (twice, gone)) == [
        "service.py: Agent.user_id == caller.id (-1), no longer in the code",
        "service.py: Skill.user_id == caller.id (-1), no longer in the code",
    ]
