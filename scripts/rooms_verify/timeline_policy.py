"""S14 acceptance for native Room writes, the Korean detector, and live recipient boundaries."""

# ruff: noqa: S101 -- assertions are acceptance criteria for this scenario.
from __future__ import annotations

import asyncio
import json
import os
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
from room_http import checked
from sqlalchemy import select
from timeline_policy_commands import (
    Command,
    accepted,
    assignment_id,
    post,
    require_status,
)
from timeline_policy_config import CompanyPolicies, company_policies, policy_race
from timeline_policy_detector import (
    MODEL,
    detect_email,
    detector_outage,
    detector_sidecar,
)
from timeline_policy_storage import (
    durable_counts,
    verify_room_storage,
    verify_worker_storage,
)

if TYPE_CHECKING:
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture

__all__ = ["detector_sidecar", "verify"]
RAW = (
    "홍길동",
    "010-0000-0000",
    "strict.fixture@example.invalid",
    "fixture.output@example.invalid",
)
MASKS = ("[이름]", "[전화번호]", "[이메일]")
PUBLIC = "E2E_CONVERSATION_GATE"
PRIVATE = "Gate stream complete."
TEXT = " ".join((*RAW[:3], PUBLIC))
EDIT = "s14.edit@example.invalid"
INSTRUCTIONS = "s14.instruction@example.invalid"
BARRIER = "공개 검수 끝"


def _safe(value: Any, forbidden: tuple[str, ...]) -> None:
    encoded = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    if any(marker in encoded for marker in forbidden):
        raise AssertionError("The recipient received an unprotected synthetic marker")


def _same(before: dict[str, int], after: dict[str, int]) -> None:
    changed = [key for key in before if before[key] != after[key]]
    if changed:
        raise AssertionError(f"Refusal or duplicate changed durable work or model calls: {changed}")


async def _refused(
    fx: WorkFixture,
    client: httpx.AsyncClient,
    command: Command,
    status: int,
    code: str | None = None,
) -> None:
    before = await durable_counts(fx)
    response = await command.send(client)
    require_status(response, status, code)
    _safe(response.json(), (*RAW, EDIT, INSTRUCTIONS))
    _same(before, await durable_counts(fx))


async def _recover(
    fx: WorkFixture,
    stack: TimelineStack,
    policies: CompanyPolicies,
    url: str,
) -> dict:
    async with (
        fx.client() as writer,
        replace(fx, api_base=stack.api_bases[1]).client() as replica,
    ):
        command = post(fx.room_id, TEXT, fx.agent_b)
        await policies.publish("block")
        await _refused(fx, writer, command, 422, "CONVERSATION_GATE_POLICY_BLOCKED")
        await policies.publish("enforce")
        other = post(fx.room_id, "같은 명령으로 복구 " + RAW[2])
        with detector_outage(url):
            await _refused(fx, writer, other, 503)
        # Drop the first success response at the transport, after the server committed.
        before = await durable_counts(fx)
        async with writer.stream(
            "POST",
            other.path,
            json=other.envelope,
            headers={"Accept": "text/event-stream"},
        ) as lost:
            require_status(lost, 200)
        replay = await accepted(other, replica)
        after = await durable_counts(fx)
        for table in (
            "room_command_receipts",
            "room_messages",
            "room_message_versions",
        ):
            assert after[table] == before[table] + 1, f"Missing or duplicated {table}"
        assert after["worker_model_calls"] == before["worker_model_calls"]
        assert replay == await accepted(other, writer)
        different = replace(
            other,
            fields={
                **other.fields,
                "text": "같은 명령으로 복구 s14.different@example.invalid",
            },
        )
        await _refused(fx, writer, different, 409)
        # A private attachment field and the unbounded text body both fail before a receipt.
        await _refused(
            fx,
            writer,
            replace(command, fields={**command.fields, "attachmentIds": [str(uuid4())]}),
            422,
        )
        await _refused(fx, writer, post(fx.room_id, RAW[2] + "가" * 8001, fx.agent_b), 422)
        prior = await durable_counts(fx)
        stale = await policy_race(fx, policies, lambda: command.send(writer))
        require_status(stale, 503, "CONVERSATION_GATE_STALE_POLICY")
        _safe(stale.json(), RAW)
        _same(prior, await durable_counts(fx))
        await policies.publish("enforce")
        # The same failed targeted command now becomes the physical-worker positive control.
        return {
            "rejected_command": command,
            "recovered_message": UUID(replay["messageId"]),
        }


