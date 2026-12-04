"""S17: publish the exact version a requester previewed, then recheck each reader."""

# ruff: noqa: S101 -- assertions are the acceptance criteria.
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import sys
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from ag_ui_acceptance.processes import managed, wait_ready
from aiohttp import web
from aiohttp.test_utils import TestServer
from app.config import settings
from app.models.conversation_artifact import ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.room import RoomFileVersion
from app.models.room_file import RoomFileCandidate, RoomFileObject, RoomFilePublication
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_file_objects import sweep_unlinked_files
from file_s17_chromium import browser_journey
from file_s17_diagnostics import error_sites
from file_s17_materials import verify_materials
from file_s17_policy import base, file_objects, no_store, verify_policy
from file_s17_provider import FIRST, FIRST_REQUEST, NAME, SECOND, SECOND_REQUEST, FileProvider
from file_s17_rollback import reject_one_publication
from room_http import checked, give, revoke
from sqlalchemy import delete, select
from timeline_client import command as send_command
from timeline_client import command_input
from work_prepared_receipts import _configure

if TYPE_CHECKING:
    import httpx
    from file_s17_chromium import BrowserJourney
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


async def command(fx: WorkFixture, operation: str, **arguments: Any) -> dict:
    payload = command_input(fx.room_id, operation, uuid4(), **arguments)
    async with fx.client() as client:
        receipt, _ = await send_command(client, fx.room_id, payload)
    return receipt


async def check_more(
    browser: BrowserJourney, name: str, prepare: Awaitable[dict], **extra: Any
) -> None:
    try:
        values = await prepare
    except Exception as error:
        values = {"preparationError": type(error).__name__}
    await browser.step(name, **values, **extra)


def _version(item: dict, number: int, text: str) -> dict[str, Any]:
    assert item["name"] == NAME
    assert item["version"] == number
    assert item["byte_size"] == len(text.encode())
    assert item["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    return {"id": item["id"], "sha256": item["sha256"], "text": text}


async def list_candidates(
    client: httpx.AsyncClient, fx: WorkFixture, assignment: UUID
) -> list[dict]:
    response = await checked(
        client, "GET", base(fx) + "/candidates", 200, params={"assignment_id": str(assignment)}
    )
    no_store(response)
    return sorted(response.json()["items"], key=lambda item: item["version"])


@contextmanager
def refuse_new_object(source: Path, root: Path) -> Iterator[None]:
    # Only block new writes in this disposable room. Existing source reads stay available.
    parent = source.parent.resolve(strict=True)
    if not parent.is_relative_to(root.resolve(strict=True)) or not source.is_file():
        raise ValueError("Expected a committed object in this fixture's Room")
    prior = stat.S_IMODE(parent.stat().st_mode)
    try:
        parent.chmod(prior & ~0o222)
        if os.access(parent, os.W_OK):
            raise RuntimeError(
                "Run the native storage outage probe with an unprivileged OS account"
            )
        yield
    finally:
        parent.chmod(prior)


async def publication_counts(fx: WorkFixture, key: UUID, first: dict) -> tuple[int, int, int]:
    async with fx.db() as db:
        versions = list(
            await db.scalars(
                select(RoomFilePublication).where(
                    RoomFilePublication.room_id == fx.room_id,
                    RoomFilePublication.source_candidate_id == UUID(first["id"]),
                )
            )
        )
        receipts = list(
            await db.scalars(
                select(RoomCommandReceipt).where(
                    RoomCommandReceipt.room_id == fx.room_id, RoomCommandReceipt.command_id == key
                )
            )
        )
        events = list(
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == fx.room_id,
                    RoomEvent.kind.like("%file%"),
                    RoomEvent.audience == "room",
                )
            )
        )
        if versions:
            [publication] = versions
            assert publication.approved_by == fx.requester_id
            assert publication.sha256 == first["sha256"]
            assert publication.source_assignment_id is not None
            assert publication.policy_version
            assert publication.detector_version
            assert [publication.receipt_id] == [receipt.id for receipt in receipts]
        return len(versions), len(receipts), len(events)


