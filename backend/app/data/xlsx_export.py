"""Minimal OOXML writer using only zipfile + bounded BytesIO.

Each worksheet row is encoded directly into the ZIP member; never use a
path, tempfile, shared strings cache, external link, or formula element.
"""
from io import BytesIO
from zipfile import ZipFile,ZIP_DEFLATED
from xml.sax.saxutils import escape,quoteattr
from datetime import date,datetime,time
from decimal import Decimal
import re
from .export import cell_text,typed,ExportLimit

MAX_OUTPUT=8*1024**2
MAX_XML=32*1024**2
NS="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE="http://schemas.openxmlformats.org/package/2006/relationships"
CT="http://schemas.openxmlformats.org/package/2006/content-types"

class BoundedBytesIO(BytesIO):
    def write(self,data):
        if self.tell()+len(data)>MAX_OUTPUT:raise ExportLimit("xlsx_output_limit")
        return super().write(data)

def xml_text(v):
    # OOXML escape literal escape tokens, then encode disallowed controls.
    v=re.sub(r"_x[0-9a-fA-F]{4}_",lambda m:"_x005F_"+m.group()[1:],str(v))
    v="".join(f"_x{ord(c):04X}_" if ord(c)<32 and c not in "\t\n\r" or ord(c) in (0xfffe,0xffff) else c for c in v)
    if len(v.encode("utf-16-le"))//2>32767:raise ExportLimit("xlsx_cell_text_limit")
    return escape(v)

def column(index):
    s=""
    while index:
        index,r=divmod(index-1,26);s=chr(65+r)+s
    return s

def serial(d):
    n=(d-date(1899,12,31)).days
    return n+(d>=date(1900,3,1))

def number_cell(ref,v,style=0):
    return f'<c r="{ref}" s="{style}"><v>{v}</v></c>'

def string_cell(ref,v,style=0):
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{xml_text(v)}</t></is></c>'

def cell_xml(ref,cell,fmt):
    kind=cell["kind"]
    if kind in ("missing","blank"):return ""
    if kind=="formula":
        # Cached values are facts; expression is inert text if no cache.
        cached=cell.get("cached")
        if cached:return cell_xml(ref,cached,fmt)
        return string_cell(ref,cell_text(cell))
    value=cell.get("value")
    if fmt=="text":return string_cell(ref,cell_text(cell))
    if kind=="boolean":return f'<c r="{ref}" t="b"><v>{int(value)}</v></c>'
    if kind in ("number","duration"):
        d=Decimal(value)
        # Excel precision and range are limited; preserve exceptional numbers
        # as exact strings instead of silently rounding or overflowing.
        if len(d.as_tuple().digits)<=15 and (not d or -307<=d.adjusted()<=307):
            return number_cell(ref,str(d),5 if fmt=="number" else 0)
    if kind in ("date","datetime","time"):
        v={"date":date,"datetime":datetime,"time":time}[kind].fromisoformat(value)
        if kind=="time" and v.tzinfo is None:
            seconds=Decimal(v.hour*3600+v.minute*60+v.second)+Decimal(v.microsecond)/1000000
            return number_cell(ref,str(seconds/86400),4)
        if kind=="date" and v>=date(1900,1,1):return number_cell(ref,serial(v),2)
        if kind=="datetime" and v.tzinfo is None and v.date()>=date(1900,1,1):
            seconds=Decimal(v.hour*3600+v.minute*60+v.second)+Decimal(v.microsecond)/1000000
            return number_cell(ref,str(Decimal(serial(v.date()))+seconds/86400),2 if fmt=="date" and not seconds else 3)
    # Explicit formats never fabricate a number/date from an ambiguous note.
    return string_cell(ref,cell_text(cell))

STYLES=f'''<styleSheet xmlns="{NS}">
<numFmts count="4"><numFmt numFmtId="164" formatCode="dd.mm.yyyy"/><numFmt numFmtId="165" formatCode="dd.mm.yyyy hh:mm:ss"/><numFmt numFmtId="166" formatCode="hh:mm:ss"/><numFmt numFmtId="167" formatCode="0.###############"/></numFmts>
<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>
<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="6"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="166" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="167" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>'''

def render(report):
    config=report["config"];cols=config["columns"];rows=report["rows"]
    out=BoundedBytesIO()
    try:
        with ZipFile(out,"w",compression=ZIP_DEFLATED,compresslevel=3,allowZip64=False) as z:
            z.writestr("[Content_Types].xml",f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
            z.writestr("_rels/.rels",f'<Relationships xmlns="{PACKAGE}"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
            z.writestr("xl/workbook.xml",f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets><sheet name="Производство" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels",f'<Relationships xmlns="{PACKAGE}"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/></Relationships>')
            z.writestr("xl/styles.xml",STYLES)
            total=0
            with z.open("xl/worksheets/sheet1.xml","w") as w:
                def emit(s):
                    nonlocal total
                    b=s.encode("utf-8");total+=len(b)
                    if total>MAX_XML:raise ExportLimit("xlsx_xml_limit")
                    w.write(b)
                emit(f'<worksheet xmlns="{NS}"><sheetPr><outlinePr summaryBelow="0"/></sheetPr><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>')
                for i,c in enumerate(cols,1):emit(f'<col min="{i}" max="{i}" width="{c["width"]}" customWidth="1"/>')
                emit('</cols><sheetData><row r="1">')
                for i,c in enumerate(cols,1):emit(string_cell(column(i)+"1",c["label"],1))
                emit('</row>')
                previous=None
                for n,row in enumerate(rows,2):
                    group=tuple(cell_text(row["cells"].get(k,typed(None))) for k in config["groups"])
                    level=0
                    if previous is not None:
                        for a,b in zip(group,previous):
                            if a!=b:break
                            level+=1
                    previous=group
                    emit(f'<row r="{n}" outlineLevel="{level}">')
                    for i,c in enumerate(cols,1):
                        emit(cell_xml(column(i)+str(n),row["cells"].get(c["key"],typed(None)),c["format"]))
                    emit('</row>')
                emit(f'</sheetData><autoFilter ref="A1:{column(len(cols))}{len(rows)+1}"/></worksheet>')
        return out.getvalue()
    finally:out.close()
