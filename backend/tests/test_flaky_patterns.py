"""Refuse the ways of writing a test that made runs fail now and then.

``KNOWN`` counts what was there before the rules and only ever gets smaller.

Two sessions of a synchronous in-memory engine share a connection as well, but in one thread
their statements always come in the same order, so only asynchronous engines are refused.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

TESTS = Path(__file__).resolve().parent
SUSPECT = re.compile(
    r"StaticPool|create_async_engine|sleep\(|timeout|wait_for\(|fail_after|move_on_after"
    r"|monotonic|perf_counter|current_time|\.time\(\)|\.(?:wait|join|result|exception)\(\s*[\d.A-Z]"
    r"|(?:Lease|Protected)CheckpointSaver|runId"
)
MEMORY_DATABASE = re.compile(r"sqlite\+aiosqlite://(?:['\"?]|/:memory:|[^'\"]*mode=memory)")
NEVER_SECONDS = 30
UNIT_SECONDS = 5
POSTGRES_SECONDS = 10

SLOW_ON_PURPOSE = TESTS / "slow_mode.py"

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
STRETCHED_IN_UNIT_RUNS = {"timeout": 0, "fail_after": 0, "move_on_after": 0, "wait_for": 1}
LIMIT_POSITIONS = STRETCHED_IN_UNIT_RUNS | {"wait": 0, "join": 0, "result": 0, "exception": 0}
LIMITED_CALLS = LIMIT_POSITIONS.keys() | {
    *("acquire", "call", "check_call", "check_output", "communicate", "get", "run")
}


def _name(node: ast.AST | None) -> str | None:
    return getattr(node, "attr", getattr(node, "id", None))


def _assigned(nodes: Iterable[ast.AST]) -> dict[str, ast.expr]:
    values = {}
    for node in nodes:
        match node:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ):
                values[name] = value
    return values


class Source:
    """A parsed test file with what the rules ask about its nodes."""

    def __init__(self, text: str, *, postgres: bool) -> None:
        tree = ast.parse(text)
        self.postgres = postgres
        self.nodes = list(ast.walk(tree))
        self.calls = [node for node in self.nodes if isinstance(node, ast.Call)]
        self.parents = {child: node for node in self.nodes for child in ast.iter_child_nodes(node)}
        self.constants = _assigned(tree.body)

    def meaning(self, node: ast.AST) -> ast.AST:
        """Return what a name was given in its function or at the top of the file."""
        if not isinstance(node, ast.Name):
            return node
        function = list(self.around(node))[-1]
        return _assigned(ast.walk(function)).get(node.id) or self.constants.get(node.id, node)

    def value(self, node: ast.AST | None) -> object:
        """Return a literal, also one that has a name."""
        node = node and self.meaning(node)
        return node.value if isinstance(node, ast.Constant) else None

    def seconds(self, node: ast.AST | None) -> float:
        value = self.value(node)
        return value if isinstance(value, int | float) else 0

    def around(self, node: ast.AST) -> Iterator[ast.AST]:
        """Yield what encloses the node, up to and including its function."""
        while parent := self.parents.get(node):
            yield parent
            if isinstance(parent, FUNCTIONS):
                return
            node = parent


def shared_connections(source: Source) -> Iterator[int]:
    for node in source.nodes:
        if isinstance(node, ast.Name | ast.Attribute) and _name(node) == "StaticPool":
            yield node.lineno
    for call in source.calls:
        if _name(call.func) == "create_async_engine":
            urls = [*call.args[:1], *(word.value for word in call.keywords if word.arg == "url")]
            if any(MEMORY_DATABASE.search(ast.unparse(source.meaning(url))) for url in urls):
                yield call.lineno


def _sleeps(call: ast.Call) -> bool:
    module = getattr(call.func, "value", call.func)
    return _name(call.func) == "sleep" and _name(module) in {"anyio", "asyncio", "sleep", "time"}


def _polls(loop: ast.AST) -> bool:
    return isinstance(loop, ast.While) or (
        isinstance(loop, ast.For | ast.AsyncFor)
        and any(isinstance(node, ast.Break | ast.Return | ast.Raise) for node in ast.walk(loop))
    )


def fixed_sleeps(source: Source) -> Iterator[int]:
    for call in source.calls:
        if _sleeps(call) and not any(map(_polls, source.around(call))):
            seconds = source.value(next(iter(call.args), None))
            if not isinstance(seconds, int | float) or 0 < seconds < NEVER_SECONDS:
                yield call.lineno


def _has_to_run_out(source: Source, limit: ast.AST) -> bool:
    """Tell a limit that the test waits for, because nothing may happen before it."""
    around = list(source.around(limit))
    denied = any(
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.Not)
        or isinstance(node, ast.Compare)
        and source.value(node.comparators[0]) is False
        for node in around
    )
    statement = next((node for node in around if isinstance(node, ast.stmt)), None)
    return (denied and isinstance(statement, ast.Assert | ast.While)) or any(
        _name(getattr(item.context_expr, "func", None)) == "raises"
        and re.search("Timeout|Empty", ast.unparse(item.context_expr))
        for node in around
        if isinstance(node, ast.With | ast.AsyncWith)
        for item in node.items
    )


def _limits(source: Source) -> Iterator[tuple[ast.expr, float]]:
    for call in source.calls:
        name = _name(call.func)
        if name not in LIMITED_CALLS:
            continue
        stretched = name in STRETCHED_IN_UNIT_RUNS or (
            isinstance(call.func, ast.Attribute) and _name(call.func.value) == "asyncio"
        )
        if stretched and not source.postgres:
            continue
        given = [keyword.value for keyword in call.keywords if keyword.arg == "timeout"]
        if name in LIMIT_POSITIONS:
            given += call.args[LIMIT_POSITIONS[name] :][:1]
        yield from ((call, source.seconds(node)) for node in given)


def _reads_clock(node: ast.AST) -> bool:
    return any(
        _name(call.func) in {"monotonic", "perf_counter", "current_time"}
        or (_name(call.func) == "time" and re.search("loop|^time", ast.unparse(call.func)))
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
    )


def _clock_limits(source: Source) -> Iterator[tuple[ast.expr | ast.stmt, float]]:
    elapsed = {
        name
        for name, value in _assigned(source.nodes).items()
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Sub) and _reads_clock(value)
    }
    for node in source.nodes:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.BinOp):
            if isinstance(node.value.op, ast.Add) and _reads_clock(node.value.left):
                yield node, source.seconds(node.value.right)
        elif isinstance(node, ast.Compare):
            left = [node.left, *node.comparators]
            for value, operator, limit in zip(left, node.ops, node.comparators, strict=False):
                if isinstance(operator, ast.Lt | ast.LtE) and (
                    _name(value) in elapsed or _reads_clock(value)
                ):
                    yield node, source.seconds(limit)


def short_limits(source: Source) -> Iterator[int]:
    least = POSTGRES_SECONDS if source.postgres else UNIT_SECONDS
    for node, seconds in (*_limits(source), *_clock_limits(source)):
        if 0 < seconds < least and not _has_to_run_out(source, node):
            yield node.lineno


def _plain_saver(source: Source, value: ast.expr) -> bool:
    saver = source.meaning(value)
    return isinstance(saver, ast.Call) and _name(saver.func) in {"InMemorySaver", "MemorySaver"}


def unordered_checkpoints(source: Source) -> Iterator[int]:
    keywords = [node for node in source.nodes if isinstance(node, ast.keyword)]
    names = {_name(node) for node in source.nodes}
    if names & {"LeaseCheckpointSaver", "ProtectedCheckpointSaver"} and not any(
        keyword.arg == "durability" and source.value(keyword.value) == "sync"
        for keyword in keywords
    ):
        for keyword in keywords:
            if keyword.arg == "checkpointer" and not _plain_saver(source, keyword.value):
                yield keyword.lineno


def random_run_ids(source: Source) -> Iterator[int]:
    """Only the ID that starts a run is inspected. A unit test's ``uuid4`` is always accepted."""
    for node in source.nodes if source.postgres else ():
        sent = None
        match node:
            case ast.Call(keywords=words):
                sent = next((word.value for word in words if word.arg == "runId"), None)
            case ast.Assign(targets=[ast.Subscript(slice=ast.Constant(value="runId"))]):
                sent = node.value
            case ast.Dict(keys=keys, values=values):
                given = dict(zip(map(source.value, keys), values, strict=True))
                sent = given.get("runId") if given.keys() & {"threadId", None} else None
        if sent is None:
            continue
        made = source.meaning(sent)
        parts = map(source.meaning, ast.walk(made))
        if _name(getattr(made, "func", None)) != "server_run_id" and any(
            _name(getattr(part, "func", None)) == "uuid4" for part in parts
        ):
            yield sent.lineno