async def publish(
    fx: WorkFixture, browser: BrowserJourney | None, first: dict, second: dict, assignment: UUID
) -> tuple[dict, Path]:
    url = base(fx)
    candidate_url = f"{url}/candidates/{first['id']}"
    key = uuid4()
    body = {"client_request_id": str(key), "sha256": first["sha256"]}
    objects = Path(settings.storage_local_root)
    room_objects = objects / "tenants" / str(fx.tenant_id) / "rooms" / str(fx.room_id)
    async with fx.db() as db:
        source = await db.get_one(RoomFileCandidate, UUID(first["id"]))
        assert source.run_id
        assert source.assignment_id == assignment
        source_path = room_objects / "file-objects" / str(source.object_id)
    before = await asyncio.to_thread(file_objects, fx)
    prior_counts = await publication_counts(fx, key, first)
    assert prior_counts[:2] == (0, 0)
    async with fx.client() as requester, fx.client("manager") as manager:
        await checked(manager, "POST", candidate_url + "/publish", 404, json=body)
        await checked(
            requester,
            "POST",
            candidate_url + "/publish",
            409,
            json={**body, "sha256": second["sha256"]},
        )
        with refuse_new_object(source_path, room_objects):
            if browser:
                fault = await browser.step("copy_failed", v2=second)
                key = UUID(fault["requestId"])
                body["client_request_id"] = str(key)
            else:
                await checked(requester, "POST", candidate_url + "/publish", 503, json=body)
        assert await publication_counts(fx, key, first) == prior_counts
        assert await asyncio.to_thread(file_objects, fx) == before
        async with reject_one_publication(fx, UUID(first["id"])):
            await checked(requester, "POST", candidate_url + "/publish", 500, json=body)
        assert await publication_counts(fx, key, first) == prior_counts
        assert await asyncio.to_thread(file_objects, fx) == before
        assert (await checked(manager, "GET", url, 200)).json()["items"] == []
        for version in (first, second):
            await checked(manager, "GET", f"{url}/{version['id']}/download", 404)
            await checked(manager, "GET", f"{url}/candidates/{version['id']}/preview", 404)
        for path in (
            "/api/notifications",
            f"/api/rooms/{fx.room_id}/snapshot",
            f"/api/rooms/{fx.room_id}/history",
        ):
            response = await checked(manager, "GET", path, 200)
            for version in (first, second):
                for private_field in ("id", "sha256", "text"):
                    assert version[private_field] not in response.text
        if browser:
            approved = await browser.step("approve")
            assert approved["requestId"] == str(key)
            public = approved["public"]
        else:
            public = (
                await checked(requester, "POST", candidate_url + "/publish", 201, json=body)
            ).json()
        replay = (
            await checked(requester, "POST", candidate_url + "/publish", 200, json=body)
        ).json()
        assert replay == public
        assert (public["name"], public["byte_size"], public["sha256"]) == (
            NAME,
            len(FIRST.encode()),
            first["sha256"],
        )
        assert public["id"] not in (first["id"], second["id"])
        assert await publication_counts(fx, key, first) == (1, 1, prior_counts[2] + 1)
        after = await asyncio.to_thread(file_objects, fx)
        assert len(after) == len(before) + 1
    return public, source_path


async def completed_candidate(fx: WorkFixture, assignment: UUID) -> tuple[UUID, UUID, dict]:
    async with asyncio.timeout(100):
        while True:
            async with fx.db() as db:
                physical = await db.scalar(
                    select(RoomAssignmentRun).where(RoomAssignmentRun.assignment_id == assignment)
                )
                row = await db.scalar(
                    select(RoomFileCandidate).where(RoomFileCandidate.assignment_id == assignment)
                )
                if physical is not None and physical.observed_status in (
                    "failed",
                    "canceled",
                    "stale",
                ):
                    reason = await db.scalar(
                        select(ConversationRun.error_code).where(
                            ConversationRun.id == physical.run_id
                        )
                    )
                    raise AssertionError(
                        f"Room file execution ended as {physical.observed_status} ({reason})"
                    )
                if (
                    row is not None
                    and physical is not None
                    and physical.observed_status == "completed"
                ):
                    assert row.run_id == physical.run_id
                    assert row.conversation_id == physical.conversation_id
                    async with fx.client() as requester:
                        versions = await list_candidates(requester, fx, assignment)
                        [item] = [i for i in versions if i["id"] == str(row.id)]
                    assert [i["version"] for i in versions] == list(range(1, item["version"] + 1))
                    return physical.run_id, physical.conversation_id, item
            await asyncio.sleep(0.15)


