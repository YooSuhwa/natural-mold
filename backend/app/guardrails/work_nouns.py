"""Tell an everyday work noun from a person's name.

``분기``, ``초안`` and ``도구`` open with a Korean surname, so the name detector takes them for
people. A noun stays a name wherever the text around it could be naming someone, as in
``담당자 표기에게``, ``이름: 반기`` and ``산정은 팀장``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from ko_pii.core.types import DetectionResult
from ko_pii.dictionaries.field_labels import FIELD_LABELS_NAME
from ko_pii.dictionaries.surnames import surname_prefix_len
from ko_pii.dictionaries.titles import is_title

WORK_NOUNS = frozenset(
    {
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
        "도구",
        "한도",
        "형식",
        "모델",
        "매출표",
        "기준일",
    }
)

_TAIL = r"의|에(?:서|는|도|만)?|에서(?:는|도|만|의)|도|만|까지|부터|보다|처럼"
_CLOSED_TAIL = re.compile(rf"(?:은|이|을|과|(?:으)?로|이(?:며|고|면|나|지만|라서|라면)|{_TAIL})?")
_OPEN_TAIL = re.compile(rf"(?:는|가|를|와|로|며|고|면|나|지만|라|라서|라면|{_TAIL})?")
_SUBJECT = ("은", "이", "가", "는")
_HANGUL_RUN = re.compile(r"[가-힣]*")

_NEVER_A_NAME = re.compile(r"별(?:로|의)?|마다")
_WIDE_SPACE = re.compile(r"[^\S \t\r\n]")
_SPACED_SURNAME = re.compile(
    r"(?<![가-힣A-Za-z0-9])(?!(?<=[가-힣] )[시후] |(?<=[`\"'”’)\]])[은가을] )([가-힣]{1,2})[ \t]+\Z"
)
_DETERMINERS = frozenset("이매당제두내위")
_DETERMINED = re.compile(
    r"[전한] (?:분기[초말]?|반기말?|회기|도구)|현 [분반]기|표 형식|월 한도|빈 초안"
)

_NAME_LABEL = r"(?:이[ \t]?름|성[ \t]?명|성함|실명)(?:은|는|이|가)?[ \t]*(?:[:：=]\s*)?"
_THING_LABEL = re.compile(
    r"(?:파일|폴더|문서|시트|표|테이블|컬럼|칼럼|열|필드|항목|변수|함수|도구|모델|제품|상품|서비스"
    rf"|프로젝트|기능|메뉴|탭|버전)의?[ \t]*{_NAME_LABEL}[\"'“‘]?\Z"
)
_ROLE = "|".join(
    sorted(
        FIELD_LABELS_NAME
        | {"고객", "담당자", "본인", "직원", "회원", "사용자", "작성자", "받는 분", "학생"}
        | {"계약자", "승인자", "예금주", "수령인", "매도인", "매수인", "임대인", "임차인", "저자"}
        | {"책임자", "대표자", "발표자"}
        | {"지은이", "아들", "딸", "남편", "아내", "친구", "동생"},
        reverse=True,
    )
)
_NAMED_BEFORE = re.compile(
    rf"(?:{_NAME_LABEL}|(?:{_ROLE})(?:[ \t]*[:：=(]\s*|(?:으?로)?[ \t]+)"
    r"|(?<!\S)@|\d:\d\d[ \t]+)[\"'“‘(]?\Z"
)
_TOPIC_BEFORE = re.compile(rf"(?:{_ROLE})[은는이가][ \t]+[\"'“‘(]?\Z")
_ITEM_START = re.compile(
    r"(?m)(?:\A|[\n\t|,、·/;:：(\[\"'“‘]|^[ \t]*(?:[-*•]|\d{1,3}[.)]))[ \t]*\Z"
)
_ITEM_END = re.compile(r"[ \t]*(?:[\r\n\t|,、·/;:：.)\]]|\Z)|[\"'”’]|\((?![은는이가을를])")
_CLAUSE = re.compile(
    r"[ \t]+[\"'“‘*`]*[가-힣A-Za-z0-9][^\n.!?]{0,40}?"
    r"(?:[가-힣](?:다|요|까|죠|며|면|음|됨|함)|[하되]고|[해어아져와]서|[하되]지|[하되있없않]는)(?![가-힣])"
)

_VALUE_BEFORE = r"[ \t)>\](,/|·:-]*"
_VALUE_AFTER = (
    r"[ \t(<\[,/|·:：-]*(?:[가-힣]{1,6}(?:[ \t]*(?:번호|주소)[은는이가]?)?[ \t(<,/:：-]*)?"
)
_GAP_BEFORE = re.compile(_VALUE_BEFORE)
_GAP_AFTER = re.compile(_VALUE_AFTER)
_MAIL_BEFORE = re.compile(rf"@[a-zA-Z\d-]+(?:\.[a-zA-Z\d-]+)+{_VALUE_BEFORE}\Z")
_MAIL_AFTER = re.compile(rf"{_VALUE_AFTER}[\w.+-]{{1,40}}@")
_OWNED = re.compile(
    r"[ \t]*(?:연락처|(?:휴대)?전화번호|(?:휴대폰|핸드폰|주민(?:등록)?|내선)[ \t]*번호|생년월일"
    r"|이메일[ \t]*주소)(?!로)|(?<=의)(?<!도구의)(?<!모델의)[ \t]*이름"
    r"|[ \t]+(?:성함|이력서|계약서|급여|연봉|월급|가족|부부|자녀|아들|딸|아내|남편|내선)"
)
_CALLED = re.compile(
    r"[ \t]*(?:씨|님|군|양)(?:에게|께|한테|이?라|(?![가-힣]{2}))"
    r"|[ \t]+(?:드림|올림|배상|귀하|참석|불참|입사|퇴사|(?:고객|회원|환자)의?)(?![가-힣])"
    r"|[ \t]+(?:(?:고객|회원|환자)님|(?:외|등)[ \t]*\d+[ \t]*[명인])"
    r"|[ \t]+(?:참석|전화|말씀|방문|문의|신청|근무|입사|퇴사)(?:했|하셨|하십|합니다)"
    r"|[ \t]+(?:기자|작가|배우|가수|선수|감독|코치|위원|총장|학장|아나운서|개발자|디자이너"
    r"|엔지니어|학생|선배|후배)(?:님|[은는이가의을를께와과])?(?![가-힣])"
    r"|[ \t]+맞(?:습|으|죠)"
)
_PERSON_VERB = re.compile(
    r"[^\n.!?]{0,16}(?:만났|만나[서고 ]|결혼|태어[나났]|사망|막내|입학|누구|몇[ \t]?살)"
)
_APPOINTED = re.compile(
    r"(?:으)?로[ \t]+(?:변경|지정|교체|배정|등록|선정|임명|정[하했]|바꾸|바꿨|바뀌)"
    r"|라[ \t]+(?:합니|해요|하[는며고]|한다|했|불[러렀렸려리린립]|부[르른를릅])"
)
_NEXT_WORD = re.compile(r"[ \t]+([가-힣]{2,8})")
_LAST_WORD = re.compile(r"([가-힣]{2,8}?)(?:으?로)?[ \t]+\Z")
_LAST_TOPIC = re.compile(r"([가-힣]{2,8}?)[은는이가][ \t]+\Z")
_LINE_END = re.compile(r"[ \t]*(?:\([^()\n]*\)[ \t]*)*(?:[\r\n.]|\Z)")
_JOINED = re.compile(r"은?(?:님|씨)?(?:와|과|하고|이?랑)?[ \t]*(?:[,、·/&+]|및)?[ \t]*")


def _title_before(word: re.Match[str] | None) -> bool:
    text = word[1].removesuffix("님") if word else ""
    return any(is_title(text[n:]) for n in range(len(text) - 1))


def _title_after(word: re.Match[str] | None) -> bool:
    text = word[1] if word else ""
    return any(is_title(text[:n]) and text[n : n + 1] not in ("별", "용") for n in range(2, 6))


def _near_a_name(text: str, start: int, end: int, people: Collection[int]) -> bool:
    """Whether a name stands next to another one: ``김민수, 산정``, ``김민수와 산정이``."""
    spaced = text[end : end + 1] in _SUBJECT
    return any(
        (gap > 1 or spaced or not text[at].isspace()) and _JOINED.fullmatch(text, at, at + gap)
        for gap in range(1, 8)
        for edge, at in ((start - gap, start - gap), (end + gap, end))
        if edge in people
    )


def _surname_before(text: str, left: int, start: int, end: int) -> bool:
    """Whether a surname stands apart from the name: ``박 형식이``, but not ``이 형식이``."""
    surname = _SPACED_SURNAME.search(text, left, start)
    return bool(
        surname
        and surname[1] not in _DETERMINERS
        and (surname[1] == "좌" or surname_prefix_len(surname[1]) == len(surname[1]))
        and not _DETERMINED.fullmatch(f"{surname[1]} {text[start:end]}")
    )


def is_work_noun(
    text: str, start: int, end: int, people: Collection[int] = (), values: Collection[int] = ()
) -> bool:
    """Whether a word of ``WORK_NOUNS`` is used as one, not as a name or the start of one.

    ``people`` and ``values`` hold where the other names and the personal data in the text start
    and end.
    """
    run = _HANGUL_RUN.match(text, end)
    tail = run[0] if run else ""
    if _NEVER_A_NAME.fullmatch(tail):
        return True
    stop, left = end + len(tail), max(0, start - 24)
    if _THING_LABEL.search(text, left, start):
        return not tail
    closed = (ord(text[end - 1]) - ord("가")) % 28 != 0
    if not (_CLOSED_TAIL if closed else _OPEN_TAIL).fullmatch(tail):
        return False
    if (
        _NAMED_BEFORE.search(text, left, start)
        or _surname_before(text, left, start, end)
        or _title_before(_LAST_WORD.search(text, left, start))
        or _near_a_name(text, start, end, people)
        or _MAIL_BEFORE.search(text, max(0, start - 64), start)
        or any(
            start - gap in values and _GAP_BEFORE.fullmatch(text, start - gap, start)
            for gap in range(5)
        )
        or _APPOINTED.match(text, end)
        or _PERSON_VERB.match(text, stop)
    ):
        return False
    if tail and tail not in (*_SUBJECT, "의"):
        return True
    if (
        _OWNED.match(text, stop)
        or _MAIL_AFTER.match(text, stop)
        or any(
            stop + gap in values and _GAP_AFTER.fullmatch(text, stop, stop + gap)
            for gap in range(16)
        )
    ):
        return False
    if tail == "의":
        return True
    if _CALLED.match(text, stop) or _title_after(_NEXT_WORD.match(text, stop)):
        return False
    if tail:
        return _CLAUSE.match(text, stop) is not None
    if _LINE_END.match(text, stop) and _title_before(_LAST_TOPIC.search(text, left, start)):
        return False
    return not (
        _ITEM_END.match(text, stop)
        and (_ITEM_START.search(text, left, start) or _TOPIC_BEFORE.search(text, left, start))
    )


def work_noun_spans(text: str, results: Sequence[DetectionResult]) -> set[tuple[int, int]]:
    """Where the results take a work noun for a person that the text does not name."""
    text = _WIDE_SPACE.sub(" ", text)
    nouns = [r for r in results if r.label == "PERSON" and r.text in WORK_NOUNS]
    people: set[int] = set()
    values: set[int] = set()
    for r in results:
        if r.label not in ("PERSON", "URL"):
            values |= {r.start, r.end}
        elif r.label == "PERSON" and r.text not in WORK_NOUNS:
            people |= {r.start, r.end}
    names = [r for r in nouns if not is_work_noun(text, r.start, r.end, people, values)]
    named = {r.start for r in names}
    forms = {text[r.start : r.end + 1] for r in names if text[r.end : r.end + 1] in ("은", "이")}
    return {
        (r.start, r.end)
        for r in nouns
        if r.start not in named and text[r.start : r.end + 1] not in forms
    }
