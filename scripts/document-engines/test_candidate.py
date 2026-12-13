import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import candidate


class CandidateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.active = Path(tmp.name) / "candidate.json"
        self.previous = self.active.with_name("previous.json")
        self.enterContext(patch.object(candidate, "require_images"))
        self.enterContext(patch.object(candidate, "qualify"))
        self.enterContext(
            patch.object(
                candidate,
                "check_web",
                side_effect=lambda slides, *_: {"slides": {}} if slides else {},
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                DOCUMENT_ENGINE_IMAGE="office",
                DOCUMENT_HANGUL_IMAGE="hangul",
            )
        )

    def select(self, *args):
        with patch.object(sys, "argv", ["candidate.py", str(self.active.parent), *args]):
            candidate.main()

    def test_restore_legacy_and_chart_candidates(self):
        self.select("--with-slides")
        old = json.loads(self.active.read_bytes())
        self.assertIs(old.pop("slide_charts"), False)
        legacy = (json.dumps(old, indent=2, sort_keys=True) + "\n").encode()
        self.active.write_bytes(legacy)
        self.select("--with-slides", "--with-slide-charts")
        current = self.active.read_bytes()
        self.assertIs(json.loads(current)["slide_charts"], True)
        self.assertEqual(self.previous.read_bytes(), legacy)
        self.select("--rollback")
        self.assertEqual(self.active.read_bytes(), legacy)
        self.select("--rollback")
        self.assertEqual(self.active.read_bytes(), current)

    def test_missing_viewer_keeps_candidate_intact(self):
        self.select("--with-slides")
        original = self.active.read_bytes()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            self.select("--with-slide-charts")
        self.assertEqual(caught.exception.code, 2)
        self.previous.write_text(json.dumps({"web": {}, "slide_charts": True}))
        with self.assertRaisesRegex(SystemExit, "slides viewer"):
            self.select("--rollback")
        self.assertEqual(self.active.read_bytes(), original)
