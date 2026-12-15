from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD, _redact_sensitive_string


def test_large_inline_image_cannot_hide_surrounding_secrets():
    image = "aZ03" * 300_000 + "=="
    data = f"password=pw, image {image} token=hello"
    assert _redact_sensitive_string(data) == (
        f"password={REDACTED_SENSITIVE_FIELD}, image {image} token={REDACTED_SENSITIVE_FIELD}"
    )


def test_assignment_scan_keeps_existing_long_key_semantics():
    from app.agent_runtime.protocol_redaction import SENSITIVE_ASSIGNMENT_RE

    key = "attachment" * 8 + "_api_key"
    text = key + ' = "secret"'
    match = SENSITIVE_ASSIGNMENT_RE.match(text)
    assert match and match.end() == len(text)
    assert _redact_sensitive_string(text) == key + ' = "<redacted>"'
