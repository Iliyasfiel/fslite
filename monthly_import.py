"""Upload, validate and apply Excel batches to the monthly BI fact table."""

import base64
import binascii
import json
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import file_digest
from io import BytesIO
from time import time
from uuid import UUID, uuid4
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

import monthly_bi as store


CHUNK_SIZE = 384 * 1024
MAX_FILE = 32 * 1024**2
MAX_ROWS = 600_000
EXPIRY = 24 * 60 * 60
MODES = {"append", "skip", "replace"}
NUMBER = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,3})?\Z")
KEY_SQL = ", ".join(store.KEY)
VALUE_SQL = ", ".join(store.SLOTS)
MATCH = " AND ".join(f"f.{key} = s.{key}" for key in store.KEY)


def paths(token):
    try:
        token = UUID(token).hex
    except (TypeError, ValueError, AttributeError):
        raise ValueError("无效的导入编号") from None
    folder = store.DATA_DIR / "uploads"
    return folder / f"{token}.xlsx", folder / f"{token}.json"


def upload_info(token):
    path, metadata = paths(token)
    if not path.is_file() or not metadata.is_file():
        raise ValueError("上传已过期，请重新选择工作簿")
    return path, metadata, json.loads(metadata.read_text(encoding="utf-8"))


def remove_upload(*files):
    for path in files:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logging.warning("Could not remove temporary upload %s", path.name)


def cleanup(connection, folder):
    expired = datetime.now() - timedelta(seconds=EXPIRY)
    with store.transaction(connection):
        connection.execute("DELETE FROM staged_rows WHERE token IN (SELECT token FROM previews WHERE created_at < ?)", [expired])
        connection.execute("DELETE FROM previews WHERE created_at < ?", [expired])
    for path in folder.iterdir():
        if path.suffix in (".xlsx", ".json") and time() - path.stat().st_mtime > EXPIRY:
            remove_upload(path)


def begin_upload(filename: str, size: int) -> dict:
    """开始一次本机 Excel 上传，返回临时编号及每块大小。"""
    filename = store.clean_text(filename, "文件名", 240)
    if any(char in filename for char in ("/", "\\", "\x00")) or not filename.lower().endswith(".xlsx"):
        raise ValueError("请选择 .xlsx 工作簿")
    if not 0 < size <= MAX_FILE:
        raise ValueError("单个 .xlsx 文件须在 32 MiB 以内")
    token = str(uuid4())
    path, metadata = paths(token)
    with store.connect() as connection:
        path.parent.mkdir(exist_ok=True)
        cleanup(connection, path.parent)
        path.touch(exist_ok=False)
        metadata.write_text(json.dumps({"filename": filename, "size": size}, ensure_ascii=False), encoding="utf-8")
    return {"token": token, "chunkSize": CHUNK_SIZE}