class Rule(NamedTuple):
    find: Callable[[Source], Iterator[int]]
    advice: str


RULES = {
    "shared connection": Rule(
        shared_connections,
        "여러 세션이 연결 하나를 같이 써서, 한 세션의 커밋이나 롤백이 다른 세션에도 적용됩니다.\n"
        "메모리 대신 파일에 만드세요: "
        'create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")',
    ),
    "fixed sleep": Rule(
        fixed_sleeps,
        "그 시간 안에 일이 끝난다는 보장이 없어, 컴퓨터가 바쁘면 실패합니다.\n"
        "시간이 아니라 조건을 기다리세요. 일이 끝나는 곳에 끼어들 수 있으면 asyncio.Event로 "
        "알리고, 아니면 `while not 조건: await asyncio.sleep(0.01)`로 확인합니다. 대화 실행은 "
        "tests/integration/run_status_wait.py의 wait_for_run_status로 기다립니다.\n"
        "아무 일도 없어야 맞으면 pytest.raises(TimeoutError) 안에서 "
        "asyncio.wait_for(event.wait(), 0.1)로 확인합니다.\n"
        f"끝나지 않는 일을 흉내 낼 때는 {NEVER_SECONDS}초 이상 자게 합니다.",
    ),
    "short limit": Rule(
        short_limits,
        "컴퓨터가 바쁘면 정상인 일도 이 제한을 넘깁니다.\n"
        "통과할 때는 끝까지 기다리지 않으니 30초처럼 넉넉히 잡으세요. PostgreSQL 테스트와 여러 "
        f"테스트가 쓰는 코드는 {POSTGRES_SECONDS}초, 단위 테스트의 스레드·프로세스·시계 제한은 "
        f"{UNIT_SECONDS}초 이상이어야 합니다.\n"
        "아무 일도 없어야 맞으면 `assert not ...wait(0.1)`이나 pytest.raises(TimeoutError)로 "
        "쓰고, 계산이 느려지지 않았는지는 time.process_time()으로 잽니다.",
    ),
    "unordered checkpoints": Rule(
        unordered_checkpoints,
        "LangGraph가 체크포인트를 뒤에서 저장해, 순서를 검사하는 저장소에서는 가끔 실패합니다.\n"
        'graph.ainvoke(..., durability="sync")나 graph.bind(durability="sync")로 실행하세요.',
    ),
    "random run ID": Rule(
        random_run_ids,
        "무작위 UUID는 전화번호나 사업자등록번호처럼 읽힐 때가 있어, 개인정보를 막는 대화에서는 "
        "가끔 실행이 거절됩니다.\n"
        "브라우저가 보내는 것처럼 숫자가 없는 번호를 쓰세요: "
        '"runId": web_run_id() (tests/authz/g03_support.py)',
    ),
}
KNOWN: dict[str, dict[str, int]] = {
    "fixed sleep": {
        "tests/agent_runtime/test_event_broker.py": 2,
        "tests/agent_runtime/test_mcp_runtime_cache.py": 1,
        "tests/agent_runtime/test_protocol_journal_flush_interval.py": 4,
        "tests/authz/prepared_run_testkit.py": 1,
        "tests/authz/task10_runtime_barriers.py": 1,
        "tests/authz/test_archive_live_run_cancellation.py": 3,
        "tests/authz/test_h02_runtime_events.py": 1,
        "tests/authz/test_h04_health_metrics.py": 1,
        "tests/authz/test_h04_reconcile_runs.py": 1,
        "tests/authz/test_prepared_mcp_resources.py": 2,
        "tests/authz/test_task10_chat_integration.py": 1,
        "tests/authz/test_tenant_member_exit_invitation_accept_first_integration.py": 1,
        "tests/authz/test_tenant_member_exit_invitation_remove_first_integration.py": 1,
        "tests/authz/test_tenant_member_exit_races_integration.py": 2,
        "tests/integration/test_agent_lifecycle_trigger_races.py": 1,
        "tests/integration/test_mcp_refresh_concurrency.py": 1,
        "tests/integration/test_member_limit_settlement.py": 1,
        "tests/integration/test_refresh_company_exit_race.py": 1,
        "tests/integration/test_room_membership_projection_recovery.py": 1,
        "tests/integration/test_steer_recovery.py": 1,
        "tests/integration/test_tool_connection_wait_cancel_concurrency.py": 2,
        "tests/integration/test_tool_connection_wait_check_concurrency.py": 1,
        "tests/integration/test_tool_connection_wait_checkpoint_pg.py": 1,
        "tests/integration/test_tool_connection_wait_creation_pg.py": 2,
        "tests/integration/test_tool_connection_wait_submission_concurrency.py": 1,
        "tests/rooms/test_member_projection.py": 1,
        "tests/rooms/test_room_timeline_audience.py": 1,
        "tests/rooms/test_room_timeline_stream.py": 2,
        "tests/rooms/test_room_timeline_transport.py": 1,
        "tests/skill_evaluation_worker_helpers.py": 1,
        "tests/skill_intake/live_checks.py": 1,
        "tests/skill_replay.py": 1,
        "tests/test_agent_api_stream_jobs.py": 3,
        "tests/test_agent_lifecycle_run_cancellation.py": 1,
        "tests/test_artifact_service.py": 1,
        "tests/test_cancel_deferred.py": 1,
        "tests/test_committed_follow.py": 10,
        "tests/test_conversation_gate_ag_ui_projection.py": 1,
        "tests/test_conversation_gate_contract.py": 1,
        "tests/test_conversation_gate_history_budget.py": 1,
        "tests/test_conversation_gate_native_messages.py": 1,
        "tests/test_conversions.py": 1,
        "tests/test_legacy_stream_journal_gap.py": 1,
        "tests/test_middleware_model_routes.py": 2,
        "tests/test_model_test.py": 1,
        "tests/test_run_wake.py": 2,
        "tests/test_scheduler_connection_loss.py": 2,
        "tests/test_skill_evaluation_worker.py": 1,
        "tests/test_spend_writer.py": 1,
        "tests/test_system_status.py": 1,
        "tests/test_trigger_run_jobs.py": 1,
    },
    "short limit": {
        "tests/rooms/test_member_projection.py": 1,
    },
}


