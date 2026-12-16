"""Check Korean auxiliary verbs without weakening names with independent evidence."""

from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate import korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, inspect_text, inspect_with_observations
from app.conversation_gate.policy import CompanyMinimum, Direction, GatePolicy
from app.conversation_gate.publication import RecipientPublication
from app.conversation_gate.stream_text import checked_prefix
from app.guardrails.detectors import detect
from tests.test_conversation_gate_contract import _body, _scope
from tests.test_conversation_gate_korean_detector import InstallWire
from tests.test_conversation_gate_korean_detector import wire as wire

SENTENCE = "일상을 도와드리는 비서예요"
CONTACT = "contact@example.invalid"
MIXED = f"{SENTENCE}. 이름: 홍길동. {CONTACT}"
PROTECTED = f"{SENTENCE}. 이름: [이름]. [이메일]"
NAMED_OBJECT = "김철수를 도와드리는 비서예요"
PROTECTED_OBJECT = "[이름]를 도와드리는 비서예요"


@pytest.mark.parametrize(
    ("text", "expected", "observed"),
    [
        (SENTENCE, SENTENCE, {}),
        (
            f"도구를 실행하기 전에 내 승인을 받아줘. 이름: 홍길동. {CONTACT}",
            "도구를 실행하기 전에 내 승인을 받아줘. 이름: [이름]. [이메일]",
            {"EMAIL": 1, "PERSON": 1},
        ),
        ("일정을 도와드리는 AI 비서예요", "일정을 도와드리는 AI 비서예요", {}),
        (MIXED, PROTECTED, {"EMAIL": 1, "PERSON": 1}),
        (NAMED_OBJECT, PROTECTED_OBJECT, {"PERSON": 1}),
    ],
)
async def test_admission_preserves_the_predicate_and_observes_only_genuine_pii(
    text: str, expected: str, observed: dict[str, int]
) -> None:
    scope = _scope()
    policy = GatePolicy(scope.tenant_id, "enforce")
    body = _body(text)
    safe, receipt = await admit(policy, scope, body)
    assert safe == _body(expected)
    assert receipt.outcome == ("redacted" if expected != text else "allowed")
    original, counts = await inspect_with_observations(replace(policy, mode="observe"), text)
    assert original == text
    assert dict(counts) == observed


@pytest.mark.parametrize(
    "text",
    [
        "이름: 도와드리는 비서예요.",
        f"이름: 도와드리. {SENTENCE}.",
        f"{SENTENCE}. 이름: 도와드리.",
        f"{PROTECTED_OBJECT}. 이름: 도와드리.",
    ],
)
async def test_explicit_name_evidence_for_the_same_surface_is_protected(text: str) -> None:
    safe = await inspect_text(GatePolicy(uuid4(), "enforce"), text)
    assert "도와드리" not in safe
    assert safe.count("[이름]") >= text.count("도와드리")


@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_mandatory_person_rule_still_blocks_the_original_evidence(
    direction: Direction,
) -> None:
    minimum = CompanyMinimum(direction, ("kr",), ("PERSON",), "block")
    policy = GatePolicy(uuid4(), "observe", minimums=(minimum,))
    with pytest.raises(GateRejected) as denied:
        await inspect_text(policy, SENTENCE, direction=direction)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


async def test_tool_phrase_respects_stricter_name_policy_and_independent_evidence() -> None:
    policy = GatePolicy(uuid4(), "enforce")
    phrase = "도구를 실행하기 전에 내 승인을 받아줘."
    assert await inspect_text(policy, phrase) == phrase
    both = "이름: 도구. " + phrase
    assert await inspect_text(policy, both) == both.replace("도구", "[이름]")
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, entity_actions=(("PERSON", "block"),)), phrase)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


async def test_predecessor_pin_and_shared_guardrails_retain_their_decision() -> None:
    current = GatePolicy(uuid4(), "enforce")
    original = replace(current, detector_version="ko-pii-1.15.2+common-kr-v1")
    old = GatePolicy.from_snapshot(original.tenant_id, original.to_snapshot())
    assert old.version != current.version
    assert await inspect_text(old, SENTENCE) == SENTENCE.replace("도와드리", "[이름]")
    spans = [(f.entity, SENTENCE[f.start : f.end]) for f in detect(SENTENCE, ["kr"])]
    assert spans == [("PERSON", "도와드리")]


async def test_current_strict_model_can_independently_classify_the_same_span(
    db: AsyncSession, wire: InstallWire
) -> None:
    start = SENTENCE.index("도와드리")
    result = {"entity": "PERSON", "start": start, "end": start + len("도와드리"), "score": 0.98}
    wire(
        lambda _: httpx.Response(
            200, json={"model": korean_detector.MODEL_ID, "results": [[result]]}
        )
    )
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(uuid4(), "enforce", required_detector="kr_model", detector_version=version)
    assert await inspect_text(policy, SENTENCE) == SENTENCE.replace("도와드리", "[이름]")


@pytest.mark.parametrize(
    ("deltas", "body"),
    [
        (
            ["일상을 도와", "드리", "는 비서예요. 이름: 홍", "길동. contact@", "example.invalid"],
            PROTECTED,
        ),
        (["김철", "수를 도와드리", "는 비서예요"], PROTECTED_OBJECT),
    ],
)
async def test_split_text_live_and_historical_publication_reassemble_the_same_safe_text(
    deltas: list[str], body: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce")
    lead = "Ordinary words in a complete sentence. " * 6
    parts = [lead, *deltas]
    expected = lead + body
    historical = RecipientPublication(policy, physical_id=None, public_id="public")
    live = RecipientPublication(policy, physical_id=None, public_id="public")
    base = {"messageId": "answer"}
    start = {**base, "type": "TEXT_MESSAGE_START", "role": "assistant"}
    await historical.publish(start, checked_row=False, discard_pending=False)
    await live.publish(start, checked_row=True, discard_pending=False)
    raw = released = displayed = ""
    for index, part in enumerate(parts):
        raw += part
        frame = {**base, "type": "TEXT_MESSAGE_CONTENT", "delta": part}
        assert await historical.publish(frame, checked_row=False, discard_pending=False) == []
        safe = await checked_prefix(policy, raw, released, final=index == len(parts) - 1)
        if index == 0:
            assert safe
        if safe != released:
            frame["delta"] = safe[len(released) :]
            [visible] = await live.publish(frame, checked_row=True, discard_pending=False)
            displayed += visible["delta"]
            assert expected.startswith(displayed)
        released = safe
    end = {**base, "type": "TEXT_MESSAGE_END"}
    assert await live.publish(end, checked_row=True, discard_pending=False) == [end]
    [replayed, terminal] = await historical.publish(end, checked_row=False, discard_pending=False)
    assert terminal == end
    assert released == displayed == replayed["delta"] == expected
