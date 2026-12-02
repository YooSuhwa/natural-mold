"""Measure normal 1:1 AG-UI reads on the dedicated Rooms benchmark stack."""

import argparse
import asyncio
import json
import math
import os
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import httpx


def distribution(values: list[float]) -> dict:
    ordered = sorted(values)
    return {
        "n": len(values),
        **{
            label: round(ordered[math.ceil(q * len(ordered)) - 1], 3) if ordered else None
            for label, q in (("p50", 0.50), ("p95", 0.95), ("max", 1.0))
        },
    }


@dataclass
class Reader:
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    status: int | None = None
    admission_ms: float | None = None
    headers_ms: float | None = None
    first_frame_ms: float | None = None
    decision: str | None = None
    started: bool = False
    error: str | None = None
    protected: bool | None = None
    applied: dict[str, float] = field(default_factory=dict)


async def consume(
    client: httpx.AsyncClient,
    fixture,
    reader: Reader,
    delay: float,
) -> None:
    await asyncio.sleep(delay)
    sent = time.perf_counter()
    path = f"/api/conversations/{fixture.conversation_id}/ag-ui/stream"
    try:
        async with client.stream("GET", path, params={"runId": fixture.public_id}) as response:
            reader.status = response.status_code
            reader.headers_ms = (time.perf_counter() - sent) * 1000
            reader.decision = response.headers.get("X-Moldy-Verify-Admission")
            reader.admission_ms = float(response.headers["X-Moldy-Verify-Admission-Wait-Ms"])
            if reader.status != 200:
                return
            reader.protected = "x-moldy-output-policy-version" in response.headers
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                if reader.first_frame_ms is None:
                    reader.first_frame_ms = (time.perf_counter() - sent) * 1000
                if event["type"] == "RUN_STARTED":
                    reader.started = True
                    reader.ready.set()
                elif event["type"] == "TEXT_MESSAGE_CONTENT":
                    # Application of a decoded AG-UI event to this client's in-memory state.
                    reader.applied.setdefault(event["delta"], time.time())
                elif event["type"] in {"RUN_FINISHED", "RUN_ERROR"}:
                    reader.error = event.get("code", event["type"])
                    return
            reader.error = "unexpected_eof"
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        reader.error = type(exc).__name__
    finally:
        reader.ready.set()


async def trial(state: dict, *, enabled: bool, n: int, spacing: float, seconds: int) -> dict:
    from journal_fixture import start
    from metrics import Sampler
    from stack import authenticated_client

    fixture = await start(state["agent_id"], enforced=enabled, user_id=state["user_id"])
    readers = [Reader() for _ in range(n)]
    tasks = []
    commits = {}
    phases = {}
    try:
        seed, _ = await fixture.append()
        async with (
            await authenticated_client(state) as session,
            httpx.AsyncClient(
                base_url=state["api_url"],
                cookies=session.cookies,
                headers={"Authorization": session.headers["Authorization"]}
                if "Authorization" in session.headers
                else {},
                limits=httpx.Limits(max_connections=max(n, 1), max_keepalive_connections=0),
                timeout=httpx.Timeout(90.0, read=None),
                trust_env=False,
            ) as client,
        ):
            # Verify the isolated admission boundary on one real GET before any group starts.
            probe_path = f"/api/conversations/{fixture.conversation_id}/ag-ui/stream"
            async with (
                asyncio.timeout(15),
                client.stream("GET", probe_path, params={"runId": fixture.public_id}) as response,
            ):
                response.raise_for_status()
                if not response.headers.get("X-Moldy-Verify-Admission"):
                    raise RuntimeError("Missing the dedicated server admission wrapper")
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        break
            meter = Sampler(state)
            await meter.start()
            try:
                tasks = [
                    asyncio.create_task(consume(client, fixture, reader, i * spacing))
                    for i, reader in enumerate(readers)
                ]
                if readers:
                    waits = [asyncio.create_task(r.ready.wait()) for r in readers]
                    _, pending = await asyncio.wait(waits, timeout=100)
                    for waiter in pending:
                        waiter.cancel()
                    await asyncio.gather(*waits, return_exceptions=True)
                    for reader, task in zip(readers, tasks, strict=True):
                        if not reader.ready.is_set():
                            reader.error = "admission_deadline"
                            task.cancel()
            finally:
                phases["open"] = await meter.stop()
            # Wait for initial replay to drain before collecting steady-state samples.
            until = time.monotonic() + 25
            while any(r.started and not r.error and seed not in r.applied for r in readers):
                if time.monotonic() >= until:
                    break
                await asyncio.sleep(0.1)
            if (
                n
                and all(r.status == 200 for r in readers)
                and not any(seed in r.applied for r in readers)
            ):
                raise RuntimeError("No subscribed client applied the initial journal marker")
            if any(r.status == 200 and r.protected != enabled for r in readers):
                raise RuntimeError("Subscriber response policy differs from requested condition")
            for phase in ("idle", "events"):
                meter = Sampler(state)
                await meter.start()
                begin = time.monotonic()
                try:
                    for second in range(seconds):
                        if phase == "events":
                            marker, committed_at = await fixture.append()
                            commits[marker] = committed_at
                        await asyncio.sleep(max(0, begin + second + 1 - time.monotonic()))
                finally:
                    phases[phase] = await meter.stop()
            # Exclude catch-up from the fixed-duration SQL/CPU sample, as in the old baseline.
            until = time.monotonic() + 45
            while any(
                r.started and not r.error and commits.keys() - r.applied.keys() for r in readers
            ):
                if time.monotonic() >= until:
                    break
                await asyncio.sleep(0.1)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await fixture.close()
    delays = [
        (reader.applied[marker] - commit) * 1000
        for reader in readers
        for marker, commit in commits.items()
        if marker in reader.applied
    ]
    return {
        "phase_metrics": phases,
        "http": dict(Counter(str(r.status or "no_headers") for r in readers)),
        "reader_errors": dict(Counter(r.error for r in readers if r.error)),
        "admission_decisions": dict(Counter(str(r.decision) for r in readers)),
        "max_opening_handshakes": 4,
        "server_admission_wait_ms": distribution(
            [r.admission_ms for r in readers if r.admission_ms is not None]
        ),
        "headers_ms": distribution([r.headers_ms for r in readers if r.headers_ms is not None]),
        "first_frame_ms": distribution(
            [r.first_frame_ms for r in readers if r.first_frame_ms is not None]
        ),
        "commit_to_client_apply_ms": distribution(delays),
        "writes": len(commits),
        "readers_started": sum(r.started for r in readers),
        "readers_with_all_writes": sum(
            r.started and commits.keys() <= r.applied.keys() for r in readers
        ),
        "missing_marker_deliveries": sum(r.started for r in readers) * len(commits) - len(delays),
        "intentional_503": sum(
            r.status == 503 and r.decision in {"deadline", "full"} for r in readers
        ),
        "policy_header_matching_200": sum(r.protected == enabled for r in readers),
        "rooms_queue_bytes": None,
    }


