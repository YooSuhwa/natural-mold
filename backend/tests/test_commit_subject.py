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
        ("squash! fix(chat): preserve message order", 0),
        ("amend! fix(chat): preserve message order", 0),
        ("[fix] changed chat", 1),
        ("Fix(chat): preserve message order", 1),
        ("fix(chat): ", 1),
        ("", 1),
        ("fix(chat): 순서를 지킴", 1),
        ("fix(채팅): preserve message order", 1),
        ('fix(chat): rename "저장" to "보내기"', 0),
        ('Revert "fix(chat): 순서를 지킴"', 0),
        ("fixup! fix(chat): 순서를 지킴", 0),
    ],
)
def test_commit_subject(tmp_path: Path, subject: str, expected: int) -> None:
    assert _commit(tmp_path, subject + "\n\nDetails.\n") == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("The draft was lost after a failed send.", 0),
        ("The button says `저장` and the toast says “저장했습니다”.", 0),
        ("```\n안건을 정리해줘\n```", 0),
        ("실패한 뒤에도 초안을 남깁니다.", 1),
        ('The "저장" 버튼 was hidden.', 1),
        ("# 커밋할 변경 사항:\n#\t수정함: chat.py", 0),
        ("# ------------------------ >8 ------------------------\n+label = 저장", 0),
    ],
    ids=["English", "quoted", "code", "Korean", "half quoted", "git status", "git commit -v"],
)
def test_commit_body(tmp_path: Path, body: str, expected: int) -> None:
    assert _commit(tmp_path, f"fix(chat): keep the draft\n\n{body}\n") == expected


def _commit(folder: Path, text: str) -> int:
    message = folder / "COMMIT_EDITMSG"
    message.write_text(text, encoding="utf-8")
    return subprocess.run(["/bin/sh", HOOK, message], check=False).returncode
