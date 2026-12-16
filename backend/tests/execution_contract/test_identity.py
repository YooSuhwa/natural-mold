from dataclasses import replace
from uuid import uuid4

import pytest

from app.services.execution_contract.identity import (
    ContractError,
    Origin,
    Scope,
    classify,
    fingerprints,
    verify_input,
)


def test_g01_key_is_stable_but_content_and_order_are_checked():
    origin = Origin(Scope(uuid4(), uuid4()), "chat", uuid4(), uuid4(), "resume:client")
    assert origin.key() != replace(origin, revision=2).key()
    assert origin.key() != replace(origin, target=uuid4()).key()
    body = {"text": "hello", "attachments": ["a", "b"], "checkpoint": "check"}
    version, original = next(iter(fingerprints(body).items()))
    verify_input(version, original, {"new": "0" * 64, version: original})
    for changed in ({"text": "hi"}, {"attachments": ["b", "a"]}, {"checkpoint": None}):
        with pytest.raises(ContractError, match="request_conflict"):
            verify_input(version, original, fingerprints(body | changed))


def test_g02_relation_is_chosen_by_server_event():
    assert classify("connection") == classify("approval") == classify("dequeue") == "continue"
    assert classify("retry") == classify("edit") == classify("fork") == "new"
    assert classify("independent") == "linked_request"
    assert classify("delegate") == "child_path"
