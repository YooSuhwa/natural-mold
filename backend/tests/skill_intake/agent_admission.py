import asyncio
from uuid import UUID


async def quoted_request(client, path, request):
    estimate = await client.post(f"{path}/estimate", json=request)
    assert estimate.status_code == 200, estimate.text
    quote = estimate.json()
    submission = {
        **request,
        "paid_consent": True,
        "external_consent": True,
        **({"command_consent": True} if request.get("kind") == "agent" else {}),
        "quote_id": quote["quote_id"],
        "expires_at": quote["expires_at"],
        "budget_usd": quote["maximum_usd"],
    }
    return quote, submission


async def submit_agent(client, path, *, options=None, copies=1):
    request = {"version": 2, "kind": "agent", "case_indexes": [2, 7], **(options or {})}
    quote, submission = await quoted_request(client, path, request)
    assert quote["kind"] == "agent"
    responses = await asyncio.gather(
        *(client.post(f"{path}/runs", json=submission) for _ in range(copies))
    )
    for response in responses:
        assert response.status_code == 201, response.text
        assert response.json()["kind"] == "agent"
    ids = {UUID(response.json()["id"]) for response in responses}
    assert len(ids) == 1
    return ids.pop(), quote, submission