async def _fields(fx: WorkFixture, message_id: UUID) -> dict:
    from app.models.room import RoomInstructionVersion
    from app.models.room_journal import RoomMessageVersion
    from timeline_instruction_observer import expect_instruction

    async with fx.client() as requester, fx.client("manager") as manager:
        edit = Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_edit",
                "messageId": str(message_id),
                "expectedVersion": 1,
                "text": f"검수 수정 {EDIT}",
            },
        )
        updated = await accepted(edit, requester)
        assert updated["messageId"] == str(message_id)
        assert updated["messageVersion"] == 2
        detail = f"/api/rooms/{fx.room_id}"
        previous = (await checked(manager, "GET", detail, 200)).json()["instruction_version"]
        instruction = Command(
            fx.room_id,
            uuid4(),
            {
                "operation": "room_instructions",
                "text": f"지침 문의 {INSTRUCTIONS}",
                "expectedVersion": previous,
            },
        )
        await accepted(instruction, manager)
        current = (await checked(manager, "GET", detail, 200)).json()
        assert current["instruction_version"] == previous + 1
        assert "[이메일]" in current["instructions"]
        _safe(current, (INSTRUCTIONS,))
    async with fx.db() as db:
        versions = list(
            await db.scalars(
                select(RoomMessageVersion)
                .where(
                    RoomMessageVersion.room_id == fx.room_id,
                    RoomMessageVersion.message_id == message_id,
                )
                .order_by(RoomMessageVersion.version)
            )
        )
        assert [v.version for v in versions] == [1, 2]
        assert all(
            v.body
            and "[이메일]" in v.body
            and v.detector_version
            and "schift-v7-9d9bc145" in v.detector_version
            for v in versions
        )
        stored = (
            await db.scalars(
                select(RoomInstructionVersion).where(
                    RoomInstructionVersion.room_id == fx.room_id,
                    RoomInstructionVersion.version == previous + 1,
                )
            )
        ).one()
        assert "[이메일]" in stored.body
        assert INSTRUCTIONS not in stored.body
        expect_instruction(Path(os.environ["ROOMS_WORK_OBSERVATIONS"]), stored.id, stored.body)
    return {
        "confirmed_message_versions": 2,
        "redacted_instruction": True,
        "required_detector": MODEL,
    }


Record = Callable[[str, object], None]
Check = Callable[[str, Awaitable[object]], Awaitable[bool]]