def upload_chunk(token: str, offset: int, content: str) -> dict:
    """按偏移追加一块 Excel 字节，允许同一块安全重试。"""
    if len(content) > ((CHUNK_SIZE + 2) // 3) * 4:
        raise ValueError("上传分块过大")
    try:
        chunk = base64.b64decode(content, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError("上传分块损坏") from None
    with store.LOCK:
        path, metadata, info = upload_info(token)
        if not 0 <= offset < info["size"] or not 0 < len(chunk) <= CHUNK_SIZE or offset + len(chunk) > info["size"]:
            raise ValueError("无效的上传分块范围")
        received = path.stat().st_size
        with path.open("r+b") as stream:
            stream.seek(offset)
            if offset == received:
                stream.write(chunk)
            elif offset > received or stream.read(len(chunk)) != chunk:
                raise ValueError("上传分块顺序或内容不一致，请重新上传")
        metadata.touch()
    return {"received": max(received, offset + len(chunk))}


def workbook_template() -> dict:
    """生成当前配置的空白 Excel 模板。"""
    config = store.get_config()["config"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = config["sheet"]
    sheet.append([config["headers"][key] for key in store.KEY] + [scope["name"] for scope in config["scopes"]])
    for cell in sheet[1]:
        cell.data_type = "s"
    sheet.freeze_panes = "D2"
    with BytesIO() as output:
        workbook.save(output)
        return {"name": "集团月度指标导入模板.xlsx", "content": base64.b64encode(output.getvalue()).decode("ascii")}


def parse_value(cell, percent):
    raw = cell.value if cell else None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if type(raw) is bool or getattr(cell, "data_type", None) == "e":
        raise ValueError("数值单元格含布尔值或 Excel 错误")
    if not isinstance(raw, (int, float, str, Decimal)):
        raise ValueError("须为数值或空白")
    value = str(raw).strip().replace("％", "%")
    suffix = value.endswith("%")
    excel_percent = isinstance(raw, (float, int)) and "%" in getattr(cell, "number_format", "")
    if (suffix or excel_percent) and not percent:
        raise ValueError("该口径应填写数值，百分比请核对指标或口径格式")
    value = value[:-1].strip() if suffix else value
    if value.startswith("(") and value.endswith(")"):
        value = "-" + value[1:-1]
    if len(value) > 96 or not NUMBER.fullmatch(value):
        raise ValueError("须为有效数值")
    try:
        amount = Decimal(value.replace(",", ""))
        if suffix:
            amount /= 100
        if abs(amount) >= Decimal("1e16"):
            raise ValueError("数值超出可存范围")
        amount = amount.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
        if abs(amount) >= Decimal("1e16"):
            raise ValueError("数值超出可存范围")
        return amount
    except InvalidOperation:
        raise ValueError("数值超出可存范围") from None


def check_archive(path):
    with ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > 1000 or sum(member.file_size for member in members) > 512 * 1024**2:
            raise ValueError("工作簿展开后过大，请拆分再导入")


def append_rows(connection, token, rows):
    columns = [list(column) for column in zip(*rows)]
    casts = ("DATE", "VARCHAR", "VARCHAR", *[store.VALUE_TYPE] * len(store.SLOTS), "INTEGER")
    selectors = ", ".join(f"unnest(?::{kind}[])" for kind in casts)
    connection.execute(f"INSERT INTO staged_rows SELECT ?, {selectors}", [token, *columns])


def read_excel(connection, token, path, config):
    try:
        check_archive(path)
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    except (BadZipFile, InvalidFileException, KeyError, OSError):
        raise ValueError("无法读取工作簿，请确认文件是有效的 .xlsx") from None
    try:
        if config["sheet"] not in workbook.sheetnames:
            raise ValueError(f"未找到工作表「{config['sheet']}」")
        sheet = workbook[config["sheet"]]
        sheet.reset_dimensions()
        source = iter(sheet.rows)
        headings = [cell.value.strip() if isinstance(cell.value, str) else cell.value for cell in next(source, ())]
        named = [value for value in headings if value not in (None, "")]
        required = [config["headers"][key] for key in store.KEY] + [scope["name"] for scope in config["scopes"]]
        store.unique(named, "工作表表头")
        missing, extra = [name for name in required if name not in named], [str(name) for name in named if name not in required]
        if missing or extra:
            raise ValueError("表头与配置不符。缺少「" + ("、".join(missing) or "无") + "」，未配置「" + ("、".join(extra) or "无") + "」")
        indexes = {name: headings.index(name) for name in required}
        occupied = set(indexes.values())
        companies = {item["name"]: item for item in config["companies"]}
        metrics = {item["name"]: item for item in config["metrics"]}
        batch, errors, count = [], [], 0
        for line, cells in enumerate(source, start=2):
            if line > MAX_ROWS + 1:
                raise ValueError(f"单次最多处理 {MAX_ROWS:,} 个 Excel 数据行，请拆分文件")
            if all(cell.value is None or (isinstance(cell.value, str) and not cell.value.strip()) for cell in cells):
                continue
            try:
                batch.append(parse_row(cells, line, config, indexes, occupied, companies, metrics))
                count += 1
            except ValueError as error:
                errors.append(f"第 {line} 行：{error}")
                if len(errors) >= 10:
                    break
            if len(batch) == 2000:
                append_rows(connection, token, batch)
                batch.clear()
        if errors:
            raise ValueError("；".join(errors))
        if not count:
            raise ValueError("没有可导入的数据行")
        if batch:
            append_rows(connection, token, batch)
        return count
    finally:
        workbook.close()


def parse_row(cells, line, config, indexes, occupied, companies, metrics):
    def at(name):
        index = indexes[name]
        return cells[index] if index < len(cells) else None

    def dimension(key):
        cell = at(config["headers"][key])
        return cell.value if cell else None

    if any(index not in occupied and cell.value not in (None, "") for index, cell in enumerate(cells)):
        raise ValueError("无表头的列含有数据")
    period = store.parse_month(dimension("period"))
    company_name = store.clean_text(dimension("company"), "公司")
    metric_name = store.clean_text(dimension("metric"), "指标名称")
    company, metric = companies.get(company_name), metrics.get(metric_name)
    if not company or not metric:
        raise ValueError(f"公司「{company_name}」或指标「{metric_name}」不在当前配置里")
    values = [None] * len(store.SLOTS)
    for scope in config["scopes"]:
        try:
            values[scope["slot"] - 1] = parse_value(at(scope["name"]), scope["format"] == "percent" or metric["format"] == "percent")
        except ValueError as error:
            raise ValueError(f"{scope['name']}：{error}") from None
    if all(value is None for value in values):
        raise ValueError("至少需要填写一个口径数值")
    return (period, company["id"], metric["id"], *values, line)


def preview_import(token: str) -> dict:
    """校验上传并统计重复业务键，供导入前选择处理方式。"""
    with store.connect() as connection:
        path, metadata, info = upload_info(token)
        if path.stat().st_size != info["size"]:
            raise ValueError("Excel 尚未上传完整")
        metadata.touch()
        with path.open("rb") as source:
            digest = file_digest(source, "sha256").hexdigest()
        revision, config = store.state(connection)
        with store.transaction(connection):
            connection.execute("DELETE FROM staged_rows WHERE token = ?", [token])
            connection.execute("DELETE FROM previews WHERE token = ?", [token])
            count = read_excel(connection, token, path, config)
            unique, existing = connection.execute(f"""
                SELECT count(*), count(f.period)
                FROM (SELECT DISTINCT {KEY_SQL} FROM staged_rows WHERE token = ?) s
                LEFT JOIN metric_facts f ON {MATCH}
            """, [token]).fetchone()
            examples = connection.execute(f"""
                SELECT strftime(s.period, '%Y-%m'), s.company, s.metric, s.copies, f.period IS NOT NULL
                FROM (SELECT {KEY_SQL}, count(*) copies FROM staged_rows WHERE token = ? GROUP BY {KEY_SQL}) s
                LEFT JOIN metric_facts f ON {MATCH} WHERE s.copies > 1 OR f.period IS NOT NULL
                ORDER BY s.period, s.company, s.metric LIMIT 8
            """, [token]).fetchall()
            result = {"rows": count, "newRows": unique - existing, "existing": existing,
                      "withinFile": count - unique, "needsConfirmation": bool(existing or count != unique), "examples": examples}
            connection.execute("INSERT INTO previews (token, revision, filename, digest, result) VALUES (?, ?, ?, ?, ?)",
                               [token, revision, info["filename"], digest, json.dumps(result)])
    return result


def apply_import(token: str, mode: str) -> dict:
    """在同一事务内增量写入，或按已确认方式处理重复。"""
    if mode not in MODES:
        raise ValueError("未知的重复处理方式")
    path, metadata = paths(token)
    with store.connect() as connection, store.transaction(connection):
        previous = connection.execute("SELECT id, added, replaced, skipped FROM import_batches WHERE token = ?", [token]).fetchone()
        if previous:
            return dict(zip(("batchId", "added", "replaced", "skipped"), previous))
        preview = connection.execute("SELECT revision, filename, digest, result FROM previews WHERE token = ?", [token]).fetchone()
        if not preview:
            raise ValueError("尚未完成预检或预检已过期，请重新上传")
        revision, filename, digest, report = preview
        if revision != store.state(connection)[0]:
            raise ValueError("预检后配置或数据已变化，请重新预检")
        report = json.loads(report)
        if mode == "append" and report["needsConfirmation"]:
            raise ValueError("发现重复记录，请确认跳过或覆盖")
        added = report["newRows"]
        replaced = report["existing"] if mode == "replace" else 0
        skipped = report["rows"] - added - replaced
        batch_id = connection.execute("""
            INSERT INTO import_batches (token, filename, digest, mode, source_rows, added, replaced, skipped)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
        """, [token, filename, digest, mode, report["rows"], added, replaced, skipped]).fetchone()[0]
        order = "DESC" if mode == "replace" else "ASC"
        connection.execute(f"""
            CREATE TEMP TABLE chosen AS SELECT {KEY_SQL}, {VALUE_SQL}, source_row FROM staged_rows WHERE token = ?
            QUALIFY row_number() OVER (PARTITION BY {KEY_SQL} ORDER BY source_row {order}) = 1
        """, [token])
        if mode == "replace":
            connection.execute(f"DELETE FROM metric_facts f USING chosen s WHERE {MATCH}")
        selects = ", ".join(f"s.{column}" for column in (*store.KEY, *store.SLOTS))
        connection.execute(f"""
            INSERT INTO metric_facts SELECT {selects}, ?, s.source_row FROM chosen s
            WHERE NOT EXISTS (SELECT 1 FROM metric_facts f WHERE {MATCH}) ORDER BY s.period, s.company, s.metric
        """, [batch_id])
        connection.execute("DELETE FROM staged_rows WHERE token = ?", [token])
        connection.execute("DELETE FROM previews WHERE token = ?", [token])
        if added or replaced:
            connection.execute("UPDATE settings SET version = version + 1")
    with store.LOCK:
        remove_upload(path, metadata)
    return {"batchId": batch_id, "added": added, "replaced": replaced, "skipped": skipped}


def cancel_import(token: str) -> dict:
    """清理未提交的上传和暂存数据。"""
    path, metadata = paths(token)
    with store.connect() as connection, store.transaction(connection):
        connection.execute("DELETE FROM staged_rows WHERE token = ?", [token])
        connection.execute("DELETE FROM previews WHERE token = ?", [token])
        remove_upload(path, metadata)
    return {"cancelled": True}
