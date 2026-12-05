import csv
import os
import re
import sqlite3
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

DATA_DIR = Path(os.getenv("DATALENS_DATA_DIR", Path.cwd() / "data")).resolve()
REPORTS_DIR = DATA_DIR / "reports"
MAX_SQL_ROWS = 50
ALLOWED_REGIONS = {"APAC", "EMEA", "NA"}
FILENAME_RE = re.compile(r"^[a-zA-Z0-9_\-]+\.csv$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

mcp = MCPServer("DataLensLocalTools")

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MEDIUM_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
HIGH_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False
)


def seed_sample_data(data_dir: Path | None = None) -> None:
    target_dir = (data_dir or DATA_DIR).resolve()
    reports_dir = target_dir / "reports"
    target_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    db_path = target_dir / "sales.db"
    csv_path = target_dir / "discounts.csv"

    if not db_path.exists():
        with sqlite3.connect(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE products (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    unit_price REAL NOT NULL
                );
                CREATE TABLE orders (
                    id INTEGER PRIMARY KEY,
                    product_id INTEGER NOT NULL,
                    region TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    order_date TEXT NOT NULL,
                    FOREIGN KEY (product_id) REFERENCES products(id)
                );
                INSERT INTO products (name, category, unit_price) VALUES
                    ('Laptop Pro', 'Hardware', 1200.00),
                    ('UltraGear Monitor', 'Hardware', 450.00),
                    ('Mechanical Keyboard', 'Accessories', 120.00),
                    ('USB-C Dock', 'Accessories', 85.00);
                INSERT INTO orders (product_id, region, quantity, order_date) VALUES
                    (1, 'APAC', 4, '2026-11-10'),
                    (2, 'EMEA', 6, '2026-11-12'),
                    (1, 'NA', 3, '2026-11-15'),
                    (3, 'APAC', 10, '2026-11-18'),
                    (4, 'EMEA', 8, '2026-11-20');
                """
            )

    if not csv_path.exists():
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["region", "promo_code", "discount_pct"])
            writer.writerow(["APAC", "APAC10", "10"])
            writer.writerow(["EMEA", "EU15", "15"])
            writer.writerow(["NA", "US05", "5"])


def _safe_data_path(filename: str, must_exist: bool = True, base: Path | None = None) -> Path:
    root = (base or DATA_DIR).resolve()
    target = (root / filename).resolve()
    if root not in target.parents:
        raise ValueError(f"Access denied: path must stay inside {root.name}/.")
    if must_exist and not target.exists():
        raise FileNotFoundError(f"File '{filename}' not found in {root.name}/.")
    return target


@mcp.tool(annotations=READ_ONLY)
def list_data_files() -> dict[str, Any]:
    """List available SQLite (.db) and CSV (.csv) files in data/ and generated reports."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(p.name for p in DATA_DIR.iterdir() if p.is_file())
    reports = sorted(p.name for p in REPORTS_DIR.iterdir() if p.is_file())
    return {"data_files": files, "reports": reports}


@mcp.tool(annotations=READ_ONLY)
def get_sqlite_schema(
    db_name: Annotated[str, Field(description="SQLite database filename in data/, e.g., sales.db")],
) -> dict[str, Any]:
    """Return table names and CREATE TABLE definitions for a SQLite database."""
    db_path = _safe_data_path(db_name)
    uri = f"{db_path.as_uri()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name;"
        ).fetchall()
    return {"database": db_name, "tables": {name: ddl for name, ddl in rows}}


@mcp.tool(annotations=READ_ONLY)
def query_sqlite(
    db_name: Annotated[str, Field(description="SQLite database filename in data/, e.g., sales.db")],
    sql: Annotated[str, Field(description="Read-only SQLite SELECT or WITH query")],
) -> dict[str, Any]:
    """Execute a read-only SQLite SELECT query and return up to 50 rows."""
    cleaned = sql.strip().rstrip(";").strip()
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        return {"error": "Only read-only SELECT or WITH queries are allowed."}
    if ";" in cleaned:
        return {"error": "Multiple SQL statements are not allowed."}

    db_path = _safe_data_path(db_name)
    uri = f"{db_path.as_uri()}?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(cleaned).fetchmany(MAX_SQL_ROWS + 1)

    truncated = len(rows) > MAX_SQL_ROWS
    records = [dict(r) for r in rows[:MAX_SQL_ROWS]]
    return {"row_count": len(records), "truncated": truncated, "rows": records}