def _held_to_postgres(path: Path, text: str) -> bool:
    """Tell files that may run with PostgreSQL, where nothing stretches a time limit."""
    return (
        path.is_relative_to(TESTS / "integration")
        or not path.name.startswith("test_")
        or "pytest.mark.integration" in text
    )


def test_no_test_gets_a_new_way_to_fail_now_and_then() -> None:
    found: dict[str, list[str]] = {rule: [] for rule in RULES}
    for path in sorted(TESTS.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path == SLOW_ON_PURPOSE or not SUSPECT.search(text):
            continue
        name = path.relative_to(TESTS.parent).as_posix()
        source = Source(text, postgres=_held_to_postgres(path, text))
        for rule, (find, _) in RULES.items():
            lines = sorted(find(source))
            known = KNOWN.get(rule, {}).get(name, 0)
            if len(lines) > known:
                note = f" (이 가운데 {known}개는 전부터 있던 것)" if known else ""
                found[rule].append(f"{name}:{','.join(map(str, dict.fromkeys(lines)))}{note}")
    problems = [
        f"{' '.join(files)}\n{RULES[rule].advice}" for rule, files in found.items() if files
    ]
    if problems:
        pytest.fail("\n\n".join(problems), pytrace=False)


@pytest.mark.parametrize(
    ("rule", "text"),
    [
        ("shared connection", "engine = create_async_engine('sqlite+aiosqlite://')"),
        ("shared connection", "engine = create_async_engine(url, poolclass=StaticPool)"),
        ("shared connection", "URL = 'sqlite+aiosqlite:///:memory:'\ncreate_async_engine(URL)"),
        ("shared connection", "create_async_engine(dsn if postgres else 'sqlite+aiosqlite://')"),
        (
            "shared connection",
            "def test():\n    url = 'sqlite+aiosqlite://'\n    create_async_engine(url=url)",
        ),
        ("fixed sleep", "async def test():\n    await asyncio.sleep(0.05)"),
        ("fixed sleep", "async def test():\n    for _ in range(3):\n        time.sleep(DELAY)"),
        ("short limit", "async def test():\n    async with asyncio.timeout(5):\n        pass"),
        ("short limit", "async def test():\n    await asyncio.wait_for(done.wait(), 1)"),
        ("short limit", "LIMIT = 2\ndef test():\n    worker.join(timeout=LIMIT)"),
        ("short limit", "def test():\n    limit: float = 2\n    worker.join(timeout=limit)"),
        ("short limit", "def test():\n    if not ready.wait(3):\n        pytest.fail('late')"),
        ("short limit", "deadline = time.monotonic() + 5"),
        ("short limit", "deadline = time.time() + 5"),
        ("short limit", "assert loop.time() - started < 1"),
        ("short limit", "elapsed = perf_counter() - started\nassert elapsed < 0.5"),
        (
            "unordered checkpoints",
            "def graph(saver):\n    return builder.compile(checkpointer=saver)\n"
            "saver = LeaseCheckpointSaver(store)",
        ),
        ("random run ID", "command = {'threadId': chat, 'runId': str(uuid4())}"),
        (
            "random run ID",
            "def test():\n    key = uuid.uuid4().hex\n    ag_ui_run_input(chat, runId=key)",
        ),
        (
            "random run ID",
            "def test():\n    run = uuid4()\n    post(url, json={**body, 'runId': str(run)})",
        ),
        ("random run ID", "body['runId'] = f'run-{uuid4()}'"),
    ],
)
def test_a_pattern_is_refused(rule: str, text: str) -> None:
    source = Source(text, postgres=True)
    assert [name for name, (find, _) in RULES.items() if list(find(source))] == [rule]


@pytest.mark.parametrize(
    "text",
    [
        "create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/test.db')",
        "create_engine('sqlite://')",
        "async def test():\n    while not done:\n        await asyncio.sleep(0.01)",
        "async def test():\n    for _ in range(100):\n        if done:\n            break\n"
        "        await asyncio.sleep(0.01)",
        "async def test():\n    await asyncio.sleep(0)",
        "async def hang():\n    await asyncio.sleep(3600)",
        "async def test():\n    async with asyncio.timeout(30):\n        pass",
        "async def test():\n    assert not await waiter.wait(0.05)",
        "def test():\n    assert ready.wait(0.05) is False",
        "async def test():\n    with pytest.raises(TimeoutError):\n"
        "        await asyncio.wait_for(done.wait(), 0.1)",
        "def test():\n    with pytest.raises(queue.Empty):\n        results.get(timeout=0.2)",
        "started = time.process_time()\nassert time.process_time() - started < 0.5",
        "saver = LeaseCheckpointSaver(store)\n"
        "graph = builder.compile(checkpointer=saver).bind(durability='sync')",
        "def test():\n    saver = InMemorySaver()\n    builder.compile(checkpointer=saver)\n"
        "    ProtectedCheckpointSaver(saver)",
        "command = {'threadId': chat, 'runId': web_run_id(), 'messages': [{'id': str(uuid4())}]}",
        "def test():\n    wait = uuid4()\n    body['runId'] = server_run_id('moldy-', wait)",
        "def test():\n    run = uuid4()\n    get(url, params={'runId': str(run)})",
    ],
)
def test_the_way_to_write_it_instead_is_accepted(text: str) -> None:
    source = Source(text, postgres=True)
    assert [name for name, (find, _) in RULES.items() if list(find(source))] == []


def test_a_unit_test_may_set_short_limits_that_become_longer_by_themselves() -> None:
    text = "async def test():\n    await asyncio.wait_for(done.wait(), 1)\n    ready.wait(1)"
    assert list(short_limits(Source(text, postgres=False))) == [3]


def test_a_unit_test_may_send_a_random_run_id() -> None:
    text = "command = {'threadId': chat, 'runId': str(uuid4())}"
    assert list(random_run_ids(Source(text, postgres=False))) == []
