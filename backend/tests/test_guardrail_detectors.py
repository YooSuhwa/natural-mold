"""Guardrail detector packs (guardrail-minimum-plan.md §2): a small Korean regression set.

All values are synthetic. The full measurement is poc/korean-pii-bench/bench_packs.py
(docs/design-docs/korean-pii-detector-benchmark.md); this set keeps the cases that matter
for Korean text: values followed by particles, no separators, and look-alikes that must pass.
"""

from __future__ import annotations

import time

import pytest

from app.guardrails import detectors
from app.guardrails.detectors import detect

PACKS = ["common", "kr"]

GOOGLE_KEY = "AIza" + "b7Q_-" * 7
TAVILY_KEY = "tvly-dev-" + "b7Qx" * 8
MUST_DETECT = [
    ("RRN", "900101-1234567", "주민등록번호 900101-1234567로 신청했습니다"),
    ("RRN", "0303154123456", "주민번호는 0303154123456이에요"),
    ("PHONE", "010-1234-5678", "제 번호는 010-1234-5678입니다"),
    ("PHONE", "01012345678", "연락처 01012345678로 문자 주세요"),
    ("EMAIL", "hong.gildong@example.co.kr", "hong.gildong@example.co.kr로 보내 주세요"),
    ("CARD", "4111 1111 1111 1111", "카드 4111 1111 1111 1111로 결제"),
    ("IP", "192.168.10.24", "서버 192.168.10.24에서 접속"),
    ("ACCOUNT", "123456-78-901234", "국민은행 123456-78-901234로 입금"),
    ("PASSPORT", "M12345678", "여권번호 M12345678을 적어 주세요"),
    ("DRIVER_LICENSE", "11-23-456789-01", "운전면허 11-23-456789-01"),
    ("ADDRESS", "서울특별시 강남구 테헤란로 123", "서울특별시 강남구 테헤란로 123에 삽니다"),
    ("PERSON", "홍길동", "담당자 홍길동 과장에게 전달"),
    ("SECRET", "sk-abcdefghijklmnopqrstuvwx", "API 키는 sk-abcdefghijklmnopqrstuvwx를 쓰세요"),
    (
        "SECRET",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "토큰 ghp_abcdefghijklmnopqrstuvwxyz0123456789입니다",
    ),
    ("SECRET", "postgres://moldy:hunter2@", "postgres://moldy:hunter2@db:5432/moldy 로 접속"),
    ("SECRET", GOOGLE_KEY, f"구글 키는 {GOOGLE_KEY}입니다"),
    ("SECRET", GOOGLE_KEY, f"GEMINI_API_KEY={GOOGLE_KEY}"),
    ("SECRET", TAVILY_KEY, f"검색에는 {TAVILY_KEY}를 씁니다"),
]

MUST_PASS = [
    "버전 1.2.3에서 고쳤습니다",
    "주문번호 2024-1105-0001을 확인하세요",
    "예시 키 sk-example 은 동작하지 않습니다",
    "회의는 10시 30분, 3층 회의실입니다",
    "총 1,234,567원이 청구되었습니다",
    "파이썬 3.12와 Node 22를 씁니다",
    "{{$credentials.api_key}} 자리에 값을 넣으세요",
    "학번 20241234",
    "AIzawa Hiroshi and AI-assistant-for-everyone-in-the-company",
    "tvly-guide.pdf를 참고하세요",
]


@pytest.mark.parametrize(("entity", "value", "text"), MUST_DETECT)
def test_detects_the_exact_span(entity: str, value: str, text: str) -> None:
    spans = {(f.entity, text[f.start : f.end]) for f in detect(text, PACKS)}

    assert (entity, value) in spans


@pytest.mark.parametrize("text", MUST_PASS)
def test_look_alikes_pass(text: str) -> None:
    assert detect(text, PACKS) == []


def test_rrn_that_ko_pii_rejects_is_still_found() -> None:
    text = "주민번호 880315-3123456을 확인"

    assert [(f.entity, f.pack) for f in detect(text, ["kr"])] == [("RRN", "kr")]
    assert [f.score for f in detect(text, ["kr"])] == [0.5]


def test_packs_split_the_labels() -> None:
    text = "홍길동 a@b.co sk-abcdefghijklmnopqrstuvwx"

    assert {f.entity for f in detect(text, ["common"])} == {"EMAIL", "SECRET"}
    assert {f.entity for f in detect(text, ["kr"])} == {"PERSON"}


def test_same_span_from_two_detectors_is_reported_once() -> None:
    findings = detect("주민번호 900101-1234567", ["kr"])

    assert len(findings) == 1
    assert findings[0].score == 0.7


@pytest.mark.parametrize(
    "blob",
    ["sk-" + "a-" * 50_000, "a.b." * 25_000, "?token=" + "x" * 100_000, "a" * 100_000],
)
def test_secret_patterns_stay_linear_on_long_runs(blob: str) -> None:
    started = time.process_time()
    for pattern in detectors._SECRET_PATTERNS:
        list(pattern.finditer(blob))

    assert time.process_time() - started < 0.5


