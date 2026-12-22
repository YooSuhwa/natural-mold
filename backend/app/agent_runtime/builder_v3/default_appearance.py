from __future__ import annotations

from app.schemas.office_appearance_catalog import EMPLOYEE_TINTS

_FNV_OFFSET = 2166136261
_FNV_PRIME = 16777619


def appearance_seed(identifier: str) -> int:
    value = _FNV_OFFSET
    for letter in identifier:
        value = ((value ^ ord(letter)) * _FNV_PRIME) & 0xFFFFFFFF
    return value


def default_appearance(identifier: str) -> dict[str, str]:
    seed = appearance_seed(identifier)
    return {
        "tint": EMPLOYEE_TINTS[seed % len(EMPLOYEE_TINTS)],
        "shape": "normal",
        "top": "sprout",
        "head": "none",
        "face": "none",
        "neck": "bowtie" if (seed >> 8) % 3 == 0 else "none",
        "hand": "none",
    }
