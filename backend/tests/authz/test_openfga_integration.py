"""Real PostgreSQL source rows and the canonical model produce permission decisions."""

import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from openfga_sdk.client import OpenFgaClient
from openfga_sdk.client.models.tuple import ClientTuple
from openfga_sdk.client.models.write_request import ClientWriteRequest
from openfga_sdk.models.create_store_request import CreateStoreRequest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.authz.client import CheckQuery, open_client, sdk_configuration
from app.authz.config import AuthzSettings
from app.authz.model_document import sdk_model
from app.authz.principal import Principal
from app.authz.service import AuthzService, ShadowSample
from app.authz.tuple_types import RelationTuple
from tests.authz.openfga_fixture import openfga_url as openfga_url

pytestmark = pytest.mark.integration


async def test_postgres_relationships_allow_only_members_when_projected_to_fga(
    openfga_url: str,
) -> None:
    actor = Principal(kind="user", id=uuid4(), org_id=uuid4())
    engine = create_async_engine(os.environ["INTEGRATION_DATABASE_URL"])
    config = AuthzSettings(
        openfga_api_url=openfga_url,
        openfga_api_token=SecretStr("p0-sdk-local-dummy"),
        openfga_timeout_ms=5000,
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    'CREATE TEMP TABLE authz_proto ("user" text, relation text, object text) '
                    "ON COMMIT DROP"
                )
            )
            await connection.execute(
                text(
                    "INSERT INTO authz_proto VALUES "
                    "('tenant:t','tenant',:org), "
                    "('user:owner','member','tenant:t'), "
                    "('user:owner','member',:org), "
                    "(:org,'org','agent:a'), "
                    "('user:owner','owner','agent:a'), "
                    "('user:outsider','consumer','agent:a'), "
                    "('tenant:other','tenant','organization:other'), "
                    "('organization:other','org','agent:b'), "
                    "(:actor,'member','tenant:t'), "
                    "(:actor,'member',:org), "
                    "(:actor,'consumer','agent:a'), "
                    "(:actor,'consumer','agent:b')"
                ),
                {"actor": actor.fga(), "org": f"organization:{actor.org_id}"},
            )
            rows = (
                await connection.execute(text('SELECT "user", relation, object FROM authz_proto'))
            ).all()
            tuples = [CheckQuery.model_validate(row._mapping) for row in rows]
            async with OpenFgaClient(sdk_configuration(config)) as admin:
                store = await admin.create_store(CreateStoreRequest(name="p0-pg-source"))
                admin.set_store_id(store.id)
                config.openfga_store_id = store.id
                try:
                    deployed = await admin.write_authorization_model(sdk_model())
                    config.openfga_model_id = deployed.authorization_model_id
                    admin.set_authorization_model_id(config.openfga_model_id)
                    await admin.write(
                        ClientWriteRequest(
                            writes=[
                                ClientTuple(user=row.user, relation=row.relation, object=row.object)
                                for row in tuples
                            ]
                        )
                    )
                    async with open_client(config) as fga:
                        results = await fga.batch_check(
                            (
                                CheckQuery(user="user:owner", relation="can_run", object="agent:a"),
                                CheckQuery(
                                    user="user:outsider", relation="can_run", object="agent:a"
                                ),
                            )
                        )
                        # The same direct grant must not confer membership in the other company.
                        config.authz_enforce_types = "agent"
                        for mode in ("legacy", "shadow", "enforce", "legacy"):
                            samples: list[ShadowSample] = []
                            svc = AuthzService.from_settings(
                                fga,
                                config.model_copy(update={"authz_mode": mode}),
                                shadow_hook=samples.append,
                            )
                            visible = await svc.filter_visible(
                                actor, "can_run", ["agent:a", "agent:b"], legacy=[]
                            )
                            assert visible == (["agent:a"] if mode == "enforce" else [])
                            assert len(samples) == (2 if mode == "shadow" else 0)
                    assert results == (True, False)
                finally:
                    await admin.delete_store()
    finally:
        await engine.dispose()


async def test_room_model_aliases_share_a_live_decision_and_observe_revocation(
    openfga_url: str,
) -> None:
    settings = AuthzSettings(
        openfga_api_url=openfga_url,
        openfga_api_token=SecretStr("p0-sdk-local-dummy"),
        openfga_timeout_ms=5000,
    )
    async with OpenFgaClient(sdk_configuration(settings)) as admin:
        store = await admin.create_store(CreateStoreRequest(name="room-live-permissions"))
        admin.set_store_id(store.id)
        try:
            model = await admin.write_authorization_model(sdk_model())
            settings.openfga_store_id = store.id
            settings.openfga_model_id = model.authorization_model_id
            async with open_client(settings) as fga:
                membership = RelationTuple("user:viewer", "member", "room:r")
                await fga.write(
                    [
                        membership,
                        RelationTuple("user:viewer", "member", "organization:o"),
                        RelationTuple("organization:o", "org", "room:r"),
                    ]
                )
                await fga.prepare_room_batch()
                queries = [
                    CheckQuery(user=user, object="room:r", relation=permission)
                    for user in ("user:viewer", "user:outsider")
                    for permission in ("can_view", "can_post", "can_request")
                ]
                send = AsyncMock(wraps=fga.sdk.batch_check)
                with patch.object(fga.sdk, "batch_check", send):
                    before = await fga.batch_check(queries, consistency="HIGHER_CONSISTENCY")
                    await fga.delete([membership])
                    after = await fga.batch_check(queries, consistency="HIGHER_CONSISTENCY")
                assert before == (True, True, True, False, False, False)
                assert after == (False,) * len(queries)
                assert [len(call.args[0].checks) for call in send.await_args_list] == [2, 2]
        finally:
            await admin.delete_store()
