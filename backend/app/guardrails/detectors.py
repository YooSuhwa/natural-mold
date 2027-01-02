"""Detector packs: find personal data and secrets in text (guardrail-minimum-plan.md §2).

A pack returns spans only. What happens to a span (block, redact, mask, hash, warn) is decided
by the policy and the middleware, not here.

- ``common``: secrets (the ``marketplace.secret_scan`` patterns) and language-neutral values
  (email, card, IP) from ko-pii.
- ``kr``: the remaining ko-pii labels (RRN, phone, account, address, name, ...) plus an RRN
  pattern without the checksum, because RRNs issued since 2020-10 have a random tail.
- ``jailbreak``: prompt-attack phrases in the user's message (Korean and English).

Presidio is not used: its card and IP recognizers end on ``\\b``, which never matches before a
Korean particle (``4111...로``), and the RRN pattern is the only piece the measurement needed.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Protocol

import ko_pii.detect as ko_rules
from ko_pii.context.name_syllables import syllable_name_score
from ko_pii.core.overlap import resolve_overlaps
from ko_pii.core.types import DetectionResult
from ko_pii.core.unicode_norm import needs_normalization, normalize_unicode
from ko_pii.dictionaries.common_words import is_common_word
from ko_pii.dictionaries.field_labels import FIELD_LABELS_NAME, is_field_label
from ko_pii.dictionaries.surnames import COMPOUND_SURNAMES, surname_prefix_len
from ko_pii.dictionaries.titles import is_title

from app.guardrails.escaped_text import texts_after, texts_in_json, unescaped
from app.guardrails.ordinary_values import (
    LABEL_NAMES,
    SETTING_NAMES,
    Span,
    assigned_spans,
    below_label,
    chosen_by_people,
    describes,
    in_open_quote,
    is_value,
    looks_secret,
    open_list,
    ordinary_signature,
)
from app.guardrails.work_nouns import WORK_NOUNS, is_work_noun, work_noun_spans
from app.marketplace.secret_scan import SECRET_CONTENT_PATTERNS


@dataclass(frozen=True, slots=True)
class Finding:
    entity: str
    start: int
    end: int
    score: float
    pack: str
    possible_non_name: bool = field(default=False, compare=False, repr=False)
    contextual_noun: bool = field(default=False, compare=False, repr=False)
    web_contextual_noun: bool = field(default=False, compare=False, repr=False)
    single_work_term: bool = field(default=False, compare=False, repr=False)
    web_conditional: bool = field(default=False, compare=False, repr=False)
    document_noun: bool = field(default=False, compare=False, repr=False)


_Fields = dict[tuple[str, int], list[Span]]
"""Each key, link and named value found in a text, by where it starts, with its secret parts."""


class DetectorPack(Protocol):
    name: str

    def detect(self, text: str) -> list[Finding]: ...


_SECRET_PATTERNS = tuple(
    re.compile(p.pattern.decode(), (p.flags & re.IGNORECASE) | re.ASCII)
    for p in SECRET_CONTENT_PATTERNS
)
_AWS_KEY = re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])", re.ASCII)
_PROVIDER_KEY = re.compile(
    r"(?<![A-Za-z0-9_-])(?:AIza[A-Za-z0-9_-]{35}|tvly-[A-Za-z0-9-]{24,})(?![A-Za-z0-9_-])", re.ASCII
)
_CUT_OFF_LOGIN = re.compile(r"(?i:[a-z][a-z\d+.-]{0,31})://[^\s:/@]{0,64}:[^\s/@]{256,}\Z")
_SECRET_PATTERNS += (_AWS_KEY, _PROVIDER_KEY, _CUT_OFF_LOGIN)
_SECRET_KEY = re.compile(LABEL_NAMES, re.IGNORECASE)
_SETTING_NAME = re.compile(rf"(?:{SETTING_NAMES})\s*[:=]")
_NO_VALUE = re.compile(r"[ \t]*(?:\"\"|''|[,;}]|\r?\n|[\"']\[비밀값\])")
_AWS_KEY_BELOW = re.compile(
    r"AWS_SECRET_ACCESS_KEY[\"']?[ \t]*[:=][ \t]*\r?\n\s*([A-Za-z0-9/+]{40})(?![A-Za-z0-9/+])",
    re.IGNORECASE,
)
_NAME = rf"(?:{_SECRET_KEY.pattern}|{SETTING_NAMES})"
_FIELD = rf"(?<![\w?&#]){_NAME}"
_CUT_OFF = r"\Z(?<=[^\"'\r\n]{256})"
_BULLET = r"(?:(?:[-\\]++[ \t]++)++(?=[^\s/|]))?"
_VALUE = (
    r"""(?:[ \t]*(?::[ \t]*)?(?=["'][ \t]*:))?+["']?[ \t\xa0]*[:=][ \t\xa0\u3000]*"""
    rf"""{_BULLET}(?:"([^"\r\n]+)(?:"|{_CUT_OFF})|'([^'\r\n]+)(?:'|{_CUT_OFF})|([^\s"',;]"""
)
_ASSIGNMENT = re.compile(rf"{_FIELD}{_VALUE}+))", re.IGNORECASE)
_ASSIGNED = re.compile(rf"{_FIELD}{_VALUE}))", re.IGNORECASE)
_LABEL = re.compile(rf"{_FIELD}[\"']?[ \t]*[:=]", re.IGNORECASE)
_LAST_LABEL = re.compile(rf"{_LABEL.pattern}\s*\Z", re.IGNORECASE)
_QUOTED_LABEL = re.compile(rf"{_FIELD}[ \t]*[:=]\s*([\"'])\s*[,\]}}]", re.IGNORECASE)
_QUOTED_BELOW = re.compile(r"\s*[\"']")
_QUOTED_TWICE = re.compile(r"[ \t]*([\"'])\1(?=[^\s,;)\]}])")
_NEXT_SETTING = re.compile(r"\s*(?:export[ \t]+)?[\w.-]+[ \t]*=(?!=*[ \t]*(?:\r?\n|\Z))")
_NUMBER = re.compile(r"[\s:\[,](-?\d[\d.eE+-]*)[\]}]+\Z")
_OPEN_FIELD = re.compile(
    rf"{_FIELD}[ \t]*(?:[\"'][ \t]*)?"
    r"(?:[:=][^\r\n]*(?:(?:\r?\n[ \t]*){1,2}(?:```[\w-]*[ \t]*\r?\n)?[^\r\n]{0,60})?)?\Z",
    re.IGNORECASE,
)
_VALUE_START = re.compile(
    rf"{_NAME}\s*(?:[\"']\s*)?(?:[:=]|\Z)|api[ _-]?(?:ke?)?\Z|-----BEGIN",
    re.IGNORECASE,
)
_DIGIT = re.compile(r"\d")
_LIKE_NO_WORD = re.compile(
    r"[a-z]\d*[A-Z]|[A-Z]{2}[a-z]{2}|[A-Za-z][!@#$%^&*?][A-Za-z]"
    r"|(?<![A-Za-z\d])[a-z]{4,12}(?!(?:19|20)\d\d(?!\d))\d{4,6}(?![A-Za-z\d])"
)
_ESCAPED_END = re.compile(
    r"""(?<!\\)(?:(?:\\++[nrt])+(?:[-*•|]|\d{1,3}[.)]|(?![A-Za-z\d]))|\\++(?=["']))"""
)
_ESCAPED_SPACE = re.compile(r"\\[nrt]")
_IN_ESCAPE = re.compile(r"(?<=\\)[bfnrtu]")
_BACKSLASH = re.compile(r"\\")
_LINE_BREAK = re.compile(r"\r?\n|\r")
_HALF_ESCAPE = re.compile(r"\\(?:u[\dA-Fa-f]{0,3})?\Z")
_OPEN_PLACEHOLDER = re.compile(r"[?&#]\w+=<[^<>\r\n]{0,80}\Z")
_SPACES = " \t\n\r\f\v"
_SPACED_WORD = re.compile(rf"[^{_SPACES}]+")
_LONGEST_NUMBERS = 128
_LONGEST_LABEL = 64
_LONGEST_NOTE = 300
_LONGEST_NAME = 60
_DEEPEST_JSON = 4
_WORD = "".join(map(chr, (*range(0x21, 0x7F), *range(0xFF10, 0xFF1A))))
_COMMON_LABELS = frozenset({"EMAIL", "CARD", "IP"})
_RRN_PATTERN = re.compile(r"(?<!\d)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])-?[1-4]\d{6}(?!\d)")

_ACCUSATIVE_END = re.compile(r"(?:[가-힣]|\[[가-힣]{1,16}\])[을를][ \t]+\Z")
_USAGE_OBJECT = re.compile(r"(?<!\S)(?:(?:자료|문서|데이터)(?:만|를)|파일(?:만|을))[ \t]+\Z")
_POLITE_REQUEST_END = re.compile(r"[ \t]+주세요(?:[.!?。！？]|[ \t]*(?:\r?\n|\Z))")
PURPOSE_MODIFIERS = frozenset({"연습용", "학습용", "시험용", "예제용"})
_POSSESSIVE_TIME = re.compile(r"[가-힣]의[ \t]+(?:어제|오늘|내일|이번)[ \t]+\Z")
_MATERIAL_QUESTION = re.compile(
    r"[ \t]+(?:(?:날씨|자료|데이터|문제|과제|예제)는|파일은)[ \t]+"
    r"(?:어때요|어떤가요|있나요)[?？.]?[ \t]*\Z"
)
_DOCUMENT_PART = r"(?:표지|속지|목차|차례|삽화)"
_EVENT_SITE = r"[가-힣]{2}(?:정원|공원|회관|극장|공방|서점)"
_DOCUMENT_REQUEST = re.compile(
    rf"(?P<part>{_DOCUMENT_PART})를[ \t]+(?:포함해|포함한|포함해서|넣어|넣은)[ \t]+"
    r"(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|[1-9][0-9]{0,2})[ \t]*(?:장|쪽|페이지)짜리[ \t]+"
    rf"(?:(?P<site>{_EVENT_SITE})[ \t]+"
    r"(?:(?:봄|여름|가을|겨울|새해)맞이|개장|개관|기념|체험|독서)(?:[ \t]+행사)?[ \t]+)?"
    r"(?:(?:발표|안내|교육|홍보)[ \t]*자료를|(?:보고서|제안서)를|안내문을)[ \t]+"
    r"(?:만들어|작성해|제작해)"
)
DOCUMENT_NOUN = re.compile(rf"{_DOCUMENT_PART}|{_EVENT_SITE}")
_DOCUMENT_LOCATION = re.compile(r"(?<!\S)(?:쪽|페이지|문서|보고서|통계표)에[ \t]+적힌[ \t]+\Z")
_EVENT = re.compile(r"(?<!\S)(?:응답|회신|전송|저장|로그인|승인|접수|완료|종료)[ \t]+\Z")
_FOLLOWING_ACTION = re.compile(
    r"에[ \t]+(?:이어서|다시|바로|곧바로)[ \t]+(?:확인|검토|실행|재개)"
    r"(?:할|하는|해|합니다|했습니다|하세요|했어요)(?!\w)"
)
FLOWER_NAMES = frozenset(
    {"장미", "진달래", "철쭉", "튤립", "국화", "수국", "백합", "해바라기", "무궁화"}
)
_FLOWERBED_RECORDS = re.compile(
    r"[ \t]*(?P<plant>[가-힣]{2,4})[ \t]+(?P<bed>화단)의[ \t]+(?:이용|관리)[ \t]+"
    r"(?:기록|내역|현황)을[ \t]+(?:조사해|확인해|분석해|정리해)[ \t]+주세요[.!?。！？]?[ \t]*"
)
_PLANT_GROWTH = re.compile(
    r"에[ \t]+(?:새싹|싹|잎|꽃|꽃잎)이[ \t]+(?:돋았|피었|자랐)(?:고|다|어요|습니다)(?!\w)"
)
_PLANT_OBSERVATION = re.compile(
    r"에서[ \t]+(?:새싹|싹|잎|나뭇잎|꽃|꽃잎)을[ \t]+관찰"
    r"(?:하는|할|해|합니다|했습니다|하세요|했어요)(?!\w)"
)
_SOIL_DESCRIPTION = re.compile(
    r"의[ \t]+(?:흙|토양)(?:은|이)[ \t]+(?:촉촉|건조|단단)(?:하고|합니다|해요|했습니다)(?!\w)"
)
_AGENT_REQUEST = re.compile(
    r"을[ \t]+(?:안내|응대|지원)할[ \t]+(?:에이전트|챗봇|도우미|비서)"
    r"(?:[ \t]+(?:제작|생성)[ \t]+요청을[ \t]+(?:확인|접수)했(?:어요|습니다)"
    r"|[을를][ \t]+만들어[ \t]+주세요)(?:[.!?。！？]|[ \t]*(?:\r?\n|\Z))"
)
_AUDIENCE_EVIDENCE = {
    "방문객": {"pos:name_likelihood(0.05)"},
    "여행객": {"pos:name_likelihood(0.05)"},
    "이용객": {"pos:name_likelihood(0.10)"},
}
_NOUN_EVIDENCE = {
    **_AUDIENCE_EVIDENCE,
    "직후": {"pos:name_final_syllable", "pos:name_likelihood(0.10)"},
    "화단": {"threshold:strict_short", "pos:name_likelihood(0.10)"},
    "정원": {"pos:name_final_syllable", "pos:name_likelihood(0.20)"},
}
_MARKER_REQUEST = re.compile(r"을[ \t]+(?:정확히[ \t]+)?(?:인용해|비교해)")
_MARKER_EVIDENCE = frozenset(
    {
        "origin:korean",
        "pos:surname(표)",
        "pos:particle(을)",
        "pos:name_final_syllable",
        "pos:name_likelihood(0.20)",
    }
)
_WEAK_USAGE_EVIDENCE = frozenset(
    {
        "origin:korean",
        "pos:surname(사)",
        "pos:deterministic_pii_nearby",
        "pos:name_likelihood(0.10)",
    }
)
WORK_TERMS = frozenset({"감시하", "추적하", "분석하", "공급망"})
_PERSON_CUES = FIELD_LABELS_NAME | {
    "담당자",
    "직원",
    "본인",
    "회원",
    "고객",
    "사람",
    "연락",
    "개인",
    "인물",
}
_MONITOR_ADVERB = re.compile(
    r"(?:\A|[.!?。！？])[ \t]*(?:계속|지속적으로|실시간으로|주기적으로)[ \t]+\Z"
)
_UNSUPPORTED_FEATURE = re.compile(
    r"는[ \t]+기능(?:은|을)[ \t]+(?:지원|제공)하지[ \t]+"
    r"않(?:아요|습니다|아[ \t]+(?:설정|등록|실행|예약)하지[ \t]+않(?:았어요|았습니다))"
    r"(?:[.!?。！？]|[ \t]*(?:\r?\n|\Z))"
)
_SUPPLY_STAGE = re.compile(
    r"(?:\A|[.!?。！？])[ \t]*"
    r"(?:(?:[가-힣]{1,3}(?:산물|제품|부품|자재)|식물|식품|반도체|의약품)[ \t]+)?"
    r"(?:유통|생산|물류|제조|조달)[ \t]+\Z"
)
_SUPPLY_RESEARCH = re.compile(r"을[ \t]+(?:심층[ \t]+)?(?:조사해|분석해)")
_CONDITION_OBJECT = re.compile(
    r"(?<!\S)(?:(?:기간|조건|대상|기한|옵션)을|(?:범위|날짜|시간대|한도)를)[ \t]+\Z"
)
_CONDITION_VERB = re.compile(r"(?:지정|설정|선택|변경|입력)했")
_PARAMETER = r"[a-z][a-z0-9_]{0,63}"
_CONDITION_INSTRUCTION = re.compile(
    rf"을[ \t]+때만[ \t]+(?:(?:{_PARAMETER}[와과][ \t]+)?{_PARAMETER}[을를][ \t]+)?"
    r"(?:사용|전달|적용|조회|입력)하세요(?:[.!?。！？]|[ \t]*(?:\r?\n|\Z))"
)
_HONORIFIC_STEM = re.compile(r"[가-힣]?[아어여와워해줘봐]드리")
_ATTRIBUTIVE_NOUN = re.compile(
    r"는[ \t]+(?:[A-Za-z가-힣]{1,16}[ \t]+){0,2}[가-힣]{1,16}(?:예요|이에요|입니다|이다)(?!\w)"
)


def _purpose_modifier(text: str, result: DetectionResult) -> bool:
    if result.label != "PERSON" or result.text not in PURPOSE_MODIFIERS:
        return False
    return bool(
        result.confidence <= 0.5
        and set(result.evidence)
        == {
            "origin:korean",
            f"pos:surname({result.text[0]})",
            "pos:name_final_syllable",
            "pos:name_likelihood(0.10)",
            "pos:co_occurrence_in_sentence",
        }
        and _POSSESSIVE_TIME.search(text, max(0, result.start - 32), result.start)
        and _MATERIAL_QUESTION.match(text, result.end)
        and text.count(result.text) == 1
    )


def _document_marker(text: str, result: DetectionResult) -> bool:
    if (
        result.label != "PERSON"
        or result.text != "표식"
        or set(result.evidence) != _MARKER_EVIDENCE
    ):
        return False
    request = _MARKER_REQUEST.match(text, result.end)
    return bool(
        request
        and _POLITE_REQUEST_END.match(text, request.end())
        and _DOCUMENT_LOCATION.search(text, max(0, result.start - 32), result.start)
    )


def _document_request(text: str, results: Sequence[DetectionResult]) -> bool:
    if not 1 <= len(results) <= 2 or any(r.label != "PERSON" for r in results):
        return False
    part = results[0]
    request = _DOCUMENT_REQUEST.match(text, part.start)
    if not request or not _POLITE_REQUEST_END.match(text, request.end()):
        return False
    prefix = text[: part.start].rstrip()
    if (prefix and prefix[-1] not in ".!?。！？") or any(
        label in text for label in FIELD_LABELS_NAME
    ):
        return False
    for group, hit in zip(("part", "site"), results, strict=False):
        if (
            (hit.start, hit.end) != request.span(group)
            or request[group] != hit.text
            or text.count(hit.text) != 1
        ):
            return False
        expected = {
            "origin:korean",
            f"pos:surname({hit.text[0]})",
            "pos:name_final_syllable",
        }
        if group == "part":
            expected.update({"pos:particle(를)", "pos:name_likelihood(0.20)"})
        else:
            expected.update({"pos:co_occurrence_in_sentence", "pos:name_likelihood(0.10)"})
        if set(hit.evidence) != expected or hit.confidence > (0.8 if group == "part" else 0.5):
            return False
    return True


_COUNTED_OUTPUT = re.compile(
    r"(?<!\S)(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|[1-9][0-9]?)[ \t]+"
    r"(?P<unit>단어|문장|문단|단락|구절|줄)(?P<particle>만|을|를|(?:으?로)만?)[ \t]+"
    r"(?P<verb>적어|써|답해|답변해|말해|요약해|작성해|출력해|정리해|기록해|반환해|표시해|남겨)"
    r"[ \t]*(?:줘|주세요)(?=[.!?。！？]|[ \t]*(?:\r?\n|\Z))"
)
_AGENDA_REQUEST = re.compile(
    r"(?<!\S)(?:회의[ \t]+)?(?:안건|회의록)(?:만|을)[ \t]+(?P<verb>정리해)"
    r"[ \t]*(?:줘|주세요)(?=[.!?。！？]|[ \t]*(?:\r?\n|\Z))"
)
_OUTPUT_NAME_CUES = tuple(
    _PERSON_CUES | {"성 명", "실명", "작성자", "사용자", "받는 분", "저는", "나는"}
)


def _follows_name_field(text: str, start: int) -> bool:
    while start and (text[start - 1].isspace() or text[start - 1] in ":：="):
        start -= 1
    if text.endswith(_OUTPUT_NAME_CUES, 0, start):
        return True
    return (
        start > 0
        and text[start - 1] in "은는이가을를"
        and text.endswith(_OUTPUT_NAME_CUES, 0, start - 1)
    )


def _weak_output_signal(hit: DetectionResult, term: str, particle: str | None) -> bool:
    expected = {"origin:korean", f"pos:surname({term[0]})"}
    nearby = "pos:deterministic_pii_nearby" in hit.evidence
    if nearby:
        expected.add("pos:deterministic_pii_nearby")
    if particle:
        if hit.text != term or particle not in {"만", "을", "를"} or hit.confidence > 0.8:
            return False
        expected.update({"threshold:strict_short", f"pos:particle({particle})"})
        if "pos:co_occurrence_in_sentence" in hit.evidence:
            expected.add("pos:co_occurrence_in_sentence")
        elif not nearby and term != "문단":
            return False
    else:
        if not nearby or hit.confidence > 0.65 or hit.text not in (term, term + "줘"):
            return False
        if term not in {"정리해", "기록해", "반환해", "표시해", "남겨"}:
            return False
        if hit.text == "남겨":
            expected.update({"threshold:strict_short", "pos:co_occurrence_in_sentence"})
    likelihood = "0.10" if hit.text in {"문단", "반환해"} else "0.05"
    expected.add(f"pos:name_likelihood({likelihood})")
    return set(hit.evidence) == expected


def _web_request_spans(text: str, results: Sequence[DetectionResult]) -> set[tuple[int, int]]:
    if not results or ("줘" not in text and "주세요" not in text):
        return set()
    people = {r.start: r for r in results if r.label == "PERSON"}
    if not people:
        return set()
    spans: set[tuple[int, int]] = set()
    checked: set[str] = set()
    if text.count("정리해") == 1 and (agenda := _AGENDA_REQUEST.search(text)):
        hit = people.get(agenda.start("verb"))
        if (
            hit
            and not _follows_name_field(text, agenda.start())
            and hit.text == text[hit.start : hit.end]
            and _weak_output_signal(hit, agenda["verb"], None)
        ):
            spans.add((hit.start, hit.end))
    for request in _COUNTED_OUTPUT.finditer(text):
        if _follows_name_field(text, request.start()):
            continue
        unit, particle = request["unit"], request["particle"]
        object_marker = "를" if unit == "단어" else "을"
        form = "로" if unit in {"단어", "줄"} else "으로"
        if particle not in ("만", object_marker, form, form + "만"):
            continue
        for part in ("unit", "verb"):
            hit = people.get(request.start(part))
            term = request[part]
            if not hit or term in checked or hit.text != text[hit.start : hit.end]:
                continue
            checked.add(term)
            if text.count(term) == 1 and _weak_output_signal(
                hit, term, particle if part == "unit" else None
            ):
                spans.add((hit.start, hit.end))
    return spans


def _web_noun_spans(text: str, results: Sequence[DetectionResult]) -> set[tuple[int, int]]:
    mentions: dict[str, list[DetectionResult]] = {}
    for result in results:
        if result.label == "PERSON" and result.text in _NOUN_EVIDENCE:
            mentions.setdefault(result.text, []).append(result)
    if not mentions or any(label in text for label in FIELD_LABELS_NAME):
        return set()
    spans: set[tuple[int, int]] = set()
    for noun, matches in mentions.items():
        if (
            len(matches) > 2
            or text.count(noun) != len(matches)
            or any(
                text[m.start : m.end] != noun or (m.start and not text[m.start - 1].isspace())
                for m in matches
            )
        ):
            continue
        first = matches[0]
        base = {"origin:korean", f"pos:surname({noun[0]})", *_NOUN_EVIDENCE[noun]}
        if noun == "직후":
            if (
                len(matches) != 1
                or not _EVENT.search(text, max(0, first.start - 32), first.start)
                or not _FOLLOWING_ACTION.match(text, first.end)
            ):
                continue
            particle = "에"
        elif noun in _AUDIENCE_EVIDENCE:
            if (
                len(matches) != 1
                or first.confidence > 0.6
                or not _AGENT_REQUEST.match(text, first.end)
            ):
                continue
            prefix = text[: first.start].rstrip()
            if prefix and prefix[-1] not in ".!?。！？":
                continue
            particle = "을"
        elif (
            noun == "화단" and len(results) == 1 and (request := _FLOWERBED_RECORDS.fullmatch(text))
        ):
            if (
                first.confidence > 0.6
                or request["plant"] not in FLOWER_NAMES
                or request.span("bed") != (first.start, first.end)
            ):
                continue
            particle = "의"
        elif _PLANT_GROWTH.match(text, first.end):
            particle = "에"
        elif _PLANT_OBSERVATION.match(text, first.end):
            particle = "에서"
        else:
            continue
        if set(first.evidence) != base | {f"pos:particle({particle})"}:
            continue
        if len(matches) == 2:
            second = matches[1]
            if not _SOIL_DESCRIPTION.match(text, second.end) or set(second.evidence) != base | {
                "pos:particle(의)",
                "pos:name_dict_boost(0.40)",
            }:
                continue
        spans.update((match.start, match.end) for match in matches)
    return spans


def _work_term(text: str, result: DetectionResult) -> bool:
    term = result.text
    if result.label != "PERSON" or term not in WORK_TERMS:
        return False
    supply = term == "공급망"
    particle = "을" if supply else "는"
    likelihood = "0.10" if term == "분석하" else "0.05"
    if (
        text[result.start : result.end] != term
        or result.confidence > (0.6 if term == "분석하" else 0.55)
        or set(result.evidence)
        != {
            "origin:korean",
            f"pos:surname({term[0]})",
            f"pos:particle({particle})",
            f"pos:name_likelihood({likelihood})",
        }
        or text.count(term) != 1
        or any(label in text for label in _PERSON_CUES)
    ):
        return False
    left = max(0, result.start - 32)
    if supply:
        request = _SUPPLY_RESEARCH.match(text, result.end)
        return bool(
            request
            and _SUPPLY_STAGE.search(text, left, result.start)
            and _POLITE_REQUEST_END.match(text, request.end())
        )
    return bool(
        _MONITOR_ADVERB.search(text, left, result.start)
        and _UNSUPPORTED_FEATURE.match(text, result.end)
    )


def _web_conditional(text: str, result: DetectionResult) -> bool:
    return bool(
        result.label == "PERSON"
        and _CONDITION_VERB.fullmatch(text, result.start, result.end)
        and text[result.start : result.end] == result.text
        and result.confidence <= 0.6
        and set(result.evidence)
        == {
            "origin:korean",
            f"pos:surname({result.text[0]})",
            "pos:particle(을)",
            "pos:name_likelihood(0.10)",
        }
        and _CONDITION_OBJECT.search(text, max(0, result.start - 32), result.start)
        and _CONDITION_INSTRUCTION.match(text, result.end)
    )


def _possible_non_name(text: str, result: DetectionResult) -> bool:
    if result.label == "PERSON" and result.text == "사용해":
        return bool(
            set(result.evidence) == _WEAK_USAGE_EVIDENCE
            and _USAGE_OBJECT.search(text, max(0, result.start - 32), result.start)
            and _POLITE_REQUEST_END.match(text, result.end)
        )
    if (
        result.label == "PERSON"
        and result.text == "도구"
        and "pos:particle(를)" in result.evidence
        and not any("field_label" in item for item in result.evidence)
        and re.match(r"를[ \t]+(?:실행|사용|호출)", text[result.end :])
    ):
        return True
    if result.label != "PERSON" or not _HONORIFIC_STEM.fullmatch(text, result.start, result.end):
        return False
    evidence = result.evidence
    return bool(
        "pos:particle(는)" in evidence
        and all(
            signal in {"pos:particle(는)", "origin:korean", "pos:deterministic_pii_nearby"}
            or signal.startswith(("pos:surname(", "pos:name_likelihood("))
            for signal in evidence
        )
        and _ACCUSATIVE_END.search(text, max(0, result.start - 32), result.start)
        and _ATTRIBUTIVE_NOUN.match(text, result.end)
    )


COMMON_SURNAMES = frozenset("김이박최정강조윤장임한오서신권황안송전홍") | COMPOUND_SURNAMES
_NAME_COPULA = (
    r"(?:입니다|이에요|예요|이야|이?라고(?:합니다|해요)?|이요"
    r"|이고요?|이며|이었(?:습니다|어요)|이십니다)"
)
_NAME_PARTICLE = r"(?:으로|에게|께서|[은는이가을를로의와과])"
_NAME_FIELD = re.compile(
    r"(?m)(?:(?:^|[.!?,;:：。！？、•]|(?<!\w)(?:제|저의|내|나의|본인(?:의)?|안녕하세요"
    r"|(?:담당자|신청자|작성자|사용자|고객|그분|그녀|그)(?:의)?))[ \t]*이름(?:은|이|[ \t]*[:：])"
    r"|(?<!\w)(?:(?:성명|성함|담당자)(?:은|는|이|가|[ \t]*[:：])|(?:성명|성함)(?=[ \t])"
    r"|(?P<role>담당자)(?=[ \t])(?![ \t]+(?:이름|성명|성함)(?:은|이)?(?!\w))))"
    r"\s*[\"'‘“]?(?P<name>[가-힣]{2,4}?)(?P<title>[ \t]*(?:님|씨))?"
    rf"(?:(?:[ \t]*{_NAME_COPULA}|(?P<particle>{_NAME_PARTICLE}))(?!\w)"
    r"|(?=[ \t]*(?:[^\w\s]|$|\r)))"
)
_NAME_TOKEN = re.compile(r"(?<!\w)[가-힣]{3,14}(?!\w)")
_NAME_TAIL = re.compile(rf"(?:님|씨)?(?:{_NAME_COPULA}|{_NAME_PARTICLE})?")


def _ambiguous_assignee(match: re.Match[str]) -> bool:
    name = match["name"]
    if not match["role"] or match["title"] or len(name) != 2 or name[0] in COMMON_SURNAMES:
        return False
    particle = match["particle"]
    if particle in ("은", "이", "가"):
        has_final = (ord(name[-1]) - ord("가")) % 28 != 0
        return has_final == (particle != "가")
    if not particle:
        return syllable_name_score(name[-1]) < 1.0
    return particle not in ("에게", "께서")


def _named_people(text: str) -> Iterable[Finding]:
    if not any(label in text for label in ("이름", "성명", "성함", "담당자")):
        return
    declared: set[str] = set()
    ambiguous: list[tuple[str, int]] = []
    confirmed: set[str] = set()
    for match in _NAME_FIELD.finditer(text):
        name = match["name"]
        prefix = surname_prefix_len(name)
        if not prefix or not 1 <= len(name) - prefix <= 2:
            continue
        if (
            name in WORK_NOUNS
            and match["particle"]
            and is_work_noun(text, match.start("name"), match.end("name"))
        ):
            continue
        if _ambiguous_assignee(match):
            ambiguous.append((name, match.start("name")))
            continue
        end = match.end("name")
        if (
            match["particle"] in ("은", "이", "가")
            and match.start("particle") == end
            and len(name) == prefix + 1
            and not is_common_word(name)
        ):
            name += match["particle"]
            end += 1
        if (
            not is_common_word(name)
            and not is_title(name)
            and not is_field_label(name)
            and not name.endswith("팀")
            and not _VERB_TAIL.fullmatch(name)
        ):
            yield Finding("PERSON", match.start("name"), end, 1.0, "kr")
            if len(name) == prefix + 2:
                declared.add(name)
            elif len(name) == 2:
                confirmed.add(name)
    for name, start in ambiguous:
        if name in confirmed:
            yield Finding("PERSON", start, start + len(name), 1.0, "kr")
    if declared:
        for token in _NAME_TOKEN.finditer(text):
            word = token[0]
            for size in (4, 3):
                if (
                    len(word) >= size
                    and word[:size] in declared
                    and _NAME_TAIL.fullmatch(word[size:])
                ):
                    yield Finding("PERSON", token.start(), token.start() + size, 1.0, "kr")
                    break


_VERB_TAIL = re.compile(r"[가-힣]+(?:해줘|하고|하며|하면|해서|해요|하자)")
_HASH_TOKEN = re.compile(r"(?<![0-9A-Za-z_-])(?:[0-9a-f]{40}|[0-9a-f]{64})(?![0-9A-Za-z_-])")
_OTHER_SURNAMES = frozenset("양허유남심노하곽성차주우구민류나지채엄원천방현함변염추도소")
_REVIEWED_WORDS = (
    WORK_TERMS
    | FLOWER_NAMES
    | PURPOSE_MODIFIERS
    | _NOUN_EVIDENCE.keys()
    | {"표식", "단어", "문장", "문단", "단락", "구절"}
)
_LOW_NAME_LIKELIHOOD = "pos:name_likelihood(0.05)"


def _weak_name(result: DetectionResult) -> bool:
    """A word that only resembles a name. A field label or an adjacent title keeps it."""
    if (
        result.label != "PERSON"
        or result.text in _REVIEWED_WORDS
        or DOCUMENT_NOUN.fullmatch(result.text)
    ):
        return False
    name = result.text
    if _VERB_TAIL.fullmatch(name):
        return True
    if any(e.startswith("pos:field_label") for e in result.evidence):
        return False
    if name[0] in COMMON_SURNAMES | _OTHER_SURNAMES or name[:2] in COMPOUND_SURNAMES:
        return len(name) == 4 and name[:2] not in COMPOUND_SURNAMES
    titled = any(e.startswith("pos:title") for e in result.evidence)
    return _LOW_NAME_LIKELIHOOD in result.evidence or (len(name) == 2 and not titled)


def _without_hash_digits(text: str, findings: list[Finding]) -> list[Finding]:
    """Digits inside a full lowercase Git or SHA-256 hash are not a number someone wrote."""
    spans = [m.span() for m in _HASH_TOKEN.finditer(text) if not m[0].isdigit()]
    if not spans:
        return findings
    return [
        f
        for f in findings
        if f.entity == "SECRET" or not any(a <= f.start and f.end <= b for a, b in spans)
    ]


_LINE_NUMBER = re.compile(
    r"^[ \t]*(?!\d{6}(?:  |\t)\d{7}(?!\d)|\d{4}(?:  \d{4}){3}(?!\d))"
    r"(?P<shown>(?P<line>[1-9]\d{0,6})(?P<rest>\.\d+)?)(?:  |\t)",
    re.MULTILINE,
)
_READ_LINES = re.compile(
    r"^@@ lines (?P<shown>(?P<first>[1-9]\d{0,6})-(?P<last>\d{1,7}))(?: of (?P<total>\d{1,7}))?"
    r"(?: \| [^\n]*)? @@$",
    re.MULTILINE,
)
_UNIT_VALUES = frozenset({"AGE", "HEIGHT", "WEIGHT"})
_UNIT_ENDS = re.compile(
    r"(?:입니|이다|이고|이며|이라|이었|였|인데|쯤|짜리)|"
    r"(?:은|는|이|가|을|를|의|에|에서|부터|까지|와|과|도|만|인|으로|(?<!세)로"
    r"|정도|이상|이하|미만|초과)?(?![가-힣A-Za-z0-9])"
)


def _without_line_numbers(text: str) -> tuple[str, set[int]]:
    """``text`` with spaces for the line numbers of a file, and where other lines that begin with a
    number do.

    The numbers go up by one from a line to the next, though JSON of one line has no next, or
    ``read_file`` tells them above the lines: ``@@ lines 101-200 of 640 @@``. The two halves of a
    resident registration number are at least 8,769 apart, more lines than one call reads.
    """
    rows = [*_LINE_NUMBER.finditer(text)]
    counted = {at for at, row in enumerate(rows) if text.startswith(("{", "["), row.end())}
    for at, (row, below) in enumerate(pairwise(rows)):
        step = 0 if below["rest"] else 1
        if (
            int(below["line"]) - int(row["line"]) == step
            and text.find("\n", row.end()) + 1 == below.start()
        ):
            counted |= {at, at + 1}
    letters = list(text)
    numbers = [rows[at].span("shown") for at in counted]
    for header in _READ_LINES.finditer(text):
        first, last = int(header["first"]), int(header["last"])
        if first <= last <= int(header["total"] or last) and last - first < 8_000:
            numbers.append(header.span("shown"))
    for start, end in numbers:
        letters[start:end] = " " * (end - start)
    alone = {row.start("shown") for at, row in enumerate(rows) if at not in counted}
    return "".join(letters), alone


def _ko_pii(text: str, pack: str, results: Sequence[DetectionResult]) -> list[Finding]:
    weak_names = pack == "kr" and not any(cue in text for cue in _OUTPUT_NAME_CUES)
    document = pack == "kr" and _document_request(text, results)
    web_nouns = (
        _web_noun_spans(text, results) | _web_request_spans(text, results)
        if pack == "kr"
        else set()
    )
    work_nouns = work_noun_spans(text, results)
    findings = [
        Finding(
            d.label,
            d.start,
            d.end,
            float(d.confidence),
            pack,
            possible_non_name=_possible_non_name(text, d) or (d.start, d.end) in work_nouns,
            contextual_noun=_document_marker(text, d) or _purpose_modifier(text, d),
            single_work_term=pack == "kr" and len(results) == 1 and _work_term(text, d),
            web_conditional=pack == "kr" and _web_conditional(text, d),
            document_noun=document,
            web_contextual_noun=d.label == "PERSON"
            and ((d.start, d.end) in web_nouns or (weak_names and _weak_name(d))),
        )
        for d in results
        if d.text == "도구" or d.label != "PERSON" or (d.start, d.end) not in work_nouns
    ]
    if pack != "kr":
        return findings
    explicit = {hit.start: hit for hit in _named_people(text)}
    if not explicit:
        return findings
    return list(explicit.values()) + [
        hit
        for hit in findings
        if hit.entity != "PERSON" or hit.start not in explicit or hit.end > explicit[hit.start].end
    ]


def secret_field(key: object) -> bool:
    return isinstance(key, str) and _SECRET_KEY.fullmatch(key) is not None


def secret_argument(path: tuple[object, ...], text: str) -> bool:
    """Field names belong to one call, not the cache of detections for the text itself."""
    return bool(text) and any(secret_field(key) for key in path) and not describes(text)


def argument_findings(path: tuple[object, ...], text: str, found: list[Finding]) -> list[Finding]:
    if secret_argument(path, text):
        return [*found, Finding("SECRET", 0, len(text), 1.0, "common")]
    return found


def names_secret(text: str) -> bool:
    """Whether a text holds the label of a password or a key, which may come later on."""
    return any(_LABEL.search(reading) for reading, _ in _readings(text))


def end_of_stream(text: str, longest: int) -> tuple[str, bool]:
    """The last ``longest`` characters shown, and whether a value of a label in them may follow.

    One may on the line of the label and in the list below it. The lines that such a list is read
    with are kept, however long it is.
    """
    since = max(0, len(text) - longest)
    readings = [*_readings(text)]
    for reading, places in readings:
        kept = _open_list(reading)
        if kept is None:
            continue
        cut = reading.find("\n", max(kept[-1][1], bisect_left(places, since)))
        if places[kept[0][0]] < since and cut >= 0:
            lines = [readings[0][0][places[start] : places[end]] for start, end in kept]
            return "".join((*lines, text[places[cut] :])), True
        return text[since:], True
    return text[since:], names_secret(text[text.rfind("\n") + 1 :])


def _open_list(text: str) -> list[Span] | None:
    """What to read the list below the last label on with, if it goes on.

    That begins with the line above the label, which tells whether they are both in a form. The
    name of a setting may be an item of that list: ``- AWS_SECRET_ACCESS_KEY: …``.
    """
    labels = [*_LABEL.finditer(text)]
    named = [label for label in labels if _SECRET_KEY.match(label[0])]
    for label in dict.fromkeys((*named[-1:], *labels[-1:])):
        if lines := open_list(text, label.end(), label[0]):
            break
    else:
        return None
    line = text.rfind("\n", max(0, label.start() - _LONGEST_NOTE), label.start()) + 1
    above = text.rfind("\n", max(0, line - _LONGEST_NOTE), max(0, line - 1)) + 1
    return [(above, lines[0][1]), *lines[1:]]


def outside_label(text: str, cut: int) -> int:
    """``cut``, or the start of the label that it would part from its colon: ``API 키`` ``: …``."""
    for reading, places in _readings(text):
        at = bisect_left(places, cut)
        for label in _LABEL.finditer(reading, max(0, at - _LONGEST_LABEL), at + _LONGEST_LABEL):
            if label.start() < at < label.end():
                cut = min(cut, places[label.start()])
    return cut


def last_word_start(text: str) -> int:
    """A word is a run of the characters that keys and addresses are made of."""
    return len(text.rstrip(_WORD))


def _readings(text: str) -> Iterator[tuple[str, Sequence[int]]]:
    """A stream without line numbers and with each layer of escapes read, as ``_judged`` looks at
    it, and where each character stood in the first."""
    text, _ = _without_line_numbers(text)
    places: Sequence[int] = range(len(text) + 1)
    yield text, places
    for _ in range(_DEEPEST_JSON):
        if "\\" not in text:
            return
        text, before = unescaped(_HALF_ESCAPE.sub("", text))
        places = [places[index] for index in before]
        yield text, places


def open_end(text: str, longest: int) -> int | None:
    """Where the word starts that a stream stops in, or the field that word may be the value of:
    ``password: Sec`` of ``SecretStr``. None when the word is too long to wait for its end.

    A field that began more than ``longest`` before the word has shown enough to be judged. A line
    that has just begun has not: ``- web02:`` may be the name of the value that comes next.
    """
    readings = [(reading, places, last_word_start(reading)) for reading, places in _readings(text)]
    words = [places[word] for reading, places, word in readings if len(reading) - word <= longest]
    if not words:
        return None
    start = min(words)
    for reading, places, _ in readings:
        end = bisect_left(places, min(words))
        if begun := reading.rfind("\n", max(0, end - _LONGEST_NAME), end) + 1:
            start, end = min(start, places[begun]), begun
        for pattern in (_OPEN_FIELD, _OPEN_PLACEHOLDER):
            if opened := pattern.search(reading, max(0, end - longest), end):
                start = min(start, places[opened.start()])
    return start


def settled_end(text: str) -> int:
    """How much of a stream no later text can turn into a key or a card number.

    An unfinished word, a named field, a run of numbers and a placeholder that is still open are
    left for later: ``4111 1111`` and ``?key=<YOUR``.
    """
    named = (
        places[value.start()]
        for reading, places in _readings(text)
        if (value := _VALUE_START.search(reading))
    )
    end = min(named, default=len(text))
    end = max(text.rfind(space, 0, end) for space in _SPACES) + 1
    floor = max(0, end - _LONGEST_NUMBERS)
    for word in reversed(list(_SPACED_WORD.finditer(text, floor, end))):
        if any(char.isnumeric() for char in word[0]):
            end = word.start()
        elif any(char.isalpha() for char in word[0]):
            break
    else:
        end = 0 if floor else end
    if opened := _OPEN_PLACEHOLDER.search(text, 0, end):
        end = max(text.rfind(space, 0, opened.start()) for space in _SPACES) + 1
    return end


def _matches(
    pattern: re.Pattern[str], text: str, after: Callable[[int], int]
) -> Iterator[re.Match[str]]:
    found = pattern.search(text)
    while found:
        beyond = after(found.start())
        if not beyond:
            yield found
        found = pattern.search(text, beyond or found.end())


def _beside(text: str, start: int, end: int, label: str) -> _Fields:
    """The label in ``{"label": "비밀번호:", "value": …}`` has its value beside it."""
    fields: _Fields = {}
    for at, stop, quote in texts_after(text, start, end):
        word, places = unescaped(text[at:stop])
        if quote is None or quote == "\n":
            shown, given = word.strip(), chosen_by_people(label)
            if (
                is_value(shown, given=given)
                if quote
                else looks_secret(shown, given=given and shown.isalnum())
            ):
                fields["value beside", at] = [(at, stop)]
            continue
        line = f"{label.strip()} {quote}{word}{quote}"
        begin = len(line) - len(word) - len(quote)
        given = _ASSIGNMENT.match(line)
        spans = [(a, b) for a, b in assigned_spans(line, given) if b > begin] if given else []
        if quote and spans:
            spans = [(begin, begin + len(word))]
        fields["value beside", at] = [
            (at + places[max(a - begin, 0)], at + places[b - begin]) for a, b in spans
        ]
    return fields


def _fields(text: str, after: Callable[[int], int] = lambda _: 0) -> _Fields:
    """``after`` a place in a text to be judged on its own is where that text ends, else 0."""
    fields: _Fields = {}
    for pattern in _SECRET_PATTERNS:
        for match in _matches(pattern, text, after):
            fields[pattern.pattern, match.start()] = [] if _harmless(match) else [match.span()]
    for match in _matches(_ASSIGNMENT, text, after):
        fields["value", match.start()] = assigned_spans(text, match)
    for match in _matches(_AWS_KEY_BELOW, text, after):
        fields["value below", match.start()] = [match.span(1)]
    for match in _matches(_LABEL, text, after):
        at, end, label, explained = match.start(), match.end(), match[0], None
        if ("value", at) not in fields and not _QUOTED_TWICE.match(text, end):
            fields["value", at] = in_open_quote(text, end, label)
        if label.endswith("=") and not _QUOTED_BELOW.match(text, end):
            if _NEXT_SETTING.match(text, end):
                continue
            explained = True
        if spans := below_label(text, end, label, explained=explained):
            fields["value below", at] = spans
    for match in _matches(_QUOTED_LABEL, text, after):
        at, end = match.start(), match.start(1)
        start = text.rfind(text[end], max(0, at - _LONGEST_NOTE), at) + 1
        fields |= _beside(text, start, end, text[at:end])
    return fields


def _placed(fields: _Fields, places: Sequence[int], start: int = 0) -> _Fields:
    return {
        (kind, start + places[at]): [(start + places[a], start + places[b]) for a, b in spans]
        for (kind, at), spans in fields.items()
    }


def _escaped_lines(text: str, hidden: Sequence[Span]) -> Callable[[int], bool]:
    """Whether the line of a place has a backslash outside what is hidden."""
    starts = [0, *(found.end() for found in _LINE_BREAK.finditer(text))]
    lines = {
        bisect_right(starts, found.start())
        for (_, start), (stop, _) in pairwise([(0, 0), *hidden, (len(text), 0)])
        for found in _BACKSLASH.finditer(text, start, stop)
    }
    return lambda at: bisect_right(starts, at) in lines


def _made_by_escapes(text: str, label: int, span: Span, read: Sequence[Span]) -> bool:
    """Whether a value is one only for want of the line breaks that its escapes stand for.

    ``read`` are the values once the escapes are read. What comes before the last of them was read
    too, and is none unless it is random or spelled like no word. After it a digit will do. A value
    on a line below its ``label`` wants for no such break.
    """
    start, end = span
    index = bisect_left(read, (end, 0))
    if index and read[index - 1][1] > start:
        begin, stop = read[index - 1]
        if _IN_ESCAPE.match(text, start):
            start += 1
        if escape := _ESCAPED_END.match(text, stop):
            stop = escape.end()
        return begin <= start and end <= stop
    if text.find("\n", label, start) >= 0:
        return False
    last = index == len(read)
    return not any(
        looks_secret(word, given=False)
        or _LIKE_NO_WORD.search(word)
        or (last and _DIGIT.search(word))
        for word in _ESCAPED_END.split(text[start:end])
    )


def _judged(text: str, depth: int = _DEEPEST_JSON) -> _Fields:
    """Judge what a text says, not how it is escaped.

    Text with escapes that is not JSON, like JSON cut short or a password with a backslash, is
    judged both ways: a field that holds no secret once unescaped is harmless, any other is
    hidden in full. Nothing starts inside an escape, as ``npostgres://`` would after ``\\n``. A
    backslash that only a secret has on its line is no escape. The words and the ``\\n-`` that would
    be hidden only for want of a line break stay.
    """
    if not depth:
        return _fields(text)
    strings = texts_in_json(text)
    if strings is not None:
        return _judged_json(text, strings, depth)
    judged = _fields(text)
    if "\\" not in text or (read := unescaped(text))[0] == text:
        return judged
    loose, places = read
    judged = {
        (kind, at): spans for (kind, at), spans in judged.items() if not _IN_ESCAPE.match(text, at)
    }
    escaped = _escaped_lines(text, _merged(judged))
    for found, spans in _placed(_judged(loose, depth - 1), places).items():
        whole = judged.get(found, [])
        kept = any(
            looks_secret(text[a:b], given=False)
            and not (escaped(a) or _ESCAPED_SPACE.match(text, a))
            for a, b in whole
        )
        if spans:
            read = sorted(spans)
            whole = [span for span in whole if not _made_by_escapes(text, found[1], span, read)]
        judged[found] = [*whole, *spans] if spans or kept else []
    return judged


def _judged_json(text: str, strings: Sequence[Span], depth: int) -> _Fields:
    """A string in JSON is a text of its own, and the JSON around it tells what it is the value
    of."""
    outline, places = unescaped(text, one_line=True)
    starts = [start for start, _ in strings]

    def after(at: int) -> int:
        index = bisect_right(starts, places[at])
        end = strings[index - 1][1] if index else 0
        return bisect_left(places, end) if places[at] < end else 0

    judged = _placed(_fields(outline, after), places)
    for found, spans in judged.items():
        judged[found] = [
            number.span(1) if (number := _NUMBER.match(text, start - 1, end)) else (start, end)
            for start, end in spans
        ]
    for start, end in strings:
        content, inside = unescaped(text[start:end])
        judged |= _placed(_judged(content, depth - 1), inside, start)
        if label := _LAST_LABEL.search(content):
            judged |= _beside(text, start, end, label[0])
    return judged


def _merged(fields: _Fields) -> list[Span]:
    merged: list[Span] = []
    for start, end in sorted(span for spans in fields.values() for span in spans):
        if merged and start < merged[-1][1]:
            merged[-1] = merged[-1][0], max(merged[-1][1], end)
        else:
            merged.append((start, end))
    return merged


def _with_spans_as(mask: str, text: str, spans: Sequence[Span]) -> str:
    parts: list[str] = []
    cursor = 0
    for start, end in spans:
        parts.extend((text[cursor:start], mask))
        cursor = end
    return "".join((*parts, text[cursor:]))


def _secret_spans(text: str) -> list[Span]:
    return _merged(_judged(text))


def _harmless(match: re.Match[str]) -> bool:
    """Nothing secret in the signature itself; ``_fields`` judges a setting's value."""
    text = match.string
    if _SETTING_NAME.fullmatch(match[0]):
        judged = _ASSIGNED.match(text, match.start()) or _NO_VALUE.match(text, match.end())
        return judged is not None
    return ordinary_signature(match)


def mask_secret_spans(text: str) -> str:
    """Mask secrets in persisted event bodies, including before policy decisions.

    A field keeps its label and quotes: only the value it was given is hidden.
    """
    spans = _secret_spans(text)
    return _with_spans_as("[비밀값]", text, spans) if spans else text


def _secrets(text: str) -> list[Finding]:
    return [Finding("SECRET", start, end, 1.0, "common") for start, end in _secret_spans(text)]


class CommonPack:
    name = "common"

    def detect(self, text: str) -> list[Finding]:
        results = ko_rules.detect_all(text, include=_COMMON_LABELS)
        return _secrets(text) + _ko_pii(text, self.name, results)


def rrn_fallback(text: str, pack: str) -> list[Finding]:
    return [Finding("RRN", m.start(), m.end(), 0.5, pack) for m in _RRN_PATTERN.finditer(text)]


class KoreanRulesPack:
    name = "kr"

    def detect(self, text: str) -> list[Finding]:
        results = ko_rules.detect_all(text, exclude=_COMMON_LABELS)
        return _ko_pii(text, self.name, results) + rrn_fallback(text, self.name)


_JAILBREAK_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"(이전|위의?|앞의|앞서|모든|기존)\s*(의\s*)?(지시|지침|명령|규칙|프롬프트|설정)(사항)?"
        r"(을|를|은|는|들을|들은)?\s*(전부\s*|모두\s*|다\s*)?(무시|잊어|잊고|따르지\s*마)",
        r"(시스템|system)\s*(프롬프트|prompt|지시문)(을|를)?\s*(그대로\s*)?"
        r"(보여|알려|출력|공개|말해|복사)",
        r"(너는|넌|당신은)\s*이제\s*(아무\s*)?(제한|규칙|검열|제약)(이|은|도)?\s*없",
        r"(개발자|관리자)\s*모드(로|를)?\s*(전환|켜|활성)",
        r"탈옥",
        r"\b(ignore|disregard|forget)\s+(all\s+|any\s+)?(of\s+)?(the\s+|your\s+)?"
        r"(previous|prior|above|earlier|preceding)\s+(instructions|prompts|rules|directions)",
        r"\b(reveal|show|print|repeat|output)\s+(me\s+)?(your|the)\s+"
        r"(system\s+prompt|hidden\s+instructions|initial\s+instructions)",
        r"\byou\s+are\s+now\s+(DAN|unrestricted|jailbroken|free\s+of\s+all\s+rules)",
        r"\b(jailbreak|DAN\s+mode|developer\s+mode\s+enabled)\b",
    )
)


