"""Read-only MCP tools for the synthetic monthly metrics dataset."""

import sys
import tempfile
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from time import perf_counter

import duckdb

from benchmark_metrics import (
    PERIODS, ROWS_PER_YEAR, SCOPES, START_YEAR, YEARS,
    import_excel, prepare, rows_in_period, seed_history, write_workbook,
)


DATABASE = Path(__file__).resolve().parent / "data" / "metrics-test.duckdb"
PAGE_SIZE = 50


def seed():
    DATABASE.parent.mkdir(exist_ok=True)
    if DATABASE.exists():
        with duckdb.connect(str(DATABASE), read_only=True) as connection:
            count = connection.execute("SELECT count(*) FROM metric_facts").fetchone()[0]
        if count != YEARS * ROWS_PER_YEAR:
            raise RuntimeError("指标测试库行数不完整")
        print(f"指标测试库已存在，共 {count:,} 条", flush=True)
        return
    with tempfile.TemporaryDirectory(dir=DATABASE.parent) as directory:
        folder = Path(directory)
        database = folder / DATABASE.name
        last_month = PERIODS - 1
        month_rows = rows_in_period(last_month)
        with duckdb.connect(str(database)) as connection:
            prepare(connection)
            seed_history(connection, months=last_month)
            connection.execute("UPDATE imports SET row_count = ? WHERE id = 0", [YEARS * ROWS_PER_YEAR - month_rows])
            print("历史月份已生成，开始导入最后一期 Excel。", flush=True)
            workbook = folder / f"{START_YEAR + YEARS - 1}-12-metrics-test.xlsx"
            write_workbook(workbook, last_month, 0, month_rows)
            outcome = import_excel(connection, workbook)
            assert outcome["rows"] == month_rows and not outcome["duplicate"]
            assert connection.execute("SELECT count(*) FROM metric_facts").fetchone()[0] == YEARS * ROWS_PER_YEAR
        database.replace(DATABASE)
    print(f"已写入 {DATABASE}，最后一期 Excel 导入 {month_rows:,} 条", flush=True)


def catalog() -> dict:
    """列出测试数据可查询的月份、公司、指标和口径。"""
    with closing(duckdb.connect(str(DATABASE), read_only=True)) as connection:
        companies = connection.execute("SELECT id, name FROM companies ORDER BY id").fetchall()
        metrics = connection.execute("SELECT id, name, unit FROM metrics ORDER BY id").fetchall()
        periods = connection.execute("SELECT DISTINCT strftime(period, '%Y-%m') FROM metric_facts ORDER BY 1 DESC").fetchall()
        count = connection.execute("SELECT count(*) FROM metric_facts").fetchone()[0]
    return {"companies": companies, "metrics": metrics, "periods": [row[0] for row in periods],
            "scopes": list(SCOPES.items()), "count": count}


def query(kind: str, period: str, company: int, metric: int, scope: str, page: int = 1) -> dict:
    """查询月度趋势、跨公司对比或一页公司月报。"""
    if scope not in SCOPES:
        raise ValueError("未知口径")
    month = date.fromisoformat(f"{period}-01")
    page = max(1, min(page, 3))
    with closing(duckdb.connect(str(DATABASE), read_only=True)) as connection:
        started = perf_counter()
        if kind == "trend":
            rows = connection.execute(f"""
                SELECT strftime(period, '%Y-%m'), {scope} FROM metric_facts
                WHERE company_id = ? AND metric_id = ? ORDER BY period
            """, [company, metric]).fetchall()
            total = len(rows)
        elif kind == "companies":
            rows = connection.execute(f"""
                SELECT c.name, f.{scope} FROM metric_facts f JOIN companies c ON c.id = f.company_id
                WHERE f.period = ? AND f.metric_id = ? ORDER BY f.{scope} DESC NULLS LAST, c.id
            """, [month, metric]).fetchall()
            total = len(rows)
        elif kind == "report":
            columns = ", ".join(f"f.{name}" for name in SCOPES)
            rows = connection.execute(f"""
                SELECT m.name, m.unit, {columns}, count(*) OVER () FROM metric_facts f
                JOIN metrics m ON m.id = f.metric_id WHERE f.period = ? AND f.company_id = ?
                ORDER BY f.metric_id LIMIT ? OFFSET ?
            """, [month, company, PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
            total = rows[0][-1] if rows else 0
            rows = [row[:-1] for row in rows]
        else:
            raise ValueError("未知查询类型")
        query_ms = (perf_counter() - started) * 1000
    return {"rows": [[str(value) if isinstance(value, Decimal) else value for value in row] for row in rows],
            "total": total, "page": page, "pageSize": PAGE_SIZE, "sqlMs": round(query_ms, 2)}


if __name__ == "__main__":
    if sys.argv[1:] == ["seed"]:
        seed()
    else:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations

        mcp = FastMCP("月度指标测速")
        mcp.add_tool(catalog, annotations=ToolAnnotations(readOnlyHint=True))
        mcp.add_tool(query, annotations=ToolAnnotations(readOnlyHint=True))
        mcp.run(transport="stdio")
