"""Check or update the reviewed lists of API routes and of the code that decides for rooms.

Run it in backend/: `uv run python ../scripts/contracts.py check` or `update`. The update writes
the API routes again, and people review the difference in the pull request. In the room lists it
drops what the code no longer has and adds what is new as REVIEW. The check fails until a person
has written a decision in place of REVIEW.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from rooms_contract import entry_http, source_inventory, source_inventory_frontend

ROOT = Path(__file__).resolve().parents[1]
API_ROUTES = ROOT / "backend/tests/authz/openapi_new_routes.json"
CHECKS = (
    "tests/authz/test_new_route_contract.py",
    "tests/rooms/test_source_inventory.py::test_reviewed_matrix_covers_product_code",
    "tests/rooms/test_entry_inventory.py::test_registered_operations_match_room_entry_contract",
)


def merge[Key](
    reviewed: Iterable[tuple[Key, str | None]], found: list[Key]
) -> list[tuple[Key, str | None]]:
    """Keep the order and the decisions of the rows that the code still has, and every heading.

    A heading has no decision. A new row follows the row before it in the code, so that two
    branches seldom add to the same line.
    """
    sites, kept = Counter(found), Counter[Key]()
    rows: list[tuple[Key, str | None]] = []
    for key, decision in reviewed:
        if decision is not None:
            if kept[key] == sites[key]:
                continue
            kept[key] += 1
        rows.append((key, decision))
    before = None
    for key in found:
        if kept[key]:
            kept[key] -= 1
        else:
            places = (place for place, (other, _) in enumerate(rows, 1) if other == before)
            rows.insert(max(places, default=len(rows)), (key, "REVIEW"))
        before = key
    return rows


def table(path: Path, found: list[str]) -> str:
    reviewed = []
    for line in path.read_text().splitlines():
        key, _, decision = line.rpartition("\t")
        heading = line.startswith(("#", "@", "method\t"))
        reviewed.append((line, None) if heading else (key, decision))
    rows = merge(reviewed, found)
    return "".join(f"{key}\n" if text is None else f"{key}\t{text}\n" for key, text in rows)


def frontend(path: Path, found: dict[str, int]) -> str:
    records = json.loads(path.read_text())
    reviewed = [((r["file"], r["expression"], r.get("count", 1)), r["rooms"]) for r in records]
    rows = merge(reviewed, [(*name.split(" :: ", 1), count) for name, count in found.items()])
    return as_json(
        [
            {"file": file, "expression": expression, "rooms": decision}
            | ({"count": count} if count > 1 else {})
            for (file, expression, count), decision in rows
        ]
    )


def as_json(value: object, *, sort_keys: bool = False) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=sort_keys) + "\n"


def update() -> None:
    os.environ["MOLDY_DISABLE_ENV_FILE"] = "true"
    sys.path.insert(0, str(ROOT / "backend"))
    from app.config import settings
    from app.main import create_app
    from tests.authz.new_route_contract import new_route_contract

    settings.e2e_test_helpers_enabled = True
    entries = entry_http.discover(create_app())
    lists = {
        API_ROUTES: as_json(new_route_contract(), sort_keys=True),
        source_inventory.MANIFEST: table(
            source_inventory.MANIFEST, [site.key for site in source_inventory.discover(ROOT)]
        ),
        source_inventory_frontend.MANIFEST: frontend(
            source_inventory_frontend.MANIFEST, source_inventory_frontend.discover(ROOT)
        ),
        entry_http.SNAPSHOT: table(
            entry_http.SNAPSHOT,
            [
                "\t".join((method, path, ",".join(sorted(entries[method, path]))))
                for method, path in sorted(entries, key=lambda operation: operation[::-1])
            ],
        ),
    }
    changed = [path for path, text in lists.items() if text != path.read_text()]
    for path in changed:
        path.write_text(lists[path])
        print(path.relative_to(ROOT))
    if changed:
        print("git diff로 바뀐 내용을 확인하고, REVIEW가 있으면 그 자리에 판단을 적으세요")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "update"))
    if parser.parse_args().command == "update":
        update()
        return 0
    pytest = [sys.executable, "-m", "pytest", "-q", "--tb=short", "-n", "3", *CHECKS]
    return subprocess.run(pytest, cwd=ROOT / "backend", check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
