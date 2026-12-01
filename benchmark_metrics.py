"""Reproducible scale test for the proposed monthly metrics wide table."""

import json
import math
import statistics
import tempfile
from datetime import date
from decimal import Decimal
from hashlib import file_digest
from pathlib import Path
from time import perf_counter

import duckdb
from openpyxl import Workbook, load_workbook


ROWS_PER_YEAR = 500_000
YEARS = 3
COMPANIES = 278
METRICS = 150
START_YEAR = 2023
PERIODS = 12 * YEARS
SCOPES = {
    "month_value": "单月值",
    "ytd_value": "本年累计",
    "prior_ytd": "上年同期累计",
    "prior_year_month": "上年同月值",
    "prior_month": "上月值",
    "yoy_growth": "同比增长",
    "mom_growth": "环比增长",
    "budget_month": "单月预算",
    "budget_ytd": "累计预算",
    "budget_progress": "预算达成率",
}
HEADERS = ("期数", "公司", "指标名称", *SCOPES.values())
KEY = ("period", "company_id", "metric_id")
KEY_SQL = ", ".join(KEY)
SCOPE_SQL = ", ".join(SCOPES)
COLUMN_TYPES = ("DATE", "INTEGER", "INTEGER", *["DECIMAL(18,6)"] * len(SCOPES), "INTEGER")


def prepare(connection):
    scope_definitions = ", ".join(f"{column} DECIMAL(18,6)" for column in SCOPES)
    connection.execute(f"""
        CREATE TABLE companies (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL);
        CREATE TABLE metrics (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, unit VARCHAR NOT NULL);
        CREATE TABLE imports (
            id INTEGER PRIMARY KEY, digest VARCHAR UNIQUE NOT NULL, filename VARCHAR NOT NULL,
            row_count INTEGER NOT NULL, imported_at TIMESTAMP NOT NULL DEFAULT current_timestamp
        );
        CREATE TABLE metric_facts (
            period DATE NOT NULL, company_id INTEGER NOT NULL, metric_id INTEGER NOT NULL,
            {scope_definitions}, import_id INTEGER NOT NULL, source_row INTEGER NOT NULL,
            PRIMARY KEY ({KEY_SQL})
        );
        INSERT INTO companies SELECT i, '公司' || lpad(i::VARCHAR, 3, '0') FROM range(1, {COMPANIES + 1}) t(i);
        INSERT INTO metrics SELECT i, '指标' || lpad(i::VARCHAR, 3, '0'),
            CASE WHEN i % 5 = 0 THEN '%' ELSE '元' END FROM range(1, {METRICS + 1}) t(i);
        INSERT INTO imports VALUES (0, 'generated', '合成历史数据', 0, current_timestamp);
    """)


def rows_in_period(month):
    return ROWS_PER_YEAR * (month + 1) // 12 - ROWS_PER_YEAR * month // 12


def seed_history(connection, months=PERIODS - 2):
    # Populate historical months directly so timed Excel imports remain isolated.
    expressions = (
        "value", "CASE WHEN NOT is_ratio THEN value * calendar_month END",
        "CASE WHEN NOT is_ratio THEN value * calendar_month * 0.91 END",
        "value * 0.91", "value * 0.97", "0.098901", "0.030928", "value * 1.05",
        "CASE WHEN NOT is_ratio THEN value * calendar_month * 1.05 END", "0.952381",
    )
    connection.execute(f"""
        INSERT INTO metric_facts
        WITH keys AS (
            SELECT make_date({START_YEAR} + (m // 12)::INT, (m % 12 + 1)::INT, 1) AS period,
                   (r // {METRICS} + 1)::INT AS company_id, (r % {METRICS} + 1)::INT AS metric_id,
                   m, (m % 12 + 1) AS calendar_month, (r + 2)::INT AS source_row
            FROM range({months}) months(m), range({math.ceil(ROWS_PER_YEAR / 12)}) item(r)
            WHERE r < ({ROWS_PER_YEAR} * (m + 1)) // 12 - ({ROWS_PER_YEAR} * m) // 12
        ), values_by_key AS (
            SELECT *, metric_id % 5 = 0 AS is_ratio,
                   CASE WHEN is_ratio THEN (metric_id + company_id % 30 + m) / 250.0
                        ELSE company_id * 137.0 + metric_id * 21.25 + m * 113.0 END AS value
            FROM keys
        )
        SELECT period, company_id, metric_id, {', '.join(expressions)}, 0, source_row
        FROM values_by_key ORDER BY period, company_id, metric_id
    """)


