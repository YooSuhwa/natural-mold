"""Give a client the cookie its browser would hold after starting this OAuth sign-in."""

from fastapi import Response
from httpx import AsyncClient
from httpx import Request as Sent
from httpx import Response as Received

from app.credentials.oauth_browser import remember_browser


def started_by(client: AsyncClient, state: str) -> None:
    response = Response()
    remember_browser(response, "http://test/api/oauth2-credential/callback", state)
    client.cookies.extract_cookies(
        Received(200, headers=response.raw_headers, request=Sent("POST", client.base_url))
    )
