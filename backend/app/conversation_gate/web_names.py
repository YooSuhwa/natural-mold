"""Additional Korean name evidence from profiles and first-person statements on the web."""

import re
from collections.abc import Iterator

from ko_pii.context.name_syllables import syllable_name_score
from ko_pii.dictionaries.common_words import is_common_word
from ko_pii.dictionaries.field_labels import is_field_label
from ko_pii.dictionaries.surnames import surname_prefix_len
from ko_pii.dictionaries.titles import is_title

from app.guardrails.detectors import (
    COMMON_SURNAMES,
    DOCUMENT_NOUN,
    FLOWER_NAMES,
    WORK_TERMS,
    Finding,
)

_PROFILE_NAME = re.compile(
    r'(?m)^- (?:preferred_display_name|사용자 표시 이름): "([가-힣]{2,4})"'
    r"(?: \(부를 때만 사용\))?$"
)
_DECLARED_NAME = re.compile(
    r"(?m)(?<!\w)(?:(?:(?:제|저의|내|나의|본인(?:의)?)[ \t]+이름|성명|성함)"
    r"(?:은|이|[ \t]*[:：])|^[ \t]*이름[ \t]*[:：])[ \t]*"
    r"(?!(?:무엇|누구)(?:이에요|예요)[ \t]*[?？])"
    r"([가-힣]{2,4}?)(?:님)?(?:입니다|이에요|예요|이야|이?라고[ \t]+합니다)(?!\w)"
)
_SELF_INTRODUCTION = re.compile(
    r"(?<!\w)(?:저는|나는)[ \t]+([가-힣]{2,4}?)이?라고[ \t]+합니다(?!\w)"
)
_SELF_DESCRIPTION = re.compile(
    r"(?m)(?<!\w)(?:저는|나는|(?:^[ \t]*|(?:제|저의|내|나의|본인(?:의)?)[ \t]+)이름(?:은|이)|"
    r"(?:성명|성함)(?:은|이))[ \t]*([가-힣]{2,4}?)"
    r"(?:(?:입니다|이에요|예요|이야)(?!\w)|(?=[.!?。！？]|$))"
)
_GARDEN_NAMES = FLOWER_NAMES | {"화단", "정원"}
_PLANT_LABEL = re.compile(r"(?<!\w)([가-힣]{2,4})[ \t]+(?:화단|정원)의(?!\w)")
_HONORIFIC = re.compile(r"(?<!\w)([가-힣]{2,4}?)[ \t]*님(?:의|이|을|에게|께|께서|은|과)?(?!\w)")


def declared_names(text: str) -> Iterator[Finding]:
    flowers: set[str] = set()
    for finding in _direct_names(text):
        name = text[finding.start : finding.end]
        if name in FLOWER_NAMES:
            flowers.add(name)
        yield finding
    if flowers:
        for match in _PLANT_LABEL.finditer(text):
            if match[1] in flowers:
                yield Finding("PERSON", match.start(1), match.end(1), 1.0, "kr")


def _likely_self_name(name: str) -> bool:
    if (
        name[:-2] not in COMMON_SURNAMES
        or is_common_word(name)
        or is_title(name)
        or is_field_label(name)
    ):
        return False
    first, last = (syllable_name_score(c) for c in name[-2:])
    if first == last == 1.0:
        return True
    return last == 1.0 and first >= 0.2 and not name.endswith(("원", "인", "자", "생"))


def _direct_names(text: str) -> Iterator[Finding]:
    if "preferred_display_name" in text or "사용자 표시 이름" in text:
        for match in _PROFILE_NAME.finditer(text):
            name = match[1]
            prefix = surname_prefix_len(name)
            if (
                prefix
                and 1 <= len(name) - prefix <= 2
                and not is_common_word(name)
                and not is_title(name)
                and not is_field_label(name)
            ):
                yield Finding("PERSON", match.start(1), match.end(1), 1.0, "kr")
    if "님" in text:
        for match in _HONORIFIC.finditer(text):
            if match[1] in _GARDEN_NAMES:
                yield Finding("PERSON", match.start(1), match.end(1), 1.0, "kr")
    if not any(word in text for word in ("이름", "성명", "성함", "라고", "저는", "나는")):
        return
    for pattern in (_DECLARED_NAME, _SELF_INTRODUCTION):
        for match in pattern.finditer(text):
            yield Finding("PERSON", match.start(1), match.end(1), 1.0, "kr")
    for match in _SELF_DESCRIPTION.finditer(text):
        name = match[1]
        if (
            name == "직후"
            or name in _GARDEN_NAMES
            or name in WORK_TERMS
            or DOCUMENT_NOUN.fullmatch(name)
            or _likely_self_name(name)
        ):
            yield Finding("PERSON", match.start(1), match.end(1), 1.0, "kr")
