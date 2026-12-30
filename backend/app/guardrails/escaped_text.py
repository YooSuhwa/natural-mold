"""What JSON text says: ``{"body": "id: a\\npassword: b"}`` holds a text of two lines.

Tools answer in JSON, sometimes in JSON inside JSON. Judged as it stands, ``\\n``, ``\\"`` and a
closing ``"}`` hide where a line or a value starts and ends.
"""

from __future__ import annotations

import json
import re
from array import array
from collections.abc import Iterator, Sequence
from typing import Final

_STRING: Final = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"(\s*:)?', re.DOTALL)
_PART: Final = {
    quote: re.compile(
        _STRING.pattern.replace('"', quote)
        + rf"|(?<=[:\s,\[])(-?\d[\d.eE+-]*)|[\[\]{{}}]|{quote}(?:([!-~]{{256,}})\Z|.*)",
        re.DOTALL,
    )
    for quote in "\"'"
}
_KEY: Final = {
    quote: re.compile(rf"{quote}([^{quote}\\]*){quote}\s*:\s*{quote}\Z") for quote in "\"'"
}
_HOLDS_VALUE: Final = re.compile(r"(?i:value|answer|(?:plain_?)?text|content)|값|내용|답")
_HOLDS_NAME: Final = re.compile(r"(?i:.*(?:id|colou?r|class(?:_?name)?|hash|icon))")
_BLANK: Final = re.compile(r"(?:\s|\\[nrt])*")
_LONGEST_KEY: Final = 80
_FARTHEST_VALUE: Final = 12
_MAY_HOLD_A_FIELD: Final = re.compile(r"[:=\\]")
_ESCAPE: Final = re.compile(r"\\(?:([\"'\\/])|([bfnrt])|u([0-9A-Fa-f]{4}))")
_CONTROL: Final = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_MASK: Final = "[비밀값]"


def unescaped(text: str, *, one_line: bool = False) -> tuple[str, Sequence[int]]:
    """``text`` with its escapes read, and where each character and the end stood before.

    ``one_line`` leaves a space for a quote or a line break, so that a quoted value stays whole.
    """
    parts, places, done = list[str](), array("I"), 0
    for escape in _ESCAPE.finditer(text):
        same, control, code = escape.groups()
        char = same or (_CONTROL[control] if control else chr(int(code, 16)))
        parts += text[done : escape.start()], " " if one_line and char in '"\r\n' else char
        places.extend(range(done, escape.start() + 1))
        done = escape.end()
    parts.append(text[done:])
    places.extend(range(done, len(text) + 1))
    return "".join(parts), places


def texts_in_json(text: str) -> list[tuple[int, int]] | None:
    """Where the values of a JSON text stand that may hold fields of their own, None if it is none.

    A number that was masked leaves ``[비밀값]`` without quotes, and the rest is JSON as before.
    """
    if text.lstrip()[:1] not in {"{", "[", '"'}:
        return None
    try:
        json.loads(text.replace(_MASK, "[0]"))
    except (ValueError, RecursionError):
        return None
    return [
        string.span(1)
        for string in _STRING.finditer(text)
        if not string[2] and _MAY_HOLD_A_FIELD.search(string[1])
    ]


def texts_after(text: str, start: int, end: int) -> Iterator[tuple[int, int, str | None]]:
    """What may be the value of a label that is a string of its own, from ``start`` to ``end``.

    With each comes how it would follow the label: in quotes for a ``"value"`` or the next one in a
    list, as it is for the next text in a row of texts, on a new line for one in the next cell of a
    table. None if only its looks tell. A long word that the text stops in may be one as well.
    """
    quote = text[end]
    own = _KEY[quote].search(text, max(0, start - _LONGEST_KEY), start)
    name, depth, lowest, same_row, seen, repeated = "", 0, 0, True, 0, False
    for part in _PART[quote].finditer(text, end + 1):
        if part[0] in {"{", "["}:
            depth += 1
        elif part[0] in {"}", "]"}:
            depth -= 1
            if depth < lowest:
                lowest, same_row = depth, same_row and part[0] == "}"
        elif part[2]:
            name = part[1]
        elif part.lastindex is None:
            return
        else:
            value = part[part.lastindex]
            if _BLANK.fullmatch(value):
                continue
            if not repeated and value.strip() == text[start:end].strip():
                repeated = True
                continue
            if value.rstrip().endswith((":", "：")) or seen == _FARTHEST_VALUE:
                return
            span = part.span(part.lastindex)
            if lowest < 0 and own and name == own[1]:
                yield (*span, "" if same_row and _HOLDS_VALUE.fullmatch(name) else "\n")
                return
            if own is None and not lowest:
                yield (*span, None if seen or depth else '"')
            elif not (_HOLDS_NAME.fullmatch(name) or (lowest and seen)):
                yield (*span, '"' if not lowest and _HOLDS_VALUE.fullmatch(name) else None)
            seen += 1
