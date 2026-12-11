"""Byte-budgeted result encoding and the registered MCP query boundary."""

import asyncio
import json
import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext

from mcp_clickhouse import mcp_server, serialization
from mcp_clickhouse.clients import CLIENT_CONFIG_OVERRIDES_KEY, _ClientCacheEntry
from mcp_clickhouse.mcp_env import MCPServerConfig
from mcp_clickhouse.serialization import _serialize_limited_query_result


@pytest.fixture(params=["stdlib", "simplejson"])
def encoder(request, monkeypatch):
    encode = (
        serialization._serialize_tool_result_with_stdlib
        if request.param == "stdlib"
        else serialization._serialize_tool_result_with_simplejson
    )
    monkeypatch.setattr(serialization, "_serialize_tool_result", encode)
    return encode


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [(1,), (2,)],
        [('quoted " text\n',), ("\u4e2d\u6587\U0001f525",)],
        [(2**63, Decimal("1.250"), date(2026, 11, 23), True, None)],
    ],
)
def test_complete_result_keeps_exact_encoding_at_budget_boundary(encoder, rows):
    columns = ["value"] if not rows else [f"value_{i}" for i in range(len(rows[0]))]
    expected = encoder({"columns": columns, "rows": rows})
    result, truncated = _serialize_limited_query_result(
        columns, iter(rows), len(expected.encode("utf-8"))
    )
    assert result == expected
    assert not truncated
    assert "truncated" not in json.loads(result)


def test_overflow_stops_consumption_and_reserves_marker_space(encoder):
    consumed = []

    def rows():
        consumed.append(1)
        yield ["first"]
        consumed.append(2)
        yield ["x" * 1000]
        raise AssertionError("Rows after the overflow must not be consumed")

    result, truncated = _serialize_limited_query_result(["value"], rows(), 150)
    assert truncated
    parsed = json.loads(result)
    assert parsed == {
        "columns": ["value"],
        "rows": [["first"]],
        "truncated": True,
        "max_result_bytes": 150,
    }
    assert len(result.encode("utf-8")) <= 150
    assert consumed == [1, 2]


def test_rows_are_removed_when_truncation_metadata_needs_space(encoder):
    rows = [["x" * 25], ["y" * 25], ["z" * 1000]]
    result, _ = _serialize_limited_query_result(["value"], iter(rows), 110)
    parsed = json.loads(result)
    assert parsed["truncated"] is True
    assert parsed["rows"] == rows[: len(parsed["rows"])]
    assert len(parsed["rows"]) < 2
    assert len(result.encode("utf-8")) <= 110


def test_escaped_unicode_and_large_integer_rows_remain_complete(encoder):
    rows = [["\u4e2d\u6587\U0001f525", 2**63], ["\U0001f525" * 1000, 2**63]]
    result, _ = _serialize_limited_query_result(["text", "id"], rows, 220)
    parsed = json.loads(result)
    assert parsed["rows"] == [["\u4e2d\u6587\U0001f525", str(2**63)]]
    assert parsed["truncated"] is True
    assert len(result.encode("utf-8")) <= 220


def test_budget_counts_unescaped_utf8_bytes(encoder):
    text = "\uff93\uff93\uff86\uff78" * 10
    expected = '{"columns": ["name"], "rows": [["' + text + '"]]}'
    size = len(expected.encode("utf-8"))

    assert _serialize_limited_query_result(["name"], iter([[text]]), size) == (expected, False)
    _, truncated = _serialize_limited_query_result(["name"], iter([[text]]), size - 1)
    assert truncated


def test_a_single_oversized_row_returns_an_explicit_empty_prefix(encoder):
    result, _ = _serialize_limited_query_result(["value"], [["x" * 1000]], 110)
    assert json.loads(result)["rows"] == []
    assert json.loads(result)["truncated"] is True
    assert len(result.encode("utf-8")) <= 110


def test_schema_larger_than_budget_fails_before_consuming_rows(encoder):
    def rows():
        raise AssertionError("The schema must be checked before reading rows")
        yield

    with pytest.raises(ValueError, match="columns exceed"):
        _serialize_limited_query_result(["column" * 100], rows(), 100)


