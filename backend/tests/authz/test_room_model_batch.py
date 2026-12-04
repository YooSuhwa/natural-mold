"""Only the pinned model can prove two fresh checks ask the same question."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from openfga_sdk.client import OpenFgaClient
from openfga_sdk.client.models.batch_check_request import ClientBatchCheckRequest
from openfga_sdk.models.object_relation import ObjectRelation
from openfga_sdk.models.userset import Userset

from app.authz.client import CheckQuery, FgaClient


def _sdk() -> Mock:
    sdk = Mock(spec=OpenFgaClient)
    sdk.get_store_id.return_value = "store"
    sdk.get_authorization_model_id.return_value = "pin"
    room = SimpleNamespace(
        type="room",
        relations={
            "can_post": Userset(computed_userset=ObjectRelation(object="", relation="can_view")),
            "can_request": Userset(computed_userset=ObjectRelation(relation="manager")),
        },
    )
    sdk.read_authorization_model = AsyncMock(
        return_value=SimpleNamespace(
            authorization_model=SimpleNamespace(
                id="pin", schema_version="1.1", type_definitions=[room]
            )
        )
    )

    async def decide(
        request: ClientBatchCheckRequest, options: dict[str, object]
    ) -> SimpleNamespace:
        return SimpleNamespace(
            result=[
                SimpleNamespace(
                    correlation_id=check.correlation_id,
                    allowed=check.user == "user:a" and check.relation != "can_request",
                    error=None,
                )
                for check in reversed(request.checks)
            ]
        )

    sdk.batch_check = AsyncMock(side_effect=decide)
    return sdk


async def test_batch_folds_only_proven_aliases_with_identical_input() -> None:
    sdk = _sdk()
    client = FgaClient(sdk, 800)
    await client.prepare_room_batch()
    queries = [
        CheckQuery(user=f"user:{user}", object=f"room:{room}", relation=verb, context={"n": n})
        for user, room, n, verb in (
            ("a", "r", 1, "can_post"),
            ("a", "r", 1, "can_view"),
            ("b", "r", 1, "can_view"),
            ("a", "r", 2, "can_post"),
            ("a", "s", 1, "can_post"),
            ("a", "r", 1, "can_request"),
        )
    ]
    assert await client.batch_check(queries, consistency="HIGHER_CONSISTENCY") == (
        True,
        True,
        False,
        True,
        True,
        False,
    )
    request, options = sdk.batch_check.await_args.args
    assert len(request.checks) == 5
    assert options["authorization_model_id"] == "pin"
    assert options["consistency"] == "HIGHER_CONSISTENCY"

    # No permission result crosses a call or a model pin change.
    sdk.get_authorization_model_id.return_value = "new-pin"
    await client.batch_check(queries, consistency="HIGHER_CONSISTENCY")
    assert len(sdk.batch_check.await_args.args[0].checks) == len(queries)


async def test_absent_or_unexpected_remote_model_leaves_every_relation_independent() -> None:
    for pin in ("", "another-model"):
        sdk = _sdk()
        sdk.get_authorization_model_id.return_value = pin
        client = FgaClient(sdk, 800)
        await client.prepare_room_batch()
        q = [
            CheckQuery(user="user:a", object="room:r", relation=v) for v in ("can_view", "can_post")
        ]
        await client.batch_check(q, consistency="HIGHER_CONSISTENCY")
        assert len(sdk.batch_check.await_args.args[0].checks) == 2
