"""Compare a real one-item listing with a 50-item listing in enforced sharing mode."""

import asyncio
import json
from pathlib import Path

import httpx
from room_http import checked, login


async def _fetch_pages(api_url: str, fixture: dict) -> None:
    async with httpx.AsyncClient(base_url=api_url, trust_env=False, timeout=30) as client:
        await login(client, fixture["owner"], fixture["org_id"])
        pages = []
        room_a = fixture["rooms"]["a"]
        for limit, search in ((1, room_a["name"]), (1, None), (50, None)):
            params = {"limit": str(limit)}
            if search:
                params["search"] = search
            response = await checked(
                client,
                "GET",
                "/api/rooms",
                200,
                params=params,
                headers={"X-Moldy-Room-List-Budget": "measure", "Accept-Encoding": "identity"},
            )
            ids = [row["id"] for row in response.json()["items"]]
            if len(ids) != limit or len(set(ids)) != limit:
                raise AssertionError(f"Expected {limit} distinct rooms in the authenticated list")
            pages.append(ids)
        if pages[0] != [room_a["id"]]:
            raise AssertionError("The named singleton control did not find room A")
        if pages[1][0] != pages[2][0]:
            raise AssertionError("Changing the page size changed the first room")


def verify_budget(api_url: str, fixture: dict, metrics_file: Path) -> dict:
    start = metrics_file.stat().st_size if metrics_file.exists() else 0
    asyncio.run(_fetch_pages(api_url, fixture))
    with metrics_file.open("rb") as metrics:
        metrics.seek(start)
        samples = [json.loads(line) for line in metrics]
    selections = [(sample["limit"], sample["filtered"]) for sample in samples]
    if selections != [(1, True), (1, False), (50, False)]:
        raise AssertionError("Missing per-request room-list counters")

    for sample in samples:
        if sample["status"] != 200 or sample["sql_statements"] == 0:
            raise AssertionError(f"Listing did not exercise the measured application/DB: {sample}")
        if sample["returned_rooms_checked_in_batches"] != sample["limit"]:
            raise AssertionError(f"Visible rooms lacked batched OpenFGA can_view checks: {sample}")
        # The candidate query reads 50 at a time. A second batch may supply has_more.
        if sample["room_single_checks"] or not 1 <= len(sample["room_view_batch_sizes"]) <= 2:
            raise AssertionError(f"Room checks were not batched by candidate page: {sample}")
        if sample["max_repeated_sql_shape"] >= 50:
            raise AssertionError(f"The same SQL statement ran for every candidate: {sample}")
    singleton, _, large = samples
    if singleton["distinct_rooms_checked_in_batches"] != 1:
        raise AssertionError(f"Singleton control did not narrow the candidates: {singleton}")
    sql_growth = large["sql_statements"] - singleton["sql_statements"]
    # The lookahead and scoped revocation-overlay reads are per-page work.
    if sql_growth > 5:
        raise AssertionError(f"SQL work grew beyond a second candidate page: {samples}")
    operations_growth = sum(large["openfga_requests"].values()) - sum(
        singleton["openfga_requests"].values()
    )
    if operations_growth > 1:
        raise AssertionError(f"OpenFGA calls grew beyond the lookahead batch: {samples}")
    return {"pages": samples, "sql_growth": sql_growth, "openfga_calls_growth": operations_growth}
