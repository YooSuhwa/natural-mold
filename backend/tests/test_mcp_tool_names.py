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
from langchain_core.tools import BaseTool, StructuredTool

from app.agent_runtime import mcp_cache
from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.mcp_preparation import McpPreparationError, prepare_mcp_tools
from app.agent_runtime.mcp_tool_loader import (
    _build_mcp_tools,
    _plan_mcp_servers,
    _server_key,
    _url_to_server_key,
)
from app.security import key_provider
from app.security.cipher import CipherKey
from app.tools.keys import ref_of

# OpenAI's documented pattern (Anthropic's is no stricter); Gemini also wants a leading
# letter or underscore.
OPENAI = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
GEMINI = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_.:-]{0,63}$")

SECRET_URL = "https://alice:SuperSecretPassw0rd@a.example.test/mcp?token=sk-query-secret"
PLAIN_URL = "https://b.example.test/mcp"
# No renamed name may carry any part of a URL; no log line the credentials.
URL_PARTS = ("alice", "SuperSecretPassw0rd", "sk-query-secret", "example")
CREDENTIALS = ("alice", "SuperSecretPassw0rd", "sk-query-secret")
LONG = "repos.list_collaborators_for_the_organization_with_their_permissions"


def _tool(name: str) -> StructuredTool:
    async def _call(**_: Any) -> str:
        return "ok"

    return StructuredTool.from_function(coroutine=_call, name=name, description=name)


def _config(
    url: str, tool: str, server_id: str | None, server_name: str | None, **extra: Any
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "definition_key": "mcp",
        "name": tool,
        "mcp_tool_name": tool,
        "mcp_tool_id": str(uuid.uuid4()),
        "mcp_server_url": url,
        **extra,
    }
    if server_id is not None:
        config["mcp_server_id"] = server_id
    if server_name is not None:
        config["mcp_server_name"] = server_name
    return config


async def _build(
    monkeypatch: pytest.MonkeyPatch,
    configs: list[dict[str, Any]],
    listed: dict[str, list[str] | BaseException],
) -> list[BaseTool]:
    """``listed``: what each server URL lists (or raises) when the run discovers it."""
    await mcp_cache.clear_mcp_tool_cache()

    async def load(config: dict[str, Any], *_args: Any) -> list[BaseTool]:
        outcome = listed[config["url"]]
        if isinstance(outcome, BaseException):
            raise outcome
        return [_tool(name) for name in outcome]

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)
    return await _build_mcp_tools([dict(config) for config in configs])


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
    tools = await _build(
        monkeypatch,
        _pair("search", LONG),
        {SECRET_URL: ["search", LONG], PLAIN_URL: ["search", LONG]},
    )

    names = [tool.name for tool in tools]
    assert len(set(names)) == 4
    for name in names:
        assert OPENAI.fullmatch(name) and GEMINI.fullmatch(name), name
        assert not any(part in name for part in URL_PARTS), name
    for tool in tools:
        assert not any(part in tool.description for part in CREDENTIALS)
    # Readable for the model: the server's name leads, the tool's name follows.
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
    listed: dict[str, list[str] | BaseException] = {SECRET_URL: ["search"], PLAIN_URL: ["search"]}

    first = [tool.name for tool in await _build(monkeypatch, configs, listed)]
    again = [tool.name for tool in await _build(monkeypatch, configs, listed)]

    # Fixed values: ``hash()`` (PYTHONHASHSEED-randomized) could never produce them.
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

    before = await _build(
        monkeypatch, configs(SECRET_URL, "old"), {SECRET_URL: ["search"], PLAIN_URL: ["search"]}
    )
    after = await _build(
        monkeypatch, configs(rotated_url, "new"), {rotated_url: ["search"], PLAIN_URL: ["search"]}
    )

    assert [tool.name for tool in before] == [tool.name for tool in after]


