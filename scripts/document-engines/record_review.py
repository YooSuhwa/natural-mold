"""Archive an existing human review reference without changing release or runtime settings."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import review


def archive(folder: Path, run: str, decision: dict) -> Path:
    if not re.fullmatch("[a-f0-9]{32}", run):
        raise ValueError("Invalid review run")
    digest, bundle = review.validated(folder / "candidate.json")
    path = folder / "reviews" / digest / f"{run}.json"
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if (
        receipt["candidate_sha256"] != digest
        or receipt["bundle"] != bundle
        or receipt["pdf_viewer"] != review.pdf_viewer()
        or receipt["manifest"]
        != f".omo/evidence/project-restart-consolidated-roadmap/document-{run}.json"
        or hashlib.sha256(raw).hexdigest() != decision.get("receipt_sha256")
    ):
        raise ValueError("Review evidence changed")
    if set(decision) != {
        "receipt_sha256",
        "format",
        "reviewer",
        "reference",
        "verdict",
        "reviewed_at",
    }:
        raise ValueError("Provide only the documented review fields")
    for value in decision.values():
        if (
            not isinstance(value, str)
            or not value.strip()
            or not value.isprintable()
            or len(value) > 256
        ):
            raise ValueError("Review fields must be concise and non-empty")
    ext = decision["format"]
    if ext not in {item for formats in review.CASES.values() for item in formats}:
        raise ValueError("Unknown document format")
    if not receipt["formats"][ext]["checks"] or decision["verdict"] not in ("approved", "rejected"):
        raise ValueError("Missing checks or invalid decision")
    reviewed = datetime.fromisoformat(decision["reviewed_at"])
    if reviewed.tzinfo is None or reviewed > datetime.now(UTC):
        raise ValueError("Expected an existing review time with timezone")
    folder = path.with_suffix(".decisions")
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f"{ext}.json"
    data = (json.dumps(decision, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=folder) as pending:
        pending.write(data)
        pending.flush()
        try:
            os.link(pending.name, target)
        except FileExistsError:
            if target.is_symlink() or target.read_bytes() != data:
                raise ValueError("Conflicting review already recorded. Run a new review.") from None
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("run")
    parser.add_argument("decision", type=Path)
    args = parser.parse_args()
    record = archive(args.directory, args.run, json.loads(args.decision.read_text()))
    print(f"Archived reference only: {record}")


if __name__ == "__main__":
    main()
