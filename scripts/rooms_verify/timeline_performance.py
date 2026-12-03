"""S10 and S11 against two real local replicas with ordinary authenticated readers."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from functools import wraps
from pathlib import Path
from typing import Any

import httpx
from app.schemas.conversation_gate import (
    ConversationGateConfig,
    ConversationGateSettingsOut,
    GatePath,
)
from room_http import login
from timeline_performance_control import normal_turn, ordinary_subscriptions
from timeline_performance_window import Timing, distribution, measure_window
from timeline_policy_config import _company_admin
from work_fixture_seed import _isolated_admin


def _save(output: Path, name: str, result: dict[str, Any]) -> None:
    destination = output / name
    temp = destination.with_suffix(".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    temp.replace(destination)


type Probe = Callable[..., Awaitable[dict[str, Any]]]


def _record_failure(name: str) -> Callable[[Probe], Probe]:
    def wrap(probe: Probe) -> Probe:
        @wraps(probe)
        async def recorded(
            fixture: Any, stack: Any, output: Path, *, cohort: Any, policy: str
        ) -> dict[str, Any]:
            try:
                return await probe(fixture, stack, output, cohort=cohort, policy=policy)
            except (Exception, asyncio.CancelledError) as error:
                path = output / name
                details = (
                    json.loads(path.read_bytes())
                    if path.exists()
                    else {"policy": policy}
                )
                details["status"] = "failed"
                details["error_type"] = type(error).__name__
                _save(output, name, details)
                raise

        return recorded

    return wrap


def _check_lane(
    fixture: Any,
    stack: Any,
    cohort: Any,
    policy: str,
    *,
    reader_counts: tuple[int, ...] = (100,),
) -> Timing:
    if len(set(stack.api_bases)) != 2 or policy not in {"off", "enforce"}:
        raise ValueError(
            "Expected two independent isolated replicas and a measured policy"
        )
    for base in stack.api_bases:
        _isolated_admin(base)
    size = len(cohort.readers)
    if size not in reader_counts or len({r.user_id for r in cohort.readers}) != size:
        raise ValueError(
            f"Expected different ordinary users in a cohort of size {reader_counts}"
        )
    if any(r.tenant_id != fixture.tenant_id for r in cohort.readers):
        raise ValueError("Reader cohort spans companies")
    return Timing.configured()


async def _normal_series(cohort: Any, policy: str, timing: Timing) -> dict[str, dict]:
    # Identical identities, payload, rate, replica split and number of real
    # create/write/readback operations in each solo and mixed-workload series.
    # Each turn creates its own conversation. A slow response must not suppress
    # subsequent offers or reduce the number measured during the write window.
    interval = timing.steady / timing.chat_samples
    turns = []
    async with asyncio.TaskGroup() as group:
        next_offer = time.monotonic()
        for i in range(timing.chat_samples):
            await asyncio.sleep(max(0, next_offer - time.monotonic()))
            next_offer = time.monotonic() + interval
            turns.append(group.create_task(normal_turn(cohort.control, i % 2, policy)))
    samples = [turn.result() for turn in turns]
    return {key: distribution([row[key] for row in samples]) for key in samples[0]}


async def _policy(fixture: Any, mode: str, *, rooms: bool) -> dict[str, Any]:
    config = ConversationGateConfig(
        web_mode="enforce" if mode == "enforce" else "off",
        prohibit_original=mode == "enforce",
        required_detector="common",
        on_detection="redact",
    )
    account = await _company_admin(fixture)
    async with httpx.AsyncClient(
        base_url=fixture.api_base, timeout=20, trust_env=False
    ) as client:
        await login(client, account, str(fixture.org_id))
        path = f"/api/tenants/{fixture.tenant_id}/guardrails/conversation-gate"
        response = await client.get(path)
        response.raise_for_status()
        current = ConversationGateSettingsOut.model_validate_json(response.content)
        paths: list[GatePath] = ["web_ingress", "web_output"]
        if rooms:
            paths.extend(["room_ingress", "room_output"])
        if current.configured != config or any(
            current.effective[key] != mode for key in paths
        ):
            raise ValueError(
                "Effective product paths do not share the requested policy"
            )
        return {
            "policy_version": current.policy_version,
            "configured_policy": current.configured.model_dump(mode="json"),
            "effective_paths": {key: current.effective[key] for key in paths},
        }


@_record_failure("performance-control.json")
async def verify_control(
    fixture: Any,
    stack: Any,
    output: Path,
    *,
    cohort: Any,
    policy: str,
) -> dict[str, Any]:
    timing = _check_lane(fixture, stack, cohort, policy)
    receipt = {
        "policy": policy,
        **await _policy(fixture, policy, rooms=False),
        "api_replicas": 2,
        "active_room_streams": 0,
        "ordinary_chat_measurement": {
            "turns_per_series": timing.chat_samples,
            "offer_interval_seconds": timing.steady / timing.chat_samples,
            "target_ratio": timing.normal_target_ratio,
            "acceptance_limit_ratio": timing.normal_limit_ratio,
            "percentile": "nearest-rank p95, submit to terminal",
        },
        "control": (
            "Ordinary AG-UI reads of seeded active runs. Separate HTTP chat turns use the worker "
            "and a scripted model."
        ),
        "status": "running",
        "windows": {},
    }
    _save(output, "performance-control.json", receipt)
    # Warm model/runtime caches equally; the first cold-start is not timed.
    await normal_turn(cohort.control, 0, policy)
    receipt["normal_chat"] = await _normal_series(cohort, policy, timing)
    _save(output, "performance-control.json", receipt)
    for tabs in (False, True):
        name = "same_owner_100_tabs" if tabs else "independent_100"
        async with ordinary_subscriptions(
            stack.api_bases[0], cohort.readers, mode=policy, same_account=tabs
        ) as active:
            receipt["windows"][name] = await measure_window(stack, active, timing.idle)
        result = receipt["windows"][name]
        if result["pool_timeouts"] or result["total_selects"] <= 0:
            raise ValueError("The paired private control has failed requests or no SQL")
        if result["accepted_reader_seconds"] < timing.idle * 100 - 1:
            raise ValueError("The ordinary controls did not remain subscribed")
        _save(output, "performance-control.json", receipt)
    receipt["status"] = "passed"
    _save(output, "performance-control.json", receipt)
    return receipt


async def _other_traffic(cohort: Any) -> dict:
    from timeline_performance_trials import post_once

    # These two ordinary accounts are outside the measured room. The other
    # company's requests use its own agent, cookies, conversation and room.
    result: dict[str, list[float]] = {"same_tenant_other_room": [], "other_tenant": []}
    start = time.monotonic()
    for index in range(12):
        await asyncio.sleep(max(0, start + index * 4 - time.monotonic()))
        for label, actor in (
            ("same_tenant_other_room", cohort.control),
            ("other_tenant", cohort.other_tenant),
        ):
            then = time.monotonic_ns()
            http = actor.client(index % 2)
            detail = await http.get(f"/api/conversations/{actor.conversation_id}")
            detail.raise_for_status()
            if detail.json()["id"] != str(actor.conversation_id):
                raise ValueError("Unrelated chat returned another conversation")
            await post_once(http, actor.room_id)
            result[label].append((time.monotonic_ns() - then) / 1e6)
    return {key: distribution(values) for key, values in result.items()}


async def _mixed_traffic(
    cohort: Any, policy: str, report: dict[str, Any], timing: Timing
) -> None:
    async with asyncio.TaskGroup() as group:
        normal = group.create_task(_normal_series(cohort, policy, timing))
        other = group.create_task(_other_traffic(cohort))
    report["mixed_chat"] = normal.result()
    report["other_traffic"] = other.result()


async def _idle_transactions(stack: Any) -> list[dict]:
    transactions = await stack.observations.idle_transactions()
    owners = {row["pid"]: f"api-{row['replica']}" for row in stack.history}
    owners.update({row["pid"]: "worker" for row in stack.worker.history})
    owners[os.getpid()] = "fixture"
    lsof = shutil.which("lsof")
    for row in transactions:
        port = row.get("port")
        if not lsof or not isinstance(port, int) or not 0 < port < 65536:
            continue
        proc = await asyncio.create_subprocess_exec(
            lsof,
            "-nP",
            "-t",
            f"-iTCP:{port}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        output, _ = await proc.communicate()
        row["local_owners"] = sorted(
            {
                owners[int(pid)]
                for pid in output.split()
                if pid.isdigit() and int(pid) in owners
            }
        )
    return transactions


async def _released(stack: Any) -> dict:
    deadline = time.monotonic() + 10
    last = {}
    while time.monotonic() < deadline:
        state = await stack.measure()
        last = {
            "idle_in_transaction": state["idle_in_transaction"],
            "replicas": [
                {
                    "active_room_loops": len(r["room_readers"]),
                    **{
                        key: r[key]
                        for key in (
                            "room_queues",
                            "room_subscribers",
                            "queued_candidates",
                            "queued_outbound",
                            "queued_bytes",
                            "room_db_sections",
                        )
                    },
                }
                for r in state["replicas"]
            ],
        }
        if last["idle_in_transaction"] == 0 and all(
            value == 0 for r in last["replicas"] for value in r.values()
        ):
            return last
        await asyncio.sleep(0.2)
    last["open_transactions"] = await _idle_transactions(stack)
    raise RuntimeError(
        f"Resources remaining ten seconds after the last disconnect: {last}"
    )


async def _human_only_effects(fixture: Any, cohort: Any) -> dict:
    from app.models.room_work import RoomAssignment, RoomRequest
    from app.models.room_work_execution import RoomAssignmentRun
    from app.models.token_usage import TokenUsage
    from sqlalchemy import func, select

    rooms = (cohort.shared_room_id, *cohort.sharded_room_ids, cohort.control.room_id)
    async with fixture.db("manager") as db:
        counts = {}
        for model, key in (
            (RoomRequest, "requests"),
            (RoomAssignment, "assignments"),
            (RoomAssignmentRun, "physical_runs"),
            (TokenUsage, "billings"),
        ):
            counts[key] = await db.scalar(
                select(func.count())
                .select_from(model)
                .where(model.tenant_id == fixture.tenant_id, model.room_id.in_(rooms))
            )
        if any(counts.values()):
            raise RuntimeError(
                "Human-only posts or reconnections created agent work or billing"
            )
        return counts


def _thresholds(receipt: dict[str, Any], timing: Timing) -> list[str]:
    trials = receipt["trials"]
    failures = []
    for label, trial in trials.items():
        for phase in ("idle", "steady"):
            window = trial[phase]
            if window["pool_timeouts"] or any(
                max(r["peak_room_db_sections"], r["process_max_room_db_sections"])
                > timing.database_limit
                for r in window["replicas"]
            ):
                failures.append(f"{label}: pool timeout / Room DB budget")
            if any(
                n != 1
                for r in window["replicas"]
                for n in r["peak_room_reader_loops"].values()
            ):
                failures.append(
                    f"{label}: multiple shared readers for one room and replica"
                )
            assigned_rooms = 10 if label == "shards_100" else 1
            if any(
                len(r["peak_room_reader_loops"]) != assigned_rooms
                for r in window["replicas"]
            ):
                failures.append(f"{label}: missing shared reader for a subscribed room")
        if trial["commit_to_client_apply_ms"]["p95"] > timing.latency_ms:
            failures.append(f"{label}: commit-to-apply p95")
        if trial["first_to_last_post_start_s"] > timing.steady + 1:
            failures.append(f"{label}: steady workload did not sustain one post/second")
    hot = trials["shared_100"]["idle"]
    small = trials["shared_10"]["idle"]
    # An asynchronous timer can straddle one timestamp boundary on each replica.
    # Normalize by the actual window; compare both readers per replica separately.
    for idx in range(2):
        for key in ("journal_selects", "watermark_batches"):
            # The empty, caught-up journal uses durable watermark reads. A quiet
            # room can execute no page SELECTs at all while polling those counters.
            base = small["replicas"][idx]
            loaded = hot["replicas"][idx]
            if key == "watermark_batches" and min(base[key], loaded[key]) <= 0:
                failures.append(f"replica {idx}: idle journal watermark not observed")
            # Compare complete one-second ticks on the API's sampling clock.
            # Depending on phase, a window includes floor(duration) or ceil(duration) ticks.
            durations = (base["observation_seconds"], loaded["observation_seconds"])
            boundary_ticks = math.ceil(max(durations)) - math.floor(min(durations))
            if abs(base[key] - loaded[key]) > max(1, boundary_ticks):
                failures.append(f"replica {idx}: idle {key} scaled with reader count")
    for room, control in (
        ("shared_100", "independent_100"),
        ("same_owner_100_tabs", "same_owner_100_tabs"),
    ):
        room_rate = trials[room]["idle"]["selects_per_accepted_reader_second"]
        ordinary = receipt["private_control"]["windows"][control][
            "selects_per_accepted_reader_second"
        ]
        reduction = 1 - room_rate / ordinary
        receipt.setdefault("select_reduction", {})[room] = reduction
        # Also compare API-only SQL so synthetic ordinary writer heartbeats
        # in the global PG counters cannot earn the reader optimization.
        room_api = trials[room]["idle"]["api_selects_per_accepted_reader_second"]
        control_api = receipt["private_control"]["windows"][control][
            "api_selects_per_accepted_reader_second"
        ]
        api_reduction = 1 - room_api / control_api
        receipt.setdefault("api_select_reduction", {})[room] = api_reduction
        if (
            room == "shared_100"
            and min(reduction, api_reduction) < timing.sql_reduction
        ):
            failures.append("100 distinct readers: idle SELECT reduction")
    solo = receipt["private_control"]["normal_chat"]["submit_to_terminal_ms"]["p95"]
    for label, trial in trials.items():
        mixed = trial["mixed_chat"]["submit_to_terminal_ms"]["p95"]
        trial["mixed_to_solo_chat_p95"] = mixed / solo
        trial["normal_chat_target_met"] = mixed <= solo * timing.normal_target_ratio
        trial["normal_chat_within_limit"] = mixed <= solo * timing.normal_limit_ratio
        if not trial["normal_chat_within_limit"]:
            failures.append(f"{label}: mixed ordinary chat p95")
    receipt["mixed_to_solo_chat_p95"] = trials["shared_100"]["mixed_to_solo_chat_p95"]
    return failures


@_record_failure("performance.json")
async def verify(
    fixture: Any, stack: Any, output: Path, *, cohort: Any, policy: str
) -> dict[str, Any]:
    from timeline_performance_trials import load_trial

    timing = _check_lane(fixture, stack, cohort, policy)
    control = await verify_control(fixture, stack, output, cohort=cohort, policy=policy)
    current = await _policy(fixture, policy, rooms=True)
    if current["policy_version"] != control["policy_version"]:
        raise ValueError(
            "Room and ordinary controls did not share the same company policy version"
        )
    report: dict[str, Any] = {
        "status": "running",
        "policy": policy,
        **current,
        "private_control": control,
        "trials": {},
    }
    _save(output, "performance.json", report)

    for label, n in (
        ("shared_100", 100),
        ("shared_10", 10),
        ("shared_50", 50),
        ("shards_100", 100),
        ("same_owner_100_tabs", 100),
    ):
        actors = (
            [cohort.readers[0]] * n
            if label == "same_owner_100_tabs"
            else cohort.readers[:n]
        )
        rooms = (
            [r.room_id for r in actors]
            if label == "shards_100"
            else [cohort.shared_room_id] * n
        )

        traffic: dict[str, Any] = {}

        def checkpoint(
            result: dict, key: str = label, traffic_result: dict = traffic
        ) -> None:
            result.update(traffic_result)
            report["latest_trial"] = key
            report["trials"][key] = result
            _save(output, "performance.json", report)

        trial = await load_trial(
            stack,
            cohort,
            actors,
            rooms,
            timing,
            checkpoint=checkpoint,
            while_writing=lambda results=traffic: _mixed_traffic(
                cohort, policy, results, timing
            ),
            same_owner_tabs=label == "same_owner_100_tabs",
        )
        if label == "shared_100":
            report.update(traffic)
        trial["distinct_accounts"] = len({r.user_id for r in actors})
        trial["stage"] = "checking_disconnect"
        checkpoint(trial)
        trial["cleanup"] = await _released(stack)
        trial["stage"] = "completed"
        report["trials"][label] = trial
        _save(output, "performance.json", report)
    report["last_disconnect"] = await _released(stack)
    report["human_only_effects"] = await _human_only_effects(fixture, cohort)
    report["failures"] = _thresholds(report, timing)
    report["status"] = "failed" if report["failures"] else "passed"
    _save(output, "performance.json", report)
    if report["failures"]:
        raise RuntimeError("; ".join(report["failures"]))
    return report


@_record_failure("performance-hot.json")
async def verify_hot(
    fixture: Any, stack: Any, output: Path, *, cohort: Any, policy: str
) -> dict[str, Any]:
    """Measure a single busy room during tuning, with a matched regular-chat control."""
    return await _single_room_trial(
        fixture, stack, output, cohort, policy, same_owner=False
    )


@_record_failure("performance-tabs.json")
async def verify_tabs(
    fixture: Any, stack: Any, output: Path, *, cohort: Any, policy: str
) -> dict[str, Any]:
    """Run only the previously failing single-account tab condition with the same fixtures."""
    return await _single_room_trial(
        fixture, stack, output, cohort, policy, same_owner=True
    )


async def _single_room_trial(
    fixture: Any,
    stack: Any,
    output: Path,
    cohort: Any,
    policy: str,
    *,
    same_owner: bool,
) -> dict[str, Any]:
    from timeline_performance_trials import load_trial

    file = "performance-tabs.json" if same_owner else "performance-hot.json"
    label = "same_owner_100_tabs" if same_owner else "shared_100"
    actors = [cohort.readers[0]] * 100 if same_owner else cohort.readers
    timing = _check_lane(fixture, stack, cohort, policy)
    report: dict[str, Any] = {
        "status": "running",
        "scope": label,
        "distinct_subscribing_accounts": len({r.user_id for r in actors}),
        "policy": policy,
        **await _policy(fixture, policy, rooms=True),
        "idle_transactions_before_opening": await _idle_transactions(stack),
    }

    def save(trial: dict) -> None:
        report[label] = trial
        _save(output, file, report)

    _save(output, file, report)
    await normal_turn(cohort.control, 0, policy)
    report["normal_chat"] = await _normal_series(cohort, policy, timing)
    trial = await load_trial(
        stack,
        cohort,
        actors,
        [cohort.shared_room_id] * len(actors),
        timing,
        checkpoint=save,
        same_owner_tabs=same_owner,
        while_writing=lambda: _mixed_traffic(cohort, policy, report, timing),
    )
    trial["stage"] = "checking_disconnect"
    save(trial)
    latest = await stack.measure()
    report["ordinary_chat_admissions_by_replica"] = {
        str(replica["id"]): replica.get("chat_admissions", [])
        for replica in latest["replicas"]
    }
    report["last_disconnect"] = await _released(stack)
    trial["stage"] = "completed"
    report["human_only_effects"] = await _human_only_effects(fixture, cohort)
    ratio = (
        report["mixed_chat"]["submit_to_terminal_ms"]["p95"]
        / report["normal_chat"]["submit_to_terminal_ms"]["p95"]
    )
    report["mixed_to_solo_chat_p95"] = ratio
    report["latency_target_met"] = (
        trial["commit_to_client_apply_ms"]["p95"] <= timing.latency_ms
    )
    report["mixed_chat_target_met"] = ratio <= timing.normal_target_ratio
    report["mixed_chat_within_limit"] = ratio <= timing.normal_limit_ratio
    if same_owner:
        # Match the release condition that failed: 8 admitted tabs on each replica, 60 writes.
        if trial["tab_admission"]["accepted_by_replica"] != [8, 8] or (
            trial["writes_accepted"],
            trial["expected_deliveries"],
            trial["applied_deliveries"],
        ) != (60, 960, 960):
            raise AssertionError(
                "The accepted tabs or expected publication count changed"
            )
        if trial["idle"]["pool_timeouts"] or trial["steady"]["pool_timeouts"]:
            raise AssertionError("A database pool expired during the focused tab trial")
    report["status"] = (
        "passed"
        if report["latency_target_met"] and report["mixed_chat_within_limit"]
        else "failed"
    )
    _save(output, file, report)
    if report["status"] == "failed":
        raise RuntimeError(f"{label} missed its delivery or ordinary-chat target")
    return report


@_record_failure("performance-smoke.json")
async def verify_smoke(
    fixture: Any, stack: Any, output: Path, *, cohort: Any, policy: str
) -> dict[str, Any]:
    """Check live contracts and commit clock with ten people before scheduling timed runs."""
    from timeline_performance_reader import connections
    from timeline_performance_trials import (
        await_publications,
        catch_up,
        deliveries,
        post_once,
        readers_for,
    )

    timing = _check_lane(fixture, stack, cohort, policy, reader_counts=(10, 100))
    current = await _policy(fixture, policy, rooms=True)
    baseline_idle = await _idle_transactions(stack)
    readers = await readers_for(cohort.readers[:10], [cohort.shared_room_id] * 10)
    async with connections(readers, seconds=30, simultaneous=False):

        async def post() -> None:
            nonlocal sent
            sent = await post_once(cohort.manager(1), cohort.shared_room_id)

        sent = None
        sampling = await measure_window(stack, readers, 2, workload=post)
        if sent is None:
            raise ValueError("No public post committed")
        await await_publications(readers, [sent], time.monotonic() + timing.reconnect)
        latency = await deliveries(stack, readers, [sent])
    result = {
        "status": "running",
        "stage": "checking_disconnect",
        "scope": "Wire, SQL and recovery smoke; timed S10 targets are separate.",
        "policy": policy,
        **current,
        "window": sampling,
        "idle_transactions_before_opening": baseline_idle,
        "commit_to_apply_ms": latency,
        "reconnect": await catch_up(stack, cohort, readers, timing),
        "human_only_effects": await _human_only_effects(fixture, cohort),
    }
    _save(output, "performance-smoke.json", result)
    result["last_disconnect"] = await _released(stack)
    result["stage"] = "completed"
    result["status"] = "passed"
    _save(output, "performance-smoke.json", result)
    return result
