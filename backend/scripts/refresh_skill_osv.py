"""Explicit local refresh of the two public OSV archives. No user data is sent."""

import argparse
import asyncio
import base64
import hashlib
import json
import tempfile
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from app.config import settings
from app.outbound.client import outbound_http_client
from app.skills.intake import osv, scanner

LIMIT = 512 * 1024**2


async def download(client, root: Path, ecosystem: str) -> tuple[str, datetime]:
    if ecosystem not in osv.ECOSYSTEMS:
        raise ValueError("unsupported ecosystem")
    path = root / ecosystem / "all.zip"
    path.parent.mkdir()
    url = f"https://osv-vulnerabilities.storage.googleapis.com/{ecosystem}/all.zip"
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        headers = response.headers
        size = int(headers["content-length"])
        if not 0 < size <= LIMIT or headers.get("content-encoding", "identity") != "identity":
            raise ValueError("invalid OSV download size or encoding")
        modified = parsedate_to_datetime(headers["last-modified"]).astimezone(UTC)
        # GCS supplies a transport checksum. Independently hash the received bytes for storage.
        transport = hashlib.md5(usedforsecurity=False)
        sha = hashlib.sha256()
        with path.open("xb") as stream:
            async for chunk in response.aiter_raw():
                if stream.tell() + len(chunk) > size:
                    raise ValueError("OSV archive exceeds declared size")
                transport.update(chunk)
                sha.update(chunk)
                stream.write(chunk)
        expected = "md5=" + base64.b64encode(transport.digest()).decode("ascii")
        if path.stat().st_size != size or expected not in {
            item.strip() for item in headers.get("x-goog-hash", "").split(",")
        }:
            raise ValueError("OSV transfer checksum mismatch")
    return sha.hexdigest(), modified


async def check_samples(root: Path) -> None:
    old = settings.skill_osv_root
    settings.skill_osv_root = str(root / "stage" / "current")
    try:
        for eco in osv.ECOSYSTEMS:
            pkg = root / ("sample-" + eco)
            pkg.mkdir()
            (pkg / "SKILL.md").write_text(
                "---\nname: sample\ndescription: Offline verification sample\n---\nSample."
            )
            if eco == "PyPI":
                (pkg / "requirements.txt").write_text("requests==2.19.0\n")
            else:
                (pkg / "package.json").write_text(
                    json.dumps(
                        {
                            "name": "sample",
                            "version": "1.0.0",
                            "dependencies": {"lodash": "4.17.10"},
                        }
                    )
                )
            report = await scanner.scan(pkg, {})
            if not report["complete"] or not any(x["rule_id"] == "SC4" for x in report["findings"]):
                raise ValueError(f"{eco} offline sample did not match")
    finally:
        settings.skill_osv_root = old


async def refresh(directory: Path):
    if not scanner.configured():
        raise ValueError("Install the pinned skill inspector image before refreshing OSV.")
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as work:
        root = Path(work)
        hashes = {}
        # A stale upstream archive must not get another week just because it was copied.
        stamp = datetime.now(UTC)
        async with (
            asyncio.timeout(600),
            outbound_http_client(
                https_only=True,
                ssrf_guard=True,
                environment_proxies=False,
                follow_redirects=False,
                timeout=60,
                headers={"Accept-Encoding": "identity"},
            ) as client,
        ):
            for eco in osv.ECOSYSTEMS:
                hashes[eco], updated = await download(client, root, eco)
                stamp = min(stamp, updated)
        await asyncio.to_thread(osv.activate, root, root / "stage", stamp, hashes)
        await check_samples(root)
        return await asyncio.to_thread(osv.activate, root, directory, stamp, hashes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", required=True)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(asyncio.run(refresh(args.directory.resolve())))