@mcp.tool(annotations=READ_ONLY)
def inspect_csv(
    filename: Annotated[str, Field(description="CSV filename in data/, e.g., discounts.csv")],
    max_rows: Annotated[int, Field(ge=1, le=50, description="Preview rows (1 to 50)")] = 10,
) -> dict[str, Any]:
    """Inspect columns, total row count, and sample rows of a local CSV file."""
    csv_path = _safe_data_path(filename)
    limit = max(1, min(max_rows, 50))
    preview: list[dict[str, Any]] = []
    total_rows = 0

    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        columns = reader.fieldnames or []
        for row in reader:
            total_rows += 1
            if len(preview) < limit:
                preview.append(row)

    return {
        "filename": filename,
        "columns": columns,
        "total_rows": total_rows,
        "preview_rows": preview,
    }


@mcp.tool(annotations=MEDIUM_WRITE)
def export_csv_report(
    filename: Annotated[
        str,
        Field(
            pattern=r"^[a-zA-Z0-9_\-]+\.csv$",
            description="Output CSV filename (alphanumeric, underscores, hyphens, ending in .csv)",
        ),
    ],
    rows: Annotated[
        list[dict[str, Any]],
        Field(min_length=1, max_length=500, description="List of flat key-value row objects"),
    ],
) -> dict[str, Any]:
    """Write an analysis report to data/reports/<filename>.csv."""
    if not FILENAME_RE.match(filename):
        raise ValueError("Filename must match ^[a-zA-Z0-9_-]+\\.csv$.")
    if not rows:
        raise ValueError("rows must contain at least one record.")

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = _safe_data_path(filename, must_exist=False, base=REPORTS_DIR)
    fieldnames = list(rows[0].keys())
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return {"status": "written", "path": f"reports/{filename}", "rows_written": len(rows)}


@mcp.tool(annotations=HIGH_WRITE)
def add_order_to_sqlite(
    product_id: Annotated[int, Field(ge=1, description="Existing product ID from products table")],
    region: Annotated[Literal["APAC", "EMEA", "NA"], Field(description="Sales region")],
    quantity: Annotated[int, Field(ge=1, le=1000, description="Order quantity (1 to 1000)")],
    order_date: Annotated[
        str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="Order date in YYYY-MM-DD format")
    ],
    db_name: Annotated[str, Field(description="SQLite database filename")] = "sales.db",
) -> dict[str, Any]:
    """Insert a new order row into the SQLite orders table."""
    if region not in ALLOWED_REGIONS:
        raise ValueError(f"region must be one of {sorted(ALLOWED_REGIONS)}.")
    if not (1 <= quantity <= 1000):
        raise ValueError("quantity must be between 1 and 1000.")
    if not DATE_RE.match(order_date):
        raise ValueError("order_date must follow YYYY-MM-DD format.")

    db_path = _safe_data_path(db_name)
    with sqlite3.connect(db_path) as conn:
        exists = conn.execute(
            "SELECT name FROM products WHERE id = ?;", (product_id,)
        ).fetchone()
        if not exists:
            return {"error": f"product_id {product_id} does not exist in products table."}

        cursor = conn.execute(
            "INSERT INTO orders (product_id, region, quantity, order_date) VALUES (?, ?, ?, ?);",
            (product_id, region, quantity, order_date),
        )
        conn.commit()
        new_id = cursor.lastrowid

    return {
        "status": "inserted",
        "order_id": new_id,
        "product_name": exists[0],
        "region": region,
        "quantity": quantity,
        "order_date": order_date,
    }


def main() -> None:
    if os.getenv("DATALENS_SEED", "1") == "1":
        seed_sample_data()
    mcp.run()


if __name__ == "__main__":
    main()