def write_workbook(path, month, first, stop, revision=False):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("指标明细")
    sheet.append(HEADERS)
    year, calendar_month = START_YEAR + month // 12, month % 12 + 1
    for offset in range(first, stop):
        company, metric = offset // METRICS + 1, offset % METRICS + 1
        is_ratio = metric % 5 == 0
        value = (metric + company % 30 + month) / 250 if is_ratio else company * 137 + metric * 21.25 + month * 113
        if revision and offset == 0:
            value += 17
        cumulative = None if is_ratio else value * calendar_month
        values = (value, cumulative, cumulative * 0.91 if cumulative is not None else None,
                  value * 0.91, value * 0.97, 0.098901, 0.030928, value * 1.05,
                  cumulative * 1.05 if cumulative is not None else None, 0.952381)
        sheet.append((f"{year}-{calendar_month:02}", f"公司{company:03}", f"指标{metric:03}",
                      *(None if number is None else round(number, 6) for number in values)))
    workbook.save(path)


def append_stage(connection, rows):
    parameters = [list(column) for column in zip(*rows)]
    columns = ", ".join(f"unnest(?::{kind}[])" for kind in COLUMN_TYPES)
    connection.execute(f"INSERT INTO stage SELECT {columns}", parameters)


def import_excel(connection, path):
    started = perf_counter()
    with path.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
    previous = connection.execute("SELECT row_count FROM imports WHERE digest = ?", [digest]).fetchone()
    if previous:
        return {"rows": previous[0], "duplicate": True, "seconds": round(perf_counter() - started, 3)}
    companies = dict(connection.execute("SELECT name, id FROM companies").fetchall())
    metrics = dict(connection.execute("SELECT name, id FROM metrics").fetchall())
    connection.execute("BEGIN TRANSACTION")
    try:
        connection.execute(f"""
            CREATE TEMP TABLE stage AS
            SELECT {KEY_SQL}, {SCOPE_SQL}, source_row FROM metric_facts WHERE false
        """)
        workbook = load_workbook(path, read_only=True, data_only=True)
        count = 0
        try:
            source = workbook["指标明细"].values
            if next(source, ()) != HEADERS:
                raise ValueError("Invalid workbook header")
            batch = []
            for row_number, (period_text, company, metric, *values) in enumerate(source, start=2):
                period = date.fromisoformat(f"{period_text}-01")
                if period.strftime("%Y-%m") != period_text:
                    raise ValueError(f"Invalid period in row {row_number}")
                decimals = tuple(None if value is None else Decimal(str(value)) for value in values)
                batch.append((period, companies[company], metrics[metric], *decimals, row_number))
                count += 1
                if len(batch) == 2_000:
                    append_stage(connection, batch)
                    batch.clear()
            if batch:
                append_stage(connection, batch)
        finally:
            workbook.close()
        if not count or connection.execute(f"SELECT 1 FROM stage GROUP BY {KEY_SQL} HAVING count(*) > 1 LIMIT 1").fetchone():
            raise ValueError("Workbook is empty or contains a duplicate business key")
        parsed_at = perf_counter()
        import_id = connection.execute("SELECT max(id) + 1 FROM imports").fetchone()[0]
        connection.execute("INSERT INTO imports (id, digest, filename, row_count) VALUES (?, ?, ?, ?)",
                           [import_id, digest, path.name, count])
        # Replace complete rows for the supplied keys, including explicitly blank scopes.
        match = " AND ".join(f"target.{key} = source.{key}" for key in KEY)
        connection.execute(f"DELETE FROM metric_facts AS target USING stage AS source WHERE {match}")
        connection.execute(f"""
            INSERT INTO metric_facts SELECT {KEY_SQL}, {SCOPE_SQL}, ?, source_row
            FROM stage ORDER BY {KEY_SQL}
        """, [import_id])
        connection.execute("DROP TABLE stage")
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finished = perf_counter()
    return {"rows": count, "duplicate": False, "read_and_stage_seconds": round(parsed_at - started, 3),
            "apply_seconds": round(finished - parsed_at, 3), "seconds": round(finished - started, 3)}


