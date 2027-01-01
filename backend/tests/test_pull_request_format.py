"""A pull request is in English, has the agreed sections and shows a changed screen."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.script_modules import load_module

problems = load_module("message_format").pull_request_problems
TEMPLATE = Path(__file__).resolve().parents[2] / ".github/pull_request_template.md"
TITLE = "fix(chat): keep the draft after a failed send"
BODY = """## Why

A failed send cleared the composer. Closes #123

## What changed

The draft stays, and the "다시 보내기" button sends it again.

## Blast radius

The composer of every chat. Revert the commit to undo it.

## Verification

```
12 passed
```
"""
IMAGE = "![The kept draft](https://github.com/user-attachments/assets/0b7c)"
SCREEN = "frontend/src/components/chat/composer.tsx"


def _filled(name: str, text: str = "Text.") -> str:
    return f"## {name}\n\n{text}\n\n"


@pytest.mark.parametrize(
    "body",
    [
        BODY,
        BODY.replace("\n", "\r\n"),
        BODY.replace("Blast radius", "Blast Radius"),
        BODY.replace("## Blast", _filled("Scope") + _filled("Tradeoffs") + "## Blast"),
        BODY.replace("12 passed", "## 결과\n12 passed"),
        BODY + "\n### By hand\n\nSent a message with the server stopped.\n",
        BODY + "\nSee [the rules](https://github.test/AGENTS.md#커밋과-pr).\n",
    ],
    ids=[
        "minimal",
        "CRLF",
        "capitals",
        "optional sections",
        "heading in code",
        "subheading",
        "link to a Korean heading",
    ],
)
def test_agreed_format(body: str) -> None:
    assert problems(TITLE, body, []) == []


@pytest.mark.parametrize("undo", ["Revert", "Reapply"])
def test_a_revert_made_on_github_is_accepted(undo: str) -> None:
    assert problems(f'{undo} "{TITLE}"', "Reverts YooSuhwa/natural-mold#123", [SCREEN]) == []


@pytest.mark.parametrize(
    ("title", "body", "reported"),
    [
        ("Keep the draft", BODY, "Keep the draft"),
        ("fix(chat): 초안을 남김", BODY, "초안을 남김"),
        (TITLE, BODY + "\n직접 눌러 확인했습니다.\n", "직접 눌러 확인했습니다."),
        (TITLE, "", "Why, What changed, Blast radius, Verification"),
        (TITLE, BODY.replace("## Why", "## Summary"), "Summary"),
        (
            TITLE,
            _filled("Verification") + BODY.partition("## Verification")[0],
            "Verification, Why",
        ),
        (TITLE, BODY + _filled("Verification"), "Verification, Verification"),
        (TITLE, BODY.replace("```\n12 passed\n```", "<!-- What you ran -->"), "Verification 아래"),
    ],
    ids=[
        "title without a type",
        "Korean title",
        "Korean body",
        "no body",
        "other heading",
        "other order",
        "heading twice",
        "section left empty",
    ],
)
def test_reports_what_to_fix(title: str, body: str, reported: str) -> None:
    [problem] = problems(title, body, [])
    assert reported in problem


@pytest.mark.parametrize(
    "file",
    [
        SCREEN,
        "office/src/style.css",
        "office/src/messages/ko.json",
        "frontend/messages/ko.json",
        "packages/moldy-character/a.tsx",
    ],
)
def test_changed_screen_is_shown_or_explained(file: str) -> None:
    [problem] = problems(TITLE, BODY, ["backend/app/main.py", file])
    assert file in problem
    assert problems(TITLE, BODY + IMAGE, [file]) == []
    assert problems(TITLE, BODY + "No visible change: only the props were renamed.", [file]) == []


@pytest.mark.parametrize(
    "file", ["frontend/src/components/chat/composer.test.tsx", "frontend/src/lib/api.ts"]
)
def test_other_files_need_no_image(file: str) -> None:
    assert problems(TITLE, BODY, [file]) == []


def test_template_reports_every_section_that_is_still_empty() -> None:
    found = problems(TITLE, TEMPLATE.read_text(encoding="utf-8"), [SCREEN])
    empty = ["Why", "What changed", "Blast radius", "Verification"]
    assert found[:-1] == [f"{name} 아래가 비었습니다" for name in empty]
    assert SCREEN in found[-1]
