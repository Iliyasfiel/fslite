import base64
import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

import monthly_bi as store
from monthly_import import apply_import, begin_upload, cancel_import, preview_import, upload_chunk, workbook_template


class MonthlyBITest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "DATA_DIR", folder))
        self.enterContext(patch.object(store, "DATABASE", folder / "test.duckdb"))
        store.initialize()

    def make_workbook(self, records, headers=None):
        config = store.get_config()["config"]
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = config["sheet"]
        columns = headers or [*config["headers"].values(), *(item["name"] for item in config["scopes"])]
        sheet.append(columns)
        for period, company, metric, values in records:
            dimensions = dict(zip(config["headers"].values(), (period, company, metric)))
            sheet.append([(dimensions | values).get(column) for column in columns])
        out = BytesIO()
        workbook.save(out)
        return out.getvalue()

    def upload(self, content):
        token = begin_upload("test.xlsx", len(content))["token"]
        for start in range(0, len(content), 1700):
            chunk = base64.b64encode(content[start:start + 1700]).decode("ascii")
            received = upload_chunk(token, start, chunk)
            self.assertEqual(upload_chunk(token, start, chunk), received)
        return token

    def import_records(self, rows):
        token = self.upload(self.make_workbook(rows))
        report = preview_import(token)
        self.assertFalse(report["needsConfirmation"])
        return apply_import(token, "append")

    def test_template_config_import_and_all_scopes_in_one_row(self):
        settings = store.get_config()
        config = settings["config"]
        config["headers"]["company"] = "法人主体"
        config["scopeLabel"] = "报告口径"
        config["companies"].append({"id": "new_company", "name": "公司C"})
        config["scopes"].append({"slot": 9, "name": "累计预算", "role": "", "format": "metric"})
        store.save_config(config, settings["revision"])
        downloaded = workbook_template()
        with BytesIO(base64.b64decode(downloaded["content"])) as stream:
            workbook = load_workbook(stream, read_only=True)
            self.assertIn("法人主体", next(workbook.active.values))
            workbook.close()
        self.import_records([
            ("2025-10", "公司C", "营业总收入", {"本年累计": 1000, "同比增长": "100%", "累计预算": "1,250"}),
            ("2025-12", "公司A", "资产负债率", {"本年累计": "20％", "单月值": 0.21}),
        ])
        data = store.query_rows(company="new_company", start="2025-10", end="2025-10", metric="revenue")
        self.assertEqual((data["page"], data["total"]), (1, 1))
        row = data["rows"][0]
        self.assertEqual(row[:3], ["2025-10", "new_company", "revenue"])
        self.assertEqual(len(row), 12)
        self.assertEqual((Decimal(row[3]), Decimal(row[5]), Decimal(row[-1])), (1000, 1, 1250))
        current = store.get_config()
        self.assertEqual(current["config"]["scopeLabel"], "报告口径")
        self.assertEqual(store.save_config(current["config"], current["revision"])["config"], current["config"])
        invalid = deepcopy(current["config"])
        invalid["metrics"][0]["unit"] = "元"
        with self.assertRaisesRegex(ValueError, "单位"):
            store.save_config(invalid, store.get_config()["revision"])
        invalid = deepcopy(current["config"])
        invalid["metrics"][0]["name"], invalid["metrics"][1]["name"] = invalid["metrics"][1]["name"], invalid["metrics"][0]["name"]
        with self.assertRaisesRegex(ValueError, "原编码与名称"):
            store.save_config(invalid, store.get_config()["revision"])
        invalid = deepcopy(current["config"])
        invalid["scopes"][0]["name"], invalid["scopes"][3]["name"] = invalid["scopes"][3]["name"], invalid["scopes"][0]["name"]
        with self.assertRaisesRegex(ValueError, "须保留列名"):
            store.save_config(invalid, store.get_config()["revision"])

    def test_duplicate_confirmation_skip_replace_and_idempotence(self):
        cell = ("2025-10", "公司A", "营业总收入")
        self.import_records([(*cell, {"本年累计": 100, "单月值": 10})])
        file = self.make_workbook([(*cell, {"本年累计": 200}), (*cell, {"本年累计": 300}),
                                   ("2025-11", "公司B", "利润总额", {"单月值": -6})])
        token = self.upload(file)
        report = preview_import(token)
        self.assertEqual((report["newRows"], report["existing"], report["withinFile"]), (1, 1, 1))
        with self.assertRaisesRegex(ValueError, "确认"):
            apply_import(token, "append")
        skipped = apply_import(token, "skip")
        self.assertEqual((skipped["added"], skipped["replaced"], skipped["skipped"]), (1, 0, 2))
        self.assertEqual(apply_import(token, "skip"), skipped)
        old = store.query_rows(metric="revenue")["rows"][0]
        self.assertEqual(Decimal(old[3]), 100)
        token = self.upload(file)
        preview_import(token)
        replaced = apply_import(token, "replace")
        self.assertEqual((replaced["added"], replaced["replaced"], replaced["skipped"]), (0, 2, 1))
        new = store.query_rows(metric="revenue")["rows"][0]
        self.assertEqual(Decimal(new[3]), 300)
        self.assertIsNone(new[6])

    def test_invalid_cancel_and_stale_preview_do_not_write(self):
        valid = ("2025-10", "公司A", "营业总收入", {"单月值": 1})
        invalid = ("2025-13", "公司A", "营业总收入", {"单月值": 1})
        failed = self.upload(self.make_workbook([valid, invalid]))
        with self.assertRaisesRegex(ValueError, "第 3 行"):
            preview_import(failed)
        with self.assertRaisesRegex(ValueError, "预检"):
            apply_import(failed, "append")
        cancel_import(failed)
        stale = self.upload(self.make_workbook([valid]))
        preview_import(stale)
        settings = store.get_config()
        store.save_config(settings["config"], settings["revision"])
        with self.assertRaisesRegex(ValueError, "已变化"):
            apply_import(stale, "append")
        cancel_import(stale)
        self.assertEqual(store.get_config()["count"], 0)

    def test_yoy_precedence_mode_and_missing_periods(self):
        def revenue(period, **values):
            return (period, "公司A", "营业总收入", values)

        self.import_records([revenue("2024-10", 单月值=50, 本年累计=100),
                             revenue("2025-10", 单月值=75, 本年累计=180, 同比增长="90%", 上年同期=120),
                             revenue("2025-12", 单月值=15, 本年累计=190, 上年同月值=-10, 上年同期=0)])
        ytd = store.query_trends("company_a", "2025-10", "2025-12", ["revenue"], "ytd")
        monthly = store.query_trends("company_a", "2025-10", "2025-12", ["revenue"], "monthly")
        self.assertEqual(ytd["periods"], ["2025-10", "2025-11", "2025-12"])
        self.assertEqual(ytd["series"][0]["points"][0], ["180.00000000", "0.90000000", "reported"])
        self.assertEqual(monthly["series"][0]["points"], [["75.00000000", "0.5", "computed"],
                         [None, None, None], ["15.00000000", None, None]])
        with self.assertRaisesRegex(ValueError, "1–5"):
            store.query_trends("company_a", "2025-10", "2025-12", ["revenue"] * 6, "monthly")


if __name__ == "__main__":
    unittest.main()
