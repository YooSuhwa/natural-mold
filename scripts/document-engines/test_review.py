import copy
import tempfile
import unittest
from pathlib import Path

import review


class BrowserReportTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            "status": "passed",
            "lane": "scripted",
            "project": "scripted-full",
            "executed_ids": [
                "scripted-full::e2e/document-artifact-viewers.spec.ts::" + s + " case"
                for s in review.CASES
            ],
            "cleanup": {"check" + str(i): True for i in range(10)},
            "unexpected_failures": [],
            "retries": 0,
            "export_tree_sha256": "a" * 64,
            "run_id": "id",
        }
        self.report["selected_ids"] = list(self.report["executed_ids"])
        self.results = {
            "stats": {"expected": len(review.CASES), "skipped": 0, "flaky": 0, "unexpected": 0},
            "config": {"metadata": dict.fromkeys(review.REQUIRED, True)},
        }

    def test_receipt_is_a_checklist_not_a_human_approval(self):
        record = review.record(self.report, self.results)
        self.assertEqual(
            set(record["formats"]), {"docx", "pptx", "xlsx", "hwp", "hwpx", "html", "md", "pdf"}
        )
        for item in record["formats"].values():
            self.assertTrue(item["checks"])
            self.assertEqual(item["review"], "pending")

    def test_reject_missing_scenario_even_if_runner_succeeded(self):
        self.report["executed_ids"].pop()
        self.report["selected_ids"].pop()
        self.results["stats"]["expected"] -= 1
        with self.assertRaisesRegex(SystemExit, "scenario"):
            review.record(self.report, self.results)

    def test_block_retries_incomplete_cleanup_and_disabled_features(self):
        for changes in ({"retries": 1}, {"cleanup": {}}, {"status": "failed"}):
            with self.assertRaisesRegex(SystemExit, "run"):
                review.record({**self.report, **changes}, self.results)
        for key in review.REQUIRED:
            altered = copy.deepcopy(self.results)
            altered["config"]["metadata"][key] = False
            with self.assertRaisesRegex(SystemExit, "disabled"):
                review.record(self.report, altered)

    def test_wrong_worker_or_mismatched_pdf_version_blocks_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bun.lock").write_text("test")
            frontend = root / "frontend"
            package = frontend / "node_modules/pdfjs-dist"
            web = frontend / "public/vendor/pdfjs/1.2.3"
            (package / "build").mkdir(parents=True)
            (frontend / "package.json").write_text('{"dependencies":{"pdfjs-dist":"1.2.3"}}')
            (package / "package.json").write_text('{"version":"1.2.3"}')
            (package / "build/pdf.mjs").write_bytes(b"module")
            for area in (web, package):
                for name in ("cmaps", "standard_fonts", "wasm", "iccs"):
                    (area / name).mkdir(parents=True)
                    (area / name / "asset").write_bytes(b"data")
            for area in (web, package / "build"):
                (area / "pdf.worker.min.mjs").write_bytes(b"worker")
            before = review.pdf_viewer(root)
            self.assertEqual(before["version"], "1.2.3")
            (web / "pdf.worker.min.mjs").write_bytes(b"old")
            with self.assertRaisesRegex(SystemExit, "Unexpected PDF"):
                review.pdf_viewer(root)
            (package / "package.json").write_text('{"version":"1.2.2"}')
            with self.assertRaisesRegex(SystemExit, "changed"):
                review.pdf_viewer(root)
