"""Tests for the names returned by list_databases."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastmcp import Client

from mcp_clickhouse.mcp_server import mcp


@pytest.mark.parametrize(
    "command_result, names",
    [
        ("", []),
        (2024, ["2024"]),
        (7, ["007"]),
        ("bob\\'s db\ndefault", ["bob's db", "default"]),
        ("a\\\\b\ndefault", ["a\\b", "default"]),
    ],
)
@pytest.mark.asyncio
async def test_list_databases_returns_exact_names(command_result, names):
    """Return names as ClickHouse stores them, whatever clickhouse-connect's command() gives."""
    clickhouse = MagicMock()
    clickhouse.command.return_value = command_result
    clickhouse.query.return_value = SimpleNamespace(result_rows=[(name,) for name in names])
    clients = "mcp_clickhouse.mcp_server._metadata.clients"
    with (
        patch(
            f"{clients}._acquire_clickhouse_client",
            return_value=SimpleNamespace(client=clickhouse),
        ),
        patch(f"{clients}._release_client_entry"),
        patch("mcp_clickhouse.clients._resolve_client_config", return_value={}),
    ):
        async with Client(mcp) as client:
            result = await client.call_tool("list_databases", {})

    assert json.loads(result.content[0].text) == names