def test_tiny_budget_reports_marker_overhead(encoder):
    empty = encoder({"columns": ["v"], "rows": []})
    with pytest.raises(ValueError, match="truncation marker"):
        _serialize_limited_query_result(["v"], [["x" * 1000]], len(empty.encode("utf-8")))


@pytest.mark.parametrize("value", ["-1", "1.5", "bad", ""])
def test_result_byte_configuration_rejects_invalid_values(monkeypatch, value):
    monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", value)
    with pytest.raises(ValueError, match="must be a non-negative integer"):
        _ = MCPServerConfig().max_result_bytes


def test_result_byte_configuration_rejects_unrepresentable_budget(monkeypatch):
    monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", "1")
    with pytest.raises(ValueError, match="at least 27 bytes"):
        _ = MCPServerConfig().max_result_bytes


def test_result_byte_configuration_defaults_to_unlimited(monkeypatch):
    monkeypatch.delenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", raising=False)
    assert MCPServerConfig().max_result_bytes == 0
    monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", "1024")
    assert MCPServerConfig().max_result_bytes == 1024


class FakeStream:
    def __init__(self, columns, blocks, error=None):
        self.source = SimpleNamespace(column_names=columns)
        self.blocks = blocks
        self.error = error
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def __iter__(self):
        yield from self.blocks
        if self.error:
            raise self.error


@pytest.fixture
def query_backend(monkeypatch):
    monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", "150")
    monkeypatch.setenv("CLICKHOUSE_ALLOW_WRITE_ACCESS", "false")
    client = MagicMock(server_version="26.3")
    client.server_settings = {}
    client.params = {}
    stream = FakeStream(["value"], [[["first"], ["x" * 1000]]])
    client.query_row_block_stream.return_value = stream
    client.query.return_value = SimpleNamespace(column_names=["value"], result_rows=[["x" * 1000]])
    client.create_query_context.return_value = SimpleNamespace(is_command=False)
    entry = _ClientCacheEntry(client, 0, active_users=1)
    acquire = MagicMock(return_value=entry)
    monkeypatch.setattr(mcp_server._queries.clients, "_acquire_clickhouse_client", acquire)
    return client, stream, entry, acquire


def test_worker_preserves_sql_parameters_readonly_and_closes_stream(query_backend):
    client, stream, entry, _ = query_backend
    query = "SELECT {value:String} AS value"
    params = {"value": "first"}
    query_id = str(uuid.uuid4())
    result = mcp_server._queries.execute_query(query, query_id, {}, params)
    assert len(result.encode("utf-8")) <= 150
    assert json.loads(result)["truncated"] is True
    kwargs = client.create_query_context.call_args.kwargs
    assert kwargs["query"] == query
    assert kwargs["parameters"] == params
    assert kwargs["settings"]["readonly"] == "1"
    assert kwargs["settings"]["query_id"] == query_id
    client.query_row_block_stream.assert_called_once_with(
        context=client.create_query_context.return_value
    )
    client.query.assert_not_called()
    assert stream.closed
    assert entry.active_users == 0
    assert query_id not in mcp_server._queries.active_queries


def test_truncation_kills_the_query_before_closing_the_stream(query_backend):
    client, stream, _, _ = query_backend
    closed_at_kill = []
    client.command.side_effect = lambda _: closed_at_kill.append(stream.closed)
    query_id = str(uuid.uuid4())
    mcp_server._queries.execute_query("SELECT 1", query_id, {})
    client.command.assert_called_once_with(f"KILL QUERY WHERE query_id = '{query_id}'")
    assert closed_at_kill == [False]
    assert stream.closed


@pytest.mark.parametrize("columns,kills", [(["value"], False), (["wide_column" * 100], True)])
def test_complete_result_does_not_kill_and_schema_overflow_does(query_backend, columns, kills):
    client, stream, _, _ = query_backend
    stream.source.column_names = columns
    stream.blocks = [[["first"]]]
    if kills:
        with pytest.raises(ToolError, match="columns exceed"):
            mcp_server._queries.execute_query("SELECT 1", str(uuid.uuid4()), {})
    else:
        mcp_server._queries.execute_query("SELECT 1", str(uuid.uuid4()), {})
    assert client.command.called is kills


