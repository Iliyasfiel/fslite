import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

import bi


class SalesImportTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.inbox = Path(directory)
        self.enterContext(patch.object(bi, "INBOX", self.inbox))
        self.database = Path(directory) / "test.duckdb"

    def test_sample_can_be_reopened_filtered_and_retried(self):
        bi.create_sample()
        with bi.connect(self.database) as connection:
            imported = bi.import_workbook(connection, bi.SAMPLE)
            self.assertEqual(imported["rows"], 54)
            self.assertFalse(imported["duplicate"])

        with bi.connect(self.database) as connection:
            self.assertTrue(bi.import_workbook(connection, bi.SAMPLE)["duplicate"])
            full = bi.query_dashboard(connection, page=2)
            self.assertEqual((full["count"], full["total"], full["page"]), (54, "23895.00", 2))
            self.assertEqual(len(full["months"]), 6)
            self.assertEqual(len(full["rows"]), 20)
            east = bi.query_dashboard(connection, region="华东")
            self.assertEqual((east["count"], east["total"]), (18, "7407.00"))
            january = bi.query_dashboard(connection, "2026-01-01", "2026-01-31", category="电子产品")
            self.assertEqual(january["count"], 3)

    def test_invalid_row_rolls_back_rows_written_earlier_in_batch(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "销售明细"
        sheet.append(bi.HEADERS)
        for _ in range(1000):
            sheet.append((date(2026, 1, 1), "华东", "家居", 123.45))
        sheet.append((date(2026, 1, 1), "华东", "家居", 123.456))
        workbook.save(self.inbox / "invalid.xlsx")

        with bi.connect(self.database) as connection:
            with self.assertRaisesRegex(ValueError, "第 1002 行"):
                bi.import_workbook(connection, "invalid.xlsx")
            summary = bi.query_dashboard(connection)
            self.assertEqual(summary["count"], 0)
            self.assertIsNone(summary["latest"])


if __name__ == "__main__":
    unittest.main()
