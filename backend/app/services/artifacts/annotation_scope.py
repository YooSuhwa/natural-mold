"""Restrict a chat revision to unique, server-readable fields in the selected version."""

import hashlib
import json
import re
from typing import Any

from fastapi import HTTPException

from app.schemas.document_annotations import DocumentAnnotations


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def selection_scope(group: DocumentAnnotations) -> str:
    """The run manifest needs a locator, never the actual comments or quoted text."""
    scope = []
    for note in group.items:
        if note.sheet and note.cells:
            scope.append({"sheet": _digest(note.sheet), "cells": note.cells})
        else:
            text = "".join(note.quote.split())
            scope.append({"page": note.page, "digest": _digest(text), "length": len(text)})
        if len(group.items) > 1:
            scope[-1]["number"] = note.number
    return json.dumps(scope, separators=(",", ":"))


def _cell(address: str) -> tuple[int, int]:
    found = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
    if not found:
        raise HTTPException(422, "OUTSIDE_ANNOTATION")
    column = 0
    for char in found[1]:
        column = column * 26 + ord(char) - 64
    return int(found[2]), column


def _selected_cell(field: dict, point: dict) -> bool:
    if field.get("kind") != "number" or not field.get("address"):
        return False
    if point["sheet"] != _digest(field.get("sheet", "")):
        return False
    cells = point["cells"].split(":")
    row, column = _cell(field["address"])
    top, left = _cell(cells[0])
    bottom, right = _cell(cells[-1])
    return top <= row <= bottom and left <= column <= right


def _text_target(fields: list[dict], point: dict) -> tuple[dict, str, str] | None:
    match = None
    length = point["length"]
    for field in fields:
        if field.get("kind") not in {"cell", "paragraph", "slide", "word"}:
            continue
        if field.get("kind") != "word" and field.get("page", field.get("slide")) != point["page"]:
            continue
        value = str(field["value"])
        positions = [i for i, char in enumerate(value) if not char.isspace()]
        if length > len(positions):
            continue
        compact = "".join(value[i] for i in positions)
        for i in range(len(compact) - length + 1):
            if _digest(compact[i : i + length]) != point["digest"]:
                continue
            if match is not None:
                return None
            match = field, value[: positions[i]], value[positions[i + length - 1] + 1 :]
    return match


def check_selection(
    scope: str,
    fields: list[dict],
    updates: list[Any],
    sort: Any,
    *,
    reference_only: list[int] | None = None,
) -> None:
    points = json.loads(scope)
    numbered = {p["number"] for p in points if "number" in p}
    ignored = set(reference_only or [])
    if not ignored <= numbered or len(ignored) != len(reference_only or []):
        raise HTTPException(422, "OUTSIDE_ANNOTATION")
    by_index = {f["index"]: f for f in fields}
    missing = {change.index for change in updates}
    pending = numbered - ignored
    matched_sort = False
    for point in points:
        number = point.get("number")
        if number in ignored:
            continue
        if "sheet" in point:
            for change in updates:
                if _selected_cell(by_index.get(change.index, {}), point):
                    missing.discard(change.index)
                    pending.discard(number)
            continue
        target = _text_target(fields, point)
        if not target:
            continue
        field, prefix, suffix = target
        if sort and field.get("table") == sort.table and field.get("page") == sort.page:
            matched_sort = True
            pending.discard(number)
        for change in updates:
            if (
                change.index == field["index"]
                and change.after.startswith(prefix)
                and change.after.endswith(suffix)
                and len(change.after) >= len(prefix) + len(suffix)
            ):
                missing.discard(change.index)
                pending.discard(number)
    if missing or (sort and not matched_sort):
        raise HTTPException(422, "OUTSIDE_ANNOTATION")
    if pending:
        raise HTTPException(422, "INCOMPLETE_ANNOTATION")
