from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import duckdb
from openpyxl import Workbook, load_workbook


ROOT = Path(__file__).resolve().parent
INBOX = ROOT / "imports"
DATABASE = ROOT / "data" / "sales.duckdb"
HEADERS = ("日期", "区域", "品类", "销售额")
SAMPLE = "sales-demo.xlsx"


def create_sample():
    INBOX.mkdir(exist_ok=True)
    path = INBOX / SAMPLE
    if path.exists():
        return path

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "销售明细"
    sheet.append(HEADERS)
    for month in range(1, 7):
        for region_index, region in enumerate(("华东", "华南", "华北")):
            for category_index, category in enumerate(("办公用品", "电子产品", "家居")):
                amount = 230 + month * 27 + region_index * 31 + category_index * 87
                sheet.append((date(2026, month, 5 + category_index * 8), region, category, amount))
    workbook.save(path)
    return path


def connect(database=DATABASE):
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(str(database))
    connection.execute("""
        CREATE TABLE IF NOT EXISTS imports (
            digest VARCHAR PRIMARY KEY, filename VARCHAR NOT NULL,
            row_count INTEGER NOT NULL, imported_at TIMESTAMP DEFAULT current_timestamp
        );
        CREATE TABLE IF NOT EXISTS sales (
            digest VARCHAR NOT NULL, row_number INTEGER NOT NULL, sold_on DATE NOT NULL,
            region VARCHAR NOT NULL, category VARCHAR NOT NULL, amount DECIMAL(18, 2) NOT NULL
        );
    """)
    return connection


def parse_row(row, row_number):
    if any(value is not None for value in row[len(HEADERS):]):
        raise ValueError(f"第 {row_number} 行包含模板之外的数据")
    sold_on, region, category, amount = (row + (None,) * len(HEADERS))[:len(HEADERS)]
    try:
        if isinstance(sold_on, datetime):
            sold_on = sold_on.date()
        if isinstance(sold_on, str):
            sold_on = date.fromisoformat(sold_on.strip())
        if not isinstance(sold_on, date):
            raise ValueError
    except ValueError:
        raise ValueError(f"第 {row_number} 行的日期应为 Excel 日期或 YYYY-MM-DD") from None

    if any(not isinstance(value, str) or not value.strip() or len(value.strip()) > 100
           for value in (region, category)):
        raise ValueError(f"第 {row_number} 行的区域和品类须为 1–100 字符的文本")
    try:
        amount = Decimal(str(amount))
        if not amount.is_finite() or abs(amount) >= Decimal("1e16") or amount != round(amount, 2):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError(f"第 {row_number} 行的销售额应为有效数字，最多两位小数") from None
    return row_number, sold_on, region.strip(), category.strip(), amount


def import_workbook(connection, filename):
    if Path(filename).name != filename or "/" in filename or "\\" in filename:
        raise ValueError("请选择导入目录中的文件名")
    path = (INBOX / filename).resolve()
    if path.parent != INBOX.resolve() or path.suffix.lower() != ".xlsx" or not path.is_file():
        raise ValueError("导入目录中没有这个 .xlsx 文件")

    contents = path.read_bytes()
    digest = sha256(contents).hexdigest()
    previous = connection.execute("SELECT row_count FROM imports WHERE digest = ?", [digest]).fetchone()
    if previous:
        return {"filename": filename, "rows": previous[0], "duplicate": True}

    workbook = load_workbook(BytesIO(contents), read_only=True, data_only=True)
    try:
        if "销售明细" not in workbook.sheetnames:
            raise ValueError("工作簿缺少「销售明细」工作表")
        sheet = workbook["销售明细"]
        source = sheet.values
        header = next(source, ())
        if header[:len(HEADERS)] != HEADERS or any(value is not None for value in header[len(HEADERS):]):
            raise ValueError("首行应依次为 日期、区域、品类、销售额")

        connection.execute("BEGIN TRANSACTION")
        try:
            count = 0
            batch = []
            for row_number, row in enumerate(source, start=2):
                if all(value is None for value in row):
                    continue
                batch.append(parse_row(row, row_number))
                if len(batch) == 1000:
                    insert_rows(connection, digest, batch)
                    count += len(batch)
                    batch.clear()
            insert_rows(connection, digest, batch)
            count += len(batch)
            if count == 0:
                raise ValueError("工作表没有可导入的明细")
            connection.execute("INSERT INTO imports (digest, filename, row_count) VALUES (?, ?, ?)",
                               [digest, filename, count])
            connection.execute("COMMIT")
        except Exception:
            connection.execute("ROLLBACK")
            raise
    finally:
        workbook.close()
    return {"filename": filename, "rows": count, "duplicate": False}


def insert_rows(connection, digest, rows):
    if rows:
        columns = [list(column) for column in zip(*rows)]
        connection.execute("""
            INSERT INTO sales
            SELECT ?, unnest(?::INTEGER[]), unnest(?::DATE[]), unnest(?::VARCHAR[]),
                   unnest(?::VARCHAR[]), unnest(?::DECIMAL(18, 2)[])
        """, [digest, *columns])


def query_dashboard(connection, start="", end="", region="", category="", page=1):
    conditions = []
    parameters = []
    if start and end and date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError("开始日期不能晚于结束日期")
    for field, operator, value in (
        ("sold_on", ">=", date.fromisoformat(start) if start else None),
        ("sold_on", "<=", date.fromisoformat(end) if end else None),
        ("region", "=", region), ("category", "=", category),
    ):
        if value:
            conditions.append(f"{field} {operator} ?")
            parameters.append(value)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    count, total = connection.execute(
        f"SELECT count(*), coalesce(sum(amount), 0) FROM sales{where}", parameters
    ).fetchone()
    months = connection.execute(f"""
        SELECT strftime(sold_on, '%Y-%m') AS month, sum(amount)
        FROM sales{where} GROUP BY month ORDER BY month
    """, parameters).fetchall()
    categories = connection.execute(f"""
        SELECT category, sum(amount) AS total FROM sales{where}
        GROUP BY category ORDER BY total DESC, category LIMIT 8
    """, parameters).fetchall()
    page_size = 20
    pages = max(1, (count + page_size - 1) // page_size)
    page = min(max(1, page), pages)
    rows = connection.execute(f"""
        SELECT sold_on, region, category, amount FROM sales{where}
        ORDER BY sold_on DESC, digest, row_number LIMIT ? OFFSET ?
    """, [*parameters, page_size, (page - 1) * page_size]).fetchall()
    latest = connection.execute("""
        SELECT filename, row_count FROM imports ORDER BY imported_at DESC, digest LIMIT 1
    """).fetchone()
    return {
        "count": count, "total": str(total), "page": page, "pages": pages,
        "months": [[label, str(value)] for label, value in months],
        "categories": [[label, str(value)] for label, value in categories],
        "rows": [[day.isoformat(), area, kind, str(amount)] for day, area, kind, amount in rows],
        "regions": [row[0] for row in connection.execute("SELECT DISTINCT region FROM sales ORDER BY region").fetchall()],
        "category_options": [row[0] for row in connection.execute("SELECT DISTINCT category FROM sales ORDER BY category").fetchall()],
        "latest": list(latest) if latest else None,
    }


if __name__ == "__main__":
    print(create_sample())
