"""Summarize SpendCallback lifecycle logs. Read only. Never infer or post charges."""

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from uuid import UUID

_RECORD = re.compile(
    r"\bspend attempt event_id=([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}) "
    r"state=(started|measured|unreported|cancelled|error)\b"
)


def summarize(lines: Iterable[str], *, include_unconfirmed: bool = False) -> dict[str, object]:
    """Correlate multiple workers and rotations by event, even with overlapping logs."""
    events: dict[UUID, set[str]] = defaultdict(set)
    for line in lines:
        if match := _RECORD.search(line):
            events[UUID(match[1])].add(match[2])
    counts: Counter[str] = Counter()
    outstanding = {}
    for event, states in events.items():
        if "started" in states:
            counts["started"] += 1
        else:
            counts["missing_start"] += 1
        # A later valid receipt wins over any preceding report of missing usage.
        if "measured" in states:
            counts["measured"] += 1
            continue
        state = next((s for s in ("cancelled", "error", "unreported") if s in states), "open")
        counts[state] += 1
        if include_unconfirmed:
            outstanding[str(event)] = state
    result: dict[str, object] = {"events": len(events), "counts": dict(counts)}
    if include_unconfirmed:
        result["unconfirmed"] = outstanding
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--include-unconfirmed",
        action="store_true",
        help="Include internal event IDs requiring review",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            summarize(sys.stdin, include_unconfirmed=args.include_unconfirmed), sort_keys=True
        )
    )


if __name__ == "__main__":
    main()
