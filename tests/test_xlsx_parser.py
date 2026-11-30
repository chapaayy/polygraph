import io
import unittest
from datetime import date
from zipfile import ZipFile
from openpyxl import Workbook
from fixtures.generate_example import generate
from pathlib import Path
from tempfile import TemporaryDirectory
from backend.app.data.xlsx import parse,InvalidWorkbook,HEADERS
from backend.app.data.normalize import normalize,plan_proposal

def book(epoch=None):
    w=Workbook()
    if epoch is not None: w.epoch=epoch
    s=w.active
    s.append([None,*HEADERS,"Future"])
    s.append([1.12,"000123 ","client","manager","type",None,20,2,3,None,
              date(2026,12,14),None,None,"Print","Unknown",None,None,"TEST-1","=1+1"])
    b=io.BytesIO();w.save(b);b.seek(0);return b

def mutate(source,func):
    result=io.BytesIO()
    with ZipFile(source) as src, ZipFile(result,"w") as out:
        for i in src.infolist():
            value=src.read(i)
            value=func(i.filename,value)
            out.writestr(i.filename,value)
    result.seek(0)
    return result

class ParserTests(unittest.TestCase):
    def test_synthetic_real_workbook(self):
        with TemporaryDirectory() as d:
            p=Path(d)/"synthetic.xlsx";generate(p)
            with p.open("rb") as f: parsed=parse(f)
        self.assertEqual(len(parsed.rows),33)
        result=normalize(parsed,date(2026,11,30))
        self.assertEqual(result["errors"],[])
        self.assertEqual(len(result["mappings"]),33)
        self.assertEqual(len(result["products"]),32)
        self.assertEqual(len({x["order_key"] for x in result["mappings"]}),21)
        self.assertEqual(result["mappings"][-1]["product_key"],result["mappings"][-2]["product_key"])
        self.assertEqual(parsed.rows[0][2][1]["value"],"000900001")
        self.assertEqual(sum(v[0].get("value")=="дек" for _,_,v in parsed.rows),6)
        self.assertEqual(sum(v[11].get("value")=="00:00:00" for _,_,v in parsed.rows),20)

    def test_exact_lexeme_formula_unknown_and_date(self):
        b=mutate(book(),lambda n,v:v.replace(b"<v>1.12</v>",b"<v>1.1200000000000001</v>") if n.endswith("sheet1.xml") else v)
        p=parse(b);row=p.rows[0][2]
        self.assertEqual(row[0]["value"],"1.1200000000000001")
        self.assertEqual(row[1]["value"],"000123 ")
        self.assertEqual(row[10]["value"],"2026-12-14")
        self.assertEqual(row[10]["excel_serial"],"46370")
        self.assertEqual(row[-1]["expression"],"=1+1")
        self.assertIsNone(row[-1]["cached"])
        self.assertEqual(normalize(p,date(2026,11,30))["products"]["000123"]["plan"]["candidates"],["2026-12-01"])
        self.assertEqual(plan_proposal({"kind":"number","value":"3.1"},date(2026,12,31))["candidates"],["2026-10-03","2027-01-03"])
        self.assertEqual(plan_proposal({"kind":"text","value":"дек"},date(2026,11,30)),{"kind":"note","note":"дек"})

    def test_1904_calendar(self):
        from openpyxl.utils.datetime import CALENDAR_MAC_1904
        p=parse(book(CALENDAR_MAC_1904))
        self.assertEqual(p.schema["date_system"],"1904")
        self.assertEqual(p.rows[0][2][10]["value"],"2026-12-14")

    def test_malformed_and_external_and_dtd(self):
        with self.assertRaises(InvalidWorkbook): parse(io.BytesIO(b"not excel"))
        for func in (
            lambda n,v:v.replace(b"<workbook ",b"<!DOCTYPE workbook [<!ENTITY x 'test'>]><workbook ",1) if n=="xl/workbook.xml" else v,
            lambda n,v:v.replace(b'Target="/xl/worksheets/sheet1.xml"',b'Target="https://invalid.example/a" TargetMode="External"') if n=="xl/_rels/workbook.xml.rels" else v,
        ):
            with self.assertRaises(InvalidWorkbook): parse(mutate(book(),func))

    def test_archive_path_and_cell_limits(self):
        result=io.BytesIO()
        with ZipFile(book()) as src,ZipFile(result,"w") as dst:
            for n in src.namelist(): dst.writestr(n,src.read(n))
            dst.writestr("../outside",b"blocked")
        result.seek(0)
        with self.assertRaises(InvalidWorkbook): parse(result)
        oversized=mutate(book(),lambda n,v:v.replace(b'<dimension ref="A1:S2"',b'<dimension ref="A1:XFD2"') if n.endswith("sheet1.xml") else v)
        with self.assertRaises(InvalidWorkbook): parse(oversized)
