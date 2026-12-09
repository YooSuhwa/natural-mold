import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LINT = Path(__file__).with_name("lint.py").resolve()


class CommentRatchetTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.file = self.repo / "feature.py"
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.file.write_text("# legacy\nx = 1\ny = 2\nz = 3\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def check(self, expected: int, *args: str) -> str:
        result = subprocess.run(
            [sys.executable, LINT, *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return result.stdout

    def test_line_shift_and_comment_like_strings_are_allowed(self) -> None:
        self.file.write_text('x = "# text"\n' + self.file.read_text())
        self.check(0)

    def test_identical_comment_may_move_within_its_file(self) -> None:
        self.file.write_text("x = 1\ny = 2\n# legacy\nz = 3\n")
        self.check(0)

    def test_directives_and_licenses_do_not_grant_prose_allowances(self) -> None:
        self.file.write_text("# SPDX-License-Identifier: MIT\nx = 1  # noqa: F841\n")
        self.check(0)
        self.file.write_text(self.file.read_text() + "# new explanation\n")
        self.assertIn("feature.py:3:", self.check(1))

    def test_vendored_comment_is_checked_when_moved_into_owned_code(self) -> None:
        vendor = self.repo / "vendor"
        vendor.mkdir()
        (vendor / "copied.py").write_text("# upstream\n")
        self.check(0)
        self.git("add", "vendor/copied.py")
        self.git("commit", "-qm", "vendor")
        self.git("mv", "vendor/copied.py", "owned.py")
        self.assertIn("owned.py:1:", self.check(1, "--staged"))

    def test_removing_comment_does_not_buy_different_comment(self) -> None:
        self.file.write_text("x = 1  # changed\n")
        self.assertIn("feature.py:1:", self.check(1))

    def test_commit_permanently_retires_comment(self) -> None:
        self.file.write_text("x = 1\n")
        self.git("commit", "-qam", "retire")
        self.file.write_text("# legacy\nx = 1\n")
        self.check(1)

    def test_untracked_files_checked_except_when_staged_only(self) -> None:
        self.file.unlink()
        (self.repo / "other.ts").write_text("// legacy\nconst n = 0\n")
        self.assertIn("other.ts:1:", self.check(1))
        self.check(0, "--staged")

    def test_uses_index_content_in_staged_mode(self) -> None:
        self.file.write_text("# new\nx = 2\n")
        self.git("add", "feature.py")
        self.file.write_text("x = 2\n")
        self.assertIn("feature.py:1:", self.check(1, "--staged"))
        self.check(0)

    def test_renamed_file_keeps_only_its_original_comments(self) -> None:
        self.git("mv", "feature.py", "moved file.py")
        self.check(0, "--staged")
        moved = self.repo / "moved file.py"
        moved.write_text(moved.read_text() + "# legacy\n")
        self.assertIn("moved file.py:5:", self.check(1))

    def test_explicit_base_covers_committed_violations(self) -> None:
        self.file.write_text("# new\nx = 1\n")
        self.git("commit", "-qam", "changed")
        self.check(0)
        self.assertIn("feature.py:1:", self.check(1, "--base", "HEAD^"))

    def test_links_are_never_read_as_source(self) -> None:
        self.file.unlink()
        self.file.symlink_to(self.repo / "absent")
        self.check(0)
        self.git("add", "feature.py")
        self.check(0, "--staged")


if __name__ == "__main__":
    unittest.main()
