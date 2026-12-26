"""A relay exclusively for the synthetic loopback upstream used in contract tests."""

import os

import uvicorn

from moldy_mcp_runtime import relay
from moldy_mcp_runtime.app import create_app


async def fixture_destination(host: str) -> str:
    if host != "127.0.0.1":
        raise relay.Refused(502, "only local test fixtures are available")
    return host


if __name__ == "__main__":
    relay.checked_destination = fixture_destination
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=int(os.environ.get("MCP_RUNTIME_PORT", "8096")),
        proxy_headers=False,
    )
