"""Source adapter contract: logical typed cells, not Excel archive bytes."""
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re

MAX_ROWS=10_000
MAX_COLUMNS=128
MAX_CELLS=100_000
MAX_TEXT=64*1024
MAX_ROW_BYTES=256*1024
MAX_PAYLOAD=8*1024**2
MAX_LAYOUT=256*1024
MAX_SHEETS=16
NUMBER=re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\Z")

def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")

def digest(value):
    return hashlib.sha256(value).hexdigest()

def text(value,limit=MAX_TEXT,*,empty=True):
    if type(value) is not str or len(value)>limit or "\x00" in value or (not empty and not value):
        raise ValueError("invalid bounded text")
    if len(value.encode("utf-8"))>limit:
        raise ValueError("text byte limit")
    return value

def numeric(value):
    text(value,128,empty=False)
    if not NUMBER.fullmatch(value):
        raise ValueError("invalid number lexeme")
    try:
        if not Decimal(value).is_finite(): raise ValueError("nonfinite numeric value")
    except InvalidOperation as exc:
        raise ValueError("invalid number") from exc
    return value

def cell(value,*,allow_formula=True):
    if type(value) is not dict or "kind" not in value:
        raise ValueError("typed cell required")
    kind=value["kind"]
    if kind in ("missing","blank"):
        allowed={"kind","number_format"}
    elif kind=="formula" and allow_formula:
        allowed={"kind","expression","cached","number_format"}
        text(value.get("expression"),MAX_TEXT,empty=False)
        if "cached" in value and value["cached"] is not None:
            cell(value["cached"],allow_formula=False)
    elif kind in ("text","number","boolean","date","datetime","time","error","duration"):
        allowed={"kind","value","number_format"}
        v=value.get("value")
        if kind=="boolean":
            if type(v) is not bool: raise ValueError("boolean required")
        elif kind in ("number","duration"):
            numeric(v)
        elif kind in ("date","datetime","time"):
            allowed.add("excel_serial")
            text(v,128,empty=False)
            {"date":date,"datetime":datetime,"time":time}[kind].fromisoformat(v)
            if "excel_serial" in value: numeric(value["excel_serial"])
        else:
            text(v,MAX_TEXT)
    else:
        raise ValueError("unknown cell kind")
    if set(value)-allowed: raise ValueError("unexpected cell property")
    if "number_format" in value: text(value["number_format"],1024)
    return value

def layout(value):
    if type(value) is not dict or set(value)!={"format","date_system","sheets"}:
        raise ValueError("invalid layout")
    if value["format"]!="xlsx-values-v1" or value["date_system"] not in ("1900","1904","unknown"):
        raise ValueError("invalid layout version")
    sheets=value["sheets"]
    if type(sheets) is not list or not 1<=len(sheets)<=MAX_SHEETS:
        raise ValueError("sheet count")
    names=set()
    cumulative=0
    for sheet in sheets:
        if type(sheet) is not dict or set(sheet)!={"name","header_row","columns"}:
            raise ValueError("invalid sheet")
        name=text(sheet["name"],128,empty=False)
        if name in names: raise ValueError("duplicate sheet")
        names.add(name)
        if type(sheet["header_row"]) is not int or not 1<=sheet["header_row"]<=1048576:
            raise ValueError("header row")
        columns=sheet["columns"]
        if type(columns) is not list or not 1<=len(columns)<=MAX_COLUMNS:
            raise ValueError("column count")
        last=0
        for c in columns:
            if type(c) is not dict or set(c)!={"index","header"} or type(c["index"]) is not int or not last<c["index"]<=16384:
                raise ValueError("column order")
            last=c["index"]
            cell(c["header"])
            cumulative+=len(canonical(c))
            if cumulative>MAX_LAYOUT: raise ValueError("layout byte limit")
    result=canonical(value)
    if len(result)>MAX_LAYOUT: raise ValueError("layout byte limit")
    return result

@dataclass(frozen=True)
class Prepared:
    layout_bytes: bytes
    rows: tuple
    payload_bytes: int

def prepare(schema,rows):
    """Bounded logical input; rows=(sheet index 1-based, original row, cells).
    A blank row that was present is supplied explicitly. Gaps remain gaps.
    """
    raw_layout=layout(schema)
    # Decode our validated copy, never depend on mutable caller data later.
    schema=json.loads(raw_layout)
    result=[]
    total=len(raw_layout)
    count=0
    last=(0,0)
    for sheet,row,values in rows:
        if type(sheet) is not int or type(row) is not int or not 1<=sheet<=len(schema["sheets"]) or not 1<=row<=1048576 or (sheet,row)<=last:
            raise ValueError("invalid or nonordered row coordinate")
        s=schema["sheets"][sheet-1]
        if row==s["header_row"] or type(values) not in (list,tuple) or len(values)!=len(s["columns"]):
            raise ValueError("row layout mismatch")
        if len(result)>=MAX_ROWS or count+len(values)>MAX_CELLS:
            raise ValueError("row/cell limit")
        row_bytes=0
        for v in values:
            cell(v)
            row_bytes+=len(canonical(v))
            if row_bytes>MAX_ROW_BYTES or total+row_bytes>MAX_PAYLOAD:
                raise ValueError("logical byte limit")
        encoded=canonical(values)
        total+=len(encoded)
        if len(encoded)>MAX_ROW_BYTES or total>MAX_PAYLOAD:
            raise ValueError("logical byte limit")
        result.append((sheet,row,encoded))
        count+=len(values);last=(sheet,row)
    return Prepared(raw_layout,tuple(result),total)
