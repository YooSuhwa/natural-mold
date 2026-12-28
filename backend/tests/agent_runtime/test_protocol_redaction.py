"""Regression tests for protocol trace redaction.

Guards two confirmed flaws in the original ``protocol_redaction``:

1. Over-redaction — substring key matching scrubbed debug-critical keys
   (``session_id``, ``token_count``, ``possession`` ...). Now keys are
   matched on word boundaries and usage metrics are explicitly safe.
2. Leak paths — secrets only redacted when a sensitive key sat directly
   before the value. A value-based masking layer now catches bare
   ``Bearer`` tokens, JWTs, ``sk-`` keys, ``moldy_at=`` cookies and URL
   userinfo credentials regardless of the surrounding key.
"""

from __future__ import annotations

import json
import string
import time
from hashlib import shake_256

import pytest

from app.agent_runtime.protocol_redaction import (
    REDACTED_SENSITIVE_FIELD,
    _is_sensitive_protocol_key,
    redact_protocol_data,
    unfinished_key,
)

SAFE_KEYS = [
    "session_id",
    "session_count",
    "token_count",
    "tokens_used",
    "possession",
    "my_secretary",
    "cookies_enabled",
    "total_tokens",
    "prompt_tokens",
    "reasoning_tokens",
    "input_token_details",
    "output_token_details",
    "usage",
    "usage_metadata",
]


SENSITIVE_KEYS = [
    "api_key",
    "access_token",
    "client_secret",
    "password",
    "authorization",
    "Authorization",
    "Set-Cookie",
    "proxy-authorization",
    "csrf_token",
    "refresh_token",
    "cookie",
    "session_token",
]


@pytest.mark.parametrize("key", SAFE_KEYS)
def test_safe_keys_are_not_sensitive(key: str) -> None:
    assert _is_sensitive_protocol_key(key) is False


@pytest.mark.parametrize("key", SENSITIVE_KEYS)
def test_sensitive_keys_are_detected(key: str) -> None:
    assert _is_sensitive_protocol_key(key) is True


def test_mapping_redacts_secrets_and_keeps_metrics() -> None:
    payload = {
        "session_id": "abc-123",
        "token_count": 42,
        "tokens_used": 99,
        "possession": "valuable",
        "my_secretary": "Pat",
        "cookies_enabled": True,
        "usage": {"total_tokens": 8, "prompt_tokens": 3},
        "api_key": "sk-abcdef0123456789abcdef",
        "access_token": "a-real-access-token",
        "headers": {
            "Authorization": "Bearer xyz",
            "Cookie": "moldy_at=abc",
            "User-Agent": "safe-agent",
        },
    }

    result = redact_protocol_data("values", payload)

    assert result["session_id"] == "abc-123"
    assert result["token_count"] == 42
    assert result["tokens_used"] == 99
    assert result["possession"] == "valuable"
    assert result["my_secretary"] == "Pat"
    assert result["cookies_enabled"] is True
    assert result["usage"] == {"total_tokens": 8, "prompt_tokens": 3}
    assert result["headers"]["User-Agent"] == "safe-agent"

    assert result["api_key"] == REDACTED_SENSITIVE_FIELD
    assert result["access_token"] == REDACTED_SENSITIVE_FIELD
    assert result["headers"]["Authorization"] == REDACTED_SENSITIVE_FIELD
    assert result["headers"]["Cookie"] == REDACTED_SENSITIVE_FIELD


def test_serialized_header_value_pair_is_masked() -> None:
    payload = {"name": "authorization", "value": "Bearer eyJabc.def.ghi"}
    result = redact_protocol_data("values", payload)
    assert "eyJabc.def.ghi" not in json.dumps(result)
    assert result["value"].startswith("Bearer <redacted>")


def test_bare_bearer_token_in_string_is_masked() -> None:
    secret = "moldy-super-secret-bearer-token-value"
    result = redact_protocol_data("debug_traces", f"Authorization: Bearer {secret}")
    assert secret not in result
    assert "Bearer <redacted>" in result


