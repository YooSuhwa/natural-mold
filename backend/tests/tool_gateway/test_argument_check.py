"""Arguments are checked against a schema that the tool's server wrote."""

from __future__ import annotations

import asyncio
import re
import threading
from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest

from app.tool_gateway import argument_check
from app.tool_gateway.contracts import Invalid, PreparedCall, ToolCallContext
from app.tool_gateway.gateway import Gateway
from tests.tool_gateway.test_grant_dispatch import Delivery

SLOW = "^(a+)+$"
DRAFT_4 = "http://json-schema.org/draft-04/schema#"
DRAFT_6 = "http://json-schema.org/draft-06/schema#"
DRAFT_7 = "http://json-schema.org/draft-07/schema#"
DRAFT_2019 = "https://json-schema.org/draft/2019-09/schema"
PAIR = [{"type": "number"}, {"type": "number"}]


async def _sends(schema: dict[str, Any], arguments: dict[str, Any]) -> bool:
    """Whether the call goes out. ``prepare`` and ``execute`` have to agree."""
    delivery = Delivery()
    delivery.descriptor = replace(Delivery.descriptor, input_schema={"type": "object", **schema})
    gateway = Gateway(delivery, timeout_seconds=30)
    prepared = await gateway.prepare(ToolCallContext(), "call", "send_note", arguments)
    result = await gateway.execute(
        ToolCallContext(), PreparedCall(delivery.descriptor, "call", arguments)
    )
    assert isinstance(prepared, Invalid) is (result.reason == "invalid_arguments")
    assert bool(delivery.sent) is (result.outcome == "success")
    return bool(delivery.sent)


@pytest.mark.parametrize(
    "schema",
    [
        {"properties": {"note": {"pattern": SLOW}}},
        {"properties": {"note": {"$schema": DRAFT_7, "pattern": SLOW}}},
        {"patternProperties": {SLOW: {}}, "additionalProperties": False},
        {"allOf": [{"patternProperties": {SLOW: {}}}], "unevaluatedProperties": False},
    ],
)
async def test_a_regex_in_the_schema_is_never_run(
    monkeypatch: pytest.MonkeyPatch, schema: dict[str, Any]
) -> None:
    search = Mock(side_effect=re.search)
    monkeypatch.setattr(re, "search", search)
    sent = await _sends(schema, {"note": "aaa!"})
    assert SLOW not in [call.args[0] for call in search.call_args_list]
    assert sent


@pytest.mark.parametrize(
    ("rule", "sent"),
    [
        ({"not": {"pattern": "^_"}}, True),
        ({"oneOf": [{"pattern": "^[a-z]+$"}, {"pattern": "^[0-9]+$"}]}, True),
        ({"if": {"pattern": "^_"}, "then": {"maxLength": 1}}, True),
        ({"not": {"minLength": 3}}, False),
        ({"oneOf": [{"minLength": 1}, {"minLength": 3}]}, False),
        ({"if": {"minLength": 3}, "then": {"maxLength": 4}}, False),
    ],
)
async def test_a_skipped_regex_does_not_turn_into_a_refusal(
    rule: dict[str, Any], sent: bool
) -> None:
    assert await _sends({"properties": {"note": rule}}, {"note": "hello"}) is sent


async def test_an_argument_may_be_called_pattern() -> None:
    schema = {
        "properties": {"pattern": {"type": "string"}},
        "required": ["pattern"],
        "additionalProperties": False,
    }
    assert await _sends(schema, {"pattern": SLOW})
    for wrong in ({}, {"pattern": 1}, {"pattern": "a", "path": "."}):
        assert not await _sends(schema, wrong)


class _Text(str):
    def __init__(self, _: str) -> None:
        self.readers: list[int] = []

    def __len__(self) -> int:
        self.readers.append(threading.get_ident())
        return super().__len__()


class _Row(dict[str, int]):
    reads = 0

    def __len__(self) -> int:
        self.reads += 1
        return super().__len__()


def _doubling(levels: int) -> dict[str, Any]:
    """Every level reads the one below it twice."""
    schema: dict[str, Any] = {"$defs": {"0": {"minLength": 1}}}
    for level in range(1, levels + 1):
        schema["$defs"][str(level)] = {"allOf": [{"$ref": f"#/$defs/{level - 1}"}] * 2}
    return {**schema, "properties": {"note": {"$ref": f"#/$defs/{levels}"}}}


async def test_rules_that_multiply_stop_at_the_limit() -> None:
    note = _Text("hello")
    sent = await _sends(_doubling(18), {"note": note})
    assert len(note.readers) < 2**18
    assert not sent


