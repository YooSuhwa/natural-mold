"""The gateway answers that the tests replay: recorded ones and three written by hand."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FOLDER = Path(__file__).parent


def _read(kind: str) -> dict[str, dict[str, Any]]:
    paths = sorted((FOLDER / kind).glob("*.json"))
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in paths}


RECORDED = _read("recorded")
SKILL_RECORDED = _read("recorded/skill_evaluation")
HANDWRITTEN = _read("handwritten")
EVERY = RECORDED | HANDWRITTEN
