"""Check Korean auxiliary verbs without weakening names with independent evidence."""

from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate import korean_detector
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit, inspect_text, inspect_with_observations
from app.conversation_gate.policy import (
    LEGACY_LOCAL_DETECTOR_VERSION,
    CompanyMinimum,
    Direction,
    GatePolicy,
)
from app.conversation_gate.publication import RecipientPublication
from app.conversation_gate.stream_text import checked_prefix
from app.guardrails.detectors import detect
from tests.test_conversation_gate_contract import _body, _scope
from tests.test_conversation_gate_korean_detector import InstallWire
from tests.test_conversation_gate_korean_detector import wire as wire

SENTENCE = "일상을 도와드리는 비서예요"
CONTACT = "contact@example.invalid"
REQUEST = f"{CONTACT} 자료만 사용해 주세요."
MASKED_REQUEST = "[이메일] 자료만 사용해 주세요."
MIXED = f"{SENTENCE}. 이름: 홍길동. {CONTACT}"
PROTECTED = f"{SENTENCE}. 이름: [이름]. [이메일]"
NAMED_OBJECT = "김철수를 도와드리는 비서예요"
PROTECTED_OBJECT = "[이름]를 도와드리는 비서예요"
PRACTICE = "도서관 정원의 오늘 연습용 날씨는 어때요?"
MONITOR = "계속 감시하는 기능은 지원하지 않아 설정하지 않았습니다."
SUPPLY = "식물 유통 공급망을 심층 조사해 주세요."
VISITOR = "방문객을 안내할 에이전트 제작 요청을 확인했어요."
TIMING = "응답 직후에 이어서 확인할 설명입니다."
ROSE_BED = "장미 화단의 이용 기록을 조사해 주세요."
AZALEA_BED = "진달래 화단의 이용 기록을 조사해 주세요."
FLOWERBED = (
    "화단에 새싹이 돋았고 남쪽 잎은 연한 녹색을 띱니다. "
    "비가 그친 날 아침 화단의 흙은 촉촉하고 줄기는 곧습니다."
)
OBSERVATION = "정원에서 잎을 관찰하는 방법을 알려 주세요."
CONDITION = "기간을 지정했을 때만 since와 as_of를 사용하세요."
PRESENTATION = (
    "표지를 포함해 세 장짜리 노을정원 봄맞이 발표 자료를 만들어 주세요. "
    "햇살 구역 대출은 12권, 바람 구역 대출은 16권입니다."
)
DOCUMENT = "첨부한 대출 기록의 첫 쪽과 마지막 쪽에 적힌 표식을 정확히 인용해 주세요."


@pytest.mark.parametrize(
    ("text", "expected", "observed"),
    [
        (SENTENCE, SENTENCE, {}),
        (DOCUMENT, DOCUMENT, {}),
        ("통계표에 적힌 표식을 비교해 주세요.", "통계표에 적힌 표식을 비교해 주세요.", {}),
        (
            "조사 보고서에 적힌 표식을 인용해 주세요.",
            "조사 보고서에 적힌 표식을 인용해 주세요.",
            {},
        ),
        (f"{DOCUMENT} 이름: 김민수.", f"{DOCUMENT} 이름: [이름].", {"PERSON": 1}),
        (REQUEST, MASKED_REQUEST, {"EMAIL": 1}),
        (
            f"{CONTACT} 자료만 박지현 주세요.",
            "[이메일] 자료만 [이름] 주세요.",
            {"EMAIL": 1, "PERSON": 1},
        ),
        (f"{CONTACT} 문서를 사용해 주세요!", "[이메일] 문서를 사용해 주세요!", {"EMAIL": 1}),
        (f"{CONTACT} 파일을 사용해 주세요", "[이메일] 파일을 사용해 주세요", {"EMAIL": 1}),
        (f"{CONTACT} 데이터만 사용해 주세요.", "[이메일] 데이터만 사용해 주세요.", {"EMAIL": 1}),
        (
            f"{REQUEST} 이름: 김민수.",
            f"{MASKED_REQUEST} 이름: [이름].",
            {"EMAIL": 1, "PERSON": 1},
        ),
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


@pytest.mark.parametrize(
    "text",
    [
        "이름: 표식",
        "제 이름은 표식입니다.",
        "저는 표식이에요.",
        "표식은 제 이름입니다.",
        "표식을 찾아 주세요.",
        "명단에 적힌 표식을 인용해 주세요.",
        "첫 쪽에 적힌 표식을 불러 주세요.",
        f"제 이름은 표식입니다. {DOCUMENT}",
        f"{DOCUMENT} 성명: 표식",
    ],
)
async def test_personal_marker_name_is_redacted_and_blocked(text: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert await inspect_text(policy, text) == text.replace("표식", "[이름]")
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_document_marker_preserves_independent_person_rules(direction: Direction) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    protected = DOCUMENT.replace("표식", "[이름]")
    assert await inspect_text(policy, DOCUMENT, direction=direction) == DOCUMENT
    assert (
        await inspect_text(policy, DOCUMENT.replace("표식", "홍길동"), direction=direction)
        == protected
    )
    assert any(f.entity == "PERSON" for f in detect(DOCUMENT, ["kr"]))
    for strict in (
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, surface="room_text"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, DOCUMENT, direction=direction) == protected
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), DOCUMENT, direction=direction)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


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


@pytest.mark.parametrize(
    "text",
    [
        "도구를 찾을 수 없습니다.",
        "이 도구의 분당 호출 한도에 도달했습니다.",
        "도구가 여럿이면 사용자에게 새 이름을 확인합니다.",
    ],
)
async def test_a_tool_is_a_person_only_to_an_explicit_name_rule(text: str) -> None:
    policy = GatePolicy(uuid4(), "enforce")
    for allowed in (policy, replace(policy, action="block")):
        assert await inspect_text(allowed, text) == text
    with pytest.raises(GateRejected):
        await inspect_text(replace(policy, entity_actions=(("PERSON", "block"),)), text)
    named = "담당자 도구에게 알립니다."
    assert await inspect_text(policy, named) == named.replace("도구", "[이름]")


@pytest.mark.parametrize(
    "suffix",
    [
        "자료만 사용해 님께 주세요.",
        "자료만 사용해 주세요님",
        "이름: 사용해 주세요.",
        "자료만 사용해 주세요. 이름: 사용해.",
        "이름: 사용해. 자료만 사용해 주세요.",
        "자료만 사용해 주세요. 사용해 님",
        "사용해 주세요.",
    ],
)
async def test_name_or_incomplete_request_is_not_exempted(suffix: str) -> None:
    text = f"{CONTACT} {suffix}"
    safe = await inspect_text(GatePolicy(uuid4(), "enforce"), text)
    assert safe == "[이메일] " + suffix.replace("사용해", "[이름]")


@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_usage_request_preserves_stronger_name_decisions(direction: Direction) -> None:
    policy = GatePolicy(uuid4(), "enforce")
    strict = MASKED_REQUEST.replace("사용해", "[이름]")
    assert await inspect_text(policy, REQUEST, direction=direction) == MASKED_REQUEST
    assert await inspect_text(policy, strict, direction=direction) == strict
    assert any(
        f.entity == "PERSON" and REQUEST[f.start : f.end] == "사용해"
        for f in detect(REQUEST, ["kr"])
    )
    for enforced in (
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(enforced, REQUEST, direction=direction) == strict
    for blocked in (
        replace(policy, action="block"),
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(
            policy,
            mode="observe",
            minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "block"),),
        ),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(blocked, REQUEST, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED


async def test_predecessor_pin_and_shared_guardrails_retain_their_decision() -> None:
    current = GatePolicy(uuid4(), "enforce")
    original = replace(current, detector_version="ko-pii-1.15.2+common-kr-v1")
    old = GatePolicy.from_snapshot(original.tenant_id, original.to_snapshot())
    assert old.version != current.version
    assert await inspect_text(old, SENTENCE) == SENTENCE.replace("도와드리", "[이름]")
    spans = [(f.entity, SENTENCE[f.start : f.end]) for f in detect(SENTENCE, ["kr"])]
    assert spans == [("PERSON", "도와드리")]


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        (SENTENCE, "도와드리", SENTENCE.replace("도와드리", "[이름]")),
        (PRACTICE, "연습용", "도서관 [이름]의 오늘 [이름] 날씨는 어때요?"),
        (DOCUMENT, "표식", DOCUMENT.replace("표식", "[이름]")),
        (REQUEST, "사용해", MASKED_REQUEST.replace("사용해", "[이름]")),
    ],
)
async def test_current_strict_model_can_independently_classify_the_same_span(
    db: AsyncSession, wire: InstallWire, text: str, name: str, expected: str
) -> None:
    start = text.index(name)
    result = {"entity": "PERSON", "start": start, "end": start + len(name), "score": 0.98}
    wire(
        lambda _: httpx.Response(
            200, json={"model": korean_detector.MODEL_ID, "results": [[result]]}
        )
    )
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(uuid4(), "enforce", required_detector="kr_model", detector_version=version)
    assert await inspect_text(policy, text) == expected