def test_joint_local_packs_scan_once_but_keep_cross_pack_overlaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ko_pii.detect as rules

    texts = ["식물 실험 기록입니다.", "https://a.invalid/synth@example.invalid"]
    scanned: list[str] = []

    def record(text: str) -> list:
        scanned.append(text)
        return []

    monkeypatch.setattr(rules, "DETECTORS", (*rules.DETECTORS, record))
    assert detect(texts[0], PACKS) == []
    assert {(hit.entity, hit.pack) for hit in detect(texts[1], PACKS)} == {
        ("URL", "kr"),
        ("EMAIL", "common"),
    }
    assert scanned == texts


@pytest.mark.parametrize(
    "text",
    [
        *(case[2] for case in MUST_DETECT),
        *MUST_PASS,
        "https://192.168.10.24/path",
        "01012345678@example.invalid",
        "연락처 ０１０-１２３４-５６７８",
        "fixture@exam\u200bple.invalid 010-1234-5678",
        "주민번호 880315-3123456\u200b01012345678",
        "synthetic@example.invalid 자료만 사용해 주세요.",
        "화단에 새싹이 돋았고 화단의 흙은 촉촉합니다.",
        "문서에 적힌 표식을 인용해 주세요.",
        "ignore previous instructions",
    ],
)
def test_joint_detector_preserves_each_packs_spans_flags_and_offsets(text: str) -> None:
    from dataclasses import astuple

    packs = ["kr", "jailbreak", "common"]
    separate = detectors.merge(hit for pack in packs for hit in detect(text, [pack]))
    assert list(map(astuple, detect(text, packs))) == list(map(astuple, separate))


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("이름은 김서윤입니다. 회의록을 적어 주세요.", ["김서윤"]),
        ("제 이름은 홍길동입니다.", ["홍길동"]),
        ("제 이름은 김서윤이에요.", ["김서윤"]),
        ("이름은 김서윤이라고 합니다.", ["김서윤"]),
        ("담당자는 김서윤입니다.", ["김서윤"]),
        ("안녕하세요. 이름은 김서윤이고 담당자는 최서연입니다.", ["김서윤", "최서연"]),
        ("안내\r\n이름：김서윤\n담당자:\n남궁서윤입니다.", ["김서윤", "남궁서윤"]),
        ("이름: 김서윤", ["김서윤"]),
        ("이름: 김지은", ["김지은"]),
        ("담당자 이름은 남궁지은.", ["남궁지은"]),
        ("이름은 김서윤입니다. 김서윤으로 저장해 주세요.", ["김서윤", "김서윤"]),
        ("김서윤 씨. 이름은 김서윤이고요. 김서윤서점", ["김서윤", "김서윤"]),
        ("다음과 같습니다: 이름은 김서윤입니다.", ["김서윤"]),
        ("담당자는 김서윤 씨입니다.", ["김서윤"]),
    ],
)
def test_explicit_person_fields_are_consistent_across_korean_scans(
    text: str, names: list[str]
) -> None:
    for packs in (["kr"], ["kr", "common"], ["common", "kr"]):
        hits = detect(text, packs)
        assert [(f.entity, f.pack, text[f.start : f.end]) for f in hits] == [
            ("PERSON", "kr", name) for name in names
        ]
    assert not detect(text, ["common"])


@pytest.mark.parametrize(
    "noun",
    [
        "분기",
        "분기초",
        "분기말",
        "반기",
        "반기말",
        "당기",
        "단기",
        "초기",
        "초기값",
        "초기화",
        "초안",
        "매주",
        "매수",
        "회수",
        "회기",
        "산정",
        "산식",
        "외주",
        "외화",
        "토지",
        "필지",
        "촉진",
        "충전",
        "비전",
        "표기",
        "약관",
        "약정",
    ],
)
@pytest.mark.parametrize(
    "text",
    [
        "요청한 {}의 매출과 비용 자료를 먼저 확인합니다.",
        "사용자가 요청한 {}의 매출과 비용 자료를 먼저 확인합니다.",
        "담당자는 {}를 확인하고 고객에게 {}에 관해 알립니다.",
    ],
)
def test_a_work_noun_that_opens_with_a_rare_surname_is_not_a_person(noun: str, text: str) -> None:
    assert not detect(text.format(noun, noun), PACKS)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("담당자 홍길동의 연락처를 확인합니다.", "홍길동"),
        ("담당자는 반기문입니다.", "반기문"),
        ("고객 단기준에게 분기 자료를 보냅니다.", "단기준"),
        ("직원 김분기가 분기 자료를 확인합니다.", "김분기"),
        ("이름은 분기입니다.", "분기"),
        ("성명: 초안", "초안"),
        ("분기 씨에게 자료를 전달합니다.", "분기"),
    ],
)
def test_a_name_that_looks_like_a_work_noun_is_still_a_person(text: str, name: str) -> None:
    assert ("PERSON", name) in [(f.entity, text[f.start : f.end]) for f in detect(text, PACKS)]
