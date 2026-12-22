"""Failure output of CI checks must explain the failure without credentials."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from ci_failure_output import announce, describe_failure, hide_credentials  # noqa: E402


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("dsn postgresql+asyncpg://moldy:canary@127.0.0.1:5432/db", "dsn [address]"),
        ("at redis://:canary@localhost:6379/0 now", "at [address] now"),
        ("Cookie: theme=dark; moldy_at=canary", "Cookie: [hidden]"),
        ("{'authorization': 'Bearer canary'}", "{'authorization': [hidden]"),
        ("sent Bearer canary.canary to it", "sent Bearer [hidden] to it"),
        ("{'refresh_token': 'canary', 'id': 3}", "{'refresh_token': [hidden], 'id': 3}"),
        ("Settings(jwt_secret='canary', port=1)", "Settings(jwt_secret=[hidden], port=1)"),
        ("OPENAI_API_KEY=canary next", "OPENAI_API_KEY=[hidden] next"),
        ("ENCRYPTION_KEYS=k1:canary,k2:canary", "ENCRYPTION_KEYS=[hidden]"),
        (
            "access_key='canary' secret_key='canary' private_key='canary'",
            "access_key=[hidden] secret_key=[hidden] private_key=[hidden]",
        ),
        ("Token(access_token=b'canary')", "Token(access_token=[hidden])"),
        (r'body "{\"password\": \"canary\"}"', r'body "{\"password\": [hidden]}"'),
        ("got a-eyJhbGciOiJI.canary.canary", "got a-[hidden]"),
        ("got sk-canary-0123456789", "got [hidden]"),
        ("password given-canary was rejected", "password [hidden] was rejected"),
        ("\x1b[31mE   red\x1b[0m", "E   red"),
        ("https://moldy.localhost/agents?page=2", "https://moldy.localhost/agents?page=2"),
        ("FAILED tests/test_token_refresh.py::TestToken::test_secret", None),
        ("E   assert token is None", None),
        ("E   assert cookie == expected", None),
        ("tiktoken==0.12.0", None),
    ],
)
def test_only_credentials_are_hidden(text: str, shown: str | None) -> None:
    assert hide_credentials(text, "given-canary") == (shown or text)


def test_token_that_pytest_split_over_lines_is_hidden_and_the_diff_stays() -> None:
    diff = (
        "E     -     'expected'\n"
        "E     +     b'moldy_at=eyJhbGciOiJI.canary'\n"
        "E     +     b'canary-canary'\n"
        "E     +     b'canary.canary; HttpOnly',\n"
        "E     +     'other'"
    )

    assert hide_credentials(diff).splitlines() == [
        "E     -     'expected'",
        "E     +     b'moldy_at=[hidden]; HttpOnly',",
        "E     +     'other'",
    ]


@pytest.mark.parametrize(
    ("longrepr", "reason"),
    [
        (SimpleNamespace(reprcrash=SimpleNamespace(message="Error: why\nmore")), "Error: why"),
        ("[XPASS(strict)] fixed\nmore", "[XPASS(strict)] fixed"),
        (
            "file a.py, line 2\nE       fixture 'x' not found\n>       others",
            "fixture 'x' not found",
        ),
        ("Hint: names\nE     File a.py\nE   SyntaxError: bad", "SyntaxError: bad"),
    ],
)
def test_failure_is_described_by_the_line_that_says_why(longrepr: object, reason: str) -> None:
    assert (
        describe_failure("tests/a.py::test_a", longrepr) == f"FAILED tests/a.py::test_a - {reason}"
    )


def test_the_first_error_reaches_the_run_page_only_in_ci(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lines: list[str] = []
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    announce("local", lines.append)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    announce("100%\ntoken=canary", lines.append)

    assert lines == ["::error::100%25%0Atoken=[hidden]"]
    assert summary.read_text() == "```text\n100%\ntoken=[hidden]\n```\n"
