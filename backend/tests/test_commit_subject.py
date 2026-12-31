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
        ('Reapply "feat(api): change response shape"', 0),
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
        ("```\n안건을\n\n정리해줘\n```", 0),
        ('It says "보내지 못했습니다.\n다시 시도해 주세요." and keeps the draft.', 0),
        ("See https://github.test/AGENTS.md#커밋과-pr for the rules.", 0),
        ("See [the rules](AGENTS.md#커밋과-pr).", 0),
        ('A 13" screen cut it off.\n\nThe "저장" button fits now.', 0),
        ('- A 13" screen cut it off.\n- The "저장" button fits now.', 0),
        ('1. A 13" screen cut it off.\n2. The "저장" button fits now.', 0),
        ("실패한 뒤에도 초안을 남깁니다.", 1),
        ('The "저장" 버튼 was hidden.', 1),
        ("# 커밋할 변경 사항:\n#\t수정함: chat.py", 0),
        ("# ------------------------ >8 ------------------------\n+label = 저장", 0),
    ],
    ids=[
        "English",
        "quoted",
        "code",
        "quoted over two lines",
        "address",
        "link",
        "unpaired mark in a paragraph",
        "unpaired mark in a list",
        "unpaired mark in a numbered list",
        "Korean",
        "half quoted",
        "git status",
        "git commit -v",
    ],
)
def test_commit_body(tmp_path: Path, body: str, expected: int) -> None:
    assert _commit(tmp_path, f"fix(chat): keep the draft\n\n{body}\n") == expected


def test_diff_in_another_encoding(tmp_path: Path) -> None:
    diff = "\n# ------------------------ >8 ------------------------\n+저장"
    assert _commit(tmp_path, "fix(chat): keep the draft\n" + diff, encoding="euc-kr") == 0


def _commit(folder: Path, text: str, encoding: str = "utf-8") -> int:
    message = folder / "COMMIT_EDITMSG"
    message.write_text(text, encoding=encoding)
    return subprocess.run(["/bin/sh", HOOK, message], check=False).returncode