@pytest.mark.parametrize(
    ("deltas", "body"),
    [
        (
            ["일상을 도와", "드리", "는 비서예요. 이름: 홍", "길동. contact@", "example.invalid"],
            PROTECTED,
        ),
        ([CONTACT, " 자료만 사", "용해 주", "세요."], MASKED_REQUEST),
        (
            ["첨부한 대출 기록의 첫 쪽과 마지막 쪽에 적힌 표", "식을 정확히 인용해 주세요."],
            DOCUMENT,
        ),
        (["김철", "수를 도와드리", "는 비서예요"], PROTECTED_OBJECT),
    ],
)
async def test_split_text_live_and_historical_publication_reassemble_the_same_safe_text(
    deltas: list[str], body: str
) -> None:
    await _assert_published_text(GatePolicy(uuid4(), "enforce"), deltas, body)


async def test_split_self_introduction_masks_only_the_name_in_live_and_replayed_messages() -> None:
    await _assert_published_text(
        GatePolicy(uuid4(), "enforce", surface="web_chat"),
        ["이름은 김", "서", "윤입", "니다."],
        "이름은 [이름]입니다.",
    )
    await _assert_published_text(
        GatePolicy(uuid4(), "enforce", surface="web_chat"),
        ["제 이름은 정", "원입", "니다."],
        "제 이름은 [이름]입니다.",
    )


