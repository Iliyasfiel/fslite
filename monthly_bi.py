"""Persistent configuration, wide facts and read queries for the monthly BI app."""

import json
import re
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from threading import RLock

import duckdb


DATA_DIR = Path(__file__).resolve().parent / "data" / "monthly-bi"
DATABASE = DATA_DIR / "monthly.duckdb"
LOCK = RLock()
KEY = ("period", "company", "metric")
SLOTS = tuple(f"v{index}" for index in range(1, 11))
VALUE_TYPE = "DECIMAL(24,8)"
PAGE_SIZE = 50
ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
PERIOD = re.compile(r"\d{4}-\d{2}\Z", re.ASCII)
ROLE = {"", "ytd", "monthly", "prior_ytd", "prior_monthly", "yoy_ytd", "yoy_monthly"}


DEFAULT_CONFIG = {
    "sheet": "指标明细",
    "scopeLabel": "口径",
    "headers": {"period": "期数", "company": "公司", "metric": "指标名称"},
    "companies": [{"id": "company_a", "name": "公司A"}, {"id": "company_b", "name": "公司B"}],
    "metrics": [
        {"id": "revenue", "name": "营业总收入", "unit": "万元", "format": "number", "digits": 2},
        {"id": "profit", "name": "利润总额", "unit": "万元", "format": "number", "digits": 2},
        {"id": "debt_ratio", "name": "资产负债率", "unit": "%", "format": "percent", "digits": 2},
    ],
    "scopes": [
        {"slot": 1, "name": "本年累计", "role": "ytd", "format": "metric"},
        {"slot": 2, "name": "上年同期", "role": "prior_ytd", "format": "metric"},
        {"slot": 3, "name": "同比增长", "role": "yoy_ytd", "format": "percent"},
        {"slot": 4, "name": "单月值", "role": "monthly", "format": "metric"},
        {"slot": 5, "name": "上年同月值", "role": "prior_monthly", "format": "metric"},
        {"slot": 6, "name": "单月同比", "role": "yoy_monthly", "format": "percent"},
        {"slot": 7, "name": "上月值", "role": "", "format": "metric"},
        {"slot": 8, "name": "环比增长", "role": "", "format": "percent"},
    ],
}


def initialize():
    with LOCK:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(DATABASE)) as connection:
            values = ", ".join(f"{name} {VALUE_TYPE}" for name in SLOTS)
            connection.execute(f"""
                CREATE TABLE IF NOT EXISTS settings (
                    singleton BOOLEAN PRIMARY KEY CHECK (singleton), version BIGINT NOT NULL,
                    config JSON NOT NULL
                );
                CREATE SEQUENCE IF NOT EXISTS import_id START 1;
                CREATE TABLE IF NOT EXISTS import_batches (
                    id BIGINT PRIMARY KEY DEFAULT nextval('import_id'), token UUID UNIQUE NOT NULL,
                    filename VARCHAR NOT NULL, digest VARCHAR NOT NULL, mode VARCHAR NOT NULL,
                    source_rows BIGINT NOT NULL, added BIGINT NOT NULL, replaced BIGINT NOT NULL,
                    skipped BIGINT NOT NULL, imported_at TIMESTAMP NOT NULL DEFAULT current_timestamp
                );
                CREATE TABLE IF NOT EXISTS metric_facts (
                    period DATE NOT NULL, company VARCHAR NOT NULL, metric VARCHAR NOT NULL,
                    {values}, batch_id BIGINT NOT NULL, source_row INTEGER NOT NULL,
                    PRIMARY KEY (period, company, metric)
                );
                CREATE TABLE IF NOT EXISTS previews (
                    token UUID PRIMARY KEY, revision BIGINT NOT NULL, filename VARCHAR NOT NULL,
                    digest VARCHAR NOT NULL, result JSON NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT current_timestamp
                );
                CREATE TABLE IF NOT EXISTS staged_rows (
                    token UUID NOT NULL, period DATE NOT NULL, company VARCHAR NOT NULL,
                    metric VARCHAR NOT NULL, {values}, source_row INTEGER NOT NULL
                );
            """)
            connection.execute("INSERT INTO settings VALUES (true, 0, ?) ON CONFLICT DO NOTHING",
                               [json.dumps(DEFAULT_CONFIG, ensure_ascii=False)])


@contextmanager
def connect(read_only=False):
    with LOCK, duckdb.connect(str(DATABASE), read_only=read_only) as connection:
        yield connection


