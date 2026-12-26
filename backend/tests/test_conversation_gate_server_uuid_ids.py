"""Server-minted random UUIDs are not content; client and name-derived values keep every check."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest

from app.agent_runtime.ag_ui_v1_children import public_subagent_id
from app.agent_runtime.ag_ui_v1_issuance import public_tool_call_id
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.conversation_gate.snapshot import _HistoryProjection, protect_snapshot
from app.conversation_gate.snapshot_children import project_snapshot_children
from app.guardrails.detectors import Finding
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.tools.keys import DELEGATION_TOOL

pytestmark = pytest.mark.asyncio

_POLICY = GatePolicy(
    UUID("feedaabb-abcd-4abc-8fed-abcdefabcdef"), "enforce", configured_mode="enforce"
)
_CARD_V4 = "71fb2734-0339-4196-80b0-150aa509c700"
_CARD_V6 = "1f0cfae4-9177-6656-8000-222013fab97d"
_CARD_V7 = "01ab6056-5065-7462-80c4-8ee047765569"
_PHONE_V4 = "15868031-f7c6-4950-838d-bab2890aca25"
_MOBILE_V4 = "deadcafe-abcd-4bad-8fac-a01012345678"
_POSTAL_V4 = "82e5f813-c579-409d-b322-edef0a98dd7c"
_BUSINESS_V4 = "fd5d5b66-c2c8-4eb3-a499-0093752ca40f"
_CARD_V5 = "a96f2644-3290-5446-93f5-81ca1780dda9"
_MOBILE_V5 = "deadcafe-abcd-5bad-8fac-a01012345678"
_CLEAN_V4 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
_RANDOM_IDS = (
    _CARD_V4,
    _CARD_V6,
    _CARD_V7,
    _PHONE_V4,
    _MOBILE_V4,
    _POSTAL_V4,
    _BUSINESS_V4,
)


def _minimum(
    packs: tuple[str, ...], entities: tuple[str, ...] | None, action: Literal["block", "redact"]
) -> tuple[CompanyMinimum, ...]:
    return (
        CompanyMinimum("ingress", packs, entities, action),
        CompanyMinimum("egress", packs, entities, action),
    )


_POLICIES = {
    "plain": _POLICY,
    "card-redact-minimum": replace(_POLICY, minimums=_minimum(("common",), ("CARD",), "redact")),
    "card-block-minimum": replace(_POLICY, minimums=_minimum(("common",), ("CARD",), "block")),
    "kr-phone-block-minimum": replace(_POLICY, minimums=_minimum(("kr",), ("PHONE",), "block")),
    "kr-every-entity-minimum": replace(_POLICY, minimums=_minimum(("kr",), None, "redact")),
    "entity-actions-block": replace(
        _POLICY, action="block", entity_actions=(("CARD", "block"), ("PHONE", "block"))
    ),
    "observe-card-minimum": replace(
        _POLICY, mode="observe", minimums=_minimum(("common",), ("CARD",), "redact")
    ),
    "kr-model": replace(
        _POLICY,
        required_detector="kr_model",
        minimums=_minimum(("kr_model",), None, "block"),
        entity_actions=(("ACCOUNT", "block"), ("PHONE", "block")),
    ),
}


@pytest.fixture(autouse=True)
def _model_must_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    async def model(text: str, _: str) -> list[Finding]:
        raise AssertionError(text)

    monkeypatch.setattr(ingress, "required_findings", model)


async def _refusal(
    value: str,
    identifier: bool | Literal["runtime", "server", "scoped"],
    *,
    policy: GatePolicy = _POLICY,
    direction: Literal["ingress", "egress"] = "egress",
) -> GateReason:
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_text(policy, value, identifier=identifier, direction=direction)
    return exc.value.reason


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize("kind", ["server", "scoped"])
@pytest.mark.parametrize("value", _RANDOM_IDS)
@pytest.mark.parametrize("policy", _POLICIES.values(), ids=_POLICIES.keys())
async def test_server_random_uuid_is_never_read_as_content(
    value: str,
    kind: Literal["server", "scoped"],
    direction: Literal["ingress", "egress"],
    policy: GatePolicy,
) -> None:
    assert await ingress.inspect_text(policy, value, identifier=kind, direction=direction) == value


@pytest.mark.parametrize("value", _RANDOM_IDS)
async def test_the_same_values_stay_refused_where_a_client_or_runtime_chose_them(
    value: str,
) -> None:
    assert await _refusal(value, True) == GateReason.POLICY_BLOCKED
    if value != _POSTAL_V4:
        assert await _refusal(value, "runtime") == GateReason.POLICY_BLOCKED
    if value in (_PHONE_V4, _POSTAL_V4):
        await ingress.inspect_public_run_id(_POLICY, value)
        return
    with pytest.raises(GateRejected) as exc:
        await ingress.inspect_public_run_id(_POLICY, value)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("value", [_CARD_V4, _CARD_V7])
async def test_card_or_phone_shaped_text_is_still_redacted(value: str) -> None:
    policy = _POLICIES["card-redact-minimum"]
    safe = await ingress.inspect_text(policy, f"card {value}", direction="egress")
    assert safe.startswith("card ") and value not in safe


@pytest.mark.parametrize(
    ("value", "minimum"),
    [
        (_CARD_V5, CompanyMinimum("egress", ("common",), ("CARD",), "redact")),
        (_MOBILE_V5, CompanyMinimum("egress", ("kr",), ("PHONE",), "block")),
    ],
)
@pytest.mark.parametrize("kind", ["server", "scoped"])
async def test_name_derived_uuid_keeps_the_company_minimum(
    value: str, minimum: CompanyMinimum, kind: Literal["server", "scoped"]
) -> None:
    assert await ingress.inspect_text(_POLICY, value, identifier=kind, direction="egress") == value
    policy = replace(_POLICY, minimums=(minimum,))
    assert await _refusal(value, kind, policy=policy) == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "value",
    [
        "lc_run--" + _CARD_V4,
        _CARD_V4 + "-0",
        "chatcmpl-" + _CARD_V4,
        _CARD_V4.upper(),
        "{" + _CARD_V4 + "}",
        "2734-0339-4196-80",
    ],
)
@pytest.mark.parametrize("kind", ["server", "scoped"])
async def test_only_the_canonical_spelling_is_exempt(
    value: str, kind: Literal["server", "scoped"]
) -> None:
    assert await _refusal(value, kind) == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "value",
    [
        "d5ad6439-2331-1126-9176-cc114e57634b",
        "845c6889-0606-3212-8705-306cd051035e",
        "b70c2378-5593-8713-8790-e9ebf338f6ab",
    ],
    ids=["v1", "v3", "v8"],
)
@pytest.mark.parametrize("kind", ["server", "scoped"])
async def test_other_uuid_versions_keep_full_inspection(
    value: str, kind: Literal["server", "scoped"]
) -> None:
    """Only versions 4, 6 and 7 are exempt; a v3 value is a name hash a client could grind."""
    assert UUID(value).version in (1, 3, 8) and str(UUID(value)) == value
    assert await _refusal(value, kind) == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("kind", ["server", "scoped"])
async def test_paused_detector_still_pauses_server_ids(kind: Literal["server", "scoped"]) -> None:
    policy = replace(_POLICY, minimums=_minimum(("kr_model",), ("PHONE",), "redact"))
    assert await _refusal(_CLEAN_V4, kind, policy=policy) == GateReason.DETECTOR_UNAVAILABLE


async def test_run_secret_equal_to_a_server_id_is_still_withheld() -> None:
    token = set_run_secrets({_CARD_V4})
    try:
        assert await _refusal(_CARD_V4, "scoped") == GateReason.POLICY_BLOCKED
    finally:
        reset_run_secrets(token)


def _run_snapshot(**fields: object) -> AgUiSnapshot:
    return AgUiSnapshot.model_validate({"threadId": _CLEAN_V4, "runStatus": "completed", **fields})


@pytest.mark.parametrize(
    ("public", "physical"),
    [("runId", "selectedPhysicalRunId"), ("activeRunId", "physicalRunId")],
)
async def test_public_run_id_is_not_rechecked_when_it_is_its_own_physical_id(
    public: str, physical: str
) -> None:
    verified = {_CLEAN_V4, _POSTAL_V4, _MOBILE_V4}
    same = _run_snapshot(**{public: _POSTAL_V4, physical: _POSTAL_V4})
    safe = await protect_snapshot(same, _POLICY, verified_server_ids=verified)
    assert safe.model_dump(by_alias=True)[public] == _POSTAL_V4

    other = _run_snapshot(**{public: _POSTAL_V4, physical: _MOBILE_V4})
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(other, _POLICY, verified_server_ids=verified)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_latest_run_on_a_sibling_branch_can_resemble_a_phone_number() -> None:
    from app.conversation_gate.snapshot import verified_display_run_ids

    latest = "678bf053-9062-4062-ab39-77125f286241"
    row = {
        "id": latest,
        "agent_id": _CLEAN_V4,
        "conversation_id": _CLEAN_V4,
        "status": "completed",
        "source": "regenerate",
        "created_at": "2026-01-01T12:00:00Z",
        "updated_at": "2026-01-01T12:01:00Z",
    }
    previous = _run_snapshot(display={"messages": [], "latest_run": row})
    verified = {_CLEAN_V4, *verified_display_run_ids(previous.display)}
    safe = await protect_snapshot(previous, _POLICY, verified_server_ids=verified)
    assert safe.display and safe.display.latest_run and str(safe.display.latest_run.id) == latest
    with pytest.raises(GateRejected):
        await protect_snapshot(_run_snapshot(runId=latest), _POLICY, verified_server_ids=verified)


async def test_message_link_run_id_is_bound_to_its_own_physical_id() -> None:
    def snapshot(physical: str) -> AgUiSnapshot:
        message = {"role": "assistant", "id": "answer", "content": "ordinary reply"}
        link = {"messageId": "answer", "runId": _POSTAL_V4, "physicalRunId": physical}
        return _run_snapshot(messages=[message], messageLinks=[link])

    verified = {_CLEAN_V4, _POSTAL_V4, _MOBILE_V4}
    safe = await protect_snapshot(snapshot(_POSTAL_V4), _POLICY, verified_server_ids=verified)
    assert [link.run_id for link in safe.message_links] == [_POSTAL_V4]
    with pytest.raises(GateRejected) as exc:
        await protect_snapshot(snapshot(_MOBILE_V4), _POLICY, verified_server_ids=verified)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


_CHILD = public_subagent_id(_CLEAN_V4, ("first",))


def _child_snapshot(physical: str) -> AgUiSnapshot:
    reply = str(uuid5(NAMESPACE_URL, "child reply"))
    call = public_tool_call_id(_POSTAL_V4, None, "issuer", "dispatch")
    run = {"runId": _POSTAL_V4, "physicalRunId": physical}
    issued = {"parentMessageId": "issuer", "parentToolCallId": call}
    tool_call = {
        "id": call,
        "type": "function",
        "function": {"name": DELEGATION_TOOL, "arguments": "{}"},
    }
    return _run_snapshot(
        runId=_POSTAL_V4,
        selectedPhysicalRunId=physical,
        messages=[
            {"id": "issuer", "role": "assistant", "toolCalls": [tool_call]},
            {"id": reply, "role": "assistant", "subagentRunId": _CHILD, "content": "done"},
        ],
        messageLinks=[
            {**run, "messageId": "issuer"},
            {**run, **issued, "messageId": reply, "subagentRunId": _CHILD},
        ],
        subagents=[{**run, **issued, "subagentRunId": _CHILD, "name": "c", "status": "completed"}],
    )


async def test_child_run_ids_are_bound_to_their_own_physical_id() -> None:
    async def project(physical: str) -> list[str]:
        projected = await project_snapshot_children(
            _child_snapshot(physical),
            _POLICY,
            authorized_children={(physical, _CHILD)},
            identifiers=_HistoryProjection(_POLICY, {_CLEAN_V4, physical}).identifiers,
            unfinished_run_ids=(),
        )
        assert "issuer" in projected.root_calls
        return [row.subagent_run_id for row in projected.subagents]

    assert await project(_POSTAL_V4) == [_CHILD]
    with pytest.raises(GateRejected) as exc:
        await project(_MOBILE_V4)
    assert exc.value.reason == GateReason.POLICY_BLOCKED


class _ClientIdChecks(_HistoryProjection):
    """Collects the values checked as client ids instead of refusing them."""

    def __init__(self, verified_server_ids: set[str]) -> None:
        super().__init__(_POLICY, verified_server_ids)
        self.client_ids: list[str | None] = []

    async def identifiers(
        self, *values: str | None, runtime: bool = False, server: bool = False
    ) -> None:
        if not runtime and not server:
            self.client_ids.extend(values)


@pytest.mark.parametrize(
    ("physical", "client_ids"), [(_POSTAL_V4, []), (_MOBILE_V4, [_POSTAL_V4, _POSTAL_V4])]
)
async def test_child_row_and_root_link_each_check_a_public_run_id_that_differs(
    physical: str, client_ids: list[str]
) -> None:
    """The child row and the issuing root link publish the public id separately.

    A server-verified public id is still a client id wherever it differs from its physical twin.
    """
    checks = _ClientIdChecks({_CLEAN_V4, _POSTAL_V4, _MOBILE_V4})
    projected = await project_snapshot_children(
        _child_snapshot(physical),
        _POLICY,
        authorized_children={(physical, _CHILD)},
        identifiers=checks.identifiers,
        unfinished_run_ids=(),
    )
    assert "issuer" in projected.root_calls
    assert [row.subagent_run_id for row in projected.subagents] == [_CHILD]
    assert checks.client_ids == client_ids
