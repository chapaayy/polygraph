"""Round-trip the generated synthetic workbook, never the private source."""
from collections import Counter
from datetime import time
from pathlib import Path
import tempfile
import unittest
from openpyxl import load_workbook
from fixtures.generate_example import HEADERS, generate


class SyntheticFixtureTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'synthetic.xlsx'
            generate(path)
            wb = load_workbook(path, read_only=True)
            try:
                rows = list(wb.active.values)
            finally:
                wb.close()
            self.assertEqual(list(rows.pop(0)), HEADERS)
            self.assertEqual(len(rows), 33)
            self.assertEqual(len({r[1] for r in rows}), 32)
            self.assertEqual(len({r[17] for r in rows}), 21)
            self.assertEqual(len({r[13] for r in rows}), 10)
            self.assertEqual(len(set(rows)), 33)
            self.assertTrue(all(isinstance(r[1], str) and len(r[1]) == 9 and r[1].startswith('0') for r in rows))
            duplicate = [r for r in rows if r[1] == '000900032']
            self.assertEqual(len(duplicate), 2)
            self.assertEqual(len({r[13] for r in duplicate}), 2)
            self.assertEqual(len({r[0] for r in duplicate}), 1)
            self.assertEqual(Counter(type(r[0]).__name__ for r in rows), {'float': 24, 'str': 6, 'datetime': 3})
            self.assertEqual(sum(r[11] == time(0) for r in rows), 20)
            self.assertTrue(all(r[2].startswith('Тестовый клиент') and r[17].startswith('TEST-') for r in rows))
        self.assertFalse(path.exists())