@contextmanager
def transaction(connection):
    connection.execute("BEGIN TRANSACTION")
    try:
        yield
        connection.execute("COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise


def state(connection):
    revision, config = connection.execute("SELECT version, config FROM settings").fetchone()
    parsed = json.loads(config)
    parsed.setdefault("scopeLabel", DEFAULT_CONFIG["scopeLabel"])
    return revision, parsed


def clean_text(value, label, maximum=100):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= maximum:
        raise ValueError(f"{label}须为 1–{maximum} 字的文本")
    return value.strip()


def unique(values, label):
    if len(set(values)) != len(values):
        raise ValueError(f"{label}不可重复")


def config_rows(config, key, maximum):
    entries = config.get(key)
    if not isinstance(entries, list) or not 0 < len(entries) <= maximum or not all(isinstance(item, dict) for item in entries):
        raise ValueError(f"{key} 须配置 1–{maximum} 项")
    return entries


def validate_config(config):
    headers = config.get("headers")
    if not isinstance(headers, dict):
        raise ValueError("请配置期数、公司和指标的 Excel 列名")
    parsed = {"sheet": clean_text(config.get("sheet"), "工作表名", 31),
              "scopeLabel": clean_text(config.get("scopeLabel"), "口径维度名", 40),
              "headers": {key: clean_text(headers.get(key), "Excel 列名") for key in KEY}}
    if any(char in parsed["sheet"] for char in "[]:*?/\\"):
        raise ValueError("工作表名含 Excel 不支持的字符")
    for key, cap in [("companies", 4000), ("metrics", 2000)]:
        entities = []
        for entry in config_rows(config, key, cap):
            identifier = clean_text(entry.get("id"), "编码", 64)
            if not ID.fullmatch(identifier):
                raise ValueError(f"编码 {identifier} 须以英文字母开头，可使用字母、数字、- 和 _")
            item = {"id": identifier, "name": clean_text(entry.get("name"), "名称")}
            if key == "metrics":
                fmt, digits = entry.get("format"), entry.get("digits")
                if fmt not in ("number", "percent") or type(digits) is not int or not 0 <= digits <= 8:
                    raise ValueError(f"指标 {item['name']} 的显示格式或小数位无效")
                unit = "%" if fmt == "percent" else clean_text(entry.get("unit"), "数值单位", 24)
                item.update(unit=unit, format=fmt, digits=digits)
            entities.append(item)
        for field in ("id", "name"):
            unique([entry[field] for entry in entities], f"{key} 的{field}")
        parsed[key] = entities
    scopes = []
    for entry in config_rows(config, "scopes", len(SLOTS)):
        slot, role, fmt = entry.get("slot"), entry.get("role"), entry.get("format")
        if type(slot) is not int or not 1 <= slot <= len(SLOTS) or role not in ROLE or fmt not in ("metric", "percent"):
            raise ValueError("口径序号、用途或数值格式无效")
        if role and (role.startswith("yoy_") != (fmt == "percent")):
            raise ValueError("同比用途须用百分比格式，累计、单月及同期用途须跟随指标格式")
        scopes.append({"slot": slot, "name": clean_text(entry.get("name"), "口径列名"), "role": role, "format": fmt})
    roles = [scope["role"] for scope in scopes if scope["role"]]
    unique(roles, "口径用途")
    unique([scope["slot"] for scope in scopes], "口径序号")
    unique([*parsed["headers"].values(), *(scope["name"] for scope in scopes)], "Excel 列名")
    if not {"ytd", "monthly"}.issubset(roles):
        raise ValueError("请分别为图表配置本年累计和单月值口径")
    parsed["scopes"] = scopes
    return parsed


def check_used_config(connection, old, new):
    for group, column in (("companies", "company"), ("metrics", "metric")):
        current = {entry["id"]: entry for entry in new[group]}
        fields = ("name", "format", "unit") if group == "metrics" else ("name",)
        changed = [entry["id"] for entry in old[group] if entry["id"] not in current or
                   any(entry[field] != current[entry["id"]][field] for field in fields)]
        if changed and connection.execute(f"SELECT 1 FROM metric_facts WHERE {column} IN (SELECT unnest(?)) LIMIT 1",
                                          [changed]).fetchone():
            raise ValueError("已入库的公司和指标须保留原编码与名称，指标单位和数值格式也须保留")
    current = {scope["slot"]: scope for scope in new["scopes"]}
    for scope in old["scopes"]:
        slot = scope["slot"]
        replacement = current.get(slot)
        if replacement and all(scope[key] == replacement[key] for key in ("name", "format", "role")):
            continue
        if connection.execute(f"SELECT 1 FROM metric_facts WHERE v{slot} IS NOT NULL LIMIT 1").fetchone():
            raise ValueError(f"口径「{scope['name']}」已有数值，须保留列名、用途和格式")


def get_config() -> dict:
    """读取当前模板、数据量及月份范围。"""
    with connect(read_only=True) as connection:
        revision, config = state(connection)
        total, start, end = connection.execute("SELECT count(*), min(period), max(period) FROM metric_facts").fetchone()
    return {"revision": revision, "config": config, "count": total,
            "minPeriod": month_label(start), "maxPeriod": month_label(end)}


def save_config(config: dict, revision: int) -> dict:
    """校验并保存 Excel 模板、公司、指标、口径和单位配置。"""
    config = validate_config(config)
    with connect() as connection, transaction(connection):
        version, previous = state(connection)
        if revision != version:
            raise ValueError("配置或数据已更新，请刷新后重试")
        check_used_config(connection, previous, config)
        connection.execute("UPDATE settings SET config = ?, version = version + 1", [json.dumps(config, ensure_ascii=False)])
    return {"revision": revision + 1, "config": config}


def parse_month(value):
    if isinstance(value, (date, datetime)):
        return date(value.year, value.month, 1)
    if not isinstance(value, str) or not PERIOD.fullmatch(value.strip()):
        raise ValueError("期数须为 YYYY-MM")
    return date.fromisoformat(value.strip() + "-01")


def month_label(value):
    return value.isoformat()[:7] if value else None


def date_range(start, end):
    first, last = (parse_month(value) if value else None for value in (start, end))
    if first and last and first > last:
        raise ValueError("起始期数不能晚于结束期数")
    return first, last


def json_number(value):
    return str(value) if isinstance(value, Decimal) else value


def query_rows(company: str = "", start: str = "", end: str = "", metric: str = "", page: int = 1) -> dict:
    """按公司、期数和指标查询；每行包含全部配置口径。"""
    first, last = date_range(start, end)
    terms, parameters = [], []
    for term, value in [("company = ?", company), ("metric = ?", metric), ("period >= ?", first), ("period <= ?", last)]:
        if value:
            terms.append(term)
            parameters.append(value)
    where = " WHERE " + " AND ".join(terms) if terms else ""
    with connect(read_only=True) as connection:
        revision, config = state(connection)
        columns = ", ".join(f"v{scope['slot']}" for scope in config["scopes"])
        total = connection.execute("SELECT count(*) FROM metric_facts" + where, parameters).fetchone()[0]
        page = max(1, min(page, (total + PAGE_SIZE - 1) // PAGE_SIZE))
        rows = connection.execute(f"""
            SELECT strftime(period, '%Y-%m'), company, metric, {columns}
            FROM metric_facts {where} ORDER BY period DESC, company, metric LIMIT ? OFFSET ?
        """, [*parameters, PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
    return {"revision": revision, "total": total, "page": page, "pageSize": PAGE_SIZE,
            "rows": [[json_number(value) for value in row] for row in rows]}


def query_trends(company: str, start: str, end: str, metrics: list[str], mode: str) -> dict:
    """返回同公司的最多五个指标的原值和同比月序列。"""
    first, last = date_range(start, end)
    if not first or not last or (last.year - first.year) * 12 + last.month - first.month >= 240 or first.year < 2:
        raise ValueError("请选择不超过 240 个月的有效区间")
    if not 1 <= len(metrics) <= 5 or len(set(metrics)) != len(metrics) or mode not in ("ytd", "monthly"):
        raise ValueError("请选择 1–5 个不同指标和有效的口径")
    with connect(read_only=True) as connection:
        revision, config = state(connection)
        if company not in {item["id"] for item in config["companies"]} or not set(metrics) <= {item["id"] for item in config["metrics"]}:
            raise ValueError("所选公司或指标不在当前模板里")
        roles = {scope["role"]: f"v{scope['slot']}" for scope in config["scopes"] if scope["role"]}
        absolute, previous, imported = (roles.get(role, "NULL") for role in (mode, "prior_" + mode, "yoy_" + mode))
        query = f"""
            SELECT period, metric, {absolute}, {previous}, {imported}
            FROM metric_facts WHERE company = ? AND metric IN (SELECT unnest(?)) AND period BETWEEN ? AND ?
        """
        rows = connection.execute(query, [company, metrics, first.replace(year=first.year - 1), last]).fetchall()
    facts = {(period, metric): (value, previous, imported) for period, metric, value, previous, imported in rows}
    periods = [date(year, month, 1) for index in range(first.year * 12 + first.month - 1, last.year * 12 + last.month)
               for year, zero_based in [divmod(index, 12)] for month in [zero_based + 1]]
    series = []
    for metric in metrics:
        points = []
        for period in periods:
            value, previous, imported = facts.get((period, metric), (None, None, None))
            historical, _, _ = facts.get((period.replace(year=period.year - 1), metric), (None, None, None))
            baseline = previous if previous is not None else historical
            derived = imported is None and value is not None and baseline is not None and baseline > 0
            yoy = (value - baseline) / baseline if derived else imported
            points.append([json_number(value), json_number(yoy), "computed" if derived else "reported" if imported is not None else None])
        series.append({"metric": metric, "points": points})
    return {"revision": revision, "periods": [month_label(period) for period in periods], "series": series}
