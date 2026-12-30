"""Compare the real model's instruction with the admitted version without retaining text."""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Callable, Sequence
from pathlib import Path
from uuid import UUID

from langchain_core.messages import BaseMessage

_FILENAME = "expected-room-instruction.json"


def _digest(key: bytes, text: str) -> str:
    return hmac.digest(key, text.encode(), "sha256").hex()


def expect_instruction(
    directory: Path, version_id: UUID, safe_body: str, earlier: Sequence[str]
) -> None:
    """``earlier`` holds the older versions of the room, which stay before their own questions."""
    key = secrets.token_bytes(32)
    expected = {
        "id": str(version_id),
        "key": key.hex(),
        "hmac": _digest(key, safe_body),
        "earlier": [_digest(key, body) for body in earlier],
    }
    temp = directory / (_FILENAME + ".tmp")
    temp.write_text(json.dumps(expected))
    temp.replace(directory / _FILENAME)


def model_instructions(
    directory: Path, messages: Sequence[BaseMessage], record: Callable[[str, int], None]
) -> None:
    pin = directory / _FILENAME
    if not pin.exists():
        return
    expected = json.loads(pin.read_bytes())
    key = bytes.fromhex(expected["key"])
    named = [message for message in messages if message.name == "moldy_room_instructions"]
    exact = [
        msg
        for msg in messages
        if isinstance(msg.content, str) and _digest(key, msg.content) == expected["hmac"]
    ]
    admitted = {expected["hmac"], *expected["earlier"]}
    matches = (
        bool(named and exact)
        and named[-1] is exact[-1]
        and all(
            msg.type == "human"
            and isinstance(msg.content, str)
            and _digest(key, msg.content) in admitted
            for msg in named
        )
    )
    record("room_instruction_matches", int(matches))


def verify_instruction(
    directory: Path, version_id: UUID, run_id: UUID, observations: Sequence[dict]
) -> None:
    expected = json.loads((directory / _FILENAME).read_bytes())
    calls = [
        r
        for r in observations
        if r["run"] == str(run_id) and r["kind"] in {"model_stream", "model_generate"}
    ]
    checks = [
        r
        for r in observations
        if r["run"] == str(run_id) and r["kind"] == "room_instruction_matches"
    ]
    if (
        expected["id"] != str(version_id)
        or not calls
        or len(calls) != len(checks)
        or not all(r["count"] == 1 for r in checks)
    ):
        raise AssertionError("The executing model did not receive its one pinned room instruction")
