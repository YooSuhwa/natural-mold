"""Names a run gives MCP tools that two servers share, and how its logs name a server.

A colliding name becomes ``<server>_<digest>_<tool>``: provider-safe, free of any URL
part (a URL can carry ``user:password@`` or a query token), the same in every process
(a HiTL resume rebuilds the agent) and unique even when two servers give the same prefix.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

import pytest

from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.mcp_tool_loader import (
    _build_mcp_tools,
)
from app.mcp import sdk
from app.security import key_provider
from app.security.cipher import CipherKey
from app.tool_gateway.executors.mcp_connection import (
    _url_to_server_key,
    checkpoint_server_key,
    connection_for,
)
from app.tool_gateway.langchain import GatewayTool
from app.tools.keys import ref_of

OPENAI = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
GEMINI = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_.:-]{0,63}$")

SECRET_URL = "https://alice:SuperSecretPassw0rd@a.example.test/mcp?token=sk-query-secret"
PLAIN_URL = "https://b.example.test/mcp"
URL_PARTS = ("alice", "SuperSecretPassw0rd", "sk-query-secret", "example")
CREDENTIALS = ("alice", "SuperSecretPassw0rd", "sk-query-secret")
LONG = "repos.list_collaborators_for_the_organization_with_their_permissions"


def _config(
    url: str, tool: str, server_id: str | None, server_name: str | None, **extra: Any
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "definition_key": "mcp",
        "name": tool,
        "mcp_tool_name": tool,
        "mcp_tool_id": str(uuid.uuid4()),
        "mcp_server_url": url,
        "mcp_approved_definition": {"description": tool, "input_schema": {"type": "object"}},
        **extra,
    }
    if server_id is not None:
        config["mcp_server_id"] = server_id
    if server_name is not None:
        config["mcp_server_name"] = server_name
    return config


@pytest.fixture(autouse=True)
def no_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("도구 이름을 확인할 때 서버에 연결했습니다.")

    monkeypatch.setattr(sdk, "discover", unexpected)


def _pair(*tools: str, a_id: str | None = None, b_id: str | None = None) -> list[dict[str, Any]]:
    """Server A (credentials in its URL) and server B, both selecting ``tools``."""
    a_id = a_id or str(uuid.uuid4())
    b_id = b_id or str(uuid.uuid4())
    return [_config(SECRET_URL, tool, a_id, "Hub Work") for tool in tools] + [
        _config(PLAIN_URL, tool, b_id, "Hub Personal") for tool in tools
    ]


async def test_colliding_names_are_provider_safe_and_carry_no_url_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools = await _build_mcp_tools(_pair("search", LONG))

    names = [tool.name for tool in tools]
    assert len(set(names)) == 4
    for name in names:
        assert OPENAI.fullmatch(name) and GEMINI.fullmatch(name), name
        assert not any(part in name for part in URL_PARTS), name
    for tool in tools:
        assert not any(part in tool.description for part in CREDENTIALS)
    assert names[0].startswith("hub_work_") and names[0].endswith("_search")
    assert names[2].startswith("hub_personal_") and names[2].endswith("_search")
    assert len(names[1]) == 64 and names[1].startswith("hub_work_")


async def test_renamed_names_are_the_same_in_every_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs = _pair(
        "search",
        a_id="11111111-1111-1111-1111-111111111111",
        b_id="22222222-2222-2222-2222-222222222222",
    )

    first = [tool.name for tool in await _build_mcp_tools(configs)]
    again = [tool.name for tool in await _build_mcp_tools(configs)]

    assert first == again == ["hub_work_ec6af44c_search", "hub_personal_2a46ed7b_search"]


async def test_names_survive_a_credential_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    a_id, b_id = str(uuid.uuid4()), str(uuid.uuid4())
    rotated_url = SECRET_URL.replace("SuperSecretPassw0rd", "NewPassw0rd")

    def configs(url: str, token: str) -> list[dict[str, Any]]:
        headers = {"mcp_transport_headers": {"Authorization": f"Bearer {token}"}}
        return [
            _config(url, "search", a_id, "Hub Work", **headers),
            _config(PLAIN_URL, "search", b_id, "Hub Personal", **headers),
        ]

    before = await _build_mcp_tools(configs(SECRET_URL, "old"))
    after = await _build_mcp_tools(configs(rotated_url, "new"))

    assert [tool.name for tool in before] == [tool.name for tool in after]


@pytest.mark.parametrize(
    ("a_name", "b_name", "prefix"),
    [
        ("Jira", "Jira", "jira_"),
        ("1Password", "1Password", "mcp_1password_"),
        ("사내 위키", "개인 위키", "mcp_"),
        (None, None, "mcp_"),
    ],
)
@pytest.mark.parametrize("with_ids", [True, False])
async def test_names_stay_unique_when_two_servers_give_the_same_prefix(
    monkeypatch: pytest.MonkeyPatch,
    a_name: str | None,
    b_name: str | None,
    prefix: str,
    with_ids: bool,
) -> None:
    cut_a, cut_b = f"{LONG}_alpha", f"{LONG}_beta"
    configs = []
    for url, name in ((SECRET_URL, a_name), (PLAIN_URL, b_name)):
        server_id = str(uuid.uuid4()) if with_ids else None
        configs += [_config(url, tool, server_id, name) for tool in ("search", cut_a, cut_b)]

    tools = await _build_mcp_tools(configs)

    names = [tool.name for tool in tools]
    assert len(set(names)) == 6
    for name in names:
        assert name.startswith(prefix) and OPENAI.fullmatch(name) and GEMINI.fullmatch(name), name


async def test_long_server_names_named_alike_keep_each_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alike = ("Engineering Knowledge Base " * 6)[:149]
    configs = [
        _config(url, tool, server_id, alike + last)
        for url, server_id, last in (
            (SECRET_URL, str(uuid.uuid4()), "A"),
            (PLAIN_URL, str(uuid.uuid4()), "B"),
        )
        for tool in ("search", "fetch")
    ]

    tools = await _build_mcp_tools(configs)

    names = {ref_of(tool).key: tool.name for tool in tools}
    assert len(set(names.values())) == 4
    for config in configs:
        name = names[f"mcp:{config['mcp_tool_id']}"]
        material = f"{config['mcp_server_id']}\0{config['mcp_tool_name']}"
        digest = hashlib.sha256(material.encode()).hexdigest()[:8]
        assert len(name) <= 64 and f"_{digest}_" in name, name


async def test_only_colliding_names_change_and_refs_keep_the_original_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id = str(uuid.uuid4())
    configs = [
        _config(SECRET_URL, "search", a_id, "Hub Work"),
        _config(SECRET_URL, "fetch", a_id, "Hub Work"),
        _config(PLAIN_URL, "search", str(uuid.uuid4()), "Hub Personal"),
    ]

    tools = await _build_mcp_tools(configs)

    by_ref = {ref_of(tool).key: tool for tool in tools}
    assert by_ref[f"mcp:{configs[1]['mcp_tool_id']}"].name == "fetch"
    for config in (configs[0], configs[2]):
        tool = by_ref[f"mcp:{config['mcp_tool_id']}"]
        assert tool.name != "search" and tool.name.endswith("_search")
        assert ref_of(tool).name == "search"


def _blocked(config: dict[str, Any]) -> dict[str, Any]:
    """The same tool, but its credential may not go to that host (plan 11.9)."""
    return {
        **config,
        "credentials": {"token": "t"},
        "credential_destination": {"allowed_hosts": ["elsewhere.example.com"]},
    }


@pytest.mark.parametrize("with_ids", [True, False])
async def test_blocked_targets_keep_the_names_and_do_not_send(
    monkeypatch: pytest.MonkeyPatch,
    with_ids: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    a_id, b_id = (str(uuid.uuid4()), str(uuid.uuid4())) if with_ids else (None, None)
    first = _config(SECRET_URL, "search", a_id, "Hub Work")
    second = _config(PLAIN_URL, "search", b_id, "Hub Personal")
    live = await _build_mcp_tools([first, second])
    blocked = await _build_mcp_tools([_blocked(first), second])
    assert [tool.name for tool in blocked] == [tool.name for tool in live]
    tool = blocked[0]
    assert isinstance(tool, GatewayTool) and ref_of(tool).name == "search"
    assert ref_of(tool).key == f"mcp:{first['mcp_tool_id']}"

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("차단한 연결의 요청을 보냈습니다.")

    monkeypatch.setattr(sdk, "http_transport", unexpected)
    result = await tool.ainvoke(
        {"type": "tool_call", "args": {}, "name": tool.name, "id": "blocked"}
    )
    assert result.status == "error" and result.name == live[0].name
    assert not any(part in caplog.text + str(result) + tool.description for part in CREDENTIALS)


@pytest.mark.parametrize(
    "problem",
    [ConnectionError(), McpAuthError("auth_required", 401), sdk.ToolMissingError("missing")],
)
async def test_live_server_failure_cannot_replace_approved_names_or_reveal_the_url(
    monkeypatch: pytest.MonkeyPatch,
    problem: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.tool_gateway.executors.mcp_target import McpTarget
    from tests.authz.f12_mock_mcp import MockMcpServer, mcp_config

    configs = [
        mcp_config(**config, credentials=None, credential_destination=None)
        for config in _pair("search")
    ]
    MockMcpServer().install(monkeypatch)

    async def fail(*args: Any, **kwargs: Any) -> None:
        raise problem

    async def refresh(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(sdk, "call_tool", fail)
    monkeypatch.setattr(McpTarget, "refresh", refresh)
    first, other = await _build_mcp_tools(configs)
    result = await first.ainvoke(
        {"type": "tool_call", "args": {}, "name": first.name, "id": "failed"}
    )
    assert result.status == "error" and result.name == first.name != other.name
    assert not any(part in caplog.text + str(result) + first.description for part in CREDENTIALS)
    assert [tool.name for tool in await _build_mcp_tools(configs)] == [first.name, other.name]


@pytest.mark.parametrize(
    "other_url",
    [
        SECRET_URL.replace("alice:SuperSecretPassw0rd", "bob:AnotherPassw0rd"),
        SECRET_URL.replace("sk-query-secret", "sk-other-secret"),
    ],
    ids=["userinfo", "query"],
)
async def test_urls_that_differ_only_in_credentials_never_share_a_connection(
    monkeypatch: pytest.MonkeyPatch, other_url: str
) -> None:
    keys = {_url_to_server_key(SECRET_URL), _url_to_server_key(other_url)}
    assert len(keys) == 2
    assert not any(part in key for key in keys for part in ("alice", "bob", "Passw0rd", "sk-"))

    both = await _build_mcp_tools(
        [_config(SECRET_URL, "search", None, None), _config(other_url, "search", None, None)]
    )
    assert (
        len(
            {
                tool.descriptor.destination_fingerprint
                for tool in both
                if isinstance(tool, GatewayTool)
            }
        )
        == 2
    )
    assert len({tool.name for tool in both}) == 2


@pytest.mark.parametrize(
    ("a_url", "b_url"),
    [
        (
            "https://mcp.example.test/mcp;key=ALICE-SECRET",
            "https://mcp.example.test/mcp;key=BOB-SECRET",
        ),
        ("https://mcp.example.test/mcp;", "https://mcp.example.test/mcp"),
        ("http://mcp.example.test/mcp", "https://mcp.example.test/mcp"),
        ("https://mcp.corp.co.kr/mcp", "https://mcp.corp.co/kr/mcp"),
    ],
    ids=["path-params", "empty-params", "scheme", "dot-or-slash"],
)
def test_distinct_urls_never_share_a_key_or_a_connection(a_url: str, b_url: str) -> None:
    a = _config(a_url, "search", str(uuid.uuid4()), "Hub A")
    b = _config(b_url, "fetch", str(uuid.uuid4()), "Hub B")

    connections = [connection_for(c, tools=[c["mcp_tool_name"]]) for c in (a, b)]
    planned = sorted((server["url"], server["tools"]) for server in connections)
    assert planned == sorted([(a_url, ["search"]), (b_url, ["fetch"])])
    keys = [_url_to_server_key(url) for url in (a_url, b_url)]
    assert len(set(keys)) == 2
    assert not any("SECRET" in key for key in keys)
    assert keys == [_url_to_server_key(url) for url in (a_url, b_url)]


def test_a_trailing_slash_names_the_same_server() -> None:
    configs = [
        _config("https://mcp.example.test/mcp/", "search", None, None),
        _config("https://mcp.example.test/mcp", "fetch", None, None),
    ]

    assert checkpoint_server_key(configs[0]) == checkpoint_server_key(configs[1])
    assert [connection_for(c, tools=[c["mcp_tool_name"]])["tools"] for c in configs] == [
        ["search"],
        ["fetch"],
    ]


async def test_keys_and_lease_ids_of_a_credentialed_url_need_the_master_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://mcp.example.test/mcp?pin=482913"

    async def seen(master_key: str) -> tuple[str, str]:
        monkeypatch.setattr(key_provider, "get_keys", lambda: [CipherKey.from_hex(master_key)])
        prepared = await prepare_mcp_tools(
            [_config(url, "search", None, None)],
        )
        return _url_to_server_key(url), prepared.tools[0].server_key

    key, lease_id = await seen("30" * 32)
    other_key, other_lease_id = await seen("31" * 32)

    assert other_key != key and other_lease_id != lease_id
    assert key == "https://c404f72f6a7b67b4@mcp.example.test/mcp"
    assert lease_id == "srv_cadee25b11d23072"


@pytest.mark.asyncio
async def test_a_header_token_reaches_lease_ids_only_keyed(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://mcp.example.test/mcp"

    async def lease_id(master_key: str, headers: dict[str, str] | None) -> str:
        monkeypatch.setattr(key_provider, "get_keys", lambda: [CipherKey.from_hex(master_key)])
        extra = {"mcp_transport_headers": headers} if headers else {}
        prepared = await prepare_mcp_tools(
            [_config(url, "search", None, None, **extra)],
        )
        return prepared.tools[0].server_key

    pin = {"X-Pin": "4829"}
    first = await lease_id("30" * 32, pin)
    assert await lease_id("30" * 32, pin) == first
    assert await lease_id("30" * 32, {"X-Pin": "4830"}) != first
    assert await lease_id("31" * 32, pin) != first
    assert await lease_id("30" * 32, None) == await lease_id("31" * 32, None)


def _lease_id(material: str) -> str:
    """``srv_<id>`` as a lease derives it (``mcp_strict_loader``), worked out apart."""
    return "srv_" + hashlib.sha256(material.encode()).hexdigest()[:16]


def _use_master_keys(monkeypatch: pytest.MonkeyPatch, master_keys: str) -> None:
    """Sign as a process started with ``ENCRYPTION_KEYS=master_keys`` (the first is active)."""
    keys = [CipherKey.from_hex(key) for key in master_keys.split(",")]
    monkeypatch.setattr(key_provider, "get_keys", lambda: keys)


async def _lease(configs: list[dict[str, Any]]) -> list[tuple[str, str]]:
    prepared = await prepare_mcp_tools(configs)
    assert prepared.discovery_count == 0
    return sorted((item.tool_name, item.descriptor_id) for item in prepared.tools)


async def test_a_server_with_an_id_keeps_its_lease_names_under_any_master_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a_id, b_id = str(uuid.uuid4()), str(uuid.uuid4())

    def configs(token: str) -> list[dict[str, Any]]:
        headers = {"mcp_transport_headers": {"Authorization": f"Bearer {token}"}}
        return [
            _config(SECRET_URL, "search", a_id, "Hub Work", **headers),
            _config(PLAIN_URL, "search", b_id, "Hub Personal", **headers),
        ]

    old, new = "30" * 32, "31" * 32
    seen = []
    for master_keys, token in ((old, "old"), (f"{new},{old}", "old"), (new, "new")):
        _use_master_keys(monkeypatch, master_keys)
        seen.append(await _lease(configs(token)))

    a_lease, b_lease = (_lease_id(f"server_id\0{server_id}") for server_id in (a_id, b_id))
    named = sorted((f"{lease}_search", f"mcp:{lease}:search") for lease in (a_lease, b_lease))
    assert seen == [named] * 3


async def test_one_server_over_two_connections_gets_two_lease_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_master_keys(monkeypatch, "30" * 32)
    server_id = str(uuid.uuid4())
    configs = [
        _config(PLAIN_URL, "search", server_id, "Hub", mcp_transport_headers={"X-Token": token})
        for token in ("before", "after")
    ]

    names, descriptors = zip(*await _lease(configs), strict=True)

    assert len(set(names)) == len(set(descriptors)) == 2


async def test_a_connection_two_servers_share_is_named_by_its_plan_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_master_keys(monkeypatch, "30" * 32)
    shared = [
        _config(PLAIN_URL, "search", str(uuid.uuid4()), "Hub One"),
        _config(PLAIN_URL, "fetch", str(uuid.uuid4()), "Hub Two"),
    ]
    other_id = str(uuid.uuid4())
    others = [_config(SECRET_URL, tool, other_id, "Hub Work") for tool in ("search", "fetch")]

    lease = await _lease([*shared, *others])

    shared_lease = _lease_id(f"plan_key\0{checkpoint_server_key(shared[0])}")
    other_lease = _lease_id(f"server_id\0{other_id}")
    assert lease == sorted(
        (f"{lease_id}_{tool}", f"mcp:{lease_id}:{tool}")
        for lease_id in (shared_lease, other_lease)
        for tool in ("search", "fetch")
    )


async def test_same_connection_and_source_keep_distinct_server_keys_when_unmigrated() -> None:
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    configs = [
        _config(PLAIN_URL, "lookup", first, "Docs"),
        _config(PLAIN_URL, "lookup", second, "CRM"),
    ]
    prepared = await prepare_mcp_tools(configs)
    keys = {_lease_id(f"server_id\0{server_id}") for server_id in (first, second)}
    assert {tool.server_key for tool in prepared.tools} == keys
    assert {tool.tool_name for tool in prepared.tools} == {f"{k}_lookup" for k in keys}
