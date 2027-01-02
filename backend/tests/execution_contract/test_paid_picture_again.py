"""A picture that was paid for and not saved is fetched again, never bought again."""

from __future__ import annotations

import io
import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from PIL import Image
from sqlalchemy import select

from app.agent_runtime.skill_executor import _create_skill_execute_tool
from app.agent_runtime.ui_data_projection import PICTURE_NOTE
from app.approvals import service as approval
from app.chat_recovery.fence import run_fence_scope
from app.chat_recovery.receipts import ToolDispatch
from app.config import settings
from app.marketplace import skill_execution_profiles as intake
from app.marketplace.skill_runtime import SkillToolContext
from app.models.conversation_artifact import ConversationArtifact
from app.models.credential import Credential
from app.models.execution_contract import ChargeLink
from app.models.skill_execution import SkillPlan
from app.services.artifact_storage import LocalArtifactStorageBackend
from app.services.execution_contract.identity import digest
from app.skills.execution import skill_dispatch
from app.skills.execution import skill_images as images
from app.skills.execution.skill_adapters import isolated
from app.skills.execution.skill_approval import PrepareSkills
from tests.execution_contract.skill_packages import attach
from tests.execution_contract.test_skill_images import Fixture
from tests.execution_contract.test_skill_plans import enabled_chat, resume_worker
from tests.test_skill_plan_contract import image_command


class Shop(Fixture):
    engine = "sha256:" + "f" * 64

    def __init__(self) -> None:
        super().__init__()
        self.bought: list[str] = []
        picture = io.BytesIO()
        Image.new("RGB", (960, 540), "teal").save(picture, "PNG")
        self.picture = picture.getvalue()

    async def send(self, key: str, request: Any, files: Any) -> images.Receipt:
        self.bought.append(key)
        day = datetime.now(UTC).date()
        receipt = images.Receipt("invoice", Decimal("0.034"), day, self.picture)
        self.receipts[key] = receipt
        return receipt


def fails_once(monkeypatch: pytest.MonkeyPatch, lost: str | None) -> None:
    """The disk fails after the payment: for the script's folder, or for the artifact store."""
    left = [OSError("disk full")]
    save, put = images.save, LocalArtifactStorageBackend.put_file

    def in_folder(*args: Any) -> str:
        if left:
            raise left.pop()
        return save(*args)

    async def in_store(self: LocalArtifactStorageBackend, **item: Any) -> Any:
        if left:
            raise left.pop()
        return await put(self, **item)

    if lost == "folder":
        monkeypatch.setattr(images, "save", in_folder)
    if lost == "store":
        monkeypatch.setattr(LocalArtifactStorageBackend, "put_file", in_store)


@pytest.mark.parametrize("lost", [None, "folder", "store"])
async def test_the_result_is_the_same_and_it_is_paid_once(
    db: Any, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lost: str | None
) -> None:
    shop = Shop()
    for key, value in {
        "artifact_storage_dir": str(tmp_path / "objects"),
        "conversation_output_dir": str(tmp_path / "conversations"),
        "skill_policy_mode": "enforce",
        "skill_image_consent": True,
        "skill_image_providers": [shop.name],
    }.items():
        monkeypatch.setattr(settings, key, value)
    run, _, fence = await enabled_chat(db)
    assert run.tenant_id
    run.run_source = "CHAT"
    run.metadata_json = {"skill_policy_mode": "enforce"}
    key = Credential(
        user_id=run.user_id,
        org_id=run.org_id,
        tenant_id=run.tenant_id,
        definition_key="test",
        name="fixture",
        data_encrypted="stub",
        key_id="fixture",
    )
    db.add(key)
    await db.flush()
    shop.binding = (key.id, key.connection_revision)
    chat = str(run.conversation_id)
    ctx = SkillToolContext(
        chat,
        tmp_path / "conversations" / chat,
        tmp_path / "skills",
        {},
        user_id=run.user_id,
        agent_id=run.agent_id,
        tenant_id=run.tenant_id,
        goal_sandbox_run_id=str(run.id),
    )
    verdicts: dict[Any, Any] = {}
    await attach(db, run, ctx, shop, verdicts, "image-generation", "image", shop.engine)
    await db.commit()

    async def read(db: Any, fence: Any, agent: Any, skill: Any, boundary: Any = None) -> Any:
        return verdicts[skill.id]

    async def container(*_: Any, **__: Any) -> bytes:
        url = shop.base_url + "/images/generations"
        asked = {"model": shop.model, "prompt": "주차 안내 표지", "size": "1536x864"}
        request = {"url": url, "payload": asked, "model": shop.model, "prompt": asked["prompt"]}
        return json.dumps(request).encode()

    monkeypatch.setattr(intake, "read_inspection", read)
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=shop))
    monkeypatch.setattr(isolated, "container", container)
    tool = _create_skill_execute_tool(ctx)
    args = {
        "skill_directory": f"/runtime/{chat}/skills/image-generation/",
        "command": image_command("주차 안내 표지"),
    }
    call = {"name": tool.name, "args": args, "id": "picture", "type": "tool_call"}
    asked = AIMessage(id="asked", content="", tool_calls=[call])
    fence = replace(fence, skill_policy_mode="enforce")
    with run_fence_scope(fence):
        state = await PrepareSkills([tool], None, None).evaluate({"messages": [asked]})
    assert state and state["skill_plans"], state
    plan = (await db.scalars(select(SkillPlan))).one()
    preview = await images.preview(db, plan.plan["quote"], plan.expires_at)
    action = {"name": tool.name, "args": args, "cost_required": True, "cost_preview": preview}
    review = {
        "action_name": tool.name,
        "allowed_decisions": ["approve", "reject"],
        "skill_call_id": call["id"],
        "skill_plan": state["skill_plans"][call["id"]],
    }
    card = {"action_requests": [action], "review_configs": [review]}
    await approval.record_pending(
        db,
        run,
        [approval.PendingInterrupt("card", card)],
        origin=approval.RunOrigin(agent_name="test"),
    )
    resumed, fence = await resume_worker(db, run, ctx)
    approved = approval.Claim(run.id, {"card": ["approve"]}, "chat", run.user_id, resumed.id)
    await approval.claim(db, approved)
    await db.commit()

    fails_once(monkeypatch, lost)
    request = SimpleNamespace(tool_call=call, tool=tool, state=state)
    dispatch = ToolDispatch(call["id"], tool.name, digest(args), False)
    with run_fence_scope(fence):
        result = await skill_dispatch.invoke(
            fence, dispatch, request, lambda asked: asked.tool.ainvoke(asked.tool_call)
        )

    assert len(shop.bought) == 1
    assert shop.lookups == (shop.bought if lost else [])
    assert len((await db.scalars(select(ChargeLink))).all()) == 1
    made = (await db.scalars(select(ConversationArtifact))).one()
    assert re.fullmatch(r"image-[0-9a-f]{32}\.png", made.logical_path)
    address = f"/api/conversations/{chat}/files/{made.logical_path}"
    assert result.content == (
        f"{PICTURE_NOTE}![image]({address})\n\nOUTPUT_FILES: {made.logical_path}"
    )
    assert (await client.get(address)).content == shop.picture
