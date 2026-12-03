"""Compare ordinary Room readers on two replicas while privacy and authorization change."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol
from uuid import UUID, uuid4

if TYPE_CHECKING:
    import httpx
    from work_fixtures import Role, WorkFixture


class ReadStack(Protocol):
    api_bases: tuple[str, str]
    denied_authz_calls: int

    def authorization_outage(self) -> AbstractAsyncContextManager[None]: ...

    async def measure(self) -> dict: ...


@dataclass(frozen=True, slots=True)
class ReadBaseline:
    room_id: UUID
    assignment_id: UUID | None
    # Cursors attest to a particular actor and scope. Never print or persist them.
    requester: str = field(repr=False)
    manager: str | None = field(repr=False)

    def cross_replica_readers(self) -> tuple[tuple[Role, int, str], ...]:
        if self.assignment_id is not None or self.manager is None:
            raise ValueError("Expected summary cursors from both ordinary readers")
        return (("requester", 1, self.requester), ("manager", 0, self.manager))


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise AssertionError(message)


def _safe(data: object, forbidden: tuple[str, ...]) -> None:
    encoded = json.dumps(data, ensure_ascii=False)
    if any(value in encoded for value in forbidden):
        raise AssertionError("Forbidden Room content reached a recipient")


def _path(room_id: UUID, assignment_id: UUID | None = None) -> str:
    root = f"/api/rooms/{room_id}"
    return root if assignment_id is None else f"{root}/assignments/{assignment_id}"


class RoomPageFailure(RuntimeError):
    """A failed authorized Room read, with bounded public data for acceptance diagnostics."""

    def __init__(self, *, status: int, code: object, role: str, detail: bool, replica: int) -> None:
        allowed = {
            "AG_UI_READ_DENIED",
            "AG_UI_READ_UNAVAILABLE",
            "AG_UI_SNAPSHOT_REQUIRED",
            "ROOM_NOT_FOUND",
            "ROOM_READ_BUSY",
            "VALIDATION_ERROR",
            "INTERNAL_ERROR",
            "CONVERSATION_GATE_DETECTOR_UNAVAILABLE",
            "CONVERSATION_GATE_STALE_POLICY",
            "CONVERSATION_GATE_TIMEOUT",
            "CONVERSATION_GATE_POLICY_BLOCKED",
        }
        self.diagnostics: dict[str, str | int | bool] = {
            "kind": "SNAPSHOT",
            "status": status if 100 <= status <= 599 else 0,
            "code": code if isinstance(code, str) and code in allowed else "unknown",
            "role": role if role in {"requester", "manager", "outsider"} else "unknown",
            "scope": "detail" if detail else "summary",
            "replica": replica if replica in (0, 1) else -1,
        }
        super().__init__(
            "Room snapshot failed: " + " ".join(f"{k}={v}" for k, v in self.diagnostics.items())
        )


async def _journal_witness(fixture: WorkFixture, assignment: UUID) -> tuple[bool, bool]:
    from app.models.room_journal import RoomEvent
    from sqlalchemy import select

    async with fixture.db() as db:
        rows = (
            (
                await db.execute(
                    select(RoomEvent.kind, RoomEvent.audience).where(
                        RoomEvent.tenant_id == fixture.tenant_id,
                        RoomEvent.org_id == fixture.org_id,
                        RoomEvent.room_id == fixture.room_id,
                        RoomEvent.assignment_id == assignment,
                        RoomEvent.kind.in_(("assignment.status", "result.published")),
                    )
                )
            )
            .tuples()
            .all()
        )
    return ("assignment.status", "room") in rows, any(
        kind == "result.published" for kind, _ in rows
    )


async def _page(
    client: httpx.AsyncClient,
    room: UUID,
    assignment: UUID | None = None,
    *,
    role: str = "requester",
    replica: int = 0,
) -> dict:
    response = await client.get(_path(room, assignment) + "/snapshot")
    if response.status_code != 200:
        try:
            envelope = response.json()
        except ValueError:
            envelope = None
        error = envelope.get("error") if isinstance(envelope, dict) else None
        raise RoomPageFailure(
            status=response.status_code,
            code=error.get("code") if isinstance(error, dict) else None,
            role=role,
            detail=assignment is not None,
            replica=replica,
        )
    page = response.json()
    _require(
        page["roomId"] == str(room) and page["version"] == 1,
        "Wrong Room snapshot scope",
    )
    _require(page.get("assignmentId") == (str(assignment) if assignment else None), "Wrong panel")
    _require(isinstance(page["cursor"], str) and bool(page["cursor"]), "Missing Room cursor")
    return page


async def read_baseline(
    fixture: WorkFixture, stack: ReadStack, *, assignment_id: UUID | None = None
) -> ReadBaseline:
    """Read before publishing, or immediately after admission for the new private panel."""
    _require(
        stack.api_bases[0] == fixture.api_base != stack.api_bases[1],
        "Need two replicas",
    )
    async with fixture.client("requester") as requester:
        before = await _journal_witness(fixture, assignment_id) if assignment_id else None
        try:
            page = await _page(requester, fixture.room_id, assignment_id)
        except RoomPageFailure as exc:
            if assignment_id and before is not None:
                after = await _journal_witness(fixture, assignment_id)
                exc.diagnostics.update(
                    public_status_before=before[0],
                    public_status_after=after[0],
                    result_before=before[1],
                    result_after=after[1],
                )
            raise
        if before is not None:
            _require(
                not before[1]
                and not any(
                    row["kind"] == "result" and row.get("assignmentId") == str(assignment_id)
                    for row in page["items"]
                ),
                "Private detail baseline was acquired after the worker completed its result",
            )
        cursor = page["cursor"]
    manager_cursor = None
    if assignment_id is None:
        async with replace(fixture, api_base=stack.api_bases[1]).client("manager") as manager:
            manager_cursor = (await _page(manager, fixture.room_id, role="manager", replica=1))[
                "cursor"
            ]
    return ReadBaseline(fixture.room_id, assignment_id, cursor, manager_cursor)


async def _error(
    client: httpx.AsyncClient,
    path: str,
    status: int,
    *,
    after: str | None = None,
    forbidden: tuple[str, ...] = (),
    code: str | None = None,
) -> str:
    async with client.stream("GET", path, params={"after": after} if after else None) as response:
        _require(
            response.status_code == status,
            f"Expected denied read {status}, got {response.status_code}",
        )
        _require(
            "json" in response.headers.get("content-type", ""),
            "Denied read streamed a body",
        )
        if status == 503 and path.endswith("/ag-ui"):
            _require(
                response.headers.get("retry-after", "").isdigit(),
                "An unavailable stream needs a retry delay",
            )
        await response.aread()
        envelope = response.json()
        _safe(envelope, forbidden)
        _require(
            set(envelope).isdisjoint({"items", "messages", "assignments", "cursor"}),
            "Denied read exposed a Room view",
        )
        actual = envelope["error"]["code"]
        if code:
            _require(actual == code, f"Wrong recovery reason, expected {code}")
        return actual


async def _hidden_target(
    client: httpx.AsyncClient,
    target: str,
    missing: str,
    stolen_cursor: str,
    forbidden: tuple[str, ...],
) -> None:
    for suffix in ("/snapshot", "/ag-ui"):
        after = stolen_cursor if suffix == "/ag-ui" else None
        code = await _error(client, target + suffix, 404, after=after, forbidden=forbidden)
        await _error(client, missing + suffix, 404, after=after, forbidden=forbidden, code=code)


async def _frames(response: httpx.Response) -> AsyncGenerator[dict]:
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            yield json.loads(line[5:])


@asynccontextmanager
async def _subscription(
    client: httpx.AsyncClient,
    room: UUID,
    assignment: UUID | None,
    after: str,
) -> AsyncIterator[AsyncIterator[dict]]:
    async with client.stream(
        "GET", _path(room, assignment) + "/ag-ui", params={"after": after}, timeout=None
    ) as r:
        _require(r.status_code == 200, f"Expected authorized stream, got {r.status_code}")
        _require(
            "text/event-stream" in r.headers.get("content-type", ""),
            "Expected AG-UI SSE",
        )
        events = _frames(r)
        async with asyncio.timeout(15):
            start = await anext(events)
        _require(
            start["type"] == "RUN_STARTED" and start["threadId"] == str(room),
            "Missing scoped observation start",
        )
        try:
            yield events
        finally:
            await events.aclose()


class RoomReplayFailure(RuntimeError):
    """Only public protocol enums and counters may cross the acceptance report boundary."""

    def __init__(
        self,
        *,
        kind: str,
        code: object,
        role: str,
        detail: bool,
        replica: int,
        frames: int,
        public: bool,
        completed: bool,
        private: bool,
        barrier: bool,
        overflows: int,
    ) -> None:
        reasons = {"AG_UI_READ_DENIED", "AG_UI_READ_UNAVAILABLE", "AG_UI_SNAPSHOT_REQUIRED"}
        self.diagnostics: dict[str, str | int | bool] = {
            "kind": kind
            if kind in {"RUN_ERROR", "RUN_FINISHED", "RAW", "TIMEOUT", "EOF"}
            else "unknown",
            "code": code if isinstance(code, str) and code in reasons else "unknown",
            "role": role if role in {"requester", "manager"} else "unknown",
            "scope": "detail" if detail else "summary",
            "replica": replica if replica in (0, 1) else -1,
            "frames": max(0, frames),
            "public": bool(public),
            "completed": bool(completed),
            "private": bool(private),
            "barrier": bool(barrier),
            "replica_overflows": max(-1, overflows),
        }
        fields = " ".join(f"{k}={v}" for k, v in self.diagnostics.items())
        super().__init__(f"Room replay incomplete: {fields}")


async def _replay(
    client: httpx.AsyncClient,
    room: UUID,
    assignment: UUID,
    cursor: str,
    *,
    detail: bool,
    role: str,
    stack: ReadStack,
    replica: int,
    public: str,
    private: str,
    barrier: str,
    forbidden: tuple[str, ...],
) -> int:
    target = assignment if detail else None
    have_public = have_summary = have_private = have_barrier = False
    frames = 0
    assembled: dict[str, str] = {}

    async def failed(kind: str, code: object = None) -> RoomReplayFailure:
        # Replica observations update on a background clock. A slow-queue reset and a
        # visibility reset both map to SNAPSHOT_REQUIRED on the wire; only record counts.
        counts = []
        try:
            for _ in range(3):
                sample = (await stack.measure())["replicas"][replica]
                counts.append(int(sample["slow_overflows"]))
                await asyncio.sleep(0.2)
        except (RuntimeError, KeyError, ValueError, TypeError):
            pass
        overflows = max(counts, default=-1)
        return RoomReplayFailure(
            kind=kind,
            code=code,
            role=role,
            detail=detail,
            replica=replica,
            frames=frames,
            public=have_public,
            completed=have_summary,
            private=have_private,
            barrier=have_barrier,
            overflows=overflows,
        )

    try:
        async with (
            asyncio.timeout(45),
            _subscription(client, room, target, cursor) as events,
        ):
            async for event in events:
                frames += 1
                _safe(event, forbidden)
                kind = event["type"]
                if kind in {"RUN_ERROR", "RUN_FINISHED", "RAW"}:
                    raise await failed(kind, event.get("code"))
                if kind == "TEXT_MESSAGE_CONTENT":
                    message = event["messageId"]
                    assembled[message] = assembled.get(message, "") + event["delta"]
                    _safe(assembled[message], forbidden)
                if kind == "TEXT_MESSAGE_END":
                    assembled.pop(event["messageId"], None)
                if kind == "ACTIVITY_SNAPSHOT":
                    row = event["content"]
                    have_summary |= row["id"] == str(assignment) and row["status"] == "completed"
                if kind != "CUSTOM":
                    continue
                name, value = event["name"], event["value"]
                _require(
                    value.get("roomId") == str(room)
                    and value.get("assignmentId") == (str(assignment) if detail else None),
                    "Replay crossed its Room or panel",
                )
                if name == "moldy.room.message":
                    message = value["message"]
                    body = message.get("body") or ""
                    if (
                        message.get("assignmentId") == str(assignment)
                        and message["author"]["kind"] == "agent"
                        and body
                    ):
                        _require(private in body, "A partial checked result reached a reader")
                    have_public |= public in body
                    have_barrier |= barrier in body
                elif name == "moldy.room.item" and value["item"]["kind"] == "result":
                    item = value["item"]
                    if item["assignmentId"] == str(assignment) and item.get("body"):
                        _require(
                            private in item["body"],
                            "A partial or unapproved result reached the Room",
                        )
                        have_private = True
                elif name == "moldy.room.cursor" and (
                    have_private if detail else have_public and have_summary and have_barrier
                ):
                    return frames
    except TimeoutError:
        raise await failed("TIMEOUT") from None
    raise await failed("EOF")


def _private_item(page: dict, assignment: UUID, private: str) -> bool:
    return any(
        row["kind"] == "result"
        and row.get("assignmentId") == str(assignment)
        and private in (row.get("body") or "")
        for row in page["items"]
    )


async def verify_recipients(
    fixture: WorkFixture,
    stack: ReadStack,
    baseline: ReadBaseline,
    *,
    assignment_id: UUID,
    public_text: str,
    private_text: str,
    forbidden: tuple[str, ...],
    barrier_text: str,
    detail_baseline: ReadBaseline,
) -> dict:
    """Use positive Room and result controls to distinguish confidentiality from an empty view."""
    _require(
        bool(public_text and private_text and barrier_text)
        and len({public_text, private_text, barrier_text}) == 3,
        "Need distinct positive content controls",
    )
    room, assignment = fixture.room_id, assignment_id
    _require(
        baseline.room_id == detail_baseline.room_id == room
        and detail_baseline.assignment_id == assignment
        and baseline.assignment_id is None,
        "Baseline scope mismatch",
    )
    reports = []
    for role, replica, cursor in baseline.cross_replica_readers():
        other = replace(fixture, api_base=stack.api_bases[replica])
        async with other.client(role) as client:
            summary = await _page(client, room, role=role, replica=replica)
            _safe(
                summary,
                forbidden if role == "requester" else (*forbidden, private_text),
            )
            rows = [a for a in summary["assignments"] if a["id"] == str(assignment)]
            _require(
                len(rows) == 1
                and rows[0]["status"] == "completed"
                and rows[0]["detailAllowed"] is (role == "requester"),
                "Unexpected completed assignment visibility",
            )
            _require(
                any(public_text in (m.get("body") or "") for m in summary["messages"]),
                "Missing retained public post in snapshot",
            )
            frames = await _replay(
                client,
                room,
                assignment,
                cursor,
                detail=False,
                role=role,
                stack=stack,
                replica=replica,
                public=public_text,
                private=private_text,
                barrier=barrier_text,
                forbidden=forbidden if role == "requester" else (*forbidden, private_text),
            )
            if role == "requester":
                detail = await _page(client, room, assignment, role=role, replica=replica)
                _safe(detail, forbidden)
                _require(
                    _private_item(detail, assignment, private_text),
                    "Missing checked private output in authorized panel",
                )
                private_frames = await _replay(
                    client,
                    room,
                    assignment,
                    detail_baseline.requester,
                    detail=True,
                    role=role,
                    stack=stack,
                    replica=replica,
                    public=public_text,
                    private=private_text,
                    barrier=barrier_text,
                    forbidden=forbidden,
                )
            else:
                await _hidden_target(
                    client,
                    _path(room, assignment),
                    _path(room, uuid4()),
                    detail_baseline.requester,
                    (*forbidden, public_text, private_text),
                )
            reports.append({"role": role, "replica": replica, "summary_replay_frames": frames})
    for url in stack.api_bases:
        async with replace(fixture, api_base=url).client("outsider") as outsider:
            for target, cursor in (
                (None, baseline.requester),
                (assignment, detail_baseline.requester),
            ):
                await _hidden_target(
                    outsider,
                    _path(room, target),
                    _path(uuid4(), target),
                    cursor,
                    (*forbidden, public_text, private_text),
                )
    return {
        "cross_replica_readers": reports,
        "requester_private_replay_frames": private_frames,
        "denied_outsider_routes": 8,
    }


async def _terminal(events: AsyncIterator[dict], code: str, forbidden: tuple[str, ...]) -> None:
    """During loss of authorization or policy reset, a previously idle stream sends no content."""
    async with asyncio.timeout(20):
        async for event in events:
            _safe(event, forbidden)
            if event["type"] == "RUN_ERROR":
                _require(
                    event.get("code") == code,
                    f"Wrong stream recovery signal, expected {code}",
                )
                return
            _require(
                event["type"] == "CUSTOM" and event.get("name") == "moldy.room.cursor",
                "Room stream released data across a failed read boundary",
            )
    raise AssertionError("Room observation ended without a recovery signal")


@asynccontextmanager
async def watch_policy_change(
    fixture: WorkFixture,
    stack: ReadStack,
    baseline: ReadBaseline,
    *,
    forbidden: tuple[str, ...],
) -> AsyncIterator[None]:
    _require(
        baseline.room_id == fixture.room_id and baseline.assignment_id is None,
        "Need a current room-summary cursor",
    )
    async with (
        replace(fixture, api_base=stack.api_bases[1]).client("requester") as client,
        _subscription(client, fixture.room_id, None, baseline.requester) as events,
    ):
        yield
        await _terminal(events, "AG_UI_SNAPSHOT_REQUIRED", forbidden)


async def verify_policy_recovery(
    fixture: WorkFixture,
    stack: ReadStack,
    old_baseline: ReadBaseline,
    *,
    forbidden: tuple[str, ...],
    public_text: str | None = None,
) -> dict:
    room = fixture.room_id
    _require(
        old_baseline.room_id == room and old_baseline.manager is not None,
        "Need an old shared scope",
    )
    for role, replica, old_cursor in old_baseline.cross_replica_readers():
        async with replace(fixture, api_base=stack.api_bases[replica]).client(role) as client:
            await _error(
                client,
                _path(room) + "/ag-ui",
                409,
                after=old_cursor,
                forbidden=forbidden,
                code="AG_UI_SNAPSHOT_REQUIRED",
            )
            page = await _page(client, room, role=role, replica=replica)
            _safe(page, forbidden)
            if public_text:
                _require(
                    any(public_text in (m.get("body") or "") for m in page["messages"]),
                    "Missing safe retained public post after policy transition",
                )
            # The fresh cursor must really open a subscription on the other process.
            async with (
                replace(fixture, api_base=stack.api_bases[1 - replica]).client(role) as cross,
                _subscription(cross, room, None, page["cursor"]),
            ):
                pass
    return {"stale_cursor_rejections": 2, "fresh_cross_replica_subscriptions": 2}


async def verify_authz_outage(
    fixture: WorkFixture,
    stack: ReadStack,
    *,
    forbidden: tuple[str, ...],
) -> dict:
    room = fixture.room_id
    async with AsyncExitStack() as resources:
        clients, snapshots, observations = [], [], []
        roles: tuple[Role, Role] = ("requester", "manager")
        for replica, role in enumerate(roles):
            client = await resources.enter_async_context(
                replace(fixture, api_base=stack.api_bases[replica]).client(role)
            )
            page = await _page(client, room, role=role, replica=replica)
            _safe(page, forbidden)
            clients.append(client)
            snapshots.append(page)
            observations.append(
                await resources.enter_async_context(
                    _subscription(client, room, None, page["cursor"])
                )
            )
        # This switch is on the private forwarding proxy of the two live product replicas.
        before = stack.denied_authz_calls
        async with stack.authorization_outage():
            await asyncio.gather(
                *(_terminal(events, "AG_UI_READ_UNAVAILABLE", forbidden) for events in observations)
            )
            for client, snapshot in zip(clients, snapshots, strict=True):
                await _error(client, _path(room) + "/snapshot", 503, forbidden=forbidden)
                await _error(
                    client,
                    _path(room) + "/ag-ui",
                    503,
                    after=snapshot["cursor"],
                    forbidden=forbidden,
                )
            rejects = stack.denied_authz_calls - before
            _require(rejects > 0, "A real OpenFGA request must fail in this window")
        for replica, (client, role) in enumerate(zip(clients, roles, strict=True)):
            page = await _page(client, room, role=role, replica=replica)
            _safe(page, forbidden)
            async with _subscription(client, room, None, page["cursor"]):
                pass
    return {
        "denied_openfga_calls": rejects,
        "open_subscriptions_closed_without_new_content": 2,
        "snapshot_and_new_stream_failures": 4,
        "healthy_subscriptions_after_restore": 2,
    }


@dataclass(frozen=True)
class Publication:
    id: str
    assignment: str
    thread: str
    request: str
    receipt: str
    source_version: int
    body: str = field(repr=False)

    def check_row(self, row: dict, *, item: bool) -> None:
        expected: dict[str, object] = {
            "id": self.id,
            "assignmentId": self.assignment,
            "body": self.body,
        }
        if item:
            # Approving this exact preview supersedes its private presentation in the UI store.
            expected.update(
                version=self.source_version + 1,
                kind="result",
                messageId=self.id,
                status="published",
                canPublish=False,
            )
        else:
            expected.update(version=self.source_version, threadId=self.thread, state="posted")
            _require(
                row.get("author", {}).get("kind") == "agent",
                "Publication message has no agent author",
            )
        wrong = [key for key, value in expected.items() if row.get(key) != value]
        label = "item" if item else "message"
        _require(not wrong, f"Publication {label} differs from consent in {','.join(wrong)}")

    def check_page(self, page: dict) -> None:
        for is_item, key in ((True, "items"), (False, "messages")):
            rows = [row for row in page[key] if row["id"] == self.id]
            _require(len(rows) == 1, f"Expected exactly one consented result in {key}")
            self.check_row(rows[0], item=is_item)


async def consented_publication(fx: WorkFixture, assignment: UUID) -> Publication:
    """Reconcile the member's consent receipt, immutable result and public journal source."""
    from app.models.room_journal import RoomCommandReceipt, RoomEvent
    from app.models.room_result import RoomAssignmentResult
    from sqlalchemy import select

    result, consent, event = RoomAssignmentResult, RoomCommandReceipt, RoomEvent
    query = (
        select(result, consent, event)
        .select_from(result)
        .join(consent, consent.id == result.approved_receipt_id)
        .join(event, event.origin_id == consent.id)
        .where(
            result.room_id == fx.room_id,
            result.assignment_id == assignment,
            result.was_room_safe.is_(False),
            consent.operation == "room_publish",
            consent.actor_user_id == fx.requester_id,
            consent.room_id == fx.room_id,
            event.room_id == fx.room_id,
            event.assignment_id == assignment,
            event.request_id == result.request_id,
            event.origin_kind == "publication",
            event.kind == "result.published",
            event.audience == "room",
            event.object_version == result.version,
        )
    )
    async with fx.db() as db:
        saved, approved, _ = (await db.execute(query)).one()
        response = approved.result or {}
        _require(
            saved.version == 1 and saved.approved_body is not None,
            "Explicit publication must retain the approved text at its immutable source revision",
        )
        _require(
            (response.get("resultId"), response.get("assignmentId"), response.get("requestId"))
            == (str(saved.id), str(assignment), str(saved.request_id)),
            "Approval receipt does not identify its result, assignment and request",
        )
        return Publication(
            str(saved.id),
            str(assignment),
            str(UUID(str(response["threadId"]))),
            str(saved.request_id),
            str(approved.id),
            saved.version,
            str(saved.approved_body),
        )


