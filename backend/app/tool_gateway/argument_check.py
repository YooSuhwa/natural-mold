"""Check arguments against a schema the tool's server wrote, without running its regexes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from functools import cache
from typing import Any
from weakref import WeakValueDictionary

import attrs
from jsonschema import Draft202012Validator, ValidationError, validators
from referencing import Registry

MAX_STEPS = 300_000
QUICK_STEPS = 1_000
_LEFT_TO_THE_SERVER = frozenset({"pattern", "patternProperties", "$dynamicRef", "$recursiveRef"})
_REVERSING = frozenset(
    {"not", "disallow", "if", "contains", "unevaluatedItems", "unevaluatedProperties"}
)


class _TooManySteps(Exception):
    pass


def _local(ref: str) -> bool:
    return ref == "#" or ref.startswith("#/")


def _objects(schema: Any) -> Iterator[dict[str, Any]]:
    nodes = [schema]
    while nodes:
        node = nodes.pop()
        if isinstance(node, dict):
            yield node
            nodes.extend(node.values())
        elif isinstance(node, list):
            nodes.extend(node)


def _has_gap(node: dict[str, Any]) -> bool:
    """An argument may be called ``pattern``: its value is a schema and not a regex."""
    ref = node.get("$ref")
    return (
        isinstance(node.get("pattern"), str)
        or any(name in node for name in _LEFT_TO_THE_SERVER if name != "pattern")
        or (isinstance(ref, str) and not _local(ref))
    )


class _Run:
    """What one check may still spend and which rules it leaves to the server."""

    def __init__(self, steps: int) -> None:
        self.left = steps
        self.price = 1
        self.sizes: dict[int, int] = {}
        self.rebased = self.partial = False

    def spend(self, steps: int) -> None:
        self.left -= steps
        if self.left < 0:
            raise _TooManySteps

    def size(self, node: Any) -> int:
        return self.sizes.get(id(node), 1)

    def measure(self, node: Any) -> int:
        size = 1
        if isinstance(node, str):
            size += len(node) // 200
        elif isinstance(node, dict | list):
            self.spend(1 + len(node) // 10)
            size += sum(map(self.measure, node))
            if isinstance(node, dict):
                size += sum(map(self.measure, node.values()))
        if size > 1:
            self.sizes[id(node)] = size
        return size

    def read(self, schema: dict[str, Any]) -> None:
        """Below a nested ``$id`` a local ``$ref`` starts from there, not from the root."""
        self.rebased = any(
            isinstance(node.get("$id"), str) for node in _objects(schema) if node is not schema
        )
        self.partial = self.rebased or any(map(_has_gap, _objects(schema)))

    def skips(self, name: str, wanted: Any, schema: dict[str, Any]) -> bool:
        """A skipped rule counts as met, which a reversing one would turn into a refusal."""
        if name == "$ref":
            return self.rebased or not _local(wanted)
        if name == "additionalProperties":
            return "patternProperties" in schema
        return name in _LEFT_TO_THE_SERVER or (self.partial and name in _REVERSING)


_run: ContextVar[_Run] = ContextVar("argument_check")


def _evolve(validator: Any, *, schema: Any, **changes: Any) -> Any:
    """The library's own method would leave this checker at a nested ``$schema``."""
    run = _run.get()
    run.spend(run.price + (len(schema) // 10 if isinstance(schema, dict) else 0))
    return attrs.evolve(validator, schema=schema, **changes)


def _unique(validator: Any, wanted: Any, value: Any, _schema: Any) -> Iterator[ValidationError]:
    """The library compares every pair."""
    if wanted and validator.is_type(value, "array"):
        run = _run.get()
        run.spend(run.size(value))
        if len({json.dumps(item, sort_keys=True) for item in value}) < len(value):
            yield ValidationError("duplicate items")


def _counted(base: Any, name: str, rule: Callable[..., Any]) -> Callable[..., Any]:
    """``unevaluated`` rules look up every key in a list that grows with each subschema."""

    def check(validator: Any, wanted: Any, value: Any, schema: Any) -> Iterator[ValidationError]:
        run = _run.get()
        if run.skips(name, wanted, schema):
            return
        run.spend(1 + run.size(wanted) // 20 + run.size(value) // 10)
        if name == "$ref":
            run.spend(len(wanted) // 4)
        price = run.price
        if name.startswith("unevaluated") and isinstance(value, dict | list):
            run.price += len(value) ** 2 // 100
        applied = base.VALIDATORS["anyOf"] if run.partial and name == "oneOf" else rule
        try:
            for error in applied(validator, wanted, value, schema):
                run.spend(3 + len(error.message) // 400)
                yield error
        finally:
            run.price = price

    return check


@cache
def _checker(base: Any) -> Any:
    """An empty meta schema has no dialect, so only JSON pointers are resolved."""
    rules = {**base.VALIDATORS, "uniqueItems": _unique}
    checker: Any = validators.create(
        meta_schema={},
        validators={name: _counted(base, name, rule) for name, rule in rules.items()},
        type_checker=base.TYPE_CHECKER,
        applicable_validators=base._APPLICABLE_VALIDATORS,  # noqa: SLF001
    )
    checker.evolve = _evolve
    return checker


def _fits(schema: dict[str, Any], arguments: dict[str, Any], steps: int) -> bool:
    """A rule that breaks its own draft refuses nothing."""
    run = _Run(steps)
    token = _run.set(run)
    try:
        base: Any = validators.validator_for(schema, default=Draft202012Validator)
        run.measure(schema)
        run.measure(arguments)
        run.read(schema)
        checker = _checker(base)(schema, registry=Registry())
        error = next(checker.iter_errors(arguments), None)
        if error is None:
            return True
        run.spend(run.size(error.schema) * 100)
        base.check_schema(error.schema, format_checker=None)
        return False
    except (_TooManySteps, RecursionError):
        raise
    except Exception:
        return True
    finally:
        _run.reset(token)


def _fits_within_the_limit(schema: dict[str, Any], arguments: dict[str, Any]) -> bool:
    try:
        return _fits(schema, arguments, MAX_STEPS)
    except (_TooManySteps, RecursionError):
        return False


_long_checks = ThreadPoolExecutor(1, thread_name_prefix="argument-check")
_turns: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def arguments_fit(schema: dict[str, Any], arguments: dict[str, Any], caller: str) -> bool:
    """Whether the server may accept the call.

    The largest check takes half a second. Long ones wait for a single thread: several at once
    would keep the event loop from running, while a short one does not have to wait for them.
    A caller has one of them in that line at a time, so many of them only hold up the caller.
    """
    try:
        return _fits(schema, arguments, QUICK_STEPS)
    except (_TooManySteps, RecursionError):
        loop = asyncio.get_running_loop()
        async with _turns.setdefault(caller, asyncio.Lock()):
            return await loop.run_in_executor(
                _long_checks, _fits_within_the_limit, schema, arguments
            )