def test_commands_keep_the_driver_command_path(query_backend):
    client, stream, entry, _ = query_backend
    client.create_query_context.return_value = SimpleNamespace(is_command=True)
    client.query.return_value = SimpleNamespace(
        column_names=["written_rows"], result_rows=[[0]]
    )
    query = "CREATE TABLE t (x UInt8) ENGINE = Memory"
    result = mcp_server._queries.execute_query(query, "command-worker", {})
    assert json.loads(result) == {"columns": ["written_rows"], "rows": [[0]]}
    assert client.query.call_args.args == (query,)
    client.query_row_block_stream.assert_not_called()
    assert entry.active_users == 0


def test_zero_limit_retains_legacy_query_path(monkeypatch, query_backend):
    client, stream, entry, _ = query_backend
    monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", "0")
    result = json.loads(mcp_server._queries.execute_query("SELECT 1", "unlimited-worker", {}))
    assert result == {"columns": ["value"], "rows": [["x" * 1000]]}
    client.query.assert_called_once()
    client.query_row_block_stream.assert_not_called()
    assert not stream.closed
    assert entry.active_users == 0


def test_stream_errors_release_the_client_and_query_state(query_backend):
    client, _, entry, _ = query_backend
    stream = FakeStream(["value"], [[["first"]]], RuntimeError("stream failure"))
    client.query_row_block_stream.return_value = stream
    with pytest.raises(ToolError, match="stream failure"):
        mcp_server._queries.execute_query("SELECT 1", "broken-stream-worker", {})
    assert stream.closed
    assert entry.active_users == 0
    assert "broken-stream-worker" not in mcp_server._queries.active_queries


def test_encoding_errors_close_stream_and_release_client(monkeypatch, query_backend):
    _, stream, entry, _ = query_backend
    stream.source.column_names = ["wide_column" * 100]
    with pytest.raises(ToolError, match="columns exceed"):
        mcp_server._queries.execute_query("SELECT 1", "tiny-limit-worker", {})
    assert stream.closed
    assert entry.active_users == 0


def test_invalid_configuration_fails_before_client_acquisition(monkeypatch, query_backend):
    _, _, _, acquire = query_backend
    monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", "bad")
    with pytest.raises(ToolError, match="non-negative integer"):
        mcp_server._queries.execute_query("SELECT 1", "invalid-limit-worker", {})
    acquire.assert_not_called()


@pytest.mark.asyncio
async def test_registered_mcp_tool_returns_bounded_json(query_backend):
    _, stream, entry, _ = query_backend
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool("run_query", {"query": "SELECT 1"})
    text = result.content[0].text
    assert isinstance(text, str)
    assert len(text.encode("utf-8")) <= 150
    assert json.loads(text)["truncated"] is True
    assert stream.closed
    assert entry.active_users == 0


@pytest.fixture
def live_limit(monkeypatch):
    """Real ClickHouse with a result byte limit and a scratch database."""
    admin = mcp_server.create_clickhouse_client()
    database = f"result_limit_{uuid.uuid4().hex[:12]}"
    admin.command(f"CREATE DATABASE {database}")

    def set_limit(limit, write=False):
        monkeypatch.setenv("CLICKHOUSE_MCP_MAX_RESULT_BYTES", str(limit))
        monkeypatch.setenv("CLICKHOUSE_ALLOW_WRITE_ACCESS", "true" if write else "false")

    try:
        yield admin, database, set_limit
    finally:
        admin.command(f"DROP DATABASE IF EXISTS {database}")


async def _call(query):
    async with Client(mcp_server.mcp) as client:
        result = await client.call_tool("run_query", {"query": query})
    return result.content[0].text


@pytest.mark.asyncio
async def test_live_results_match_unlimited_until_the_byte_boundary(live_limit):
    _, _, set_limit = live_limit
    query = (
        "SELECT number, bitNot(number) AS big, "
        "concat('\u4e2d\"\\\\', toString(number)) AS s FROM numbers(200) "
        "SETTINGS max_block_size = 7"
    )
    set_limit(0, write=True)
    expected = await _call(query)
    size = len(expected.encode("utf-8"))
    for limit in (size, size + 1):
        set_limit(limit, write=True)
        assert await _call(query) == expected
    set_limit(size - 1, write=True)
    truncated = json.loads(await _call(query))
    assert truncated["truncated"] is True
    assert truncated["rows"] == json.loads(expected)["rows"][: len(truncated["rows"])]
    assert truncated["rows"][0][1] == "18446744073709551615"

    empty = "SELECT number AS x FROM numbers(10) WHERE number > 100"
    set_limit(0)
    expected_empty = await _call(empty)
    set_limit(1024)
    assert await _call(empty) == expected_empty
    oversized = json.loads(await _call("SELECT repeat('x', 5000) AS payload"))
    assert oversized == {
        "columns": ["payload"], "rows": [], "truncated": True, "max_result_bytes": 1024
    }