async def create_versions(
    fx: WorkFixture, browser: BrowserJourney, provider: FileProvider
) -> tuple[dict, dict, UUID]:
    initial = await command(
        fx,
        "room_post",
        text=FIRST_REQUEST,
        audience="room",
        recipientIds=[{"kind": "agent", "id": str(fx.agent_a)}],
        fileVersionIds=[],
        resultFileFormat="markdown",
    )
    message = initial["messageId"]
    [original] = initial["assignmentIds"]
    assignment = UUID(original)
    run, conversation, item = await completed_candidate(fx, assignment)
    first = _version(item, 1, FIRST)
    url = base(fx)
    async with fx.client() as requester:
        preview = await checked(requester, "GET", f"{url}/candidates/{first['id']}/preview", 200)
        assert preview.content == FIRST.encode()
        no_store(preview)
    await browser.step("preview", assignment_id=original, filename=NAME, v1=first)
    edit = await command(fx, "room_edit", messageId=message, expectedVersion=1, text=SECOND_REQUEST)
    assert edit["messageVersion"] == 2
    assert provider.model_sends == [1]
    retried = await command(
        fx, "room_retry", assignmentId=original, messageId=message, expectedVersion=2
    )
    task = UUID(retried["taskId"])
    async with asyncio.timeout(100):
        while True:
            async with fx.db() as db:
                latest = await db.scalar(
                    select(RoomAssignment.id).where(
                        RoomAssignment.task_id == task,
                        RoomAssignment.is_current,
                        RoomAssignment.attempt_no == 2,
                    )
                )
                if latest:
                    break
            await asyncio.sleep(0.15)
    successor = str(latest)
    assert successor != original
    assert retried["assignmentId"] in (original, successor)
    async with fx.db() as db:
        attempts = [await db.get_one(RoomAssignment, UUID(i)) for i in (original, successor)]
        assert [a.task_id for a in attempts] == [UUID(retried["taskId"])] * 2
        assert [a.request_id for a in attempts] == [UUID(initial["requestId"])] * 2
        assert [a.input_version for a in attempts] == [1, 2]
    later, later_conversation, item_two = await completed_candidate(fx, UUID(successor))
    assert later != run
    assert item_two["file_id"] == item["file_id"]
    second = _version(item_two, 2, SECOND)
    assert provider.model_sends == [1, 2]
    async with fx.db() as db:
        all_private = await db.scalars(
            select(ConversationArtifact.id).where(
                ConversationArtifact.conversation_id.in_({conversation, later_conversation})
            )
        )
        assert all_private.all() == []
    async with fx.client() as req:
        await checked(req, "GET", f"/api/conversations/{conversation}/files", 404)
        await checked(req, "GET", f"/api/conversations/{later_conversation}/files", 404)
        v1 = await checked(req, "GET", f"{url}/candidates/{first['id']}/preview", 200)
        assert v1.content == FIRST.encode()
    return first, second, assignment


@asynccontextmanager
async def file_worker(workers: WorkProcesses) -> AsyncIterator[None]:
    argv = [sys.executable, "-m", "app.jobs.worker", "--types", "room.result_file@v1"]
    with managed("file-s17-result-worker", argv, workers.backend, workers.env, workers.logs) as (
        process,
        log,
    ):
        await asyncio.to_thread(
            wait_ready, process, log, workers.env, marker="started for", timeout=60
        )
        yield


async def verify(fx: WorkFixture, workers: WorkProcesses) -> dict:
    try:
        return await _verify(fx, workers)
    except Exception:
        folder = Path(os.environ["ROOMS_BROWSER_OUTPUT"]).parent
        diagnostic = await asyncio.to_thread(error_sites, workers.logs)
        (folder / "s17-error-sites.json").write_text(json.dumps(diagnostic, indent=2) + "\n")
        raise