def benchmark_queries(connection):
    queries = (
        ("company_metric_trend", """
            SELECT period, month_value, ytd_value, yoy_growth FROM metric_facts
            WHERE company_id = 1 AND metric_id = 1 ORDER BY period
        """, 36),
        ("monthly_company_comparison", """
            SELECT c.name, f.month_value, f.yoy_growth FROM metric_facts f JOIN companies c ON c.id = f.company_id
            WHERE period = DATE '2025-12-01' AND metric_id = 1 ORDER BY month_value DESC
        """, 278),
        ("company_monthly_report", f"""
            SELECT m.name, m.unit, {SCOPE_SQL} FROM metric_facts f JOIN metrics m ON m.id = f.metric_id
            WHERE period = DATE '2025-12-01' AND company_id = 1 ORDER BY f.metric_id
        """, 150),
        ("three_year_monthly_aggregation", """
            SELECT period, sum(month_value), sum(ytd_value) FROM metric_facts
            WHERE metric_id = 1 GROUP BY period ORDER BY period
        """, 36),
        ("monthly_detail_page", f"""
            SELECT c.name, m.name, {SCOPE_SQL} FROM metric_facts f
            JOIN companies c ON c.id = f.company_id JOIN metrics m ON m.id = f.metric_id
            WHERE period = DATE '2025-12-01' ORDER BY f.company_id, f.metric_id LIMIT 50 OFFSET 5000
        """, 50),
    )
    for name, sql, expected in queries:
        timings = []
        for _ in range(21):
            started = perf_counter()
            result = connection.execute(sql).fetchall()
            timings.append((perf_counter() - started) * 1000)
            assert len(result) == expected, (name, len(result), expected)
        warm = timings[1:]
        print_record(name, {"rows": expected, "first_ms": round(timings[0], 2),
                            "p50_ms": round(statistics.median(warm), 2),
                            "p95_ms": round(sorted(warm)[math.ceil(len(warm) * 0.95) - 1], 2)})


def print_record(stage, values):
    print(json.dumps({"stage": stage, **values}), flush=True)


def run(folder):
    path = folder / "metrics.duckdb"
    print_record("environment", {"duckdb": duckdb.__version__, "companies": COMPANIES,
                                 "metrics": METRICS, "scopes": len(SCOPES)})
    with duckdb.connect(str(path)) as connection:
        prepare(connection)
        seed_history(connection)
        expected_history = ROWS_PER_YEAR * YEARS - sum(rows_in_period(m) for m in range(PERIODS - 2, PERIODS))
        connection.execute("UPDATE imports SET row_count = ? WHERE id = 0", [expected_history])
        assert connection.execute("SELECT count(*) FROM metric_facts").fetchone()[0] == expected_history
        print_record("seed_history", {"rows": expected_history})
        first_month, last_month = PERIODS - 2, PERIODS - 1
        split_at = rows_in_period(last_month) // 2
        for label, month, first, stop, revision in (
            ("xlsx_full_month", first_month, 0, rows_in_period(first_month), False),
            ("xlsx_half_month_1", last_month, 0, split_at, False),
            ("xlsx_half_month_2", last_month, split_at, rows_in_period(last_month), False),
            ("xlsx_revised_month", first_month, 0, rows_in_period(first_month), True),
        ):
            workbook = folder / f"{label}.xlsx"
            write_workbook(workbook, month, first, stop, revision)
            imported = import_excel(connection, workbook)
            assert imported["rows"] == stop - first and not imported["duplicate"]
            print_record(label, {**imported, "file_mib": round(workbook.stat().st_size / 2**20, 2)})
        duplicate = import_excel(connection, workbook)
        assert duplicate["duplicate"]
        print_record("exact_file_retry", duplicate)

    start_open = perf_counter()
    with duckdb.connect(str(path), read_only=True) as connection:
        open_ms = round((perf_counter() - start_open) * 1000, 2)
        years = connection.execute("SELECT year(period), count(*) FROM metric_facts GROUP BY 1 ORDER BY 1").fetchall()
        assert years == [(year, ROWS_PER_YEAR) for year in range(START_YEAR, START_YEAR + YEARS)]
        value, source, filename = connection.execute("""
            SELECT month_value, source_row, filename FROM metric_facts JOIN imports ON imports.id = import_id
            WHERE period = DATE '2025-11-01' AND company_id = 1 AND metric_id = 1
        """).fetchone()
        assert value == Decimal("4017.25") and source == 2 and filename == "xlsx_revised_month.xlsx"
        printed_scopes = connection.execute("SELECT count(*) FROM metric_facts WHERE ytd_value IS NULL").fetchone()[0]
        assert printed_scopes > 0
        print_record("verified_storage", {"rows_by_year": years, "null_ytd_rows": printed_scopes,
                                           "open_ms": open_ms, "file_mib": round(path.stat().st_size / 2**20, 2)})
        benchmark_queries(connection)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="fslite-metrics-") as directory:
        run(Path(directory))