@pytest.mark.parametrize(
    ("a_name", "b_name", "prefix"),
    [
        ("Jira", "Jira", "jira_"),
        ("1Password", "1Password", "mcp_1password_"),  # Gemini: a name starts with a letter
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
    # Two long names alike until past the cut, as well as one short name.
    cut_a, cut_b = f"{LONG}_alpha", f"{LONG}_beta"
    configs = []
    for url, name in ((SECRET_URL, a_name), (PLAIN_URL, b_name)):
        server_id = str(uuid.uuid4()) if with_ids else None
        configs += [_config(url, tool, server_id, name) for tool in ("search", cut_a, cut_b)]

    tools = await _build(
        monkeypatch,
        configs,
        {SECRET_URL: ["search", cut_a, cut_b], PLAIN_URL: ["search", cut_a, cut_b]},
    )

    names = [tool.name for tool in tools]
    assert len(set(names)) == 6
    for name in names:
        assert name.startswith(prefix) and OPENAI.fullmatch(name) and GEMINI.fullmatch(name), name


async def test_long_server_names_named_alike_keep_each_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Server names run to 150 characters (``mcp_servers.name``). A label taking the whole 64
    # would cut off the digest, and two servers named alike would give the same names.
    alike = ("Engineering Knowledge Base " * 6)[:149]
    configs = [
        _config(url, tool, server_id, alike + last)
        for url, server_id, last in (
            (SECRET_URL, str(uuid.uuid4()), "A"),
            (PLAIN_URL, str(uuid.uuid4()), "B"),
        )
        for tool in ("search", "fetch")
    ]

    tools = await _build(
        monkeypatch, configs, {SECRET_URL: ["search", "fetch"], PLAIN_URL: ["search", "fetch"]}
    )

    names = {ref_of(tool).key: tool.name for tool in tools}
    assert len(set(names.values())) == 4
    for config in configs:
        name = names[f"mcp:{config['mcp_tool_id']}"]
        # The digest covers the server's id and the tool's name.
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

    tools = await _build(
        monkeypatch, configs, {SECRET_URL: ["search", "fetch"], PLAIN_URL: ["search"]}
    )

    by_ref = {ref_of(tool).key: tool for tool in tools}
    assert by_ref[f"mcp:{configs[1]['mcp_tool_id']}"].name == "fetch"  # as it was
    for config in (configs[0], configs[2]):
        tool = by_ref[f"mcp:{config['mcp_tool_id']}"]
        assert tool.name != "search" and tool.name.endswith("_search")
        # Settings are read through the ref, saved under the name before the rename.
        assert ref_of(tool).name == "search"


def _blocked(config: dict[str, Any]) -> dict[str, Any]:
    """The same tool, but its credential may not go to that host (plan 11.9)."""
    return {
        **config,
        "credentials": {"token": "t"},
        "credential_destination": {"allowed_hosts": ["elsewhere.example.com"]},
    }


@pytest.mark.parametrize("stub", ["error", "auth", "missing", "blocked"])
@pytest.mark.parametrize("with_ids", [True, False])
async def test_a_stub_gets_the_name_its_live_tool_would_get(
    monkeypatch: pytest.MonkeyPatch, stub: str, with_ids: bool
) -> None:
    a_id, b_id = (str(uuid.uuid4()), str(uuid.uuid4())) if with_ids else (None, None)
    live_a = _config(SECRET_URL, "search", a_id, "Hub Work")
    live_b = _config(PLAIN_URL, "search", b_id, "Hub Personal")
    live = await _build(
        monkeypatch, [live_a, live_b], {SECRET_URL: ["search"], PLAIN_URL: ["search"]}
    )

    outcomes: dict[str, list[str] | BaseException] = {
        "error": RuntimeError("Client failed to connect: All connection attempts failed"),
        "auth": McpAuthError("auth_required", 401),
        "missing": [],
        "blocked": ["search"],
    }
    first = _blocked(live_a) if stub == "blocked" else live_a
    stubbed = await _build(
        monkeypatch, [first, live_b], {SECRET_URL: outcomes[stub], PLAIN_URL: ["search"]}
    )

    assert sorted(tool.name for tool in stubbed) == sorted(tool.name for tool in live)
    [a_stub] = [tool for tool in stubbed if ref_of(tool).key == f"mcp:{live_a['mcp_tool_id']}"]
    assert a_stub.name == live[0].name and ref_of(a_stub).name == "search"
    expected = {
        "error": "currently unavailable",
        "auth": "authorization required",
        "missing": "no longer offered",
        "blocked": "(blocked)",
    }
    assert expected[stub] in a_stub.description
    assert isinstance(a_stub, MCPToolWithRetry) == (stub == "auth")


async def test_logs_name_the_server_never_its_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    gone_url = SECRET_URL.replace("a.example.test", "gone.example.test")
    down_url = SECRET_URL.replace("a.example.test", "down.example.test")
    auth_url = SECRET_URL.replace("a.example.test", "auth.example.test")
    configs = [
        _blocked(_config(SECRET_URL, "post", str(uuid.uuid4()), "Blocked Hub")),
        _config(gone_url, "gone", str(uuid.uuid4()), "Weather Hub"),
        _config(down_url, "down", str(uuid.uuid4()), None),  # no name: its URL, cleaned
        _config(auth_url, "secured", str(uuid.uuid4()), "Slack"),
    ]

    with caplog.at_level("WARNING", logger="app.agent_runtime"):
        await _build(
            monkeypatch,
            configs,
            {
                gone_url: [],
                down_url: RuntimeError("Client failed to connect: All connection attempts failed"),
                auth_url: McpAuthError("auth_required", 401),
            },
        )

    assert [record.getMessage() for record in caplog.records] == [
        "MCP tool post blocked by credential destination: "
        "host 'a.example.test' is not in the credential's allowed hosts",
        "MCP server Weather Hub no longer offers tool gone",
        "MCP tool loading failed for https://down.example.test/mcp",
        "MCP tool loading for Slack refused: auth_required",
    ]
    assert not any(part in caplog.text for part in CREDENTIALS)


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

    discovered: list[str] = []
    await mcp_cache.clear_mcp_tool_cache()

    async def load(config: dict[str, Any], *_args: Any) -> list[BaseTool]:
        discovered.append(config["url"])
        return [_tool("search")]

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)
    # One run each, same headers and no identity fields: only the URL keeps them apart.
    await _build_mcp_tools([_config(SECRET_URL, "search", None, None)])
    await _build_mcp_tools([_config(other_url, "search", None, None)])
    both = await _build_mcp_tools(
        [_config(SECRET_URL, "search", None, None), _config(other_url, "search", None, None)]
    )

    # The second run is not served the first one's cached tools, and a run with both keeps
    # two servers (each from its own cache entry: nothing is discovered again).
    assert discovered == [SECRET_URL, other_url]
    assert len({tool.name for tool in both}) == 2


@pytest.mark.parametrize(
    ("a_url", "b_url"),
    [
        # ``urlparse`` cut ``;params`` off the path and dropped them, credential and all.
        (
            "https://mcp.example.test/mcp;key=ALICE-SECRET",
            "https://mcp.example.test/mcp;key=BOB-SECRET",
        ),
        ("https://mcp.example.test/mcp;", "https://mcp.example.test/mcp"),  # another path still
        # Without the scheme, the https server's calls could go out over http.
        ("http://mcp.example.test/mcp", "https://mcp.example.test/mcp"),
        # ".", ":" and "/" all became "_": two hosts.
        ("https://mcp.corp.co.kr/mcp", "https://mcp.corp.co/kr/mcp"),
    ],
    ids=["path-params", "empty-params", "scheme", "dot-or-slash"],
)
def test_distinct_urls_never_share_a_key_or_a_connection(a_url: str, b_url: str) -> None:
    # One key is one connection: the second server's tools would be listed and called at the
    # first one's URL, with the first one's credentials.
    a = _config(a_url, "search", str(uuid.uuid4()), "Hub A")
    b = _config(b_url, "fetch", str(uuid.uuid4()), "Hub B")

    plan = _plan_mcp_servers([a, b])

    planned = sorted((server["url"], server["tools"]) for server in plan.servers.values())
    assert planned == sorted([(a_url, ["search"]), (b_url, ["fetch"])])
    keys = [_url_to_server_key(url) for url in (a_url, b_url)]
    assert len(set(keys)) == 2
    # No key holds a credential, and a URL gives the same key on every call.
    assert not any("SECRET" in key for key in keys)
    assert keys == [_url_to_server_key(url) for url in (a_url, b_url)]


def test_a_trailing_slash_names_the_same_server() -> None:
    configs = [
        _config("https://mcp.example.test/mcp/", "search", None, None),
        _config("https://mcp.example.test/mcp", "fetch", None, None),
    ]

    [server] = _plan_mcp_servers(configs).servers.values()

    assert server["tools"] == ["fetch", "search"]


async def test_keys_and_lease_ids_of_a_credentialed_url_need_the_master_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A lease id (``srv_<id>``) shows in tool names and failure reasons; without a server id it
    # comes from the plan key. Were it a plain hash of the URL, anyone who knows the host and
    # path could test guesses of a short token.
    url = "https://mcp.example.test/mcp?pin=482913"

    async def unreachable(*_args: Any) -> list[BaseTool]:
        raise ConnectionError("refused")

    async def seen(master_key: str) -> tuple[str, str]:
        monkeypatch.setattr(key_provider, "get_keys", lambda: [CipherKey.from_hex(master_key)])
        with pytest.raises(McpPreparationError) as error:
            await prepare_mcp_tools(
                [_config(url, "search", None, None)],
                per_server_timeout=1.0,
                total_timeout=2.0,
                discover=unreachable,
            )
        return _url_to_server_key(url), error.value.reason

    key, reason = await seen("30" * 32)
    other_key, other_reason = await seen("31" * 32)

    # Same URL, another master key: neither follows from the URL alone.
    assert other_key != key and other_reason != reason
    # Fixed values: one master key gives the same ones in every process (a HiTL resume
    # prepares the lease again, maybe in another worker).
    assert key == "https://c404f72f6a7b67b4@mcp.example.test/mcp"
    assert reason == "discovery:srv_cadee25b11d23072"


@pytest.mark.asyncio
async def test_a_header_token_reaches_lease_ids_only_keyed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Transport headers usually hold the token. A plain hash of them in the lease id of a server
    # without an id would let anyone who sees it test guesses of a short one, as with a query.
    url = "https://mcp.example.test/mcp"

    async def unreachable(*_args: Any) -> list[BaseTool]:
        raise ConnectionError("refused")

    async def reason(master_key: str, headers: dict[str, str] | None) -> str:
        monkeypatch.setattr(key_provider, "get_keys", lambda: [CipherKey.from_hex(master_key)])
        extra = {"mcp_transport_headers": headers} if headers else {}
        with pytest.raises(McpPreparationError) as error:
            await prepare_mcp_tools(
                [_config(url, "search", None, None, **extra)],
                per_server_timeout=1.0,
                total_timeout=2.0,
                discover=unreachable,
            )
        return error.value.reason

    pin = {"X-Pin": "4829"}
    first = await reason("30" * 32, pin)
    assert await reason("30" * 32, pin) == first  # the same in every process for one key
    assert await reason("30" * 32, {"X-Pin": "4830"}) != first  # another token, another server
    assert await reason("31" * 32, pin) != first  # does not follow from the headers alone
    # No headers, nothing secret: the id is the same under any master key.
    assert await reason("30" * 32, None) == await reason("31" * 32, None)


def _lease_id(material: str) -> str:
    """``srv_<id>`` as a lease derives it (``mcp_strict_loader``), worked out apart."""
    return "srv_" + hashlib.sha256(material.encode()).hexdigest()[:16]


def _use_master_keys(monkeypatch: pytest.MonkeyPatch, master_keys: str) -> None:
    """Sign as a process started with ``ENCRYPTION_KEYS=master_keys`` (the first is active)."""
    keys = [CipherKey.from_hex(key) for key in master_keys.split(",")]
    monkeypatch.setattr(key_provider, "get_keys", lambda: keys)


async def _lease(configs: list[dict[str, Any]], *listed: str) -> list[tuple[str, str]]:
    """``(tool name, descriptor id)`` of a lease whose servers each list ``listed``."""

    async def discover(*_args: Any) -> list[BaseTool]:
        return [_tool(name) for name in listed]

    prepared = await prepare_mcp_tools(
        configs, per_server_timeout=1.0, total_timeout=2.0, discover=discover
    )
    return sorted((item.tool_name, item.descriptor_id) for item in prepared.tools)


async def _lease_failure(configs: list[dict[str, Any]]) -> str:
    async def unreachable(*_args: Any) -> list[BaseTool]:
        raise ConnectionError("refused")

    with pytest.raises(McpPreparationError) as error:
        await prepare_mcp_tools(
            configs, per_server_timeout=1.0, total_timeout=2.0, discover=unreachable
        )
    return error.value.reason


async def test_a_server_with_an_id_keeps_its_lease_names_under_any_master_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A HiTL resume prepares the lease again and must give the tools the names the checkpoint
    # holds: after a master-key rotation, in a process of a rolling restart that still has
    # the other active key, and after the token changed. The plan key holds master-key HMACs
    # of the URL credentials and the headers; the server's id holds none of them.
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
        seen.append((await _lease(configs(token), "search"), await _lease_failure(configs(token))))

    # Names, descriptors and failure reasons come from the server's id alone: all alike.
    a_lease, b_lease = (_lease_id(f"server_id\0{server_id}") for server_id in (a_id, b_id))
    named = sorted((f"{lease}_search", f"mcp:{lease}:search") for lease in (a_lease, b_lease))
    assert seen == [(named, f"discovery:{a_lease}")] * 3


async def test_one_server_over_two_connections_gets_two_lease_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A token that changed between two of a run's links gives one server two connections, and
    # the lease keeps apart what the plan keeps apart: named by the server's id alone, a tool
    # both connections list would get one name and one descriptor.
    _use_master_keys(monkeypatch, "30" * 32)
    server_id = str(uuid.uuid4())
    configs = [
        _config(PLAIN_URL, "search", server_id, "Hub", mcp_transport_headers={"X-Token": token})
        for token in ("before", "after")
    ]

    names, descriptors = zip(*await _lease(configs, "search"), strict=True)

    assert len(set(names)) == len(set(descriptors)) == 2


async def test_a_connection_two_servers_share_is_named_by_its_plan_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two servers at one URL with the same headers share a connection (one discovery). It is
    # neither server's, and one id taken from the two could differ from process to process.
    _use_master_keys(monkeypatch, "30" * 32)
    shared = [
        _config(PLAIN_URL, "search", str(uuid.uuid4()), "Hub One"),
        _config(PLAIN_URL, "fetch", str(uuid.uuid4()), "Hub Two"),
    ]
    other_id = str(uuid.uuid4())
    others = [_config(SECRET_URL, tool, other_id, "Hub Work") for tool in ("search", "fetch")]

    lease = await _lease([*shared, *others], "search", "fetch")

    shared_lease = _lease_id(f"plan_key\0{_server_key(shared[0])}")
    other_lease = _lease_id(f"server_id\0{other_id}")
    assert lease == sorted(
        (f"{lease_id}_{tool}", f"mcp:{lease_id}:{tool}")
        for lease_id in (shared_lease, other_lease)
        for tool in ("search", "fetch")
    )
