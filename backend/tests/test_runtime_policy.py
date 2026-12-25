"""Strict RuntimePolicyV1 parsing, resolution, and canonicalization contracts."""

from __future__ import annotations

import hashlib

import pytest
from pydantic import ValidationError

from app.agent_runtime.runtime_policy import (
    JsonObject,
    JsonValue,
    RuntimePolicyV1,
    canonical_runtime_policy_json,
    resolve_runtime_policy,
    runtime_policy_to_json,
)


def test_explicit_v1_defaults_are_behavior_equivalent_to_legacy_null() -> None:
    explicit = {"version": 1}

    legacy = resolve_runtime_policy(None)
    stored = resolve_runtime_policy(explicit)

    assert legacy.source == "legacy_compat"
    assert stored.source == "stored"
    assert legacy.effective == stored.effective == RuntimePolicyV1(version=1)
    assert legacy.canonical_json == stored.canonical_json
    assert legacy.policy_hash == stored.policy_hash


def test_explicit_false_survives_strict_parse_and_canonical_serialization() -> None:
    raw = {"version": 1, "todo": {"enabled": False}}

    resolved = resolve_runtime_policy(raw)

    assert resolved.effective.todo.enabled is False
    assert resolved.effective.model_dump(mode="json")["todo"] == {"enabled": False}
    assert '"enabled":false' in resolved.canonical_json


@pytest.mark.parametrize("version", [None, True, 1.0, "1", 2])
def test_runtime_policy_rejects_missing_or_non_exact_version(version: JsonValue) -> None:
    raw: JsonObject = {} if version is None else {"version": version}

    with pytest.raises(ValidationError):
        resolve_runtime_policy(raw)


@pytest.mark.parametrize(
    "raw",
    [
        {"version": 1, "unexpected": True},
        {"version": 1, "filesystem": {"mode": "legacy_compat"}},
        {"version": 1, "filesystem": {"mode": "artifact_write", "extra": True}},
        {"version": 1, "filesystem": None},
        {"version": 1, "todo": {"enabled": 0}},
        {"version": 1, "todo": None},
        {"version": 1, "summarization": {"mode": "off"}},
        {"version": 1, "summarization": None},
        {"version": 1, "summarization": {"mode": "preset"}},
        {
            "version": 1,
            "summarization": {"mode": "preset", "preset": "unknown"},
        },
    ],
)
def test_runtime_policy_rejects_unknown_or_malformed_nested_values(
    raw: JsonObject,
) -> None:

    with pytest.raises(ValidationError):
        resolve_runtime_policy(raw)


def test_canonical_json_and_hash_are_deterministic_for_equivalent_input_order() -> None:
    left = {
        "version": 1,
        "filesystem": {"mode": "inspect"},
        "todo": {"enabled": False},
        "summarization": {"mode": "preset", "preset": "balanced_context_v1"},
    }
    right = {
        "summarization": {"preset": "balanced_context_v1", "mode": "preset"},
        "todo": {"enabled": False},
        "filesystem": {"mode": "inspect"},
        "version": 1,
    }

    left_resolved = resolve_runtime_policy(left)
    right_resolved = resolve_runtime_policy(right)
    encoded = left_resolved.canonical_json.encode("utf-8")

    assert left_resolved.canonical_json == right_resolved.canonical_json
    assert left_resolved.policy_hash == right_resolved.policy_hash
    assert left_resolved.canonical_json == (
        '{"filesystem":{"mode":"inspect"},'
        '"summarization":{"mode":"preset","preset":"balanced_context_v1"},'
        '"todo":{"enabled":false},"version":1}'
    )
    assert left_resolved.policy_hash == hashlib.sha256(encoded).hexdigest()
    assert canonical_runtime_policy_json(left_resolved.effective) == left_resolved.canonical_json


def test_an_agent_is_connected_to_past_conversations_unless_its_policy_says_no() -> None:
    plain = resolve_runtime_policy({"version": 1})
    connected = resolve_runtime_policy({"version": 1, "reference": {"past_conversations": True}})
    off = resolve_runtime_policy({"version": 1, "reference": {"past_conversations": False}})

    assert plain.effective.past_conversations and connected.effective.past_conversations
    assert off.effective.past_conversations is False
    assert "reference" not in plain.canonical_json
    assert connected.canonical_json == plain.canonical_json
    assert connected.policy_hash == plain.policy_hash != off.policy_hash
    assert '"reference":{"past_conversations":false}' in off.canonical_json
    assert off.effective.model_dump(mode="json")["reference"] == {"past_conversations": False}
    assert "reference" not in plain.effective.model_dump(mode="json")
    with pytest.raises(ValidationError):
        resolve_runtime_policy({"version": 1, "reference": {"past_conversations": "no"}})
    with pytest.raises(ValidationError):
        resolve_runtime_policy({"version": 1, "reference": {"projects": True}})


def test_every_policy_section_has_an_openapi_output_property() -> None:
    schema = RuntimePolicyV1.model_json_schema(mode="serialization")
    assert set(schema["properties"]) == set(RuntimePolicyV1.model_fields)


CHANGED_SECTIONS: dict[str, JsonValue] = {
    "filesystem": {"mode": "inspect"},
    "todo": {"enabled": False},
    "summarization": {"mode": "preset", "preset": "balanced_context_v1"},
    "tool_approval": {"paths": {"chat": "auto"}},
    "reference": {"past_conversations": False, "conversation_messages": True},
    "async_subagents": {
        "agents": {"0b6f1d2e-4c1a-4a52-9f0e-3d2c1b0a9f8e": {"update_strategy": "interrupt"}}
    },
    "goals": {"enabled": False},
}


@pytest.mark.parametrize("section", sorted(set(RuntimePolicyV1.model_fields) - {"version"}))
def test_a_changed_section_is_saved_and_changes_the_hash(section: str) -> None:
    assert section in CHANGED_SECTIONS, f"add a changed value of {section} to CHANGED_SECTIONS"
    changed = resolve_runtime_policy({"version": 1, section: CHANGED_SECTIONS[section]})

    saved = resolve_runtime_policy(runtime_policy_to_json(changed.effective))
    assert getattr(saved.effective, section) == getattr(changed.effective, section)
    assert saved.effective != RuntimePolicyV1(version=1)
    assert saved.policy_hash == changed.policy_hash != resolve_runtime_policy(None).policy_hash


@pytest.mark.parametrize("raw", [None, {"version": 1}, {"version": 1, "goals": {"enabled": True}}])
def test_the_default_policy_keeps_the_json_and_hash_saved_in_conversations(
    raw: JsonObject | None,
) -> None:
    resolved = resolve_runtime_policy(raw)
    assert resolved.canonical_json == (
        '{"filesystem":{"mode":"artifact_write"},"summarization":{"mode":"auto"},'
        '"todo":{"enabled":true},"version":1}'
    )
    assert (
        resolved.policy_hash == "6b4a6a3dd09f19146168b613f9f903526a91a374e71cfd28166d458a79841340"
    )