async def test_long_checks_take_turns_off_the_event_loop_and_a_short_one_does_not_wait() -> None:
    loop, notes = threading.get_ident(), [_Text("hello") for _ in range(4)]
    checks = (_sends(_doubling(12), {"note": note}) for note in notes)
    assert all(await asyncio.gather(*checks))
    readers = [reader for note in notes for reader in note.readers]
    assert len(set(readers) - {loop}) == 1
    assert readers.count(loop) < len(readers) / 4
    short = _Text("hello")
    assert await _sends({"properties": {"note": {"minLength": 1}}}, {"note": short})
    assert set(short.readers) == {loop}


async def test_many_long_checks_of_one_person_hold_up_nobody_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delivery = Delivery()
    schema = {"type": "object", **_doubling(12)}
    delivery.descriptor = replace(Delivery.descriptor, input_schema=schema)
    all_wait, order, check = threading.Event(), [], argument_check._fits_within_the_limit

    def check_in_turn(schema: dict[str, Any], arguments: dict[str, Any]) -> bool:
        order.append(arguments["note"])
        return all_wait.wait(30) and check(schema, arguments)

    monkeypatch.setattr(argument_check, "_fits_within_the_limit", check_in_turn)

    async def send(note: str) -> str:
        call = PreparedCall(delivery.descriptor, note, {"note": note})
        ctx = ToolCallContext(user_id=note.partition(" ")[0])
        return (await Gateway(delivery, timeout_seconds=30).execute(ctx, call)).outcome

    calls = [asyncio.create_task(send(note)) for note in ("lee 1", "lee 2", "lee 3", "kim 1")]
    for _ in range(10):
        await asyncio.sleep(0)
    all_wait.set()
    assert await asyncio.gather(*calls) == ["success"] * 4
    assert order == ["lee 1", "kim 1", "lee 2", "lee 3"]


async def test_a_large_table_stays_within_the_limit() -> None:
    cell = {"type": ["string", "number", "null"]}
    schema = {"properties": {"rows": {"items": {"type": "array", "items": cell}}}}
    rows = [["a", 1, None, "b", 2.5] * 2 for _ in range(5_000)]
    assert await _sends(schema, {"rows": rows})
    rows[-1][-1] = True
    assert not await _sends(schema, {"rows": rows})


async def test_unique_rows_are_not_compared_with_each_other() -> None:
    schema = {"properties": {"rows": {"uniqueItems": True}}}
    rows = [_Row(id=number) for number in range(300)]
    assert await _sends(schema, {"rows": rows})
    assert sum(row.reads for row in rows) < 20 * len(rows)
    assert not await _sends(schema, {"rows": [*rows, {"id": 7}]})


@pytest.mark.parametrize(
    ("schema", "right", "wrong"),
    [
        (
            {"$schema": DRAFT_4, "properties": {"at": {"minimum": 0, "exclusiveMinimum": True}}},
            1,
            0,
        ),
        ({"$schema": DRAFT_6, "properties": {"at": {"items": PAIR}}}, [37.5, 127.0], [37.5, ""]),
        ({"$schema": DRAFT_7, "properties": {"at": {"items": PAIR}}}, [37.5, 127.0], [37.5, ""]),
        (
            {"$schema": DRAFT_2019, "properties": {"at": {"items": PAIR, "minContains": 0}}},
            [37.5, 127.0],
            [37.5, ""],
        ),
        ({"properties": {"at": {"prefixItems": PAIR}}}, [37.5, 127.0], [37.5, ""]),
    ],
)
async def test_the_schema_is_read_by_its_own_draft(
    schema: dict[str, Any], right: Any, wrong: Any
) -> None:
    assert await _sends(schema, {"at": right})
    assert not await _sends(schema, {"at": wrong})


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "text"},
        {"exclusiveMinimum": True},
        {"items": PAIR},
        {"$ref": "#/nowhere"},
        {"$ref": "https://schemas.example.com/note.json"},
        {"$id": "https://schemas.example.com/", "$ref": "note.json"},
    ],
)
async def test_what_cannot_be_checked_is_left_to_the_server(
    monkeypatch: pytest.MonkeyPatch, rule: dict[str, Any]
) -> None:
    fetch = Mock()
    monkeypatch.setattr("urllib.request.urlopen", fetch)
    value = [1, 2] if "items" in rule else 1
    assert await _sends({"properties": {"note": rule}}, {"note": value})
    fetch.assert_not_called()
