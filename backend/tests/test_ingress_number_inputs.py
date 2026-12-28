"""A number sent to a workflow is read as the digits a person would write."""

from __future__ import annotations

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.observations import INPUT
from app.conversation_gate.policy import new_company_gate_settings
from app.conversation_gate.reviewed_edits import refuse_private_edits
from app.models.audit_event import AuditEvent
from app.models.organization import Tenant
from app.models.workflow import WorkflowRun
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, ensure_unit_tenant
from tests.conftest import TestSession
from tests.test_ingress_every_entrance import _policy
from tests.test_workflow_nodes import SUMMARY, FakeModel, _graph, _output, _publish
from tests.test_workflow_nodes import model as model
from tests.test_workflow_runs import _job
from tests.test_workflow_starts import _webhook
from tests.workflow_fixtures import ref, text

CARD = "4111111111111111"
INPUTS = {"card": "number", "count": "integer", "ratio": "number", "urgent": "boolean"}
PLAIN = {"count": 3, "ratio": 0.5, "urgent": True}

numbers = pytest.mark.parametrize("card", [int(CARD), float(CARD)], ids=["integer", "whole float"])
entrances = pytest.mark.parametrize("hook", [False, True], ids=["workflow", "webhook"])


async def run_with(
    client: AsyncClient, db: AsyncSession, workflow: str, inputs: dict[str, object], *, hook: bool
) -> WorkflowRun:
    url, headers = f"/api/workflows/{workflow}/runs", {}
    if hook:
        created = await _webhook(client, workflow)
        url = f"/hooks/workflows/{created['public_id']}/runs"
        headers = {"Authorization": f"Bearer {created['token']}"}
    started = await client.post(url, json={"inputs": inputs}, headers=headers)
    assert started.status_code == (202 if hook else 201), started.text
    run_id = started.json()["run_id" if hook else "id"]
    assert await _job(run_id) == {"outcome": "completed"}
    run = await db.get(WorkflowRun, UUID(run_id))
    assert run is not None
    return run


@pytest.fixture
async def workflow(client: AsyncClient, model: FakeModel, monkeypatch: pytest.MonkeyPatch) -> str:
    """One model step whose prompt holds every input."""
    monkeypatch.setattr("app.database.async_session", TestSession)
    model.answers.append({"summary": "ok"})
    prompt = [part for name in INPUTS for part in (text(f" {name}="), ref("input", f"/{name}"))]
    step = {"id": "sum", "type": "llm", "prompt": prompt, "output_schema": SUMMARY}
    return await _publish(
        client,
        _graph(
            [step, _output(s=[ref("sum", "/summary")])],
            [("start", "sum", None), ("sum", "done", None)],
            inputs=[{"name": name, "type": kind} for name, kind in INPUTS.items()],
        ),
    )


@numbers
@entrances
async def test_a_private_number_is_masked_before_it_is_stored_or_sent(
    client: AsyncClient, db: AsyncSession, model: FakeModel, workflow: str, card: float, hook: bool
) -> None:
    await _policy(db)

    run = await run_with(client, db, workflow, {"card": card, **PLAIN}, hook=hook)

    assert run.input == {"card": "[카드번호]", **PLAIN}
    assert [type(run.input[name]) for name in PLAIN] == [int, float, bool]
    [prompt] = model.prompts
    assert "[카드번호]" in prompt and CARD not in prompt


@numbers
@entrances
async def test_a_company_that_only_observes_counts_a_private_number(
    client: AsyncClient, db: AsyncSession, model: FakeModel, workflow: str, card: float, hook: bool
) -> None:
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = {**tenant.settings, **new_company_gate_settings()}
    await db.commit()

    run = await run_with(client, db, workflow, {"card": card, **PLAIN}, hook=hook)

    assert run.input == {"card": card, **PLAIN}
    assert CARD in model.prompts[0]
    [audit] = await db.scalars(select(AuditEvent).where(AuditEvent.action == INPUT))
    assert audit.event_metadata and audit.event_metadata["observed_counts"] == {"CARD": 1}


@numbers
async def test_a_reviewer_cannot_add_a_private_number(db: AsyncSession, card: float) -> None:
    await ensure_unit_tenant(db)
    await _policy(db)
    edit = {"decisions": [{"type": "edit", "edited_action": {"args": {"card": card}}}]}

    def shown(value: float) -> dict[str, object]:
        return {"action_requests": [{"name": "pay", "args": {"card": value}}]}

    await refuse_private_edits(db, TEST_TENANT_ID, [(edit, shown(card))])
    with pytest.raises(GateRejected) as refused:
        await refuse_private_edits(db, TEST_TENANT_ID, [(edit, shown(0))])
    assert refused.value.reason is GateReason.PRIVATE_EDIT
