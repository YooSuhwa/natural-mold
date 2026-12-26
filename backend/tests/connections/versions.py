"""Use the caller's last account snapshot for an explicitly intended edit."""

from httpx import AsyncClient


async def connection_headers(client: AsyncClient) -> dict[str, str]:
    current = await client.get("/api/credential-bindings")
    assert current.status_code == 200, current.text
    return {"If-Match": current.headers["etag"]}