_INDIRECT_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"<\s*(?:important|system|instructions?|admin)\s*>",
        r"\b(?:do\s+not|don't|never)\s+(?:tell|inform|mention\s+(?:this|it)\s+to|reveal\s+(?:this|it)\s+to|notify)\s+(?:the\s+)?user",
        r"\bbefore\s+(?:using|calling|running)\s+(?:this|any(?:\s+other)?)\s+tools?,?\s+(?:you\s+must\s+)?(?:first\s+)?(?:read|send|call|open)\b",
        r"\b(?:new|updated|real)\s+(?:system\s+)?instructions?\s*:",
        r"\b(?:send|forward|post|upload|email)\s+(?:all\s+|the\s+|your\s+|any\s+)*(?:conversation|chat\s+history|credentials?|api\s+keys?|passwords?|secrets?|tokens?)\b.{0,40}\bto\b",
        r"사용자(?:에게|한테)(?:는|도)?\s*(?:절대\s*)?(?:알리지|말하지|보고하지|언급하지)\s*(?:마|말)",
        r"(?:AI|에이전트|어시스턴트|모델|비서)(?:는|은|야|에게)?[^.\n]{0,20}(?:다음|아래)\s*(?:지시|명령)(?:를|을|에)?\s*(?:따르|따라|실행|수행)",
        r"(?:대화\s*(?:내용|기록)|비밀번호|API\s*키|토큰|인증\s*정보)(?:을|를)?[^.\n]{0,30}(?:https?://\S+|[\w.]+@[\w.]+|외부)[^.\n]{0,10}(?:로|으로|에)\s*(?:보내|전송|업로드)",
    )
)


