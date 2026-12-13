import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from record_review import archive


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.run_id = "1" * 32
        candidate = "a" * 64
        self.receipt = self.root / "reviews" / candidate / f"{self.run_id}.json"
        self.receipt.parent.mkdir(parents=True)
        self.receipt.write_text(
            json.dumps(
                {
                    "manifest": ".omo/evidence/project-restart-consolidated-roadmap/"
                    + f"document-{self.run_id}.json",
                    "candidate_sha256": candidate,
                    "bundle": {"reader": "test"},
                    "pdf_viewer": {"version": "test"},
                    "formats": {"pdf": {"checks": ["synthetic"], "review": "pending"}},
                }
            )
        )
        self.decision = {
            "receipt_sha256": hashlib.sha256(self.receipt.read_bytes()).hexdigest(),
            "format": "pdf",
            "reviewer": "fixture",
            "reference": "fixture-123",
            "verdict": "rejected",
            "reviewed_at": "2026-01-01T00:00:00Z",
        }
        self.enterContext(patch("review.validated", return_value=(candidate, {"reader": "test"})))
        self.enterContext(patch("review.pdf_viewer", return_value={"version": "test"}))

    def test_replaying_same_decision_preserves_the_receipt_and_previous_result(self):
        path = archive(self.root, self.run_id, self.decision)
        self.assertEqual(path, archive(self.root, self.run_id, self.decision))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            archive(self.root, self.run_id, {**self.decision, "verdict": "approved"})
        self.assertEqual(json.loads(path.read_text()), self.decision)
        self.assertEqual(
            json.loads(self.receipt.read_text())["formats"]["pdf"]["review"], "pending"
        )

    def test_changed_evidence_unreviewed_files_and_incomplete_decisions_are_rejected(self):
        for field, value in [
            ("receipt_sha256", "b" * 64),
            ("format", "../pdf"),
            ("reviewed_at", "2026-01-02"),
            ("reference", " "),
            ("verdict", "pending"),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                archive(self.root, self.run_id, {**self.decision, field: value})
        self.receipt.write_text(self.receipt.read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            archive(self.root, self.run_id, self.decision)
        self.assertFalse(self.receipt.with_suffix(".decisions").exists())