async def _published_replay(
    client: httpx.AsyncClient,
    room: UUID,
    assignment: UUID,
    cursor: str,
    *,
    result: Publication,
    forbidden: tuple[str, ...],
) -> int:
    """Receive the approved immutable result as both a user-visible row and a typed item."""
    message = item = False
    frames = 0
    text: list[str] = []
    rid, body = result.id, result.body
    _require(str(assignment) == result.assignment, "Wrong publication assignment")
    async with asyncio.timeout(40), _subscription(client, room, None, cursor) as events:
        async for event in events:
            frames += 1
            _safe(event, forbidden)
            kind = event["type"]
            _require(kind not in {"RUN_ERROR", "RUN_FINISHED", "RAW"}, "Publication replay failed")
            if kind == "TEXT_MESSAGE_CONTENT" and event["messageId"] == rid:
                text.append(event["delta"])
                _require(
                    body.startswith("".join(text)),
                    "Streamed publication differs from approved preview",
                )
            if kind != "CUSTOM":
                continue
            name, value = event["name"], event["value"]
            _require(
                value["roomId"] == str(room) and value.get("assignmentId") is None,
                "Publication replay crossed scopes",
            )
            if name in {"moldy.room.item", "moldy.room.message"}:
                row = value["item" if name == "moldy.room.item" else "message"]
                if row["id"] != rid:
                    continue
                is_item = name == "moldy.room.item"
                result.check_row(row, item=is_item)
                item |= is_item
                message |= not is_item
            if name == "moldy.room.cursor" and item and message and "".join(text) == body:
                return frames
    raise AssertionError("Published result did not reach an eligible Room reader")


