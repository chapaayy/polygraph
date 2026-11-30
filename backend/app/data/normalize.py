"""Provisional 1C mapping. Raw cells are not mutated or discarded."""
from collections import Counter
from datetime import date,datetime
from decimal import Decimal,ROUND_HALF_UP,InvalidOperation
import re
from .codec import canonical
from .xlsx import HEADERS,heading

RULE={"name":"1c-provisional","normalization_version":"1","matching_version":"1","status_version":"unknown"}

def scalar(cell):
    if cell["kind"]=="formula":
        cell=cell.get("cached") or {"kind":"missing"}
    if cell["kind"] in ("missing","blank","error"): return None
    return cell.get("value")

def plan_proposal(cell,reference):
    kind=cell["kind"]
    if kind=="formula": return {"kind":"unresolved","reason":"formula_plan"}
    value=scalar(cell)
    if value is None or value=="": return {"kind":"unset"}
    if kind in ("date","datetime"):
        return {"kind":"date","date":value[:10]}
    if kind=="text":
        s=value.strip()
        if not s: return {"kind":"unset"}
        if len(s.encode())>2000: return {"kind":"unresolved","reason":"plan_note_limit"}
        for fmt in ("%d.%m.%Y","%Y-%m-%d"):
            try: return {"kind":"date","date":datetime.strptime(s,fmt).date().isoformat()}
            except ValueError: pass
        match=re.fullmatch(r"(\d{1,2})[.,](\d{1,2})",s)
        if not match: return {"kind":"note","note":s}
        day,month=map(int,match.groups())
        months=[month]
    elif kind=="number":
        n=Decimal(value)
        if n<0 or n>32: return {"kind":"unresolved","reason":"ambiguous_numeric_plan"}
        try: rounded=n.quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
        except InvalidOperation: return {"kind":"unresolved","reason":"ambiguous_numeric_plan"}
        if n<0 or abs(n-rounded)>Decimal("0.00000001"):
            return {"kind":"unresolved","reason":"ambiguous_numeric_plan"}
        day=int(rounded)
        month=int((rounded-day)*100)
        months=[month]
        # Excel strips the trailing zero: 3.1 can mean 3 Jan or 3 Oct.
        if month==10: months=[1,10]
    else: return {"kind":"unresolved","reason":"unsupported_plan_type"}
    candidates=[]
    for month in months:
        dates=[]
        for year in (reference.year-1,reference.year,reference.year+1):
            try: dates.append(date(year,month,day))
            except ValueError: pass
        if dates:
            distance=min(abs((d-reference).days) for d in dates)
            candidates.extend(d.isoformat() for d in dates if abs((d-reference).days)==distance)
    return {"kind":"proposal","candidates":sorted(set(candidates))} if candidates else {"kind":"unresolved","reason":"invalid_day_month"}

def observed_fields(layout,sheet,cells):
    columns=layout["sheets"][sheet-1]["columns"]
    result={}
    for i,c in enumerate(columns):
        label=heading(c["header"])
        if i==0 or label in ("Номер","Заявка"): continue
        if label not in HEADERS and (cells[i]['kind'] in ('blank','missing') or scalar(cells[i])==''): continue
        key=label if label in HEADERS else f"Доп. столбец {c['index']}: {label[:120] or 'без заголовка'}"
        # Styles are raw facts but not production changes.
        v={k:x for k,x in cells[i].items() if k not in ("number_format","excel_serial")}
        result[key]=v
    return result

def normalize(parsed,reference):
    if type(reference) is not date: raise ValueError("confirmed local source date required")
    maps={};products={};errors=[];duplicates=Counter();mapped=[]
    for s,sheet in enumerate(parsed.schema["sheets"],1):
        maps[s]={heading(c["header"]):i for i,c in enumerate(sheet["columns"]) if heading(c["header"]) in HEADERS}
    def error(sheet,row,code):
        if len(errors)<100: errors.append({"sheet":sheet,"row":row,"code":code})
    for sheet,row,values in parsed.rows:
        if row<parsed.schema["sheets"][sheet-1]["header_row"]: continue
        if all(c["kind"] in ("missing","blank") or scalar(c)=="" for c in values): continue
        m=maps[sheet]
        p=values[m["Номер"]];o=values[m["Заявка"]]
        number=scalar(p);order=scalar(o)
        # Numeric IDs may have lost leading zeros: do not infer them from formatting.
        if p["kind"]!="text" or o["kind"]!="text" or not isinstance(number,str) or not number.strip() or not isinstance(order,str) or not order.strip():
            error(sheet,row,"invalid_product_or_order");continue
        number=number.strip();order=order.strip()
        if len(number.encode())>300 or len(order.encode())>300:
            error(sheet,row,"identity_length");continue
        proposal=plan_proposal(values[0],reference)
        fields={k:values[i] for k,i in m.items() if k not in ("Номер","Заявка")}
        if any(c["kind"]=="formula" and c.get("cached") is None for c in fields.values()):
            error(sheet,row,"uncached_source_formula")
        obs={"sheet_no":sheet,"row_no":row,"product_key":number,"order_key":order}
        for dst,src in (("operation_label","Операция"),("source_status","Статус операции"),("next_operation","Следующая операция")):
            v=scalar(fields[src])
            if v is not None and (not isinstance(v,str) or len(v.encode())>300):
                error(sheet,row,"invalid_operation_text");v=None
            obs[dst]=v
        current=products.setdefault(number,{"order":order,"plan":proposal,"observations":[]})
        if current["order"]!=order: error(sheet,row,"product_order_conflict")
        if current["plan"]!=proposal: error(sheet,row,"product_plan_conflict")
        current["observations"].append(observed_fields(parsed.schema,sheet,values))
        duplicates[(sheet,canonical(values))]+=1
        mapped.append(obs)
    return {"mappings":mapped,"products":products,"errors":errors,
            "potential_duplicate_rows":sum(n-1 for n in duplicates.values() if n>1)}
