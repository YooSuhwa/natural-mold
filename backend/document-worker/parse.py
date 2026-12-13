import asyncio
import json
import os
import sys
from pathlib import Path

from kordoc import AsyncKordocClient, KordocConfig


async def parse() -> None:
    root = Path(__file__).parent
    config = KordocConfig(
        cli=root / "node_modules/kordoc/dist/cli.js",
        env={
            "KORDOC_OFFLINE": "1",
            "KORDOC_MODEL_CACHE": os.getenv("KORDOC_MODEL_CACHE", "/models"),
        },
        max_worker_rss_bytes=1024**3,
        max_response_bytes=32 * 1024**2,
        request_timeout=55,
    )
    data = sys.stdin.buffer.read(20 * 1024**2 + 1)
    if len(data) > 20 * 1024**2:
        raise ValueError("Input too large")
    async with AsyncKordocClient(config) as client:
        result = await client.parse_bytes(data, suffix=sys.argv[1], ocr=False)
        print(json.dumps({"text": result.markdown[:2000000], "warnings": len(result.warnings)}))


if __name__ == "__main__":
    asyncio.run(parse())
