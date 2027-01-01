"""Keep commit messages and pull requests in English and in one format.

The commit-msg hook passes the message file, and the pr-format workflow passes a pull request
through the environment. Quotation marks and backticks may hold Korean text from the screen.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from pre_push_checks import changed_files

UNDONE = re.compile(r'(?:Revert|Reapply) "')
WRITTEN_BY_GIT = re.compile(rf"Merge |{UNDONE.pattern}|(?:fixup|squash|amend)! ")
BELOW_THE_MESSAGE = "\n# ------------------------ >8 ---"
SUBJECT = re.compile(r"[a-z]+(?:\([\w./-]+\))?!?: \S.*")
KOREAN = re.compile("[ㄱ-ㆎ가-힣]")
CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
QUOTED = re.compile(r"`[^`]*`|\"[^\"]*\"|“[^”]*”|\]\([^)]*\)|https?://\S+")
BLOCK_START = re.compile(r"\n(?=\n|\s*(?:[-*|]|\d+\.) )")
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
HEADING = re.compile(r"^## +(.+?) *$", re.MULTILINE)
SECTIONS = ("Why", "What changed", "Scope", "Tradeoffs", "Blast radius", "Verification")
OPTIONAL = ("Scope", "Tradeoffs")
SCREEN = re.compile(
    r"(?:frontend/src|office/src|packages)/(?!.*\.test\.).*\.(?:tsx|css)"
    r"|(?:frontend|office/src)/messages/.*"
)
UPLOADED = "https://github.com/user-attachments/assets/"
NOTHING_TO_SHOW = "no visible change"


def text_problems(subject: str, text: str) -> list[str]:
    problems = []
    if not SUBJECT.fullmatch(subject):
        problems.append(f"제목은 fix(chat): keep the draft 형식으로 씁니다: {subject}")
    blocks = BLOCK_START.split(CODE_BLOCK.sub("", text))
    prose = "\n".join(QUOTED.sub("", block) for block in blocks)
    if korean := [line.strip() for line in prose.splitlines() if KOREAN.search(line)]:
        problems.append(
            '영어로 씁니다. 화면 문구는 "저장"처럼 따옴표나 백틱으로 감쌉니다: ' + korean[0]
        )
    return problems


def commit_problems(message: str) -> list[str]:
    message = message.partition(BELOW_THE_MESSAGE)[0]
    text = "\n".join(line for line in message.splitlines() if not line.startswith("#")).strip()
    subject = text.partition("\n")[0]
    return [] if WRITTEN_BY_GIT.match(subject) else text_problems(subject, text)


def pull_request_problems(title: str, body: str, files: Iterable[str]) -> list[str]:
    if UNDONE.match(title):
        return []
    body = HTML_COMMENT.sub("", body.replace("\r", ""))
    problems = text_problems(title, f"{title}\n{body}")
    _, *parts = HEADING.split(CODE_BLOCK.sub("code", body))
    headings = [heading.capitalize() for heading in parts[::2]]
    expected = [name for name in SECTIONS if name in headings or name not in OPTIONAL]
    if headings != expected:
        problems.append(
            f"본문의 ## 제목을 {', '.join(expected)} 순서로 씁니다. "
            f"지금은 {', '.join(headings) or '제목이 없습니다'}"
        )
    problems += [
        f"{heading} 아래가 비었습니다"
        for heading, content in zip(headings, parts[1::2])
        if not content.strip()
    ]
    screens = sorted(filter(SCREEN.fullmatch, files))
    if screens and UPLOADED not in body and NOTHING_TO_SHOW not in body.lower():
        problems.append(
            f"화면 파일이 바뀌었습니다({screens[0]}). Verification에 바뀐 화면의 이미지나 영상을 "
            'gh pr edit --attach로 넣거나, 보이는 변화가 없으면 "No visible change"와 '
            "이유를 적습니다"
        )
    return problems


def main() -> int:
    if sys.argv[1] == "commit":
        problems = commit_problems(Path(sys.argv[2]).read_text(encoding="utf-8", errors="replace"))
        fix = "커밋 메시지를 고쳐 다시 커밋합니다."
    else:
        files = changed_files("HEAD^1", "HEAD")
        problems = pull_request_problems(os.environ["TITLE"], os.environ["BODY"], files)
        fix = "gh pr edit로 제목과 본문을 고칩니다. 고치면 이 검사만 다시 돌므로 push하지 않습니다."
    if problems:
        print(
            *problems,
            f"{fix} 규칙은 AGENTS.md의 '커밋과 PR'에 있습니다.",
            sep="\n",
            file=sys.stderr,
        )
    return bool(problems)


if __name__ == "__main__":
    raise SystemExit(main())
