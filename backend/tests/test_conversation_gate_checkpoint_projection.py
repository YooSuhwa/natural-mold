from __future__ import annotations

from dataclasses import replace
from typing import Literal
from uuid import UUID, uuid4

import pytest

from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.conversation_gate.snapshot import protect_snapshot
from app.exceptions import ConflictError
from app.guardrails.detectors import Finding
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from tests.test_conversation_gate_snapshot_projection import (
    historical_snapshot as historical_snapshot,
)

pytestmark = pytest.mark.asyncio

_CHECKPOINT = "1fa7bead-a123-5456-8456-abcdefabcdef"
_SAFE_CHECKPOINT = "1fa7bead-abcd-6ace-8fed-abcdefabcdef"
_THREAD = "abcdefab-1234-5567-890a-abcdefabcdef"
_RANDOM_CHECKPOINT = "1fa7bead-a123-6456-8456-abcdefabcdef"
_RANDOM_THREAD = "abcdefab-1234-4567-890a-abcdefabcdef"


@pytest.fixture
def checkpoint_snapshot(historical_snapshot: AgUiSnapshot) -> AgUiSnapshot:
    snapshot = historical_snapshot
    assert snapshot.display
    snapshot.checkpoint_id = _CHECKPOINT
    snapshot.display.active_checkpoint_id = _CHECKPOINT
    snapshot.message_links[0].checkpoint_id = _SAFE_CHECKPOINT
    link = snapshot.message_links[1]
    link.checkpoint_id = link.parent_checkpoint_id = _CHECKPOINT
    link.sibling_checkpoint_ids = [_CHECKPOINT, _SAFE_CHECKPOINT]
    row = snapshot.display.messages[0]
    row.branch_checkpoint_id = _CHECKPOINT
    row.siblings = [row.id, UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeef")]
    row.sibling_checkpoint_ids = [_CHECKPOINT, _SAFE_CHECKPOINT]
    row.branch_index, row.branch_total = 0, 2
    return snapshot


@pytest.fixture
def checkpoint_policy(monkeypatch: pytest.MonkeyPatch) -> GatePolicy:
    async def required(text: str, _: str) -> list[Finding]:
        if text == _CHECKPOINT:
            return [Finding("ACCOUNT", 10, 23, 0.99, "kr_model")]
        if text == _THREAD:
            return [Finding("ACCOUNT", 9, 22, 0.99, "kr_model")]
        return []

    monkeypatch.setattr(ingress, "required_findings", required)
    return GatePolicy(tenant_id=uuid4(), mode="enforce", required_detector="kr_model")


async def test_sensitive_authorized_checkpoint_is_omitted_without_losing_history(
    checkpoint_snapshot: AgUiSnapshot, checkpoint_policy: GatePolicy
) -> None:
    snapshot = await protect_snapshot(
        checkpoint_snapshot,
        checkpoint_policy,
        verified_checkpoint_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
        verified_server_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
    )

    assert snapshot.checkpoint_id is None
    assert snapshot.display and snapshot.display.active_checkpoint_id is None
    assert snapshot.message_links[0].checkpoint_id == _SAFE_CHECKPOINT
    link = snapshot.message_links[1]
    assert link.checkpoint_id is None and link.parent_checkpoint_id is None
    assert _CHECKPOINT not in link.sibling_checkpoint_ids
    row = snapshot.display.messages[0]
    assert row.branch_checkpoint_id is None
    assert _CHECKPOINT not in row.sibling_checkpoint_ids
    assert len(row.siblings) == len(row.sibling_checkpoint_ids)
    assert [m.id for m in snapshot.messages] == [m.id for m in checkpoint_snapshot.messages[:2]]
    assert "[이메일]" in str(snapshot.messages[0].content)
    assert "[이메일]" in str(snapshot.messages[1].content)
    public = snapshot.model_dump_json(by_alias=True)
    for forbidden in (_CHECKPOINT, "splitlocal", "example.net", "dispatcher", "example.org"):
        assert forbidden not in public


@pytest.mark.parametrize("location", ["root", "link", "unverified_checkpoint"])
async def test_sensitive_checkpoint_approval_is_field_specific(
    location: str, checkpoint_snapshot: AgUiSnapshot, checkpoint_policy: GatePolicy
) -> None:
    verified_checkpoints = {_CHECKPOINT, _SAFE_CHECKPOINT}
    if location == "root":
        checkpoint_snapshot.run_id = _CHECKPOINT
    elif location == "link":
        checkpoint_snapshot.message_links[1].run_id = _CHECKPOINT
    else:
        verified_checkpoints.remove(_CHECKPOINT)
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(
            checkpoint_snapshot,
            checkpoint_policy,
            verified_checkpoint_ids=verified_checkpoints,
            verified_server_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_required_detector_error_on_authorized_checkpoint_propagates(
    checkpoint_snapshot: AgUiSnapshot,
    checkpoint_policy: GatePolicy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable_on_checkpoint(text: str, _: str) -> list[Finding]:
        if text == _CHECKPOINT:
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        return []

    monkeypatch.setattr(ingress, "required_findings", unavailable_on_checkpoint)
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(
            checkpoint_snapshot,
            checkpoint_policy,
            verified_checkpoint_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
            verified_server_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
        )
    assert exc.value.reason == GateReason.DETECTOR_UNAVAILABLE


async def test_delta_with_an_unpublishable_verified_base_requires_a_full_snapshot(
    checkpoint_snapshot: AgUiSnapshot, checkpoint_policy: GatePolicy
) -> None:
    with pytest.raises(ConflictError) as exc:
        await protect_snapshot(
            checkpoint_snapshot,
            checkpoint_policy,
            verified_checkpoint_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
            base_checkpoint=_CHECKPOINT,
        )
    assert (exc.value.status, exc.value.code) == (409, "AG_UI_SNAPSHOT_REQUIRED")
    assert _CHECKPOINT not in str(exc.value)

    delta = await protect_snapshot(
        checkpoint_snapshot,
        checkpoint_policy,
        verified_checkpoint_ids={_CHECKPOINT, _SAFE_CHECKPOINT},
        base_checkpoint=_SAFE_CHECKPOINT,
    )
    assert delta.message_links[0].checkpoint_id == _SAFE_CHECKPOINT
    assert "[이메일]" in str(delta.messages[1].content)


async def test_unverified_sensitive_delta_selector_still_rejects(
    checkpoint_policy: GatePolicy,
) -> None:
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(
            AgUiSnapshot(thread_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
            checkpoint_policy,
            verified_server_ids={_CHECKPOINT},
            base_checkpoint=_CHECKPOINT,
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_authorized_thread_uuid_with_model_account_span_keeps_its_identity(
    checkpoint_policy: GatePolicy,
) -> None:
    snapshot = AgUiSnapshot(thread_id=_THREAD)
    protected = await protect_snapshot(snapshot, checkpoint_policy, verified_server_ids={_THREAD})
    assert protected.thread_id == _THREAD

    with pytest.raises(GateRejected) as unverified:
        await protect_snapshot(snapshot, checkpoint_policy)
    assert unverified.value.reason == GateReason.POLICY_BLOCKED

    snapshot.run_id = _THREAD
    with pytest.raises(GateRejected) as client_run:
        await protect_snapshot(snapshot, checkpoint_policy, verified_server_ids={_THREAD})
    assert client_run.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_company_account_minimum_applies_to_authorized_thread_uuid(
    checkpoint_policy: GatePolicy, action: Literal["redact", "block"]
) -> None:
    policy = replace(
        checkpoint_policy,
        minimums=(CompanyMinimum("egress", ("kr_model",), ("ACCOUNT",), action),),
    )
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(
            AgUiSnapshot(thread_id=_THREAD), policy, verified_server_ids={_THREAD}
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_explicit_account_block_applies_to_authorized_thread_uuid(
    checkpoint_policy: GatePolicy,
) -> None:
    policy = replace(checkpoint_policy, entity_actions=(("ACCOUNT", "block"),))
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(
            AgUiSnapshot(thread_id=_THREAD), policy, verified_server_ids={_THREAD}
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_runtime_credential_equal_to_authorized_thread_uuid_still_blocks(
    checkpoint_policy: GatePolicy,
) -> None:
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(
            AgUiSnapshot(thread_id=_THREAD),
            checkpoint_policy,
            verified_server_ids={_THREAD},
            secret_values={_THREAD},
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "minimum", [None, CompanyMinimum("egress", ("kr_model",), ("ACCOUNT",), "block")]
)
async def test_server_random_checkpoint_and_thread_are_not_read_as_content(
    checkpoint_policy: GatePolicy,
    minimum: CompanyMinimum | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def required(text: str, _: str) -> list[Finding]:
        seen.append(text)
        if text in (_RANDOM_CHECKPOINT, _RANDOM_THREAD):
            return [Finding("ACCOUNT", 9, 22, 0.99, "kr_model")]
        return []

    monkeypatch.setattr(ingress, "required_findings", required)
    policy = replace(
        checkpoint_policy,
        minimums=(minimum,) if minimum else (),
        entity_actions=(("ACCOUNT", "block"),),
    )
    safe = await protect_snapshot(
        AgUiSnapshot(thread_id=_RANDOM_THREAD, checkpoint_id=_RANDOM_CHECKPOINT),
        policy,
        verified_checkpoint_ids={_RANDOM_CHECKPOINT},
        verified_server_ids={_RANDOM_THREAD},
    )
    assert (safe.thread_id, safe.checkpoint_id) == (_RANDOM_THREAD, _RANDOM_CHECKPOINT)
    assert not {_RANDOM_CHECKPOINT, _RANDOM_THREAD} & set(seen)
