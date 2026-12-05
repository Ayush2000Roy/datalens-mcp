import pytest

from datalens import mcp_server


@pytest.fixture()
def isolated_data_dir(tmp_path, monkeypatch):
    reports_dir = tmp_path / "reports"
    monkeypatch.setattr(mcp_server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(mcp_server, "REPORTS_DIR", reports_dir)
    mcp_server.seed_sample_data(tmp_path)
    return tmp_path


def test_list_data_files(isolated_data_dir):
    res = mcp_server.list_data_files()
    assert "sales.db" in res["data_files"]
    assert "discounts.csv" in res["data_files"]


def test_query_sqlite_allows_select(isolated_data_dir):
    res = mcp_server.query_sqlite("sales.db", "SELECT COUNT(*) AS cnt FROM products")
    assert res["row_count"] == 1
    assert res["rows"][0]["cnt"] == 4


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE products",
        "DELETE FROM orders",
        "INSERT INTO products (name, category, unit_price) VALUES ('X', 'Y', 1)",
        "SELECT 1; DROP TABLE products",
    ],
)
def test_query_sqlite_blocks_writes_and_stacked_queries(isolated_data_dir, malicious_sql):
    res = mcp_server.query_sqlite("sales.db", malicious_sql)
    assert "error" in res


def test_path_traversal_blocked(isolated_data_dir):
    with pytest.raises(ValueError, match="Access denied"):
        mcp_server.inspect_csv("../.env")


def test_export_csv_report_validates_filename(isolated_data_dir):
    with pytest.raises(ValueError):
        mcp_server.export_csv_report("../evil.csv", [{"a": 1}])

    res = mcp_server.export_csv_report("summary.csv", [{"region": "APAC", "net": 1000}])
    assert res["status"] == "written"
    assert (isolated_data_dir / "reports" / "summary.csv").exists()


def test_add_order_validation_and_insert(isolated_data_dir):
    with pytest.raises(ValueError, match="region"):
        mcp_server.add_order_to_sqlite(1, "LATAM", 2, "2026-12-05")  # type: ignore[arg-type]

    missing = mcp_server.add_order_to_sqlite(999, "APAC", 2, "2026-12-05")
    assert "error" in missing

    ok = mcp_server.add_order_to_sqlite(1, "APAC", 2, "2026-12-05")
    assert ok["status"] == "inserted"
    assert ok["order_id"] is not None