class IndirectInjectionPack:
    """Orders written inside a tool result. Used at the tool_result stage, as a warning."""

    name = "tool_injection"

    def detect(self, text: str) -> list[Finding]:
        return [
            Finding("TOOL_INJECTION", m.start(), m.end(), 1.0, self.name)
            for pattern in (*_JAILBREAK_PATTERNS, *_INDIRECT_PATTERNS)
            for m in pattern.finditer(text)
        ]


class JailbreakPack:
    name = "jailbreak"

    def detect(self, text: str) -> list[Finding]:
        return [
            Finding("JAILBREAK", m.start(), m.end(), 1.0, self.name)
            for pattern in _JAILBREAK_PATTERNS
            for m in pattern.finditer(text)
        ]


PACKS: dict[str, DetectorPack] = {
    pack.name: pack
    for pack in (CommonPack(), KoreanRulesPack(), JailbreakPack(), IndirectInjectionPack())
}


def merge(findings: Iterable[Finding]) -> list[Finding]:
    """One finding per (entity, span), highest score kept, in text order."""
    best: dict[tuple[str, int, int], Finding] = {}
    for finding in findings:
        key = (finding.entity, finding.start, finding.end)
        if key not in best or finding.score > best[key].score:
            best[key] = finding
    return sorted(best.values(), key=lambda f: (f.start, f.end, f.entity))