async def _readback(
    fx: WorkFixture, stack: TimelineStack, command: Command, record: Record, check: Check
) -> None:
    from app.models.room_work import RoomAssignment
    from app.models.room_work_execution import RoomAssignmentRun
    from timeline_instruction_observer import verify_instruction
    from timeline_policy_reads import (
        ReadBaseline,
        read_baseline,
        verify_publication,
        verify_recipients,
    )
    from timeline_policy_rollback import (
        capture_rollback_cursor,
        verify_installation_rollback,
    )
    from timeline_policy_worker import observed

    baseline = await read_baseline(fx, stack)
    before = await durable_counts(fx)
    async with fx.client() as requester:
        receipt = await accepted(command, requester)
        message = UUID(receipt["messageId"])
        assignment = await assignment_id(fx, message)
        assert receipt.get("assignmentIds") == [str(assignment)]
        private_start: list[ReadBaseline] = []

        async def capture_private_baseline() -> dict:
            private_start.append(await read_baseline(fx, stack, assignment_id=assignment))
            return {"requester_pre_result_cursor": True}

        await check("initial_private_cursor", capture_private_baseline())
        worker = await verify_worker_storage(fx, message, raw_markers=RAW, input_masks=MASKS)
        async with fx.db() as db:
            version_id, run_id = (
                await db.execute(
                    select(RoomAssignment.instruction_version_id, RoomAssignmentRun.run_id)
                    .join(
                        RoomAssignmentRun,
                        RoomAssignmentRun.assignment_id == RoomAssignment.id,
                    )
                    .where(
                        RoomAssignment.room_id == fx.room_id,
                        RoomAssignment.id == assignment,
                    )
                )
            ).one()
        assert version_id
        directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
        verify_instruction(directory, version_id, run_id, observed(directory))
        after = await durable_counts(fx)
        assert after["worker_model_calls"] == before["worker_model_calls"] + 1
        assert after["api_model_calls"] == before["api_model_calls"]
        assert await accepted(command, requester) == receipt
        _same(after, await durable_counts(fx))
        await accepted(post(fx.room_id, BARRIER), requester)
    record(
        "physical_execution",
        {
            "worker": worker,
            "pinned_instruction_in_model_request": True,
            "worker_model_invocations": 1,
            "duplicate_business_effects": 0,
        },
    )
    if private_start:
        await check(
            "private_execution",
            verify_recipients(
                fx,
                stack,
                baseline,
                assignment_id=assignment,
                public_text=PUBLIC,
                private_text=PRIVATE,
                forbidden=RAW,
                barrier_text=BARRIER,
                detail_baseline=private_start[0],
            ),
        )
    disabled_cursor = await capture_rollback_cursor(fx, stack)
    published = await check(
        "publication",
        verify_publication(fx, stack, assignment_id=assignment, safe=PRIVATE, forbidden=RAW),
    )
    if published:
        await check(
            "installation_rollback",
            verify_installation_rollback(
                fx,
                stack,
                command,
                receipt,
                assignment_id=assignment,
                safe=PRIVATE,
                forbidden=RAW,
                before_publication=disabled_cursor,
            ),
        )


async def _policy_history(fx: WorkFixture, stack: TimelineStack, policies: CompanyPolicies) -> dict:
    from timeline_policy_reads import (
        read_baseline,
        verify_policy_recovery,
        watch_policy_change,
    )

    off_marker = "s14.off@example.invalid"
    observed_marker = "s14.observe@example.invalid"
    async with fx.client() as requester:
        await policies.publish("off")
        off = post(fx.room_id, "이전 원문 " + off_marker)
        old_receipt = await accepted(off, requester)
        await policies.publish("observe")
        await accepted(post(fx.room_id, "현재 관찰 " + observed_marker), requester)
        url = f"/api/rooms/{fx.room_id}/snapshot"
        old_page = (await checked(requester, "GET", url, 200)).json()
        for marker in (off_marker, observed_marker):
            assert any(marker in (row["body"] or "") for row in old_page["messages"])
        old = await read_baseline(fx, stack)
        async with watch_policy_change(fx, stack, old, forbidden=(off_marker, observed_marker)):
            await policies.publish("enforce")
        recovery = await verify_policy_recovery(
            fx, stack, old, forbidden=(off_marker, observed_marker)
        )
        before = await durable_counts(fx)
        assert await accepted(off, requester) == old_receipt
        _same(before, await durable_counts(fx))
    return {
        "modes": ["off", "observe", "enforce"],
        "published_before_strengthening": 2,
        "stale_cursor": recovery,
    }


