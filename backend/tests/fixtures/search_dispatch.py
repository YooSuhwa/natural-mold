"""Transport-only tests inject a scoped key. test_search_dispatch covers real S0 claims."""

from contextlib import asynccontextmanager

from app.services.research_search_policy import reserve_attempt
from app.services.search_credentials import Prepared


def transport_scope(key: str):
    @asynccontextmanager
    async def fixture(actor, provider, payload):
        endpoint = await reserve_attempt(actor, provider)
        yield Prepared(
            "test", endpoint or "https://api.tavily.com/search", key if not endpoint else ""
        )

    return fixture
