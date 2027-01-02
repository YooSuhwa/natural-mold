"""A script's picture opens at the address that its result tells the model to write.

An approved script saves its files only as artifacts, so nothing is in the chat's output folder.
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import update

from app.agent_runtime.skill_executor import picture_note
from app.config import settings
from app.models.conversation import Conversation
from app.models.user import User
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.authz.test_independent_job_authority import delegation as delegation
from tests.conftest import TestSession
from tests.test_share_artifacts_router import _create_artifact_for_conversation

CHART = "chart.png"


def picture(color: str) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (1600, 900), color).save(data, "PNG")
    return data.getvalue()


RED, BLUE = picture("red"), picture("blue")


@pytest.fixture(autouse=True)
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "artifacts"))
    monkeypatch.setattr(settings, "conversation_output_dir", str(tmp_path / "conversations"))
    return tmp_path


class Chat:
    def __init__(self, folders: Path, ids: tuple[UUID, UUID]) -> None:
        self.folders = folders
        self.id, self.agent = ids
        self.folder = folders / "conversations" / str(self.id)

    async def saves(self, name: str, content: bytes, run: str | None = None) -> str:
        """The artifact that a script of this chat makes."""
        _, artifact = await _create_artifact_for_conversation(
            self.folders,
            conv_id=self.id,
            agent_id=self.agent,
            assistant_msg_id=run or str(uuid4()),
            filename=name,
            content=content,
        )
        return artifact

    def address(self, name: str) -> str:
        return f"/api/conversations/{self.id}/files/{quote(name, safe='')}"


@pytest.fixture
async def chat(folders: Path) -> Chat:
    return Chat(folders, await seed_artifact_conversation())


@pytest.mark.parametrize("name", [CHART, "매출 표 (1차) 50%.png"])
async def test_the_address_in_the_result_opens_the_picture(
    client: AsyncClient, chat: Chat, name: str
) -> None:
    await chat.saves(name, RED)
    (address,) = re.findall(r"\]\((\S+)\)", picture_note(str(chat.id), [name]))

    shown = await client.get(address)
    assert (shown.status_code, shown.content) == (200, RED)
    assert shown.headers["content-type"] == "image/png"
    assert shown.headers["cache-control"] == "private, no-store"
    small = await client.get(address, params={"variant": "preview"})
    assert small.headers["content-type"] == "image/webp"
    assert max(Image.open(io.BytesIO(small.content)).size) == 768


@pytest.mark.parametrize(
    ("name", "opens_as"),
    [
        ("견적.pdf", "application/pdf"),
        ("표.csv", "text/plain; charset=utf-8"),
        ("page.html", "text/plain; charset=utf-8"),
    ],
)
async def test_the_link_on_the_result_card_opens_the_file(
    client: AsyncClient, chat: Chat, name: str, opens_as: str
) -> None:
    """A page that a script wrote never runs on the address of the app."""
    await chat.saves(name, b"<script>1</script>")
    opened = await client.get(chat.address(name))

    assert (opened.status_code, opened.content) == (200, b"<script>1</script>")
    assert opened.headers["content-type"] == opens_as
    downloads = opens_as.startswith("text/plain")
    assert ("attachment" in opened.headers.get("content-disposition", "")) is downloads
    assert (opened.headers.get("x-content-type-options") == "nosniff") is downloads


async def test_a_file_in_the_output_folder_comes_first(client: AsyncClient, chat: Chat) -> None:
    await chat.saves(CHART, RED)
    chat.folder.mkdir(parents=True)
    (chat.folder / CHART).write_bytes(BLUE)

    assert (await client.get(chat.address(CHART))).content == BLUE


async def test_the_picture_of_a_sent_answer_stays(client: AsyncClient, chat: Chat) -> None:
    """A later edit, and a copy that the person saves under the same name, are other files."""
    text = "notes.md"
    artifact = await chat.saves(text, b"# first")
    url = f"/api/artifacts/{artifact}"
    (version,) = (await client.get(url + "/versions")).json()["items"]

    async def saved(mode: str, base: str, **change: Any) -> dict[str, Any]:
        body = {
            "mode": mode,
            "base_version_id": base,
            "target_conversation_id": str(chat.id),
            "request_id": str(uuid4()),
            **change,
        }
        staged = (await client.post(url + "/proposals", json=body)).json()
        proof = {key: staged[key] for key in ("request_id", "base_version_id", "digest")}
        link = f"{url}/proposals/{staged['proposal_id']}/commit"
        done = await client.post(link, json=proof)
        assert done.status_code == 201, done.text
        return done.json()

    change = {"op": "replace", "before": "first", "value": "edited"}
    edited = await saved("edit", version["version_id"], changes=[change])
    copied = await saved("copy", edited["version_id"])

    assert edited["artifact_id"] == artifact != copied["artifact_id"]
    for item in (artifact, copied["artifact_id"]):
        assert (await client.get(f"/api/artifacts/{item}/download")).content == b"# edited"
    assert (await client.get(chat.address(text))).content == b"# first"
    await client.delete(f"/api/conversations/{chat.id}/artifacts/{artifact}")
    assert (await client.get(chat.address(text))).status_code == 404


async def test_the_newest_answer_wins_as_in_the_output_folder(
    client: AsyncClient, chat: Chat
) -> None:
    await chat.saves(CHART, RED)
    newer = await chat.saves(CHART, BLUE)

    assert (await client.get(chat.address(CHART))).content == BLUE
    await client.delete(f"/api/conversations/{chat.id}/artifacts/{newer}")
    assert (await client.get(chat.address(CHART))).content == RED


async def test_a_deleted_file_does_not_open(client: AsyncClient, chat: Chat) -> None:
    artifact = await chat.saves(CHART, RED)
    assert (await client.get(chat.address(CHART), params={"variant": "preview"})).is_success
    await client.delete(f"/api/conversations/{chat.id}/artifacts/{artifact}")

    for variant in ("original", "preview"):
        denied = await client.get(chat.address(CHART), params={"variant": variant})
        assert denied.status_code == 404


async def test_only_this_chat_of_its_owner_opens_it(
    client: AsyncClient, folders: Path, chat: Chat
) -> None:
    """Another chat does not read it under its own address, and another person not at all."""
    other = Chat(folders, await seed_artifact_conversation())
    await chat.saves(CHART, RED)

    assert (await client.get(other.address(CHART))).status_code == 404
    await other.saves(CHART, BLUE)
    assert (await client.get(other.address(CHART))).content == BLUE
    assert (await client.get(chat.address(CHART))).content == RED
    async with TestSession() as own:
        stranger = User(id=uuid4(), email="other@example.com", name="Other")
        own.add(stranger)
        await own.flush()
        moved = update(Conversation).where(Conversation.id == chat.id)
        await own.execute(moved.values(user_id=stranger.id))
        await own.commit()
    assert (await client.get(chat.address(CHART))).status_code == 404


@pytest.mark.usefixtures("share_saver")
async def test_a_shared_link_does_not_open_it(
    client: AsyncClient, raw_client: AsyncClient, chat: Chat
) -> None:
    await chat.saves(CHART, RED)
    shared = await client.post(f"/api/conversations/{chat.id}/share")
    assert shared.is_success

    assert (await raw_client.get(chat.address(CHART))).status_code == 401


@pytest.mark.parametrize("variant", ["original", "preview"])
@pytest.mark.parametrize(
    "path",
    [
        "../{other}/chart.png",
        "../../artifacts/{key}",
        "{artifacts}/{key}",
        "sub/../chart.png",
        "./chart.png",
        "/chart.png",
        "..%2F{other}%2Fchart.png",
        "chart%.png",
        "CHART.png",
        ".moldy-work/chart.png",
    ],
)
async def test_a_path_is_never_followed_out_of_the_chat(
    client: AsyncClient, folders: Path, chat: Chat, path: str, variant: str
) -> None:
    other = Chat(folders, await seed_artifact_conversation())
    await chat.saves(CHART, RED)
    await other.saves(CHART, BLUE)
    other.folder.mkdir(parents=True)
    (other.folder / CHART).write_bytes(BLUE)
    stored = next(path for path in (folders / "artifacts").rglob(CHART))
    key = stored.relative_to(folders / "artifacts")
    asked = path.format(other=other.id, artifacts=folders / "artifacts", key=key)

    for address in (chat.address(asked), chat.address(asked).replace(".", "%2E")):
        denied = await client.get(address, params={"variant": variant})
        assert denied.status_code == 404, address


async def test_a_file_of_a_background_chat_follows_its_own_address(
    client: AsyncClient, folders: Path, delegation: Any
) -> None:
    """Only what a run of the job made is read there, as with the artifact itself."""
    _, parent, child, job = delegation
    chat = Chat(folders, (job.child_conversation_id, job.child_agent_id))
    base = f"/api/conversations/{chat.id}/artifacts"
    made = await chat.saves(CHART, RED, run=str(child.id))
    hidden = await chat.saves(CHART, BLUE, run=str(parent.id))
    for address in (f"{base}/{made}/content", chat.address(CHART)):
        assert (await client.get(address)).content == RED

    assert (await client.delete(f"{base}/{made}")).is_success
    for address in (f"{base}/{hidden}/content", chat.address(CHART)):
        assert (await client.get(address)).status_code == 404