def test_bare_jwt_in_string_is_masked() -> None:
    jwt = (
        "eyJhbGciOiJIUzI1NiJ9"
        ".eyJzdWIiOiIxMjM0NTY3ODkwIn0"
        ".dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    result = redact_protocol_data("debug_traces", f"token is {jwt} here")
    assert jwt not in result
    assert REDACTED_SENSITIVE_FIELD in result


def test_openai_style_key_in_string_is_masked() -> None:
    key = "sk-proj-abcdefABCDEF0123456789abcdefABCDEF0123"
    result = redact_protocol_data("debug_traces", f"using key {key} now")
    assert key not in result
    assert REDACTED_SENSITIVE_FIELD in result


_ALNUM = string.ascii_letters + string.digits
_URL_SAFE = f"{_ALNUM}-_"
PROVIDER_KEYS = {
    "openai": ("sk-", _ALNUM, 48),
    "openai project": ("sk-proj-", _URL_SAFE, 156),
    "openai service account": ("sk-svcacct-", _URL_SAFE, 156),
    "openai admin": ("sk-admin-", _URL_SAFE, 156),
    "anthropic": ("sk-ant-api03-", _URL_SAFE, 95),
    "openrouter": ("sk-or-v1-", "0123456789abcdef", 64),
    "google": ("AIza", _URL_SAFE, 35),
}


@pytest.mark.parametrize("form", PROVIDER_KEYS)
@pytest.mark.parametrize(
    "around",
    [
        "key {} now",
        "키는{}입니다",
        "OPENAI={}",
        "/{}/",
        "my_{}",
        r'{{"stdout":"목록\n{}"}}',
        r"이름\t{}",
        "q=a%0A{}",
        "\x1b[32m{}\x1b[0m",
        "\x1b[1;31m{}\x1b[0m",
        "\x1b[38;5;196m{}\x1b[0m",
        "\x1b[m{}",
        "\x1b[K{}",
        r"이름\u000a{}",
        r"이름\x0a{}",
        "q=a%20{}",
        "q=%22{}%22",
        "key%3D{}",
    ],
)
def test_no_part_of_a_provider_key_is_left(form: str, around: str) -> None:
    start, characters, length = PROVIDER_KEYS[form]
    for n in range(200):
        made = shake_256(f"{form}{n}".encode()).digest(length)
        key = start + "".join(characters[byte % len(characters)] for byte in made)
        shown = redact_protocol_data("messages", around.format(key))
        assert shown == around.format(REDACTED_SENSITIVE_FIELD), key
        named = redact_protocol_data("messages", {"found": {around.format(key): 1}})
        assert named == {"found": {shown: 1}}, key


@pytest.mark.parametrize(
    "text",
    [
        "https://news.example.com/sk-hynix-posts-record-operating-profit-2026",
        "sk-telecom-ai-data-center-plan-2026.pdf",
        "class sk-loading-bounce-animation-wrapper",
        "disk-0123456789abcdef0123456789abcdef",
        "AIzawa Hiroshi and AI-assistant-for-everyone-in-the-company",
        "sk-1234",
        r"C:\new\task-list-for-the-release-notes-2026",
        r"제목\nsk-hynix-posts-record-operating-profit",
    ],
)
def test_words_that_only_begin_like_a_key_stay(text: str) -> None:
    assert redact_protocol_data("messages", text) == text


@pytest.mark.parametrize(
    ("text", "held"),
    [
        ("키는 sk-", "sk-"),
        ("키는 sk-proj-ab_c", "sk-proj-ab_c"),
        ("키는sk", "sk"),
        ("a s", "s"),
        ("생성형 AI", "AI"),
        ("key=AIzaSy0", "AIzaSy0"),
        ("key sk-abc ", ""),
        (r"목록\nsk-ab", "sk-ab"),
        ("목록\\", "\\"),
        ("q=a%0", "%0"),
        ("\x1b[1;31", ";31"),
        ("\x1b[38;5;196", ";196"),
        (r"목록\u00", r"\u00"),
        ("q=a%2", "%2"),
        ("진행률 50%입니다", ""),
        (r"C:\new\task-", ""),
        ("disk", ""),
        ("CIA", ""),
        ("", ""),
    ],
)
def test_text_still_arriving_is_held_only_where_a_key_may_begin(text: str, held: str) -> None:
    assert text[unfinished_key(text) :] == held


def test_nonstandard_cookie_token_name_is_masked() -> None:
    for cookie in ("moldy_at", "moldy_rt", "moldy_csrf"):
        value = f"{cookie}=secret-cookie-payload-value"
        result = redact_protocol_data("debug_traces", value)
        assert "secret-cookie-payload-value" not in result
        assert result == f"{cookie}=<redacted>"


def test_url_userinfo_credentials_are_masked() -> None:
    url = "http://admin:hunter2pass@internal.example.com/path"
    result = redact_protocol_data("debug_traces", url)
    assert "hunter2pass" not in result
    assert "admin" not in result
    assert result == "http://<redacted>@internal.example.com/path"


def test_assignment_secret_in_string_is_masked() -> None:
    result = redact_protocol_data("debug_traces", "api_key=sk-abcdef0123456789abcdef")
    assert "sk-abcdef0123456789abcdef" not in result
    assert REDACTED_SENSITIVE_FIELD in result


@pytest.mark.parametrize(
    "raw",
    [
        "Authorization: Bearer moldy-super-secret-bearer-token-value",
        "Authorization: Bearer eyJabc.def.ghi",
        "Authorization: Bearer sk-proj-AAAA1111BBBB2222CCCC3333",
        "Bearer aB3kLm9Qp5Rs7Tv1Wx+yz/0123==",
    ],
)
def test_m2_bearer_tightened_still_masks_real_tokens(raw: str) -> None:
    token = raw.split("Bearer ", 1)[1]
    result = redact_protocol_data("debug_traces", raw)
    assert token not in result
    assert "Bearer <redacted>" in result


@pytest.mark.parametrize(
    ("raw", "preserved_tail"),
    [
        ('header "Bearer abc123token"; next=value', '"; next=value'),
        ("Bearer abc123token,next-element", ",next-element"),
        ("(Bearer eyJabc.def.ghi)", ")"),
        ("{Bearer sometoken12345}", "}"),
    ],
)
def test_m2_bearer_tightened_preserves_trailing_delimiters(raw: str, preserved_tail: str) -> None:
    result = redact_protocol_data("debug_traces", raw)
    assert "Bearer <redacted>" in result
    assert result.endswith(preserved_tail)


def test_m2_bearer_does_not_eat_following_json_field() -> None:
    raw = '{"auth":"Bearer abc123tokenvalue","next":"keep-me"}'
    result = redact_protocol_data("debug_traces", raw)
    assert "abc123tokenvalue" not in result
    assert "keep-me" in result


def test_m2_bearer_body_is_linear_on_adversarial_run() -> None:
    blob = "Bearer " + "aA0-_." * 12000
    start = time.process_time()
    redact_protocol_data("custom", {"detail": blob})
    elapsed = time.process_time() - start
    assert elapsed < 1.0, f"Bearer redaction took {elapsed:.2f}s — possible ReDoS regression"


@pytest.mark.parametrize(
    ("raw", "leaked_tail"),
    [
        ("... Bearer v2.local.abcDEF#sha256sum and then", "#sha256sum"),
        ("Bearer tok%enWith%percent next", "%percent"),
        ("Bearer a&b&c&d after", "&b&c&d"),
        ("Bearer p|q|r done", "|q|r"),
        ("Bearer x!y!z end", "!y!z"),
        ("Bearer foo(bar*baz tail", "(bar*baz"),
        ("Bearer one@two@three rest", "@two@three"),
    ],
)
def test_bearer_special_char_body_is_fully_masked(raw: str, leaked_tail: str) -> None:
    result = redact_protocol_data("debug_traces", raw)
    assert "Bearer <redacted>" in result
    assert leaked_tail not in result


def test_bearer_leading_quote_in_prose_is_residual_not_masked() -> None:
    raw = 'Bearer "opaquetoken123" downstream'
    result = redact_protocol_data("debug_traces", raw)
    assert result == raw

    keyed = redact_protocol_data("values", {"authorization": 'Bearer "opaquetoken123"'})
    assert keyed["authorization"] == REDACTED_SENSITIVE_FIELD


def test_normal_prose_is_untouched() -> None:
    prose = (
        "The session lasted two hours and we used 42 tokens to summarize the "
        "secretary's notes about the upcoming possession hearing."
    )
    result = redact_protocol_data("debug_traces", prose)
    assert result == prose


def test_plain_url_without_credentials_is_untouched() -> None:
    url = "https://api.example.com/v1/resource?id=42"
    result = redact_protocol_data("debug_traces", url)
    assert result == url


@pytest.mark.parametrize("method", ["values", "updates"])
def test_state_snapshot_output_matches_key_redaction(method: str) -> None:
    payload = {
        "messages": [{"role": "user", "content": "hi"}],
        "session_id": "keep-me",
        "api_key": "leak-me",
        "nested": {"refresh_token": "secret", "total_tokens": 5},
    }
    result = redact_protocol_data(method, payload)
    assert result == {
        "messages": [{"role": "user", "content": "hi"}],
        "session_id": "keep-me",
        "api_key": REDACTED_SENSITIVE_FIELD,
        "nested": {"refresh_token": REDACTED_SENSITIVE_FIELD, "total_tokens": 5},
    }


CAMEL_CASE_SENSITIVE_KEYS = [
    "sessionToken",
    "XAuthToken",
    "authToken",
    "xApiKey",
    "accessToken",
    "refreshToken",
    "csrfToken",
    "IDToken",
    "SSOToken",
    "JWTSecret",
    "OAUTHToken",
    "URLSecret",
]


@pytest.mark.parametrize("key", CAMEL_CASE_SENSITIVE_KEYS)
def test_camel_case_sensitive_keys_are_redacted(key: str) -> None:
    assert _is_sensitive_protocol_key(key) is True


def test_camel_case_opaque_token_value_does_not_leak() -> None:
    result = redact_protocol_data("values", {"sessionToken": "9f3a2bRANDOMopaque1234567890"})
    assert result == {"sessionToken": REDACTED_SENSITIVE_FIELD}


@pytest.mark.parametrize(
    "dsn",
    [
        "postgres://user:p4ss@host/db",
        "redis://user:secretpw@host:6379",
        "mongodb://admin:topsecret@host",
    ],
)
def test_dsn_userinfo_password_is_masked(dsn: str) -> None:
    rendered = json.dumps(redact_protocol_data("custom", {"detail": dsn}))
    assert "p4ss" not in rendered
    assert "secretpw" not in rendered
    assert "topsecret" not in rendered
    assert "<redacted>" in rendered


def test_plain_url_without_credentials_is_preserved() -> None:
    result = redact_protocol_data("custom", {"detail": "https://api.example.com/v1?id=42"})
    assert result == {"detail": "https://api.example.com/v1?id=42"}


@pytest.mark.parametrize(
    "blob",
    [
        "token" + "a0_" * 20000,
        "a" * 60000,
        "deadbeef" * 12000,
        "sk-" * 20000,
        "sk-ab-" * 10000 + " ",
        "AIza-" * 12000,
    ],
)
def test_redaction_is_not_quadratic(blob: str) -> None:
    start = time.process_time()
    redact_protocol_data("custom", {"detail": blob})
    elapsed = time.process_time() - start
    assert elapsed < 1.0, f"redaction took {elapsed:.2f}s — possible ReDoS regression"