async def verify_publication(
    fixture: WorkFixture,
    stack: ReadStack,
    *,
    assignment_id: UUID,
    safe: str,
    forbidden: tuple[str, ...],
) -> dict:
    from timeline_policy_commands import Command, accepted, require_status

    room = fixture.room_id
    baseline = await read_baseline(fixture, stack)
    other = replace(fixture, api_base=stack.api_bases[1])
    async with fixture.client("requester") as requester, other.client("manager") as manager:
        detail = await _page(requester, room, assignment_id)
        _safe(detail, forbidden)
        previews = [
            row
            for row in detail["items"]
            if row["kind"] == "result"
            and row["assignmentId"] == str(assignment_id)
            and row.get("messageId") is None
            and safe in (row.get("body") or "")
        ]
        _require(len(previews) == 1, "Need exactly one private, checked preview to approve")
        result = previews[0]
        _safe(await _page(manager, room, role="manager", replica=1), (*forbidden, safe))
        fields = {
            "operation": "room_publish",
            "assignmentId": str(assignment_id),
            "resultId": result["id"],
            "expectedVersion": result["version"],
        }
        denied = await Command(room, uuid4(), fields).send(manager)
        require_status(denied, 404)
        _safe(denied.json(), (*forbidden, safe))
        approval = Command(room, uuid4(), fields)
        receipt = await accepted(approval, requester)
        _safe(receipt, (*forbidden, safe))
        async with other.client("requester") as second:
            repeat = await accepted(approval, second)
        _require(receipt == repeat, "Publication retry returned a different receipt")
    source = await consented_publication(fixture, assignment_id)
    _require(
        (source.id, source.source_version, source.body)
        == (result["id"], result["version"], result["body"]),
        "Publication source differs from the accepted private preview",
    )
    controls = {
        "receiptId": source.receipt,
        "resultId": source.id,
        "threadId": source.thread,
        "assignmentId": source.assignment,
        "requestId": source.request,
    }
    wrong = [key for key, value in controls.items() if receipt.get(key) != value]
    _require(not wrong, f"Publication response mismatches its stored receipt in {','.join(wrong)}")
    counts = []
    for role, replica, cursor in baseline.cross_replica_readers():
        async with replace(fixture, api_base=stack.api_bases[replica]).client(role) as client:
            counts.append(
                await _published_replay(
                    client, room, assignment_id, cursor, result=source, forbidden=forbidden
                )
            )
            page = await _page(client, room, role=role, replica=replica)
            _safe(page, forbidden)
            source.check_page(page)
        async with replace(fixture, api_base=stack.api_bases[replica]).client(
            "outsider"
        ) as outsider:
            await _hidden_target(outsider, _path(room), _path(uuid4()), cursor, (*forbidden, safe))
    return {
        "consented_version": source.source_version,
        "public_item_revision": source.source_version + 1,
        "receipt_and_journal_aligned": True,
        "positive_snapshot_readers": 2,
        "cross_replica_replay_frames": counts,
        "owner_publish_denials": 1,
        "idempotent_receipts": 1,
        "outsider_denied_routes": 4,
    }