def verified_state(path: Path) -> dict:
    state = json.loads(path.read_text())
    if urlparse(state["api_url"]).hostname != "127.0.0.1":
        raise ValueError("Expected the dedicated loopback API")
    pg = urlparse(state["pg_dsn"])
    if pg.hostname != "127.0.0.1" or "rooms" not in pg.path or "e2e" not in pg.path:
        raise ValueError("Expected the dedicated Rooms test database")
    app_env = json.loads(Path(state["backend_env_file"]).read_text())
    os.environ.update(app_env)
    sys.path[:0] = app_env["PYTHONPATH"].split(os.pathsep)
    return state


def verify_trial(result: dict) -> None:
    if (
        result["readers_started"] + result["intentional_503"] != result["readers"]
        or result["reader_errors"]
        or result["missing_marker_deliveries"]
        or any(phase["pool_queue"]["queue_timeouts"] for phase in result["phase_metrics"].values())
    ):
        raise RuntimeError("Stopped after an incomplete trial or pool timeout; see captured trial")


def save_result(path: Path, result: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(result, indent=2) + "\n")
    temporary.replace(path)


async def matrix(args: argparse.Namespace) -> None:
    state = verified_state(args.state)
    from solo import run_solo
    from stack import set_policy

    args.out.mkdir(parents=True, exist_ok=True)
    for enabled in args.policies:
        policy = "enforce" if enabled == "on" else "off"
        await set_policy(state, enabled == "on")
        for rep in args.repetitions:
            solo_path = args.out / f"{policy}-solo-{rep}.json"
            if args.solo_samples:
                if solo_path.exists():
                    solo = json.loads(solo_path.read_text())
                else:
                    solo = await run_solo(state, samples=args.solo_samples)
                    save_result(solo_path, solo)
                    print(f"completed {solo_path.name}", flush=True)
                if solo["failures"]:
                    raise RuntimeError(f"Solo chat/write regression in {solo_path.name}")
            for n in args.readers:
                for admission in args.admission:
                    path = args.out / f"{policy}-{n}-{admission}-{rep}.json"
                    if path.exists():
                        existing = json.loads(path.read_text())
                        if existing["seconds_per_phase"] != args.seconds:
                            raise ValueError(
                                "Use a fresh output directory for a different duration"
                            )
                        verify_trial(existing)
                        continue
                    print(f"starting {path.name}", flush=True)
                    result = await trial(
                        state,
                        enabled=enabled == "on",
                        n=n,
                        spacing=0.12 if admission == "staggered" else 0.0,
                        seconds=args.seconds,
                    )
                    result.update(
                        policy=policy,
                        readers=n,
                        admission=admission,
                        repetition=rep,
                        seconds_per_phase=args.seconds,
                    )
                    save_result(path, result)
                    print(f"finished {path.name} {result['http']}", flush=True)
                    verify_trial(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path, help="Isolated stack's private.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--policies", choices=["off", "on"], nargs="+", default=["off", "on"])
    parser.add_argument("--repetitions", type=int, nargs="+", default=[1, 2, 3])
    parser.add_argument(
        "--readers",
        type=int,
        choices=[0, 1, 10, 50, 100],
        nargs="+",
        default=[0, 10, 50, 100],
    )
    parser.add_argument(
        "--admission",
        choices=["staggered", "simultaneous"],
        nargs="+",
        default=["staggered", "simultaneous"],
    )
    parser.add_argument("--seconds", type=int, choices=range(1, 11), default=10)
    parser.add_argument("--solo-samples", type=int, default=20)
    asyncio.run(matrix(parser.parse_args()))