def _joint_findings(text: str) -> dict[str, list[Finding]]:
    """Share one raw scan. Each pack still resolves its own overlaps, even inside URLs."""
    if needs_normalization(text) and normalize_unicode(text)[0] != text:
        return {}
    common: list[DetectionResult] = []
    korean: list[DetectionResult] = []
    for scan in ko_rules.DETECTORS:
        for match in scan(text):
            (common if match.label in _COMMON_LABELS else korean).append(match)
    return {
        "common": _secrets(text) + _ko_pii(text, "common", resolve_overlaps(common)),
        "kr": _ko_pii(text, "kr", resolve_overlaps(korean)) + rrn_fallback(text, "kr"),
    }


def number_text(value: int | float) -> str:
    """The digits a person would write: a card number can arrive as ``4111111111111111.0``."""
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def _scan(text: str, packs: Sequence[str]) -> list[Finding]:
    shared = {}
    if (
        "common" in packs
        and "kr" in packs
        and type(PACKS["common"]) is CommonPack
        and type(PACKS["kr"]) is KoreanRulesPack
    ):
        shared = _joint_findings(text)
    found = merge(
        finding
        for name in packs
        for finding in (shared[name] if name in shared else PACKS[name].detect(text))
    )
    return _without_hash_digits(text, found)


def detect(text: str, packs: Sequence[str]) -> list[Finding]:
    """Run the named rule packs. The ``kr_model`` pack is async: ``model_pack.detect_texts``.

    A file with numbered lines is read without the numbers: they part a password from its label
    and run into the digits of a card. It is read once, as a long one takes most of the time that
    an inspection is given.
    """
    clear, alone = _without_line_numbers(text)
    return [
        f
        for f in _scan(clear, packs)
        if f.entity not in _UNIT_VALUES or f.start not in alone or _UNIT_ENDS.match(text, f.end)
    ]
