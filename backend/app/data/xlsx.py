"""Bounded read-only OOXML value adapter. Never extracts archive members.

Only ordinary transitional XLSX workbooks are supported. No macro execution,
network access, external relationships, or shared-formula expansion.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import posixpath
import re
import stat
import struct
import time as clock
from xml.parsers import expat
from xml.etree.ElementTree import TreeBuilder
from zipfile import ZipFile, BadZipFile, ZIP_STORED, ZIP_DEFLATED
from .codec import (prepare, canonical, cell, numeric, text, MAX_ROWS, MAX_COLUMNS,
                    MAX_CELLS, MAX_PAYLOAD, MAX_SHEETS, MAX_ROW_BYTES)

MIB=1024**2
MAX_FILE=20*MIB
MAX_UNPACKED=128*MIB
MAX_XML=8*MIB
MAX_PARTS=256
MAX_NODES=180_000
MAX_PARSE_SECONDS=20
NS="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL="http://schemas.openxmlformats.org/package/2006/relationships"
DOCREL="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CT="http://schemas.openxmlformats.org/package/2006/content-types"
HEADERS=("Номер","Контрагент","Менеджер","ШаблонПродукции","Бренд","Тираж",
         "Длина","Ширина","Дата","Дата исполнения","Время исполнения","В производстве с",
         "Операция","Статус операции","Следующая операция","Взял в работу","Заявка")
COORD=re.compile(r"([A-Z]{1,3})([1-9]\d{0,6})\Z")
BUILTIN={0:"General",14:"mm-dd-yy",15:"d-mmm-yy",16:"d-mmm",17:"mmm-yy",
         18:"h:mm AM/PM",19:"h:mm:ss AM/PM",20:"h:mm",21:"h:mm:ss",22:"m/d/yy h:mm",
         45:"mm:ss",46:"[h]:mm:ss",47:"mmss.0",49:"@"}

class InvalidWorkbook(ValueError):
    pass

def q(name,ns=NS):
    return "{"+ns+"}"+name

def fail(message):
    raise InvalidWorkbook(message)

def tick(deadline):
    if clock.monotonic()>deadline: fail("parse_timeout")

def archive_header(stream):
    stream.seek(0,2);size=stream.tell()
    if not 22<=size<=MAX_FILE: fail("archive_size")
    stream.seek(max(0,size-65557))
    tail=stream.read()
    pos=tail.rfind(b"PK\x05\x06")
    if pos<0 or len(tail)-pos<22: fail("invalid_zip")
    _,disk,cd_disk,local_count,count,cd_size,cd_offset,comment=struct.unpack_from("<4s4H2LH",tail,pos)
    if disk or cd_disk or local_count!=count or not 1<=count<=MAX_PARTS or cd_size> MIB:
        fail("unsupported_zip_directory")
    if pos+22+comment!=len(tail) or cd_offset+cd_size!=size-len(tail)+pos:
        fail("invalid_zip_directory")
    stream.seek(0)
    return size

def safe_name(name):
    if not name or len(name)>240 or "\\" in name or "\x00" in name or name.startswith("/") or ":" in name:
        fail("unsafe_archive_path")
    clean=name.rstrip("/")
    if not clean or posixpath.normpath(clean)!=clean or any(x in (".","..","") for x in clean.split("/")):
        fail("unsafe_archive_path")

def inspect_archive(z,deadline):
    names=set();total=0
    for info in z.infolist():
        tick(deadline)
        name=info.filename
        safe_name(name)
        if name in names: fail("duplicate_archive_member")
        names.add(name)
        if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED,ZIP_DEFLATED):
            fail("unsupported_archive_member")
        if stat.S_ISLNK(info.external_attr>>16):
            fail("archive_symlink")
        lower=name.lower()
        if any(x in lower for x in ("vbaproject","externallinks/","activex/","embeddings/","macrosheets/")):
            fail("unsupported_active_content")
        total+=info.file_size
        if total>MAX_UNPACKED: fail("unpacked_size")
    # Read every member to EOF, including nonparsed parts: validate actual
    # decompressed bytes and CRC, not only central-directory declarations.
    total=0
    for info in z.infolist():
        actual=0
        with z.open(info) as f:
            while chunk:=f.read(64*1024):
                tick(deadline)
                actual+=len(chunk);total+=len(chunk)
                if actual>info.file_size or total>MAX_UNPACKED: fail("unpacked_size")
        if actual!=info.file_size: fail("invalid_member_size")
    return names

def xml(z,name,deadline):
    info=z.getinfo(name)
    if info.file_size>MAX_XML: fail("xml_size")
    builder=TreeBuilder()
    parser=expat.ParserCreate(namespace_separator="}")
    parser.buffer_text=True
    count=depth=0
    def qualify(tag):
        return "{"+tag if "}" in tag else tag
    def start(tag,attrs):
        nonlocal count,depth
        tick(deadline);count+=1;depth+=1
        if count>MAX_NODES or depth>40 or len(attrs)>64: fail("xml_complexity")
        builder.start(qualify(tag),{qualify(k):v for k,v in attrs.items()})
    def end(tag):
        nonlocal depth
        builder.end(qualify(tag));depth-=1
    def reject(*args): fail("xml_dtd_or_entity")
    parser.StartElementHandler=start
    parser.EndElementHandler=end
    parser.CharacterDataHandler=builder.data
    parser.StartDoctypeDeclHandler=reject
    parser.EntityDeclHandler=reject
    parser.ExternalEntityRefHandler=reject
    with z.open(info) as f:
        while chunk:=f.read(64*1024):
            tick(deadline);parser.Parse(chunk,False)
        parser.Parse(b"",True)
    return builder.close()

def target(base,value):
    if not value or "%" in value or "\\" in value or ":" in value or "#" in value or "?" in value:
        fail("unsupported_relationship_target")
    path=posixpath.normpath(value.lstrip("/") if value.startswith("/") else posixpath.join(base,value))
    safe_name(path)
    return path

def relationships(z,name,base,deadline):
    root=xml(z,name,deadline)
    if root.tag!=q("Relationships",REL): fail("relationship_structure")
    result={}
    for x in root:
        if x.tag!=q("Relationship",REL): fail("relationship_structure")
        if x.get("TargetMode","Internal")!="Internal": fail("external_relationship")
        oid=x.get("Id")
        if not oid or oid in result: fail("relationship_identity")
        result[oid]=(x.get("Type",""),target(base,x.get("Target")))
    return result

def rich_text(node):
    if node is None: return ""
    # Phonetic annotations are not part of the actual cell value.
    parts=[]
    for child in node:
        if child.tag==q("t"): parts.append(child.text or "")
        elif child.tag==q("r"):
            t=child.find(q("t"))
            if t is not None: parts.append(t.text or "")
    return text("".join(parts))

def styles(z,name,deadline):
    if name is None: return ["General"]
    root=xml(z,name,deadline)
    if root.tag!=q("styleSheet"): fail("style_structure")
    formats=dict(BUILTIN)
    for n in root.findall(q("numFmts")+"/"+q("numFmt")):
        i=int(n.attrib["numFmtId"])
        formats[i]=text(n.attrib["formatCode"],1024)
    xf=root.find(q("cellXfs"))
    if xf is None or len(xf)>4096: fail("style_limit")
    return [formats.get(int(x.get("numFmtId","0")), "builtin:"+x.get("numFmtId","0")) for x in xf]

def temporal_format(fmt):
    # Preserve the original format; classify only recognized date/time tokens.
    s=re.sub(r'"[^"]*"|\\.|_.|\*.',"",fmt.lower())
    if re.search(r"\[(?:h+|m+|s+)\]",s): return "duration"
    s=re.sub(r"\[[^\]]*\]","",s).split(";")[0]
    if fmt.startswith("builtin:") or any(c in s for c in ("#","?")):
        return None
    d=bool(re.search(r"[yd]",s))
    t=bool(re.search(r"[hs]",s) or "am/pm" in s)
    if not d and not t and "m" in s and re.fullmatch(r"[m /.-]+",s): d=True
    return "datetime" if d and t else "date" if d else "time" if t else None

def number_value(raw,fmt,epoch):
    numeric(raw)
    result={"kind":"number","value":raw,"number_format":fmt}
    kind=temporal_format(fmt)
    if not kind: return result
    n=Decimal(raw)
    # Excel's nonexistent 1900-02-29 and out-of-range dates are retained
    # as numeric facts, never silently shifted into another calendar day.
    if n<0 or n>Decimal(2958465) or (epoch=="1900" and 60<=n<61):
        return result
    if kind=="duration": return {"kind":"duration","value":raw,"number_format":fmt}
    days=int(n)
    fraction=n-days
    micros=int((fraction*Decimal(86400_000000)).to_integral_value(rounding=ROUND_HALF_UP))
    try:
        if kind=="time" and days==0 and micros<86400_000000:
            v=(datetime(2000,1,1)+timedelta(microseconds=micros)).time().isoformat()
        elif kind=="time":
            # A time format can hide full days; preserve the serial.
            return result
        else:
            base=datetime(1904,1,1) if epoch=="1904" else datetime(1899,12,31)
            dt=base+timedelta(days=days-(epoch=="1900" and days>=61),microseconds=micros)
            if kind=="date" and micros==0: v=dt.date().isoformat()
            else: kind="datetime";v=dt.isoformat()
        return {"kind":kind,"value":v,"excel_serial":raw,"number_format":fmt}
    except (OverflowError,ValueError):
        return result

def read_cell(node,shared,formats,epoch):
    style=int(node.get("s","0"))
    if not 0<=style<len(formats): fail("invalid_cell_style")
    fmt=formats[style]
    typ=node.get("t","n")
    v=node.find(q("v"))
    raw=None if v is None else v.text
    formula=node.find(q("f"))
    if typ=="inlineStr":
        value={"kind":"text","value":rich_text(node.find(q("is")))}
    elif raw is None:
        value={"kind":"blank"}
    elif typ=="s":
        idx=int(raw)
        if not 0<=idx<len(shared): fail("invalid_shared_string")
        value={"kind":"text","value":shared[idx]}
    elif typ=="n": value=number_value(raw,fmt,epoch)
    elif typ=="b":
        if raw not in ("0","1"): fail("invalid_boolean")
        value={"kind":"boolean","value":raw=="1"}
    elif typ=="e": value={"kind":"error","value":raw}
    elif typ=="str": value={"kind":"text","value":raw}
    elif typ=="d":
        # ISO date cells (explicit OOXML type).
        value={"kind":"datetime" if "T" in raw else "date","value":raw}
    else: fail("unsupported_cell_type")
    value["number_format"]=fmt
    if formula is not None:
        if formula.get("t","normal")!="normal" or not formula.text:
            fail("unsupported_formula_encoding")
        value={"kind":"formula","expression":"="+formula.text,
               "cached":None if value["kind"]=="blank" else value,"number_format":fmt}
    return cell(value)

def column_index(letters):
    n=0
    for letter in letters: n=n*26+ord(letter)-64
    return n

def sheet_rows(z,path,shared,formats,epoch,deadline):
    root=xml(z,path,deadline)
    if root.tag!=q("worksheet"): fail("worksheet_structure")
    data=root.find(q("sheetData"))
    if data is None: fail("worksheet_structure")
    result=[];width=0;last=0;cell_count=0;payload=0
    dim=root.find(q("dimension"))
    if dim is not None and dim.get("ref"):
        match=COORD.fullmatch(dim.get("ref").split(":")[-1])
        if not match: fail("worksheet_dimension")
        width=column_index(match.group(1))
        if width>MAX_COLUMNS: fail("column_limit")
    for row in data:
        tick(deadline)
        if row.tag!=q("row"): fail("worksheet_row")
        number=int(row.attrib["r"])
        if not last<number<=1048576 or len(result)>=MAX_ROWS+1: fail("row_limit_or_order")
        last=number
        values={};row_bytes=0
        for c in row:
            if c.tag!=q("c"): fail("worksheet_cell")
            match=COORD.fullmatch(c.attrib["r"])
            if not match or int(match.group(2))!=number: fail("invalid_cell_coordinate")
            index=column_index(match.group(1))
            if not 1<=index<=MAX_COLUMNS or index in values: fail("column_limit_or_duplicate")
            width=max(width,index);cell_count+=1
            if cell_count>MAX_CELLS: fail("cell_limit")
            value=read_cell(c,shared,formats,epoch)
            row_bytes+=len(canonical(value))
            if row_bytes>MAX_ROW_BYTES or payload+row_bytes>MAX_PAYLOAD: fail("logical_byte_limit")
            values[index]=value
        payload+=row_bytes
        result.append((number,values))
    if not result or not width: fail("empty_sheet")
    if len(result)*width>MAX_CELLS: fail("cell_limit")
    return result,width

def heading(value):
    return value.get("value","").strip() if value.get("kind")=="text" else ""

def sheet_layout(name,raw,width):
    matches=[]
    for number,values in raw[:50]:
        headers=[heading(v) for v in values.values()]
        if all(h in headers for h in HEADERS):
            matches.append(number)
    if len(matches)!=1: fail("missing_or_ambiguous_header")
    header=matches[0]
    h=dict(raw)[header]
    columns=[{"index":i,"header":h.get(i,{"kind":"missing"})} for i in range(1,width+1)]
    named=[heading(c["header"]) for c in columns]
    if any(named.count(x)!=1 for x in HEADERS): fail("duplicate_required_header")
    if columns[0]["header"]["kind"] not in ("blank","missing") and heading(columns[0]["header"])!="":
        fail("manual_plan_column_ambiguous")
    return {"name":name,"header_row":header,"columns":columns},[
        (r,[v.get(i,{"kind":"missing"}) for i in range(1,width+1)]) for r,v in raw if r!=header]

@dataclass(frozen=True)
class ParsedWorkbook:
    file_digest: str
    schema: dict
    rows: tuple

def parse(stream):
    """Read from a seekable Storage Manager lease or a test BytesIO."""
    deadline=clock.monotonic()+MAX_PARSE_SECONDS
    try:
        archive_header(stream)
        sha=hashlib.sha256()
        while chunk:=stream.read(64*1024):
            tick(deadline);sha.update(chunk)
        stream.seek(0)
        with ZipFile(stream) as z:
            names=inspect_archive(z,deadline)
            ct=xml(z,"[Content_Types].xml",deadline)
            if ct.tag!=q("Types",CT): fail("content_types")
            if not any(x.get("PartName")=="/xl/workbook.xml" and
                       x.get("ContentType")=="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml" for x in ct):
                fail("not_standard_xlsx")
            if any("macroenabled" in x.get("ContentType","").lower() for x in ct): fail("unsupported_active_content")
            # Refuse external links anywhere, including hyperlinks and drawing relationships.
            for name in sorted(names):
                if name.endswith(".rels"):
                    base=posixpath.dirname(posixpath.dirname(name))
                    relationships(z,name,base,deadline)
            wb=xml(z,"xl/workbook.xml",deadline)
            if wb.tag!=q("workbook"): fail("workbook_structure")
            rels=relationships(z,"xl/_rels/workbook.xml.rels","xl",deadline)
            props=wb.find(q("workbookPr"))
            flag=props.get("date1904","0") if props is not None else "0"
            if flag not in ("0","1","false","true"): fail("invalid_date_system")
            epoch="1904" if flag in ("1","true") else "1900"
            def part(kind):
                paths=[p for t,p in rels.values() if t==DOCREL+"/"+kind]
                if len(paths)>1: fail("duplicate_workbook_part")
                return paths[0] if paths else None
            formats=styles(z,part("styles"),deadline)
            shared=[];shared_bytes=0
            shared_part=part("sharedStrings")
            if shared_part:
                sr=xml(z,shared_part,deadline)
                if sr.tag!=q("sst") or len(sr)>MAX_CELLS: fail("shared_string_limit")
                for si in sr:
                    v=rich_text(si);shared_bytes+=len(v.encode("utf-8"))
                    if shared_bytes>MAX_PAYLOAD: fail("shared_string_limit")
                    shared.append(v)
            sheets=wb.find(q("sheets"))
            if sheets is None or not 1<=len(sheets)<=MAX_SHEETS: fail("sheet_limit")
            schema={"format":"xlsx-values-v1","date_system":epoch,"sheets":[]}
            rows=[];total=0;cells=0;seen_paths=set()
            for i,s in enumerate(sheets,1):
                rel=s.attrib[q("id",DOCREL)]
                typ,path=rels[rel]
                if typ!=DOCREL+"/worksheet" or path in seen_paths: fail("unsupported_sheet")
                seen_paths.add(path)
                raw,width=sheet_rows(z,path,shared,formats,epoch,deadline)
                layout,values=sheet_layout(s.attrib["name"],raw,width)
                schema["sheets"].append(layout)
                for r,v in values:
                    total+=len(canonical(v));cells+=len(v)
                    if total>MAX_PAYLOAD or cells>MAX_CELLS or len(rows)>=MAX_ROWS: fail("logical_workbook_limit")
                    rows.append((i,r,v))
            prepare(schema,rows)
            tick(deadline)
            return ParsedWorkbook(sha.hexdigest(),schema,tuple(rows))
    except InvalidWorkbook: raise
    except (BadZipFile,expat.ExpatError,KeyError,IndexError,ValueError,TypeError,OverflowError,OSError,RuntimeError) as exc:
        # Only bounded, non-payload diagnostic codes escape the adapter.
        raise InvalidWorkbook("invalid_or_unsupported_xlsx") from None
