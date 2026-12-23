"""scripts/contracts.py updates the reviewed lists without losing a decision."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from contracts import frontend, table  # noqa: E402
from rooms_contract import entry_http, source_inventory  # noqa: E402
from rooms_contract import source_inventory_frontend as frontend_inventory  # noqa: E402


def test_update_leaves_the_lists_alone_when_the_code_did_not_change() -> None:
    _, rows = source_inventory.read_manifest()
    source, entries = source_inventory.MANIFEST, entry_http.SNAPSHOT
    operations = [line.rsplit("\t", 1)[0] for line in entries.read_text().splitlines()[1:]]
    records = json.loads(frontend_inventory.MANIFEST.read_text())
    counts = {f"{r['file']} :: {r['expression']}": r.get("count", 1) for r in reversed(records)}

    assert table(source, sorted(site for site, _ in rows)) == source.read_text()
    assert table(entries, sorted(operations)) == entries.read_text()
    assert frontend(frontend_inventory.MANIFEST, counts) == frontend_inventory.MANIFEST.read_text()


def test_update_drops_old_rows_and_puts_new_ones_after_their_neighbor(tmp_path: Path) -> None:
    listed = tmp_path / "source.tsv"
    listed.write_text(
        "# Heading\n@keep\tMeaning\n"
        "b.py\tf\tstays\tkeep\nb.py\tf\tgone\tkeep\n"
        "@late\tMeaning\n"
        "a.py\tf\tfirst\tlate\na.py\tf\ttwice\tlate\n"
    )
    found = ["a.py\tf\tfirst", "a.py\tf\tnew", "a.py\tf\ttwice", "a.py\tf\ttwice", "b.py\tf\tstays"]
    assert table(listed, found) == (
        "# Heading\n@keep\tMeaning\n"
        "b.py\tf\tstays\tkeep\n"
        "@late\tMeaning\n"
        "a.py\tf\tfirst\tlate\na.py\tf\tnew\tREVIEW\n"
        "a.py\tf\ttwice\tlate\na.py\tf\ttwice\tREVIEW\n"
    )


def test_update_asks_for_a_new_decision_when_an_entry_reads_other_inputs(tmp_path: Path) -> None:
    listed = tmp_path / "entries.tsv"
    listed.write_text(
        "method\tpath\tinputs\troom\n"
        "GET\t/api/a\tpath.thread_id\tdeny-room-id\n"
        "GET\t/api/b\trelated\tomit-room\n"
    )
    found = ["GET\t/api/a\tpath.thread_id,query.chat_id", "GET\t/api/b\trelated"]
    assert sorted(table(listed, found).splitlines()) == [
        "GET\t/api/a\tpath.thread_id,query.chat_id\tREVIEW",
        "GET\t/api/b\trelated\tomit-room",
        "method\tpath\tinputs\troom",
    ]


def test_update_asks_for_a_new_decision_when_frontend_code_is_repeated(tmp_path: Path) -> None:
    listed = tmp_path / "frontend.json"
    records = [
        {"file": "a.ts", "expression": "x :: y", "rooms": "Keep x."},
        {"file": "b.ts", "expression": "z", "rooms": "Keep z.", "count": 2},
    ]
    listed.write_text(json.dumps(records))
    assert json.loads(frontend(listed, {"a.ts :: x :: y": 2, "b.ts :: z": 2})) == [
        records[1],
        {"file": "a.ts", "expression": "x :: y", "rooms": "REVIEW", "count": 2},
    ]


def test_a_list_with_an_open_review_is_rejected(tmp_path: Path) -> None:
    source, frontend_list = tmp_path / "source.tsv", tmp_path / "frontend.json"
    source.write_text(source_inventory.MANIFEST.read_text() + "a.py\tf\tnew\tREVIEW\n")
    with pytest.raises(ValueError, match="Unreviewed policy for a.py"):
        source_inventory.read_manifest(source)

    records = json.loads(frontend_inventory.MANIFEST.read_text())
    frontend_list.write_text(json.dumps([records[0] | {"rooms": "REVIEW"}, *records[1:]]))
    with pytest.raises(ValueError, match="Missing Rooms expectation"):
        frontend_inventory.inventory(ROOT, frontend_list)
