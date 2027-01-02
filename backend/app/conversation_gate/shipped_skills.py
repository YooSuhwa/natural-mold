"""Tell the guides of the skills that ship with the product from what people wrote."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Final

from app.guardrails.detectors import Finding
from app.marketplace.document_skills import STUDIO_LISTINGS

_PACKAGES: Final = Path(__file__).parents[1] / "seed" / "system_skill_packages"
_MIN_LENGTH: Final = 20
_MAX_LENGTH: Final = 2000
_ADDED = re.compile(r"[ \t]{0,9}\d{1,9}(?:(?:\.\d{1,9})?(?:  |\t)|[:-] )|- \*\*[^*\n]+\*\*: ")
_READ_AS_TEXT: Final = frozenset({".md", ".json", ".py"})


@lru_cache(maxsize=1)
def _lines() -> frozenset[str]:
    lines = {description for _, description in STUDIO_LISTINGS.values()}
    for path in _PACKAGES.rglob("*"):
        if path.suffix not in _READ_AS_TEXT:
            continue
        for line in path.read_text(encoding="utf-8").split("\n"):
            lines |= {line, line.removeprefix("description: ")}
    return frozenset(line for line in lines if _MIN_LENGTH <= len(line) < _MAX_LENGTH)


def in_shipped_guide(text: str, finding: Finding) -> bool:
    """Whether a name, a major or a date was found in a line copied unchanged from a shipped skill.

    ``read_file`` and ``grep`` number the lines and the skill list puts a name before them.
    """
    if finding.entity not in ("PERSON", "MAJOR", "DT_BIRTH"):
        return False
    before = text[max(0, finding.start - _MAX_LENGTH) : finding.start].rpartition("\n")[2]
    after = text[finding.start : finding.end + _MAX_LENGTH].partition("\n")[0]
    added = _ADDED.match(before)
    return before[added.end() if added else 0 :] + after in _lines()