async def _assert_published_text(policy: GatePolicy, deltas: list[str], body: str) -> None:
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


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize(
    ("text", "owner"),
    [
        (PRACTICE, "정원"),
        ("김민수의 내일 학습용 자료는 어떤가요?", "김민수"),
        ("홍길동의 이번 시험용 데이터는 있나요?", "홍길동"),
        ("정원의 어제 예제용 파일은 있나요?", "정원"),
    ],
)
async def test_educational_modifiers_preserve_the_owner_mask(
    text: str, owner: str, direction: Direction
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert await inspect_text(policy, text, direction=direction) == text.replace(owner, "[이름]")
    for strict in (
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, surface="room_text"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert (await inspect_text(strict, text, direction=direction)).count("[이름]") == 2
    with pytest.raises(GateRejected):
        await inspect_text(replace(policy, action="block"), text, direction=direction)


@pytest.mark.parametrize(
    ("text", "term"),
    [
        ("정원의 오늘 이재용 날씨는 어때요?", "이재용"),
        ("정원의 오늘 김태용 자료는 어떤가요?", "김태용"),
        ("정원의 오늘 연습용 연락처는 어때요?", "연습용"),
        ("이름: 연습용. " + PRACTICE, "연습용"),
        ("성명은 연습용 " + PRACTICE, "연습용"),
        (PRACTICE + " " + CONTACT, "연습용"),
        ("정원의 오늘 연습용 날씨는", "연습용"),
    ],
)
async def test_names_and_incomplete_phrases_keep_their_protection(text: str, term: str) -> None:
    safe = await inspect_text(GatePolicy(uuid4(), "enforce", surface="web_chat"), text)
    assert term not in safe and "정원" not in safe and CONTACT not in safe


async def test_self_identification_prevents_reinterpreting_a_repeated_name() -> None:
    text = f"제 이름은 연습용입니다. {PRACTICE}"
    safe = await inspect_text(GatePolicy(uuid4(), "enforce", surface="web_chat"), text)
    assert safe == "제 이름은 [이름]입니다. 도서관 [이름]의 오늘 [이름] 날씨는 어때요?"


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("제 이름은 정원입니다.", "정원"),
        ("제 이름은 김민수입니다.", "김민수"),
        ("저의 성명은 남궁민수입니다.", "남궁민수"),
        ("내 이름은 박지현이에요.", "박지현"),
        ("안녕하세요. 제 이름은 한유리예요!", "한유리"),
        ("본인 이름은 김민수입니다.", "김민수"),
        ("성명은 정원입니다.", "정원"),
        ("성명：화단입니다.", "화단"),
        ("제 이름: 정원입니다.", "정원"),
        ("이름: 박지현입니다.", "박지현"),
        ("제 이름은 정원이라고 합니다.", "정원"),
        ("나의 이름은 정원이야.", "정원"),
        ("저는 한유리라고 합니다.", "한유리"),
        ("저는 김민수입니다.", "김민수"),
        ("안녕하세요. 저는 홍길동입니다.", "홍길동"),
        ("저는 박지현이에요.", "박지현"),
        ("나는 남궁지훈이야.", "남궁지훈"),
        ("저는 이영희예요.", "이영희"),
        ("이름은 김민수입니다.", "김민수"),
        ("이름은 김서윤입니다. 회의록을 적어 주세요.", "김서윤"),
        ("이름은 김서윤이라고 합니다.", "김서윤"),
        ("안녕하세요! 이름은 최서연이에요.", "최서연"),
        ("제 이름은 김서윤이에요.", "김서윤"),
        ("담당자는 김서윤입니다.", "김서윤"),
        ("담당자: 김서윤님입니다.", "김서윤"),
        ("담당자가 박지현으로 바뀌었어요.", "박지현"),
        ("성함은 김하늘이고요.", "김하늘"),
        ("두 번째 줄입니다.\n이름은\n남궁서윤입니다!", "남궁서윤"),
        ("이름은 ‘김서윤’입니다.", "김서윤"),
        ("이름은 김서윤, 회의록을 적어 주세요.", "김서윤"),
        ("이름은 김서윤", "김서윤"),
        ("이름은 김지은.", "김지은"),
        ("이름은 김지은이고요.", "김지은"),
        ("담당자 이름은 남궁지은.", "남궁지은"),
        ("담당자는 김서윤이요.", "김서윤"),
        ("이름은 김서윤 이라고 합니다.", "김서윤"),
        ("제 이름은 김서윤님입니다.", "김서윤"),
        ("성함은 김서윤이십니다.", "김서윤"),
        ("저는 김서윤입니다.", "김서윤"),
        ("제 이름은 김민수.", "김민수"),
        ("제 이름은 정원.", "정원"),
        ("안녕하세요. 저는 홍길동이라고 합니다.", "홍길동"),
        ("제 이름은 홍길동이에요?", "홍길동"),
        ("이름: 도구", "도구"),
        ("성명: 사용해", "사용해"),
        ("제 이름은 표식입니다.", "표식"),
    ],
)
async def test_explicit_korean_self_introduction_is_protected(
    direction: Direction, text: str, name: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    safe, observed = await inspect_with_observations(policy, text, direction=direction)
    assert safe == text.replace(name, "[이름]")
    assert observed == ()
    original, observed = await inspect_with_observations(
        replace(policy, mode="observe"), text, direction=direction
    )
    assert original == text
    assert dict(observed) == {"PERSON": 1}
    assert await inspect_text(replace(policy, mode="off"), text, direction=direction) == text
    for blocked in (
        replace(policy, action="block"),
        replace(
            policy,
            mode="observe",
            minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "block"),),
        ),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(blocked, text, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "text",
    [
        "문서 이름은 안내서입니다.",
        "프로젝트 이름은 김서윤입니다.",
        "파일 이름은 김서윤입니다.",
        "사물 이름은 솔빛입니다.",
        "에이전트 이름은 정원입니다.",
        "이름은 중요하지 않아요.",
        "이름은 정하기 나름입니다.",
        "이름은 무엇인가요?",
        "담당자는 아직 정하지 않았습니다.",
        "담당자는 운영팀입니다.",
        "담당자는 누구인가요?",
        "담당자는 저입니다.",
        "담당자는 관리자입니다.",
        "문서 이름: 안내서입니다.",
        "프로젝트 이름: 정원입니다.",
        "프로젝트 이름은 솔빛입니다.",
        "내 파일 이름은 정원입니다.",
        "제 이름은 무엇이에요?",
        "제 이름은 뭐예요?",
        "제 이름은 없습니다.",
        "저는 학생입니다.",
        "저는 연구원입니다.",
        "저는 직장인입니다.",
        "저는 회사원입니다.",
        "저는 강아지입니다.",
        "저는 공무원입니다.",
        "저는 개발자입니다.",
        "저는 한국인입니다.",
        "저는 주인공입니다.",
        "저는 선임자입니다.",
        "저는 안내원입니다.",
        "저는 정회원입니다.",
        "저는 정직원입니다.",
        "저는 이용객입니다.",
        "저는 계약직입니다.",
        "이름은 기억이 안 나요.",
        "담당자 지정이 필요합니다.",
        "담당자 정보가 필요합니다.",
        "저는 이방인입니다.",
        "저는 처음입니다.",
        "저는 관리자입니다.",
        "저는 대학원생입니다.",
        "저는 회원입니다.",
        "저는 휴가 중입니다.",
        "저는 도우미입니다.",
        "근처 공원에서 꽃을 보고 싶어요.",
        "도서관에서 책을 찾고 있어요.",
        "도구를 호출해 주세요.",
        "자료만 사용해 주세요.",
        "오늘 날씨는 어떤가요?",
    ],
)
@pytest.mark.parametrize("action", ["block", "redact"])
async def test_ordinary_statements_do_not_become_explicit_names(text: str, action: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    if action == "block":
        policy = replace(policy, action="block")
    assert await inspect_text(policy, text) == text


@pytest.mark.parametrize("place", ["정원", "화단"])
async def test_existing_ambiguous_location_detection_keeps_its_rules(place: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    text = f"{place}에서 잎을 관찰하는 방법을 알려 주세요."
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize(
    ("text", "noun"),
    [
        (VISITOR, "방문객"),
        ("여행객을 응대할 챗봇 생성 요청을 접수했습니다.", "여행객"),
        ("이용객을 지원할 비서 제작 요청을 확인했습니다.", "이용객"),
        ("방문객을 안내할 에이전트를 만들어 주세요.", "방문객"),
        (TIMING, "직후"),
        ("로그인 직후에 바로 확인했습니다.", "직후"),
        ("작업 완료 직후에 다시 검토했습니다.", "직후"),
        (FLOWERBED, "화단"),
        ("화단에서 꽃을 관찰했어요.", "화단"),
        ("정원에 꽃이 피었습니다.", "정원"),
        (OBSERVATION, "정원"),
    ],
)
async def test_time_and_place_nouns_require_clear_context_and_default_masking(
    direction: Direction, text: str, noun: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert [text[f.start : f.end] for f in detect(text, ["kr"])] == [noun] * text.count(noun)
    assert await inspect_text(policy, text, direction=direction) == text
    for strict in (
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, surface="room_text"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, text, direction=direction) == text.replace(noun, "[이름]")
    for blocked in (
        replace(policy, action="block"),
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(
            policy,
            mode="observe",
            minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "block"),),
        ),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(blocked, text, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    ("text", "noun"), [(TIMING, "직후"), (FLOWERBED, "화단"), (OBSERVATION, "정원")]
)
@pytest.mark.parametrize("label", ["이름: {}", "성명: {}", "제 이름은 {}입니다", "저는 {}입니다"])
async def test_same_word_in_a_personal_introduction_protects_all_mentions(
    text: str, noun: str, label: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    statement = label.format(noun) + "."
    for mixed in [statement + " " + text, text + " " + statement]:
        assert await inspect_text(policy, mixed) == mixed.replace(noun, "[이름]")


@pytest.mark.parametrize(
    ("text", "person"),
    [
        (VISITOR.replace("방문객", "방문석"), "방문석"),
        (VISITOR.replace("방문객", "김민객"), "김민객"),
        ("방문객을 안내할 에이전트 제작 요청을", "방문객"),
        ("방문객을 찾아 주세요.", "방문객"),
        ("방문객을 안내할 에이전트 연락처를 주세요.", "방문객"),
        ("이름: 방문객. " + VISITOR, "방문객"),
        ("제 이름은 방문객입니다. " + VISITOR, "방문객"),
        ("이름은 " + VISITOR, "방문객"),
        ("응답 김민수에 이어서 확인할 설명입니다.", "김민수"),
        ("직후에 연락하세요.", "직후"),
        ("응답 직후에 다시 확인할 설명입니다. 직후가 올 거예요.", "직후"),
        ("이름은 " + OBSERVATION, "정원"),
        ("제 이름은 " + OBSERVATION, "정원"),
        ("신청인 " + OBSERVATION, "정원"),
        ("성명=정원에서 잎을 관찰하는 방법을 알려 주세요.", "정원"),
        ("성명은 화단에 새싹이 돋았습니다.", "화단"),
        ("직후에게 확인해 주세요.", "직후"),
        ("응답 직후에", "직후"),
        ("화단의 흙은 촉촉합니다.", "화단"),
        ("화단에 연락을 남겨 주세요.", "화단"),
        ("화단에 새싹이", "화단"),
        ("김민수에서 잎을 관찰하는 방법을 알려 주세요.", "김민수"),
        ("정원의 자료를 확인해 주세요.", "정원"),
        ("정원에서 잎을", "정원"),
        ("정원 통계 검토 " + CONTACT, "정원"),
        (CONTACT + " 화단에 새싹이 돋았습니다.", "화단"),
        (CONTACT + " " + TIMING, "직후"),
        ("화단이 도와줍니다. 화단에 새싹이 돋았습니다.", "화단"),
    ],
)
async def test_weak_or_additional_person_signals_do_not_get_a_noun_exception(
    text: str, person: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    safe = await inspect_text(policy, text)
    assert safe == text.replace(person, "[이름]").replace(CONTACT, "[이메일]")


@pytest.mark.parametrize(
    ("text", "noun"),
    [
        (TIMING, "직후"),
        (OBSERVATION, "정원"),
        (FLOWERBED, "화단"),
        (PRESENTATION, "표지"),
        (PRESENTATION, "노을정원"),
        (CONDITION, "지정했"),
        (VISITOR, "방문객"),
        (ROSE_BED, "화단"),
        (AZALEA_BED, "화단"),
        (MONITOR, "감시하"),
        (SUPPLY, "공급망"),
    ],
)
async def test_independent_name_detector_still_protects_web_nouns(
    db: AsyncSession, wire: InstallWire, text: str, noun: str
) -> None:
    start = text.index(noun)
    result = {"entity": "PERSON", "start": start, "end": start + len(noun), "score": 0.98}
    wire(
        lambda _: httpx.Response(
            200, json={"model": korean_detector.MODEL_ID, "results": [[result]]}
        )
    )
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(
        uuid4(),
        "enforce",
        surface="web_chat",
        required_detector="kr_model",
        detector_version=version,
    )
    expected = text.replace(noun, "[이름]")
    if text == PRESENTATION:
        expected = text.replace("표지", "[이름]").replace("노을정원", "[이름]")
    assert await inspect_text(policy, text) == expected


@pytest.mark.parametrize(
    "parts",
    [
        ["계속 감시", "하는 기능은 지원하지 않아 ", "설정하지 않았습니다."],
        ["식물 유통 공급", "망을 심층 조", "사해 주세요."],
        ["방문", "객을 안내할 에이전트 제작 ", "요청을 확인했어요."],
        ["응답 직", "후에 이어서 ", "확인할 설명입니다."],
        [
            "화단에 새싹이 돋았고 남쪽 잎은 연한 녹색을 띱니다. ",
            "비가 그친 날 아침 화",
            "단의 흙은 촉촉하고 줄기는 곧습니다.",
        ],
        ["정원에서 잎을 ", "관찰하는 방법을 알려 주세요."],
        ["담당자는 초", "안은 두 쪽으로 쓰고 도", "구의 호출 한", "도를 확인합니다."],
    ],
)
async def test_contextual_nouns_have_matching_live_and_historical_text(parts: list[str]) -> None:
    await _assert_published_text(
        GatePolicy(uuid4(), "enforce", surface="web_chat"), parts, "".join(parts)
    )


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize(
    "text",
    [
        PRESENTATION,
        "표지를 넣어 두 장짜리 한빛정원 개장 안내 자료를 만들어 주세요.",
        "표지를 포함한 4쪽짜리 강변정원 체험 행사 안내문을 작성해 주세요.",
        "표지를 넣은 2쪽짜리 보고서를 작성해 주세요.",
    ],
)
async def test_paginated_document_request_preserves_structure_only_for_web_redaction(
    text: str, direction: Direction
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    findings = detect(text, ["kr"])
    names = ["표지", *[term for term in ("노을정원", "한빛정원", "강변정원") if term in text]]
    assert [(f.entity, text[f.start : f.end]) for f in findings] == [
        ("PERSON", name) for name in names
    ]
    masked = text
    for name in names:
        masked = masked.replace(name, "[이름]")
    assert await inspect_text(policy, text, direction=direction) == text
    for strict in (
        replace(policy, surface="room_text"),
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, text, direction=direction) == masked
    for blocked in (
        replace(policy, action="block"),
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "block"),)),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(blocked, text, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED
    with pytest.raises(GateRejected):
        await inspect_text(policy, text, direction=direction, identifier=True)


@pytest.mark.parametrize(
    ("text", "person"),
    [
        (PRESENTATION.replace("표지", "민지"), "민지"),
        (PRESENTATION.replace("표지", "김지"), "김지"),
        (PRESENTATION.replace("노을정원", "김민정원"), "김민정원"),
        (PRESENTATION.replace("노을정원", "남궁정원"), "남궁정원"),
        (PRESENTATION.replace("노을정원", "홍길동"), "홍길동"),
        (PRESENTATION.replace("노을정원", "강민수"), "강민수"),
        ("표지를 포함해 세 장짜리 노을정원", "노을정원"),
        ("표지를 포함해 세 장짜리 노을정원 인물 소개 자료를 만들어 주세요.", "노을정원"),
        ("표지를 포함해 세 명을 불러 주세요.", "표지"),
        ("이름: 표지. " + PRESENTATION, "표지"),
        (PRESENTATION + " 성명: 노을정원.", "노을정원"),
        ("저는 표지입니다. " + PRESENTATION, "표지"),
        (PRESENTATION + " 저는 노을정원입니다.", "노을정원"),
        (PRESENTATION + " 제 이름은 노을정원입니다.", "노을정원"),
        (PRESENTATION + " " + CONTACT, "노을정원"),
    ],
)
async def test_document_format_does_not_excuse_personal_evidence(text: str, person: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    safe = await inspect_text(policy, text)
    assert person not in safe and "[이름]" in safe and CONTACT not in safe
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


async def test_presentations_keep_the_same_title_in_submissions_and_restored_streams() -> None:
    scope = _scope()
    policy = GatePolicy(scope.tenant_id, "enforce", surface="web_chat")
    body = _body(PRESENTATION)
    safe, receipt = await admit(policy, scope, body)
    assert safe == body and receipt.outcome == "allowed"
    await _assert_published_text(
        policy, [PRESENTATION[:4], PRESENTATION[4:16], PRESENTATION[16:]], PRESENTATION
    )


@pytest.mark.parametrize(
    ("text", "predicate"),
    [
        (CONDITION, "지정했"),
        ("사용자가 범위를 설정했을 때만 range를 전달하세요.", "설정했"),
        ("대상을 선택했을 때만 조회하세요.", "선택했"),
        ("시간대를 변경했을 때만 적용하세요.", "변경했"),
    ],
)
@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_conditional_verb_requires_technical_object_and_complete_instruction(
    text: str, predicate: str, direction: Direction
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert [text[f.start : f.end] for f in detect(text, ["kr"])] == [predicate]
    assert await inspect_text(policy, text, direction=direction) == text
    assert await inspect_text(replace(policy, action="block"), text, direction=direction) == text
    masked = text.replace(predicate, "[이름]")
    for strict in (
        replace(policy, surface="room_text"),
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, text, direction=direction) == masked
    for strict in (
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "block"),)),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(strict, text, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED
    with pytest.raises(GateRejected):
        await inspect_text(policy, text, direction=direction, identifier=True)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("기간을 지정했을 때만", "기간을 [이름]을 때만"),
        ("기간을 설정했을 때만 연락하세요.", "기간을 [이름]을 때만 연락하세요."),
        ("담당자를 지정했을 때만 조회하세요.", "담당자를 [이름]을 때만 조회하세요."),
        (CONDITION.replace("지정했", "지민수"), CONDITION.replace("지정했", "[이름]")),
        (CONDITION + " 이름: 지정했.", CONDITION.replace("지정했", "[이름]") + " 이름: [이름]."),
        ("제 이름은 홍길동입니다. " + CONDITION, "제 이름은 [이름]입니다. " + CONDITION),
        (CONDITION + " 이름: 홍길동.", CONDITION + " 이름: [이름]."),
        (CONDITION + " " + CONTACT, CONDITION + " [이메일]"),
    ],
)
async def test_condition_cannot_hide_dynamic_pii_or_an_ambiguous_name(
    text: str, expected: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert await inspect_text(policy, text) == expected
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("name", ["홍길동", "김민수", "박지현", "김봄", "한유리", "남궁민수"])
async def test_web_prompt_protects_a_corroborated_korean_profile_name(name: str) -> None:
    from app.services.conversation_stream_service import with_user_display_name_context
    from tests.conftest import override_get_current_user

    user = replace(await override_get_current_user(), display_name=name)
    text = with_user_display_name_context(CONDITION, user)
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert name in text
    assert await inspect_text(policy, text) == text.replace(name, "[이름]")
    assert await inspect_text(replace(policy, mode="off"), text) == text
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("nickname", ["ABC", "체스터", "몰디", "사용자", "관리자"])
async def test_profile_field_alone_is_not_enough_to_classify_an_alias(nickname: str) -> None:
    from app.services.conversation_stream_service import with_user_display_name_context
    from tests.conftest import override_get_current_user

    user = replace(await override_get_current_user(), display_name=nickname)
    text = with_user_display_name_context(CONDITION, user)
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert await inspect_text(policy, text) == text
    assert await inspect_text(replace(policy, action="block"), text) == text


@pytest.mark.parametrize(
    ("contact", "masked"), [(CONTACT, "[이메일]"), ("010-0000-0000", "[전화번호]")]
)
async def test_visitor_agent_confirmation_keeps_contact_checks(contact: str, masked: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    text = f"{VISITOR} {contact}"
    assert await inspect_text(policy, text, direction="egress") == f"{VISITOR} {masked}"
    assert await inspect_text(replace(policy, mode="off"), text, direction="egress") == text
    with pytest.raises(GateRejected) as denied:
        await inspect_text(
            replace(
                policy,
                minimums=(CompanyMinimum("egress", ("common", "kr"), ("EMAIL", "PHONE"), "block"),),
            ),
            text,
            direction="egress",
        )
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "text",
    [
        "안녕하세요. 오늘도 반가워요.",
        "반갑습니다. 어떤 일을 도와드릴까요?",
        "오늘 서울 날씨는 어때요?",
        "서울 기온은 섭씨 18도입니다.",
        SUPPLY,
        "심층 조사를 진행할지 확인해 주세요.",
        "정원 자료 조사원에게 서가별 대출 통계 조사를 맡겨 주세요.",
        "조사를 맡기려면 담당자와 범위를 확인해 주세요.",
        "평일 오전 아홉 시에 오늘 일정 브리핑을 보내 주세요.",
        "계정과 시간을 확인한 뒤 일정을 등록해 주세요.",
        "경쟁사 가격을 계속 감시하다가 변화가 생기면 알려 주세요.",
        MONITOR,
        "실시간으로 추적하는 기능은 지원하지 않습니다.",
        "지속적으로 분석하는 기능은 제공하지 않아요.",
        "농산물 유통 공급망을 분석해 주세요.",
        "반도체 생산 공급망을 조사해 주세요.",
    ],
)
@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_public_work_request_and_response_keep_their_meaning(
    text: str, direction: Direction
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    for current in (policy, replace(policy, action="block")):
        assert await inspect_text(current, text, direction=direction) == text


@pytest.mark.parametrize(("text", "term"), [(MONITOR, "감시하"), (SUPPLY, "공급망")])
async def test_work_phrases_still_respect_stricter_name_rules(text: str, term: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert [text[f.start : f.end] for f in detect(text, ["kr"])] == [term]
    for strict in (
        replace(policy, surface="room_text"),
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum("ingress", ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, text) == text.replace(term, "[이름]")
    for blocked in (
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(policy, minimums=(CompanyMinimum("ingress", ("kr",), ("PERSON",), "block"),)),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(blocked, text)
        assert denied.value.reason is GateReason.POLICY_BLOCKED
    with pytest.raises(GateRejected):
        await inspect_text(policy, text, identifier=True)
    for statement in (
        "이름: " + term + ".",
        "제 이름은 " + term + "입니다.",
        "저는 " + term + "입니다.",
        text,
    ):
        for mixed in (statement + " " + text, text + " " + statement):
            assert await inspect_text(policy, mixed) == mixed.replace(term, "[이름]")
            with pytest.raises(GateRejected):
                await inspect_text(replace(policy, action="block"), mixed)


@pytest.mark.parametrize(
    ("text", "person"),
    [
        (MONITOR.replace("감시하", "김민수"), "김민수"),
        (MONITOR.replace("감시하", "남궁민수"), "남궁민수"),
        (SUPPLY.replace("공급망", "공민석"), "공민석"),
        ("감시하에게 연락해 주세요.", "감시하"),
        ("계속 감시하는 기능은", "감시하"),
        ("담당자 감시하는 기능은 지원하지 않습니다.", "감시하"),
        ("계속 감시하는 직원에게 연락하세요.", "감시하"),
        ("공급망을 조사해 주세요.", "공급망"),
        ("식물 유통 공급망을 불러 주세요.", "공급망"),
        ("공급망을 담당자로 지정해 주세요.", "공급망"),
        ("고객 유통 공급망을 조사해 주세요.", "공급망"),
        ("사람 유통 공급망을 분석해 주세요.", "공급망"),
        ("담당자 유통 공급망을 조사해 주세요.", "공급망"),
        (SUPPLY + " 이 사람에게 연락해 주세요.", "공급망"),
        ("회원을 찾아 주세요. " + SUPPLY, "공급망"),
        ("이 사람을 확인하세요. " + MONITOR, "감시하"),
        ("저는 분석하입니다.", "분석하"),
        ("저는 추적하입니다.", "추적하"),
    ],
)
async def test_ambiguous_work_terms_and_personal_instructions_stay_protected(
    text: str, person: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    safe = await inspect_text(policy, text)
    assert person not in safe and "[이름]" in safe
    with pytest.raises(GateRejected):
        await inspect_text(replace(policy, action="block"), text)


@pytest.mark.parametrize(("text", "term"), [(MONITOR, "감시하"), (SUPPLY, "공급망")])
@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ("성명: 홍길동.", "성명: [이름]."),
        ("남궁민수에게 연락하세요.", "[이름]에게 연락하세요."),
        (CONTACT, "[이메일]"),
        ("010-0000-0000", "[전화번호]"),
    ],
)
async def test_work_context_is_not_sufficient_if_another_finding_exists(
    text: str, term: str, extra: str, expected: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    mixed = text + " " + extra
    masked = text.replace(term, "[이름]")
    if text == SUPPLY and expected in {"[이메일]", "[전화번호]"}:
        masked = "식물 [이름] [이름]을 [이름] [이름] 주세요."
    assert await inspect_text(policy, mixed) == masked + " " + expected
    assert await inspect_text(replace(policy, mode="off"), mixed) == mixed
    with pytest.raises(GateRejected):
        await inspect_text(replace(policy, action="block"), mixed)


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize(
    "text",
    [
        ROSE_BED,
        AZALEA_BED,
        "철쭉 화단의 관리 내역을 확인해 주세요.",
        "튤립 화단의 이용 현황을 분석해 주세요.",
        "국화 화단의 관리 기록을 정리해 주세요.",
    ],
)
async def test_flowerbed_records_only_disambiguate_single_weak_web_redactions(
    text: str, direction: Direction
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert [(f.entity, text[f.start : f.end]) for f in detect(text, ["kr"])] == [("PERSON", "화단")]
    assert await inspect_text(policy, text, direction=direction) == text
    masked = text.replace("화단", "[이름]")
    for strict in (
        replace(policy, surface="room_text"),
        replace(policy, surface=None),
        replace(policy, detector_version="ko-pii-1.15.2+common-kr-v1"),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, text, direction=direction) == masked
    for blocked in (
        replace(policy, action="block"),
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(policy, minimums=(CompanyMinimum(direction, ("kr",), ("PERSON",), "block"),)),
    ):
        with pytest.raises(GateRejected) as denied:
            await inspect_text(blocked, text, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED
    with pytest.raises(GateRejected):
        await inspect_text(policy, text, direction=direction, identifier=True)


@pytest.mark.parametrize(
    ("text", "private"),
    [
        ("화단의 이용 기록을 조사해 주세요.", "화단"),
        ("장미 정원의 이용 기록을 조사해 주세요.", "정원"),
        ("진달래 정원의 이용 기록을 조사해 주세요.", "정원"),
        ("장미 화단의 비공개 기록을 조사해 주세요.", "화단"),
        ("진달래 화단의 연락처를 확인해 주세요.", "화단"),
        ("장미 화단의 이용 기록을", "화단"),
        ("장미 김민수의 이용 기록을 조사해 주세요.", "김민수"),
        ("진달래 남궁민수의 이용 기록을 조사해 주세요.", "남궁민수"),
        ("고객 화단의 이용 기록을 조사해 주세요.", "화단"),
        ("화단님의 이용 기록을 조사해 주세요.", "화단"),
        ("정원님의 이용 기록을 조사해 주세요.", "정원"),
        ("저는 장미입니다.", "장미"),
        ("저는 진달래입니다.", "진달래"),
        ("이름: 장미. " + ROSE_BED, "장미"),
        ("성명: 진달래. " + AZALEA_BED, "진달래"),
        ("저는 화단입니다. " + ROSE_BED, "화단"),
        (AZALEA_BED + " " + ROSE_BED, "화단"),
        (ROSE_BED + " " + CONTACT, "화단"),
        (AZALEA_BED + " 010-0000-0000", "화단"),
    ],
)
async def test_flowerbed_records_keep_name_and_private_evidence(text: str, private: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    safe = await inspect_text(policy, text)
    assert private not in safe and "[이름]" in safe
    assert "화단" not in safe and CONTACT not in safe and "010-0000-0000" not in safe
    assert await inspect_text(replace(policy, mode="off"), text) == text
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(("name", "request_text"), [("장미", ROSE_BED), ("진달래", AZALEA_BED)])
async def test_flowerbed_record_repeated_declared_names_stay_private(
    name: str, request_text: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    for statement in (f"저는 {name}입니다.", f"제 이름은 {name}입니다.", f"{name}님의 기록입니다."):
        for text in (statement + " " + request_text, request_text + " " + statement):
            safe = await inspect_text(policy, text)
            assert safe == text.replace(name, "[이름]").replace("화단", "[이름]")
            with pytest.raises(GateRejected):
                await inspect_text(replace(policy, action="block"), text)


@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_declared_name_survives_model_misses_and_legacy_pins(
    db: AsyncSession, wire: InstallWire, direction: Direction
) -> None:
    seen = wire(
        lambda _: httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [[]]})
    )
    pin = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", required_detector="kr_model")
    text = "이름은 김서윤입니다."
    for version in (pin, pin.replace("/v3:", "/v2:"), pin.replace("/v3:", "/v1:")):
        current = replace(policy, detector_version=version)
        assert await inspect_text(current, text, direction=direction) == "이름은 [이름]입니다."
        minimum = CompanyMinimum(direction, ("kr_model",), ("PERSON",), "block")
        with pytest.raises(GateRejected) as denied:
            await inspect_text(
                replace(current, mode="observe", minimums=(minimum,)), text, direction=direction
            )
        assert denied.value.reason is GateReason.POLICY_BLOCKED
    assert [r.url.path for r in seen] == ["/healthz", "/detect"] * 6


async def test_long_legacy_message_retains_declared_name_offset_and_existing_contact() -> None:
    lead = "Notes. " * 30000
    text = f"{lead}이름은 김서윤입니다. {CONTACT}"
    expected = f"{lead}이름은 [이름]입니다. [이메일]"
    policy = GatePolicy(
        uuid4(), "enforce", surface="web_chat", detector_version=LEGACY_LOCAL_DETECTOR_VERSION
    )
    assert await inspect_text(policy, text, direction="egress") == expected
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text.removesuffix(CONTACT))
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "text",
    [
        "담당자 소개는 도구로 조회하세요.",
        "담당자 소개를 보여줘",
        "담당자 소개는 어디 있어?",
        "담당자 소개가 필요해요.",
        "담당자 소개와 연락 방법을 알려주세요.",
        "담당자 목록은 어디 있어요?",
        "담당자 위임을 요청합니다.",
        "담당자 추가를 도와주세요.",
        "담당자 승인은 언제 필요합니까?",
        "담당자 이름을 알려주세요.",
        "담당자 이름이 뭐예요?",
        "담당자 성함이 어떻게 되세요?",
        "담당자 성명은 무엇인가요?",
    ],
)
async def test_assignee_noun_phrases_are_not_name_fields(text: str) -> None:
    assert not detect(text, ["kr", "common"])
    policy = GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
    for direction in ("ingress", "egress"):
        assert await inspect_text(policy, text, direction=direction) == text
        assert (
            await inspect_text(replace(policy, action="block"), text, direction=direction) == text
        )


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("담당자 김서윤", "김서윤"),
        ("담당자 김지은", "김지은"),
        ("담당자 김하은", "김하은"),
        ("담당자 문지은", "문지은"),
        ("담당자 소연", "소연"),
        ("담당자 유진", "유진"),
        ("담당자 소개. 이름: 소개", "소개"),
        ("이름: 소개. 담당자 소개.", "소개"),
        ("담당자 김별", "김별"),
        ("담당자 성명준님입니다.", "성명준"),
        ("담당자 하늘에게 알려 주세요.", "하늘"),
        ("담당자 하늘께서 오셨어요.", "하늘"),
        ("담당자 소연입니다.", "소연"),
        ("담당자 소연. 이름은 소연입니다.", "소연"),
        ("이름은 소연입니다. 담당자 소연.", "소연"),
        ("담당자 남궁서윤입니다.", "남궁서윤"),
        ("담당자 윤아", "윤아"),
        ("담당자 소개 님입니다.", "소개"),
        ("담당자: 소개", "소개"),
        ("담당자 이름은 김서윤입니다.", "김서윤"),
        ("담당자 성함이 김서윤입니다.", "김서윤"),
        ("담당자 성명은 김서윤입니다.", "김서윤"),
        ("담당자 김서윤입니다. 김서윤에게 전달해 주세요.", "김서윤"),
    ],
)
async def test_assignee_names_keep_explicit_and_independent_evidence(text: str, name: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
    assert await inspect_text(policy, text) == text.replace(name, "[이름]")
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text)
    assert denied.value.reason == GateReason.POLICY_BLOCKED


@pytest.mark.parametrize("direction", ["ingress", "egress"])
@pytest.mark.parametrize(
    "instruction",
    [
        "파란구슬 한 단어만 적어 줘.",
        "두 단어를 써 주세요.",
        "1 단어만 적어줘!",
        "한 문장만 답해 주세요.",
        "한 문장으로 요약해 줘.",
        "두 문장으로 정리해 주세요.",
        "한 줄로 정리해줘.",
        "한 줄로 적어 주세요.",
        "한 문단만 작성해 줘.",
        "한 단락을 써 주세요.",
        "한 구절만 적어 줘.",
        "한 문장만 기록해 줘.",
        "한 줄로 반환해 줘.",
        "한 줄로 반환해줘.",
        "한 문장만 표시해 줘.",
        "한 단어만 남겨 줘.",
        "한 줄만 남겨줘.",
    ],
)
async def test_counted_output_preserves_the_instruction_but_protects_contacts(
    direction: Direction, instruction: str
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    for contact, mask in ((CONTACT, "[이메일]"), ("010-1234-5678", "[전화번호]")):
        text = f"{instruction} {contact}"
        assert await inspect_text(policy, text, direction=direction) == f"{instruction} {mask}"
        with pytest.raises(GateRejected) as denied:
            await inspect_text(replace(policy, action="block"), text, direction=direction)
        assert denied.value.reason is GateReason.POLICY_BLOCKED
        assert await inspect_text(replace(policy, mode="off"), text, direction=direction) == text


@pytest.mark.parametrize(
    "prefix",
    [
        "담당자: 단어.",
        "이름: 단어.",
        "제 이름은 단어입니다.",
        "성명: 단어.",
        "담당자:",
        "담당자:\n",
        "담당자:" + " " * 50,
        "성 명 ：",
        "작성자:",
        "신청인은\n",
        "성명:",
        "한 단어만 적어 줘.",
    ],
)
async def test_counted_output_keeps_personal_and_repeated_evidence(prefix: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    text = f"{prefix} 한 단어만 적어 줘. {CONTACT}"
    safe = await inspect_text(policy, text)
    assert "단어" not in safe and "[이름]" in safe and CONTACT not in safe


@pytest.mark.parametrize(
    "phrase", ["단어만 적어 줘.", "한 단어만", "한 단어를 찾아 주세요.", "한 단어만 보내 줘."]
)
async def test_unconfirmed_counted_output_is_conservative(phrase: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    text = f"{phrase} {CONTACT}"
    assert await inspect_text(policy, text) == text.replace("단어", "[이름]").replace(
        CONTACT, "[이메일]"
    )


async def test_counted_output_only_changes_current_web_redaction() -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    text = f"한 단어만 적어 줘. 성명: 홍길동. {CONTACT}"
    assert await inspect_text(policy, text) == "한 단어만 적어 줘. 성명: [이름]. [이메일]"
    assert [text[h.start : h.end] for h in detect(text, ["kr"]) if h.entity == "PERSON"] == [
        "단어",
        "홍길동",
    ]
    for strict in (
        replace(policy, surface="room_text"),
        replace(policy, detector_version=LEGACY_LOCAL_DETECTOR_VERSION),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
        replace(policy, minimums=(CompanyMinimum("ingress", ("kr",), ("PERSON",), "redact"),)),
    ):
        assert await inspect_text(strict, text) == "한 [이름]만 적어 줘. 성명: [이름]. [이메일]"
    single = f"한 단어만 적어 줘. {CONTACT}"
    for locked in (
        replace(policy, entity_actions=(("PERSON", "block"),)),
        replace(policy, minimums=(CompanyMinimum("ingress", ("kr",), ("PERSON",), "block"),)),
    ):
        with pytest.raises(GateRejected):
            await inspect_text(locked, single)
    await _assert_published_text(
        policy, ["한 단", "어만 적어 줘. ", CONTACT], "한 단어만 적어 줘. [이메일]"
    )


async def test_counted_output_cannot_override_a_confirmed_name(
    db: AsyncSession, wire: InstallWire
) -> None:
    text = f"한 단어만 적어 줘. {CONTACT}"
    hit = {"entity": "PERSON", "start": 2, "end": 4, "score": 0.99}
    wire(
        lambda _: httpx.Response(200, json={"model": korean_detector.MODEL_ID, "results": [[hit]]})
    )
    version = await korean_detector.pinned_detector_version(db)
    await db.rollback()
    policy = GatePolicy(
        uuid4(),
        "enforce",
        surface="web_chat",
        required_detector="kr_model",
        detector_version=version,
    )
    assert await inspect_text(policy, text) == "한 [이름]만 적어 줘. [이메일]"


async def test_counted_output_does_not_replace_adjacent_names_or_contacts() -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    assert (
        await inspect_text(policy, "김서윤에게 한 단어만 적어 줘.")
        == "[이름]에게 한 단어만 적어 줘."
    )
    text = f"한 문장으로 정리해 줘. 담당자: 단어. {CONTACT} 010-1234-5678"
    assert (
        await inspect_text(policy, text)
        == "한 문장으로 정리해 줘. 담당자: [이름]. [이메일] [전화번호]"
    )
    with pytest.raises(GateRejected):
        await inspect_text(replace(policy, action="block"), "한 문단만 적어 줘.")


@pytest.mark.parametrize(
    "instruction", ["회의 안건만 정리해 줘.", "안건을 정리해 주세요.", "회의록을 정리해줘."]
)
@pytest.mark.parametrize("direction", ["ingress", "egress"])
async def test_agenda_verb_masks_contacts_and_preserves_the_request(
    instruction: str, direction: Direction
) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    text = f"후속 자료는 {CONTACT} 주소를 제외하고 {instruction}"
    assert await inspect_text(policy, text, direction=direction) == text.replace(
        CONTACT, "[이메일]"
    )
    for other in (
        replace(policy, surface="room_text"),
        replace(policy, detector_version=LEGACY_LOCAL_DETECTOR_VERSION),
        replace(policy, entity_actions=(("PERSON", "redact"),)),
    ):
        assert "[이름]" in await inspect_text(other, text, direction=direction)
    with pytest.raises(GateRejected) as denied:
        await inspect_text(replace(policy, action="block"), text, direction=direction)
    assert denied.value.reason is GateReason.POLICY_BLOCKED


@pytest.mark.parametrize(
    "instruction",
    [
        "담당자: 정리해.",
        "안건만 정리해 님에게 전달.",
        "이름: 안건만 정리해 줘.",
        "안건만 정리해 줘. 담당자: 정리해.",
        "회의록을 정리해 줘. 다음 안건도 정리해 줘.",
    ],
)
async def test_agenda_does_not_exempt_a_name_or_repeated_signal(instruction: str) -> None:
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat", prohibit_original=True)
    safe = await inspect_text(policy, f"{instruction} {CONTACT}")
    assert "정리해" not in safe and "[이름]" in safe and CONTACT not in safe
