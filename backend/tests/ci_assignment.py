"""Keep files intact across shards, including files added since the timing sample."""

import hashlib
import json
import os
from pathlib import Path
from typing import Literal


def load_plan(lane: Literal["unit", "postgres"]) -> tuple[str, dict[str, int]]:
    root = Path(__file__).resolve().parents[1] / "quality"
    if os.environ.get("MOLDY_COMPARE_BALANCED") != "1":
        return hashlib.sha256(lane.encode()).hexdigest(), {}
    raw = (root / f"{lane}-assignment.json").read_bytes()
    plan = json.loads(raw)
    files = plan["files"]
    if (
        plan["schema"] != 1
        or plan["lane"] != lane
        or not isinstance(files, dict)
        or not files
        or not all(type(n) is int and 1 <= n <= 4 for n in files.values())
    ):
        raise ValueError("Invalid test assignment")
    return hashlib.sha256(raw).hexdigest(), files


def shard_index(node_id: str, files: dict[str, int], fallback_byte: int) -> int:
    path = node_id.split("::", 1)[0]
    if path in files:
        return files[path] - 1
    return hashlib.sha256(path.encode()).digest()[fallback_byte] % 4
