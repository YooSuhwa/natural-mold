"""Build two public revisions and private and withdrawn controls for Office deep links."""

from hashlib import sha256
from uuid import UUID, uuid4

import httpx
from file_s17_policy import base, no_store, upload
from room_http import checked, login
from timeline_client import command, command_input
from timeline_office_live_roles import room_observer
from work_file_s17 import completed_candidate, file_worker
from work_fixtures import WorkFixture, build_fixture
from work_processes import WorkProcesses


def _version(row: dict, content: str) -> dict:
    if row["sha256"] != sha256(content.encode()).hexdigest():
        raise AssertionError("The stored file version contains different bytes")
    return {key: row[key] for key in ("id", "file_id", "version", "name", "sha256")} | {
        "text": content,
    }


async def _candidate(
    fx: WorkFixture, requester: httpx.AsyncClient, number: int
) -> tuple[dict, str]:
    receipt, _ = await command(
        requester,
        fx.room_id,
        command_input(
            fx.room_id,
            "room_post",
            uuid4(),
            text=f"E2E_ROOM_HANDOFF_SAMPLE {number}",
            audience="room",
            recipientIds=[{"kind": "agent", "id": str(fx.agent_a)}],
            fileVersionIds=[],
            resultFileFormat="markdown",
        ),
    )
    (assignment,) = receipt["assignmentIds"]
    _, _, candidate = await completed_candidate(fx, UUID(assignment))
    return _version(candidate, f"Evidence item {number}."), assignment


async def _check_scope(
    fx: WorkFixture, accounts: dict, versions: dict, private_assignment: str
) -> None:
    files = base(fx)
    expected = {versions[key]["id"] for key in ("v1", "v2")}
    candidate_id = versions["candidate"]["id"]
    for role, account in accounts.items():
        status = 404 if role == "outsider" else 200
        async with httpx.AsyncClient(base_url=fx.api_base, timeout=25, trust_env=False) as actor:
            await login(actor, account, str(fx.org_id))
            listed = await checked(actor, "GET", files, status)
            if status == 200 and {row["id"] for row in listed.json()["items"]} != expected:
                raise AssertionError(f"{role} received different published versions")
            for key, version in versions.items():
                visible_status = status if key in ("v1", "v2") else 404
                for action in ("preview", "download"):
                    known = await checked(
                        actor, "GET", f"{files}/{version['id']}/{action}", visible_status
                    )
                    if visible_status == 200:
                        no_store(known)
                        if known.content != version["text"].encode():
                            raise AssertionError(f"{role} opened different file bytes")
            private = await checked(
                actor,
                "GET",
                f"{files}/candidates/{candidate_id}/preview",
                200 if role == "requester" else 404,
            )
            if role == "requester":
                choices = await checked(
                    actor,
                    "GET",
                    files + "/candidates",
                    200,
                    params={"assignment_id": private_assignment, "exact_attempt": "true"},
                )
                if {row["id"] for row in choices.json()["items"]} != {candidate_id}:
                    raise AssertionError("The pending private candidate is not in its own attempt")
                if private.content != versions["candidate"]["text"].encode():
                    raise AssertionError("The requester could not open their private candidate")


async def file_version_fixture(api_base: str, workers: WorkProcesses) -> dict:
    """Return private browser inputs. Only a newly provisioned organization's room is changed."""
    fx = await build_fixture(api_base, "timeline", office=True)
    accounts = {
        **fx.identities.accounts,
        "observer": await room_observer(fx, (fx.room_id,)),
    }
    files = base(fx)
    async with (
        fx.client("requester") as requester,
        fx.client("manager") as owner,
        file_worker(workers),
    ):
        original, assignment = await _candidate(fx, requester, 1)
        published = await checked(
            requester,
            "POST",
            f"{files}/candidates/{original['id']}/publish",
            201,
            json={"client_request_id": str(uuid4()), "sha256": original["sha256"]},
        )
        first = _version(published.json(), original["text"])
        revised_text = "The revised public report contains the second delivery decision."
        updated = await upload(
            owner,
            files,
            first["name"],
            "text/markdown",
            revised_text.encode(),
            201,
            **{"X-Room-File-Id": first["file_id"], "X-Expected-Version": "1"},
        )
        second = _version(updated.json(), revised_text)
        if (
            first["file_id"] != second["file_id"]
            or (first["version"], second["version"]) != (1, 2)
            or first["sha256"] == second["sha256"]
        ):
            raise AssertionError("The two public revisions must share a file and differ in bytes")
        private, private_assignment = await _candidate(fx, requester, 3)
        withdrawn_text = "Withdrawn report from a separate file."
        uploaded = await upload(
            owner, files, "withdrawn-report.md", "text/markdown", withdrawn_text.encode(), 201
        )
        withdrawn = _version(uploaded.json(), withdrawn_text)
        await checked(
            owner,
            "DELETE",
            f"{files}/{withdrawn['id']}",
            204,
            headers={"X-Client-Request-Id": str(uuid4())},
        )
    versions = {"v1": first, "v2": second, "candidate": private, "revoked": withdrawn}
    await _check_scope(fx, accounts, versions, private_assignment)
    return {
        "api_base": api_base,
        "tenant_id": str(fx.tenant_id),
        "org_id": str(fx.org_id),
        "accounts": accounts,
        "room_id": str(fx.room_id),
        "versions": versions,
        "public_assignment_id": assignment,
        "candidate_assignment_id": private_assignment,
    }