@pytest.mark.asyncio
async def test_live_truncation_kills_the_query(live_limit):
    admin, _, set_limit = live_limit
    set_limit(4096)
    tag = uuid.uuid4().hex
    result = json.loads(
        await _call(
            f"SELECT number, randomPrintableASCII(100) AS s, '{tag}' AS tag "
            "FROM numbers(20000000)"
        )
    )
    assert result["truncated"] is True
    admin.command("SYSTEM FLUSH LOGS")
    rows = admin.query(
        "SELECT exception_code, read_rows FROM system.query_log "
        "WHERE type != 'QueryStart' AND position(query, {tag:String}) > 0 "
        "AND query NOT LIKE '%system.query_log%'",
        parameters={"tag": tag},
    ).result_rows
    assert len(rows) == 1
    code, read_rows = rows[0]
    assert code == 394
    assert read_rows < 20_000_000
    assert json.loads(await _call("SELECT 13 AS n"))["rows"] == [[13]]


class SessionOverrideMiddleware(Middleware):
    def __init__(self, overrides):
        self.overrides = overrides

    async def on_call_tool(self, context: MiddlewareContext, call_next: CallNext):
        await get_context().set_state(
            CLIENT_CONFIG_OVERRIDES_KEY, self.overrides, serializable=False
        )
        return await call_next(context)


@pytest.mark.asyncio
@pytest.mark.parametrize("session_check", [False, True])
async def test_live_truncation_kills_a_query_that_holds_a_session(live_limit, session_check):
    admin, _, set_limit = live_limit
    tag = uuid.uuid4().hex
    session_id = uuid.uuid4().hex
    overrides = {"session_id": session_id}
    if session_check:
        overrides["settings"] = {"session_check": 1}
    opener = mcp_server.create_clickhouse_client({"session_id": session_id})
    opener.command("SELECT 1")
    middleware = SessionOverrideMiddleware(overrides)
    mcp_server._clickhouse_clients._clear_client_cache()
    mcp_server.mcp.add_middleware(middleware)
    try:
        set_limit(4096, write=True)
        await _call("SET max_threads = 3")
        entries = list(mcp_server._clickhouse_clients.cache.values())
        assert len(entries) == 1
        entry = entries[0]
        client = entry.client
        client_settings = {
            key: client.get_client_setting(key)
            for key in ("session_id", "session_check", "session_timeout")
        }
        assert client_settings["session_id"] == session_id

        set_limit(4096)
        result = json.loads(
            await _call(
                f"SELECT number, randomPrintableASCII(1000) AS s, '{tag}' AS tag "
                "FROM numbers(4000000)"
            )
        )
        assert result["truncated"] is True
        entries_after = list(mcp_server._clickhouse_clients.cache.values())
        assert len(entries_after) == 1
        assert entries_after[0] is entry
        assert entry.active_users == 0
        with mcp_server._queries.active_queries_lock:
            assert mcp_server._queries.active_queries == {}
        assert {
            key: client.get_client_setting(key)
            for key in ("session_id", "session_check", "session_timeout")
        } == client_settings
        admin.command("SYSTEM FLUSH LOGS")
        rows = admin.query(
            "SELECT exception_code, read_rows FROM system.query_log "
            "WHERE type != 'QueryStart' AND position(query, {tag:String}) > 0 "
            "AND query NOT LIKE '%system.query_log%'",
            parameters={"tag": tag},
        ).result_rows
        assert len(rows) == 1
        code, read_rows = rows[0]
        assert code == 394
        assert read_rows < 4_000_000
        assert json.loads(await _call("SELECT 13 AS n"))["rows"] == [[13]]
        setting = json.loads(await _call("SELECT getSetting('max_threads') AS t"))
        assert setting["rows"] == [[3]]
    finally:
        mcp_server.mcp.middleware.remove(middleware)
        mcp_server._clickhouse_clients._clear_client_cache()
        opener.close()


