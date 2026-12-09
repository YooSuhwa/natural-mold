"""Exercise the installed hook's message-file interface."""

import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / ".husky" / "commit-msg"


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("fix(chat): preserve message order", 0),
        ("ci: collect results", 0),
        ("feat(api)!: change response shape", 0),
        ('Revert "feat(api): change response shape"', 0),
        ("Merge branch 'main'", 0),
        ("fixup! fix(chat): preserve message order", 0),
        ("[fix] changed chat", 1),
        ("fix(chat): ", 1),
        ("", 1),
    ],
)
def test_commit_subject(tmp_path: Path, subject: str, expected: int) -> None:
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text(subject + "\n\nDetails.\n")
    assert subprocess.run(["/bin/sh", HOOK, message], check=False).returncode == expected