async def verify(fixture: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    from timeline_answer import OPTION_MARKER, ProtectedRoomWorkerFailure, verify_answer
    from timeline_browser_policy import verify_policy_browser
    from timeline_followup import verify_followup
    from timeline_policy_reads import RoomPageFailure, RoomReplayFailure, verify_authz_outage
    from timeline_policy_storage import verify_blocked_tools
    from timeline_retry import verify_retry

    fx = fixture
    url = os.environ["ROOMS_S14_DETECTOR_URL"]
    await asyncio.to_thread(detect_email, url)
    evidence: dict[str, Any] = {}

    def record(stage: str, result: object) -> None:
        # Retain completed, body-free checks if a later browser or worker operation fails.
        evidence[stage] = result
        interim = output / "policy-checks.tmp"
        interim.write_text(json.dumps(evidence, indent=2) + "\n")
        interim.replace(output / "policy-checks.json")

    record("required_detector", MODEL)
    failures: dict[str, dict[str, Any]] = {}

    async def check(stage: str, work: Awaitable[object]) -> bool:
        try:
            result = await work
        except Exception as exc:
            # All diagnostics are classifications or source positions. Exception messages, URLs,
            # database values, UUIDs and tokens are deliberately excluded.
            frames = [
                {"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(exc.__traceback__)
                if Path(frame.filename).parent.name == "rooms_verify"
            ]
            entry: dict[str, Any] = {"type": type(exc).__name__, "frames": frames}
            if isinstance(exc, RoomReplayFailure):
                entry["replay"] = exc.diagnostics
            elif isinstance(exc, RoomPageFailure):
                entry["page"] = exc.diagnostics
            elif isinstance(exc, ProtectedRoomWorkerFailure):
                entry["worker_states"] = exc.worker_states
            failures[stage] = entry
            record("failed_stages", failures)
            return False
        if result is not None:
            record(stage, result)
        return True

    async def native_input_and_work(policies: CompanyPolicies) -> None:
        state = await _recover(fx, stack, policies, url)
        record(
            "admission",
            {
                "block_status": 422,
                "detector_outage_status": 503,
                "late_policy_status": 503,
                "different_body_status": 409,
                "new_work_on_refusal": 0,
                "post_commit_response_discarded": True,
                "extra_field_and_oversize_rejected": True,
            },
        )
        record("fields", await _fields(fx, state["recovered_message"]))
        await _readback(fx, stack, state["rejected_command"], record, check)

    async def check_tools() -> dict:
        room = await fx.sibling_room()
        async with room.client() as requester:
            receipt = await accepted(post(room.room_id, "E2E_TOOL_GROUP", room.agent_b), requester)
        return await verify_blocked_tools(room, UUID(receipt["messageId"]))

    async def check_authz() -> dict:
        room = await fx.sibling_room()
        async with room.client() as requester:
            await accepted(post(room.room_id, BARRIER), requester)
        return await verify_authz_outage(room, stack, forbidden=RAW)

    async def check_storage() -> dict:
        counts = await verify_room_storage(fx, raw_markers=(*RAW, EDIT, INSTRUCTIONS))
        assert counts["room_message_versions"] >= 3
        assert counts["room_instruction_versions"] >= 1
        assert counts["room_assignment_results"] >= 1
        return counts

    async with company_policies(fx) as policies:
        await policies.publish("enforce")
        strict = (await policies.read()).configured

        async def run_strict(work: Callable[[], Awaitable[object]]) -> object:
            if (await policies.read()).configured != strict:
                await policies.save(strict)
            return await work()

        async def check_history() -> dict:
            return await _policy_history(await fx.sibling_room(), stack, policies)

        async def check_browser() -> dict:
            return await verify_policy_browser(
                await fx.sibling_room(), stack, output, policies, url
            )

        await check("native_input_and_work", native_input_and_work(policies))
        cases: tuple[tuple[str, Callable[[], Awaitable[object]]], ...] = (
            ("room_storage", check_storage),
            ("authz_outage", check_authz),
            ("unsupported_tool", check_tools),
            ("history", check_history),
            ("r19_retry", lambda: verify_retry(fixture, stack)),
            ("r13_followup", lambda: verify_followup(fixture, stack, on_subcase=record)),
            ("protected_question", lambda: verify_answer(fixture, stack)),
            ("protected_option", lambda: verify_answer(fixture, stack, marker=OPTION_MARKER)),
            ("browser", check_browser),
        )
        for stage, work in cases:
            await check(stage, run_strict(work))
    if failures:
        raise AssertionError("Failed Room policy checks: " + ", ".join(failures))
    return evidence
