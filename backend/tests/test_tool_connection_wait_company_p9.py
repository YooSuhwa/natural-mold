"""A company shared credential change asks for a check of the waits naming it (2-5, D6)."""

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e07_support import TENANT
from tests.authz.e09_support import MEMBER, acting_as, make_admin
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_check_p9 import _missing, _reload, _tool, _wait

CREDENTIALS = f"{TENANT}/credentials"
NEW = {"definition_key": "openai", "name": "사내 키", "data": {"api_key": "sk-company"}}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI):
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def test_a_company_credential_update_wakes_the_waits_naming_it(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    created = (await client.post(CREDENTIALS, json=NEW)).json()
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    item = _missing(tool)
    item["connect"]["credential_id"] = created["id"]
    named = await _wait(db, conversation_id, [item])
    other = await _wait(db, conversation_id, [_missing(tool)])

    changed = await client.patch(
        f"{CREDENTIALS}/{created['id']}",
        headers={"If-Match": '"' + created["updated_at"] + '"'},
        json={"data": {"api_key": "x"}},
    )

    assert changed.status_code == 200, changed.text
    assert (await _reload(db, named)).status == "verifying"
    assert (await _reload(db, other)).status == "waiting"
