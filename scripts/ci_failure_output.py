"""Show why a check failed without showing credentials.

GitHub keeps logs of this public repository, so output that a runner used to throw away is
masked before it is printed. The first error also becomes an annotation and a line in the run
summary, where it is visible without opening the log.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Final

_TERMINAL_CODES: Final = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_NAMED_VALUE: Final = r"[\w-]{0,40}(?:password|passwd|secret|token|api[_-]?key)['\"]?"
_CREDENTIALS: Final = tuple(
    (re.compile(pattern, re.IGNORECASE), replacement)
    for pattern, replacement in (
        (r"\bpostgres(?:ql)?(?:\+\w+)?://[^\s'\"]+", "[address]"),
        (r"\b[a-z][a-z0-9+.-]{0,20}://[^\s/@'\"]+@[^\s'\"]+", "[address]"),
        (r"\b((?:set-)?cookie|authorization)(['\"]?\s*[:=]\s*).+", r"\1\2[hidden]"),
        (r"\b(bearer)\s+[\w.~+/=-]+", r"\1 [hidden]"),
        (rf"\b({_NAMED_VALUE}\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\")", r"\1[hidden]"),
        (rf"\b({_NAMED_VALUE}[:=])(?!=)[^\s'\",;&)}}\[\]]+", r"\1[hidden]"),
        (r"\beyJ[\w-]{8,}(?:\.[\w-]+)+", "[hidden]"),
        (r"\b(?:sk-|gh[opsu]_|github_pat_|xox[abp]-|AKIA)[\w-]{12,}", "[hidden]"),
    )
)


def hide_credentials(text: str, *values: str) -> str:
    """Mask the given values and everything that looks like an address, password or token."""
    text = _TERMINAL_CODES.sub("", text)
    for value in filter(None, values):
        text = text.replace(value, "[hidden]")
    for pattern, replacement in _CREDENTIALS:
        text = pattern.sub(replacement, text)
    return text


def announce(error: str, write: Callable[[str], object] = print) -> None:
    """Repeat one error as an annotation and in the summary of a GitHub Actions run."""
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    escaped = error.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    write(f"::error::{escaped}")
    with Path(summary).open("a", encoding="utf-8") as stream:
        stream.write(f"```text\n{error}\n```\n")
