from typing import Any
from uuid import UUID

from httpx import AsyncClient


async def reviewed_root(
    client: AsyncClient, item_id: str | UUID, headers: dict[str, str], previous: str | None = None
) -> dict[str, Any]:
    response = await client.post(
        f"/api/marketplace/items/{item_id}/install-plan",
        headers=headers,
        json={"installation_id": previous},
    )
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["enabled"] and [row["path"] for row in view["dependencies"]] == ["root"]
    return {k: view[k] for k in ("plan_id", "digest", "client_request_id")} | {"consents": ["root"]}
