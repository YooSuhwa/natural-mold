"""Runtime UUID grammar is a narrow input to the local postal rule."""

from dataclasses import replace
from typing import Literal
from uuid import UUID

import pytest

from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate import ingress, runtime_ids
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.guardrails.detectors import Finding

pytestmark = pytest.mark.asyncio

_POLICY = GatePolicy(UUID("feedaabb-abcd-4abc-8fed-abcdefabcdef"), "enforce")
_POSTAL_UUID = "82e5f813-c579-409d-b322-edef0a98dd7c"
_PHONE_UUID = "deadcafe-abcd-4bad-8fac-a01012345678"
_DERIVED_PHONE_UUID = "deadcafe-abcd-5bad-8fac-a01012345678"


@pytest.mark.parametrize("template", ["{}", "lc_run--{}", "lc_run--{}-0", "chatcmpl-{}"])
async def test_runtime_uuid_round_trips_and_client_id_remains_strict(template: str) -> None:
    identifier = template.format(_POSTAL_UUID)
    assert await ingress.inspect_text(_POLICY, identifier, identifier="runtime") == identifier
    if template == "{}":
        await ingress.inspect_public_run_id(_POLICY, identifier)
        return
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_public_run_id(_POLICY, identifier)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "typed",
    [
        _PHONE_UUID,
        _DERIVED_PHONE_UUID,
        "01012345678",
        "010-1234-5678",
        "900101-1234568",
        "4111-1111-1111-1111",
        "fixture.privacy@example.org",
        "chatcmpl-01012345678",
    ],
)
async def test_a_client_cannot_type_private_text_into_an_id(typed: str) -> None:
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_public_run_id(_POLICY, typed)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_langgraph_uuid6_checkpoint_runs_the_same_structural_check() -> None:
    checkpoint = "82e5f813-c579-609d-b322-edef0a98dd7c"
    assert (
        await ingress.inspect_text(_POLICY, checkpoint, identifier="runtime", direction="egress")
        == checkpoint
    )
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(
            replace(
                _POLICY, minimums=(CompanyMinimum("egress", ("kr",), ("POSTAL_CODE",), "block"),)
            ),
            checkpoint,
            identifier="runtime",
            direction="egress",
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "identifier",
    [
        _PHONE_UUID,
        "4f3a5b41-c033-403c-bf32-e1923485832f",  # valid business number inside the tail
        "6586ca9b-1887-4458-bb7f-ff086d7866b0",  # service phone across two entire groups
        "prefix-" + _POSTAL_UUID,
        _POSTAL_UUID + "-0",
        "contact@example.invalid",
    ],
)
async def test_sensitive_or_unrecognised_identifiers_still_fail_closed(identifier: str) -> None:
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(_POLICY, identifier, identifier="runtime", direction="egress")
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_client_chosen_uuid_can_contain_a_real_phone_span() -> None:
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_public_run_id(_POLICY, _PHONE_UUID)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_server_owned_id_is_a_distinct_trust_decision() -> None:
    assert (
        await ingress.inspect_text(
            _POLICY, _DERIVED_PHONE_UUID, identifier="server", direction="egress"
        )
        == _DERIVED_PHONE_UUID
    )
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(
            replace(_POLICY, minimums=(CompanyMinimum("egress", ("kr",), ("PHONE",), "block"),)),
            _DERIVED_PHONE_UUID,
            identifier="server",
            direction="egress",
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_hashed_graph_node_namespace_keeps_its_real_numeric_findings() -> None:
    name = "model:326ba509-499c-d917-bfa6-04da7c5819be"
    assert (
        await ingress.inspect_text(_POLICY, name, identifier="runtime", direction="egress") == name
    )
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(
            _POLICY, "tools:" + _PHONE_UUID, identifier="runtime", direction="egress"
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_call_identity_is_selected_before_the_provider_is_invoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    safe = UUID("cdefabcd-fabc-4abc-bcad-abcdefabedca")
    candidates = iter((UUID(_PHONE_UUID), safe))
    monkeypatch.setattr(runtime_ids, "uuid4", lambda: next(candidates))
    assert runtime_ids.new_model_call_id() == safe
    monkeypatch.setattr(runtime_ids, "uuid4", lambda: UUID(_PHONE_UUID))
    with pytest.raises(GateRejected) as exc:
        runtime_ids.new_model_call_id()
    assert exc.value.reason == GateReason.LIMIT_EXCEEDED


async def test_egress_id_cannot_contain_an_injected_credential() -> None:
    token = set_run_secrets({_POSTAL_UUID})
    try:
        with pytest.raises(GateRejected) as exc:
            await ingress.inspect_text(
                _POLICY, _POSTAL_UUID, identifier="runtime", direction="egress"
            )
        assert exc.value.reason == GateReason.POLICY_BLOCKED
    finally:
        reset_run_secrets(token)


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_locked_local_rule_is_never_discarded(action: Literal["redact", "block"]) -> None:
    minimum = CompanyMinimum("egress", ("kr",), ("POSTAL_CODE",), action)
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(
            replace(_POLICY, minimums=(minimum,)),
            _POSTAL_UUID,
            identifier="runtime",
            direction="egress",
        )
    assert exc.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("available", [True, False])
async def test_required_inspector_always_has_the_full_identifier(
    available: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    observed = []

    async def required(text: str, _: str) -> list[Finding]:
        observed.append(text)
        if not available:
            raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
        return [Finding("POSTAL_CODE", 10, 17, 0.8, "kr_model")]

    monkeypatch.setattr(ingress, "required_findings", required)
    policy = replace(_POLICY, required_detector="kr_model")
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(policy, _POSTAL_UUID, identifier="runtime", direction="egress")
    assert observed == [_POSTAL_UUID]
    assert exc.value.reason == (
        GateReason.POLICY_BLOCKED if available else GateReason.DETECTOR_UNAVAILABLE
    )
