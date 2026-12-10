"""Current organization cookie matches the authentication transport contract."""

from uuid import uuid4

import pytest
from fastapi import Response

from app.auth.cookies import ACTIVE_ORG_COOKIE, clear_auth_cookies, set_active_org_cookie
from app.config import settings


def test_active_org_cookie_uses_authentication_security_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr(settings, "cookie_samesite", "strict")
    monkeypatch.setattr(settings, "cookie_domain", "moldy.example.com")
    response = Response()
    set_active_org_cookie(response, uuid4())
    cookie = response.headers["set-cookie"]
    assert all(
        token in cookie
        for token in (
            ACTIVE_ORG_COOKIE,
            "HttpOnly",
            "Secure",
            "SameSite=strict",
            "Path=/",
            "Domain=moldy.example.com",
            f"Max-Age={settings.refresh_token_expire_days * 86400}",
        )
    )


def test_logout_clears_active_org_cookie_with_matching_domain_and_security(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr(settings, "cookie_samesite", "strict")
    monkeypatch.setattr(settings, "cookie_domain", "moldy.example.com")
    response = Response()
    clear_auth_cookies(response)
    cookie = next(
        value for value in response.headers.getlist("set-cookie") if ACTIVE_ORG_COOKIE in value
    )
    assert all(
        token in cookie
        for token in (
            "Max-Age=0",
            "Secure",
            "SameSite=strict",
            "Path=/",
            "Domain=moldy.example.com",
        )
    )