@pytest.mark.asyncio
async def test_live_truncation_kills_a_query_with_a_null_session_id(live_limit):
    admin, _, set_limit = live_limit
    tag = uuid.uuid4().hex
    middleware = SessionOverrideMiddleware({"settings": {"session_id": None}})
    mcp_server._clickhouse_clients._clear_client_cache()
    mcp_server.mcp.add_middleware(middleware)
    try:
        set_limit(4096)
        text = await _call(
            f"SELECT number, randomPrintableASCII(1000) AS s, '{tag}' AS tag "
            "FROM numbers(4000000)"
        )
        assert len(text.encode("utf-8")) <= 4096
        assert json.loads(text)["truncated"] is True
        entries = list(mcp_server._clickhouse_clients.cache.values())
        assert len(entries) == 1
        assert entries[0].active_users == 0
        with mcp_server._queries.active_queries_lock:
            assert mcp_server._queries.active_queries == {}
        admin.command("SYSTEM FLUSH LOGS")
        rows = admin.query(
            "SELECT exception_code, read_rows FROM system.query_log "
            "WHERE type != 'QueryStart' AND position(query, {tag:String}) > 0 "
            "AND query NOT LIKE '%system.query_log%'",
            parameters={"tag": tag},
        ).result_rows
        assert len(rows) == 1
        code, read_rows = rows[0]
        assert code == 394
        assert read_rows < 4_000_000
    finally:
        mcp_server.mcp.middleware.remove(middleware)
        mcp_server._clickhouse_clients._clear_client_cache()


@pytest.mark.asyncio
async def test_live_driver_version_query_is_answered_with_a_limit(live_limit):
    _, _, set_limit = live_limit
    query = "SELECT __connect_version__"
    set_limit(0)
    expected = await _call(query)
    assert json.loads(expected)["columns"] == ["connect_version"]
    set_limit(1024)
    assert await _call(query) == expected
    set_limit(60)
    with pytest.raises(ToolError, match="truncation marker"):
        await _call(query)


@pytest.mark.asyncio
async def test_live_commands_keep_their_results_with_a_limit(live_limit):
    _, database, set_limit = live_limit
    statements = [
        f"CREATE TABLE {database}.t (x UInt8) ENGINE = MergeTree ORDER BY x",
        f"ALTER TABLE {database}.t ADD COLUMN y String",
        "SET max_threads = 1",
        f"USE {database}",
    ]
    set_limit(0, write=True)
    expected = []
    for statement in statements:
        expected.append(sorted(json.loads(await _call(statement))["columns"]))
    mcp_server.create_clickhouse_client().command(f"DROP TABLE {database}.t")

    set_limit(64, write=True)
    for statement, columns in zip(statements, expected):
        result = json.loads(await _call(statement))
        assert sorted(result["columns"]) == columns
        assert "truncated" not in result
    assert "written_rows" in expected[0]


@pytest.mark.asyncio
async def test_live_gates_and_errors_are_unchanged_with_a_limit(live_limit):
    _, database, set_limit = live_limit
    set_limit(1024)
    with pytest.raises(ToolError, match="164|readonly"):
        await _call(f"CREATE TABLE {database}.ro (x UInt8) ENGINE = Memory")
    set_limit(1024, write=True)
    with pytest.raises(ToolError, match="Destructive operations are not allowed"):
        await _call(f"DROP DATABASE {database}")
    with pytest.raises(ToolError, match="UNKNOWN_IDENTIFIER|Unknown expression"):
        await _call("SELECT no_such_column FROM system.one")


@pytest.mark.asyncio
async def test_live_concurrent_truncating_calls_share_the_cached_client(live_limit):
    _, _, set_limit = live_limit
    set_limit(2048)
    query = "SELECT number, randomPrintableASCII(200) AS s FROM numbers(2000000)"
    results = await asyncio.gather(*(_call(query) for _ in range(12)))
    for text in results:
        parsed = json.loads(text)
        assert parsed["truncated"] is True
        assert len(text.encode("utf-8")) <= 2048
        assert [row[0] for row in parsed["rows"]] == list(range(len(parsed["rows"])))
