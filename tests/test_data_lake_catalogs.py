"""Tests for listing the tables of DataLakeCatalog databases."""

from types import SimpleNamespace

import pytest
from clickhouse_connect.driver.models import SettingDef

from mcp_clickhouse import fetch_table_names_from_system, get_paginated_table_data

SETTING = "show_data_lake_catalogs_in_system_tables"


class CatalogClient:
    """Act like ClickHouse 25.10 and later: hide catalog tables unless the setting is on."""

    def __init__(self, setting):
        self.server_settings = {SETTING: setting} if setting else {}
        self.sent_settings = []

    def query(self, query, settings=None):
        self.sent_settings.append(settings or {})
        if "system.columns" in query:
            columns = ["database", "table", "name", "column_type"]
            columns += ["default_kind", "default_expression", "comment"]
            rows = [["lake", "shop.orders", "id", "Int64", "", "", ""]]
        elif "SELECT name" in query:
            columns, rows = ["name"], [["shop.orders"]]
        else:
            columns = ["database", "name", "engine", "create_table_query"]
            columns += ["dependencies_database", "dependencies_table", "engine_full"]
            columns += ["sorting_key", "primary_key", "total_rows", "total_bytes"]
            columns += ["total_bytes_uncompressed", "parts", "active_parts", "total_marks"]
            rows = [["lake", "shop.orders", "IcebergS3"] + [None] * 12]
        if (settings or {}).get(SETTING) != 1:
            rows = []
        return SimpleNamespace(column_names=columns, result_rows=rows)


def test_catalog_tables_and_columns_are_listed():
    client = CatalogClient(SettingDef(SETTING, "0", 0))

    names = fetch_table_names_from_system(client, "lake")
    tables, _, _ = get_paginated_table_data(client, "lake", ["shop.orders"], 0, 50)

    assert names == ["shop.orders"]
    assert [table.name for table in tables] == ["shop.orders"]
    assert [column.name for column in tables[0].columns] == ["id"]


@pytest.mark.parametrize(
    "setting",
    [None, SettingDef(SETTING, "0", 1)],
    ids=["server-without-the-setting", "user-cannot-change-it"],
)
def test_setting_is_not_sent_when_the_server_would_reject_it(setting):
    client = CatalogClient(setting)

    fetch_table_names_from_system(client, "lake")
    get_paginated_table_data(client, "lake", ["shop.orders"], 0, 50)

    assert client.sent_settings == [{}, {}]
