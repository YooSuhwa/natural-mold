from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.message_attachment import MessageAttachment
from app.models.model import Model
from app.models.user import User
from app.services.artifact_storage import LocalArtifactStorageBackend
from app.services.chat_resource_context import (
    ChatResourceContextResolver,
    ResourceContextDependencies,
    ResourceContextScope,
)
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID


@dataclass(frozen=True, slots=True)
class SeededResourceContext:
    user: User
    agent: Agent
    conversation: Conversation


async def seed_resource_context(db: AsyncSession) -> SeededResourceContext:
    user = User(id=TEST_USER_ID, email="owner@test.com", name="Owner")
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add_all([user, model])
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
    agent = Agent(
        user_id=user.id,
        name="Agent",
        system_prompt="system",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()
    conversation = Conversation(
        agent_id=agent.id,
        title="Current",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.flush()
    return SeededResourceContext(user=user, agent=agent, conversation=conversation)


def resource_context_resolver(
    db: AsyncSession,
    seeded: SeededResourceContext,
    storage_root: Path,
) -> ChatResourceContextResolver:
    return ChatResourceContextResolver(
        db,
        ResourceContextScope(
            context=unit_context(seeded.user.id),
            agent_id=seeded.agent.id,
            conversation_id=seeded.conversation.id,
        ),
        ResourceContextDependencies(
            artifact_storage=LocalArtifactStorageBackend(storage_root),
        ),
    )


async def seed_context_attachment(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    storage_root: Path,
) -> MessageAttachment:
    stored = storage_root / "context.txt"
    stored.write_text("enqueue snapshot", encoding="utf-8")
    attachment = MessageAttachment(
        user_id=TEST_USER_ID,
        conversation_id=conversation_id,
        message_id=str(uuid.uuid4()),
        filename="context.txt",
        mime_type="text/plain",
        size_bytes=stored.stat().st_size,
        storage_path=str(stored),
        url="/api/uploads/context",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(attachment)
    await db.flush()
    return attachment


def context_command(
    conversation_id: uuid.UUID, attachment_id: uuid.UUID, run_id: str, **controls: str
) -> dict[str, Any]:
    return ag_ui_run_input(
        conversation_id,
        runId=run_id,
        messages=[{"id": "turn", "role": "user", "content": "use context"}],
        forwardedProps={
            "moldy": {
                **controls,
                "resourceContext": {
                    "resources": [
                        {"kind": "file", "id": str(attachment_id), "label": "shown label"}
                    ]
                },
            }
        },
    )


async def input_for_command(
    db: AsyncSession, conversation_id: uuid.UUID, run_id: str
) -> ConversationRunInput:
    receipt = await db.get(AgUiCommandReceipt, (conversation_id, run_id))
    assert receipt is not None and receipt.input_id is not None
    item = await db.get(ConversationRunInput, receipt.input_id)
    assert item is not None
    return item