async def _verify(fx: WorkFixture, workers: WorkProcesses) -> dict:
    url = base(fx)
    other = await fx.other_room()
    async with fx.client("manager") as manager, fx.client("outsider") as outsider:
        await checked(outsider, "GET", url, 404)
        grant = await give(manager, "room", str(fx.room_id), "user", str(fx.outsider_id), "member")
    provider = FileProvider()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider.respond)
    async with (
        TestServer(app, host="127.0.0.1") as server,
        browser_journey(fx) as browser,
        file_worker(workers),
    ):
        await _configure(fx, str(server.make_url("/v1")), provider.key)
        await workers.start()
        if browser:
            from file_s17_instruction_fixture import prepare_instruction_room

            await check_more(browser, "instructions", prepare_instruction_room(fx))
        try:
            first, second, assignment = await create_versions(fx, browser, provider)
        except Exception as error:
            error.add_note(
                f"S17 model contacts={provider.contacts} offered={provider.offered_tool_sets} "
                f"answers={provider.model_sends}"
            )
            raise
        public, source = await publish(fx, browser, first, second, assignment)
        await browser.step("published", public={"id": public["id"], "sha256": public["sha256"]})
        if browser:
            from file_s17_metadata_fixture import verify_result_metadata

            await check_more(
                browser,
                "attribution",
                verify_result_metadata(fx, public["id"], assignment),
                versionId=public["id"],
                assignmentId=str(assignment),
                expectedAgentId=str(fx.agent_a),
            )
        async with other.client() as req:
            await checked(req, "GET", f"{url}/{public['id']}/download", 404)
        async with fx.client("manager") as manager:
            await revoke(manager, grant)
            await browser.step("revoked")
            assert (
                await checked(manager, "GET", f"{url}/{public['id']}/download", 200)
            ).content == FIRST.encode()
            grant = await give(
                manager, "room", str(fx.room_id), "user", str(fx.outsider_id), "member"
            )
        async with fx.client("outsider") as rejoined:
            assert (
                await checked(rejoined, "GET", f"{url}/{public['id']}/download", 200)
            ).content == FIRST.encode()
            await checked(rejoined, "GET", f"{url}/candidates/{second['id']}/preview", 404)
        async with fx.db() as db:
            await db.execute(
                delete(RoomFileCandidate).where(RoomFileCandidate.id == UUID(first["id"]))
            )
            published = await db.get_one(RoomFileVersion, UUID(public["id"]))
            assert Path(settings.storage_local_root) / published.storage_key != source
            lease = await db.get_one(RoomFileObject, UUID(source.name))
            lease.cleanup_after = datetime.now(UTC) - timedelta(seconds=1)
        async with fx.db() as db:
            swept = await sweep_unlinked_files(db, tenant_id=fx.tenant_id)
            assert swept >= 1
        assert not await asyncio.to_thread(source.exists)
        async with fx.client("manager") as manager:
            downloaded = await checked(manager, "GET", f"{url}/{public['id']}/download", 200)
            assert downloaded.content == FIRST.encode()
            no_store(downloaded)
            await revoke(manager, grant)
            await checked(
                manager,
                "DELETE",
                f"{url}/{public['id']}",
                204,
                headers={"X-Client-Request-Id": str(uuid4())},
            )
            await give(manager, "room", str(fx.room_id), "user", str(fx.outsider_id), "member")
        async with fx.client("outsider") as rejoined:
            await checked(rejoined, "GET", f"{url}/{public['id']}/download", 404)
        async with fx.client("manager") as manager:
            await revoke(manager, fx.room_grant_id)
            await give(manager, "room", str(fx.room_id), "user", str(fx.requester_id), "member")
        async with fx.client() as returning_requester:
            await checked(
                returning_requester, "GET", f"{url}/candidates/{second['id']}/preview", 404
            )
            await checked(
                returning_requester,
                "POST",
                f"{url}/candidates/{second['id']}/publish",
                404,
                json={"client_request_id": str(uuid4()), "sha256": second["sha256"]},
            )
            await checked(
                returning_requester,
                "GET",
                f"{url}/candidates",
                404,
                params={"assignment_id": str(assignment)},
            )
        materials = await verify_materials(fx, workers, provider)
        if browser:
            from file_s17_metadata_fixture import prepare_metadata_room

            await check_more(browser, "metadata", prepare_metadata_room(fx))
        observed = dict(browser.observations)
    policy = await verify_policy(fx)
    extensions = {
        name: observed.pop(name)
        for name in ("instructions", "attribution", "metadata")
        if name in observed
    }
    evidence = {
        "separate_worker": True,
        "model_http_sends": provider.model_sends,
        "model_offered_tool_sets": provider.offered_tool_sets,
        "private_versions": 2,
        "approved_version": 1,
        "copy_and_commit_failures_then_retry_http": [503, 500, 201, 200],
        "published_objects": 1,
        "after_source_retention": "same V1",
        "after_reader_revocation": 404,
        "private_preview_and_publication_in_new_requester_period": 404,
        "cross_organization": 404,
        "raw_format_and_policy": policy,
        "selected_file_materials": materials,
        "browser": observed,
    }
    if extensions:
        folder = Path(os.environ["ROOMS_BROWSER_OUTPUT"]).parent
        (folder / "s17-core.json").write_text(json.dumps(evidence, indent=2) + "\n")
        (folder / "s17-extensions.json").write_text(json.dumps(extensions, indent=2) + "\n")
        failed = [name for name, item in extensions.items() if item["status"] != "passed"]
        if failed:
            raise AssertionError(f"Room file checks did not pass: {failed}")
        evidence["extensions"] = extensions
    return evidence
