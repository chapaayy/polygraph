"""Bounded export read model, using ProductionStore predicates and one PG snapshot.

No files, temporary files, or persistent binary data. Renderer receives only
typed rows. Unknown completion policy is independent of XLSX encoding.
"""
from datetime import date,datetime,time
from decimal import Decimal
from functools import cmp_to_key
from hashlib import sha256
from threading import Lock
from time import monotonic
from .production import ProductionStore,COLUMNS,SOURCE_FIELDS,DATE_FIELDS,NUMERIC,GROUPS
from .codec import canonical,text
from .snapshots import uuid
from .policy import VERSION,CATEGORIES,completion_label
from .local import RevisionConflict

MAX_PRODUCTS=1000
MAX_ROWS=2000
MAX_CELLS=40000
MAX_BYTES=4*1024**2
EXPORT_LOCK=Lock()
EXTRA={"manual_status":"Ручной статус","assignment":"Ответственный","comment":"Последний комментарий",
       "plan_kind":"Тип ручного плана","raw_plan":"План из Excel","observation":"Наблюдение",
       "observation_count":"Число наблюдений","product_count":"Число позиций",
       "completion":"Выполнение (предварительно)"}
FIELDS=dict(COLUMNS)|EXTRA
FILTERS={"search","presence","plan","deadline","manager","client","operation","status","sort","direction","group","category",
         "new_from","new_to","plan_from","plan_to","deadline_from","deadline_to","section","order","card_state","card_due"}
FORMATS=("auto","text","date","number")
UNITS=("product","order","observation")

class ExportLimit(ValueError):pass

def unknown_key(index,label):
    return "raw_"+sha256(canonical([index,label])).hexdigest()[:32]

def normalize_config(config,fields=FIELDS):
    if type(config) is not dict or set(config)!={"unit","filters","categories","selected","columns","sorts","groups","current_view"}:
        raise ValueError("export configuration")
    if config["unit"] not in UNITS or type(config["current_view"]) is not bool:raise ValueError("unit")
    filters=config["filters"]
    if type(filters) is not dict or set(filters)-FILTERS:raise ValueError("filters")
    for k,v in filters.items():
        if v is not None:text(v,300 if k=="order" else 64 if k=="section" else 200)
    cats=config["categories"]
    if type(cats) is not list or len(cats)>len(CATEGORIES) or len(set(cats))!=len(cats) or any(k not in CATEGORIES for k in cats):raise ValueError("categories")
    selected=config["selected"]
    if selected is not None:
        if type(selected) is not list or len(selected)>1000:raise ValueError("selection")
        selected=list(dict.fromkeys(str(uuid(v)) for v in selected))
    cols=config["columns"]
    if type(cols) is not list or not 1<=len(cols)<=256:raise ValueError("columns")
    seen=set()
    for c in cols:
        if type(c) is not dict or set(c)!={"key","label","width","format"} or c["key"] not in fields or c["key"] in seen:raise ValueError("unknown or duplicate column")
        text(c["label"],256)
        if type(c["width"]) is not int or not 5<=c["width"]<=100 or c["format"] not in FORMATS:raise ValueError("column options")
        seen.add(c["key"])
    sorts=config["sorts"];groups=config["groups"]
    if type(sorts) is not list or len(sorts)>5 or type(groups) is not list or len(groups)>3:raise ValueError("sort/group count")
    for s in sorts:
        if type(s) is not dict or set(s)!={"key","direction"} or s["key"] not in fields or s["direction"] not in ("asc","desc"):raise ValueError("sort")
    if len({s["key"] for s in sorts})!=len(sorts) or len(set(groups))!=len(groups) or any(k not in fields for k in groups):raise ValueError("groups")
    return {**config,"selected":selected}

def original():
    return {"unit":"observation","filters":{"presence":"present"},"categories":[],"selected":None,
        "columns":[{"key":k,"label":"" if k=="plan" else v,"width":18 if k in ("plan","number") else 24,"format":"date" if k in DATE_FIELDS else "auto"}
                   for k,v in COLUMNS if k not in ("presence","priority","first_seen","last_seen","agreed_date","actual_date","raw_plan","completion")],
        "sorts":[],"groups":[],"current_view":False}

def presets():
    result=[]
    for key,label,cats,filters in (
        ("original","Структура 1С",[],{"presence":"present"}),
        ("new_incomplete","Новые и невыполненные",["new","incomplete"],{"presence":"present"}),
        ("new","Новые",["new"],{"presence":"present"}),
        ("incomplete","Невыполненные",["incomplete"],{"presence":"present"}),
        ("completed","Выполненные",["completed"],{"presence":"present"}),
        ("daily","Ежедневный наряд (включая неизвестные)",["new","incomplete","unknown"],{"presence":"present"}),
        ("today","На сегодня",[],{"presence":"present","plan":"today"}),
        ("tomorrow","На завтра",[],{"presence":"present","plan":"tomorrow"}),
        ("overdue","Просроченные",["overdue_plan","overdue_source"],{"presence":"present"}),
        ("active","Полный актуальный",[],{"presence":"present"})):
        c=original();c["filters"]=filters;c["categories"]=cats
        if key!="original":
            c["unit"]="product"
            c["columns"].extend({"key":k,"label":FIELDS[k],"width":24,"format":"date" if k.endswith("_date") else "auto"} for k in ("agreed_date","actual_date","completion"))
        result.append({"id":key,"name":label,"config":c,"builtin":True})
    return result

def plain(value):
    if isinstance(value,(date,datetime,time)):return value.isoformat()
    return value

def typed(value,kind="text"):
    return {"kind":"blank"} if value is None else {"kind":kind,"value":plain(value)}

def cell_text(cell):
    kind=cell["kind"]
    if kind in ("missing","blank"):return ""
    if kind=="formula":
        cached=cell.get("cached")
        return cell_text(cached) if cached else cell.get("expression","")
    return str(cell.get("value",""))

def aggregate(cells,labels=None,force_context=False):
    # No addition of quantities. Distinct values retained; typed scalar where
    # identical. Observation multiplicity is retained by the observation unit.
    values=[];seen=set()
    for cell in cells:
        if cell["kind"] in ("missing","blank"):continue
        k=canonical({k:v for k,v in cell.items() if k not in ('number_format','excel_serial')})
        if k not in seen:seen.add(k);values.append(cell)
    if not values:return typed(None)
    if len(values)==1 and not force_context:return values[0]
    if labels is not None:
        return typed(" | ".join(f"{label}: {cell_text(c) or '—'}" for label,c in zip(labels,cells)))
    return typed(" | ".join(cell_text(c) for c in values))

def catalog(store,scope,conn):
    result=dict(FIELDS)
    # Scope-local unknown fields by original column index and header label.
    schemas=conn.execute("""SELECT DISTINCT v.schema_id FROM scope_product_state st
        JOIN operation_observations ob ON ob.product_id=st.product_id AND ob.projection_id=st.last_projection_id
        JOIN source_row_versions v ON v.id=ob.row_version_id
        WHERE st.scope_id=%s LIMIT 33""",(scope,)).fetchall()
    if len(schemas)>32:raise ExportLimit("too_many_source_schemas")
    from .xlsx import heading
    for schema in schemas:
        sid=schema["schema_id"]
        layout=conn.execute("SELECT layout FROM source_schemas WHERE id=%s",(sid,)).fetchone()["layout"]
        for sheet_no,sheet in enumerate(layout["sheets"],1):
            unnamed=[]
            for i,c in enumerate(sheet["columns"]):
                label=heading(c["header"])
                if i==0 or label in SOURCE_FIELDS.values() or label in ("Номер","Заявка"):continue
                if not label:
                    unnamed.append(i+1);continue
                result[unknown_key(c["index"],label)]="1С: "+label[:100]+" ["+str(c["index"])+"]"
            if unnamed:
                # A blank header with real observed values is an available
                # field. Completely empty trailing columns are not.
                used=conn.execute("""SELECT DISTINCT x.idx FROM scope_product_state st
                    JOIN operation_observations ob ON ob.product_id=st.product_id AND ob.projection_id=st.last_projection_id
                    JOIN source_row_versions v ON v.id=ob.row_version_id
                    CROSS JOIN LATERAL jsonb_array_elements(v.cells) WITH ORDINALITY AS x(cell,idx)
                    WHERE st.scope_id=%s AND v.schema_id=%s AND v.sheet_no=%s AND x.idx=ANY(%s::bigint[])
                      AND coalesce(production_value(x.cell),'')<>''""",(scope,sid,sheet_no,unnamed)).fetchall()
                for r in used:
                    index=sheet["columns"][r["idx"]-1]["index"]
                    result[unknown_key(index,"")]="1С: Столбец "+str(index)+" (без заголовка)"
            if len(result)>256:raise ExportLimit("too_many_columns")
    return result

def local_cells(row,comment):
    plan=typed(row["plan_date"],"date") if row["plan_kind"]=="date" else typed(row["plan_note"])
    return {"plan":plan,"agreed_date":typed(row["agreed_date"],"date"),"actual_date":typed(row["actual_date"],"date"),"number":typed(row["number"]),"order":typed(row["order_key"]),
        "presence":typed("Нет в полной выгрузке" if row["presence"]=="absent" else "В выгрузке"),
        "priority":typed(str(row["priority"]) if row["priority"] is not None else None,"number"),
        "first_seen":typed(row["first_seen"].isoformat()),"last_seen":typed(row["last_seen"].isoformat()),
        "manual_status":typed(row["manual_status"]),"assignment":typed(row["assignment"]),
        "plan_kind":typed(row["plan_kind"]),"comment":typed(comment),"completion":typed(completion_label(row))}

def observation_cells(o):
    from .xlsx import heading
    reverse={v:k for k,v in SOURCE_FIELDS.items()}
    result={}
    for i,f in enumerate(o["fields"]):
        label=heading(f["header"])
        if i==0:result["raw_plan"]=f["cell"]
        elif label in reverse:result[reverse[label]]=f["cell"]
        elif label not in ("Номер","Заявка"):result[unknown_key(f["index"],label)]=f["cell"]
    return result

def compare_value(c):
    k=c["kind"]
    if k in ("missing","blank"):return None
    if k=="number":
        d=Decimal(c["value"])
        return (0,d)
    if k in ("date","datetime","time"):return (1,str(c["value"]))
    return (2,cell_text(c).casefold())

def ordered(rows,config):
    keys=[{"key":k,"direction":"asc"} for k in config["groups"]]+config["sorts"]
    if not keys:return rows
    def compare(a,b):
        for s in keys:
            x=compare_value(a["cells"].get(s["key"],typed(None)));y=compare_value(b["cells"].get(s["key"],typed(None)))
            if x is None or y is None:
                if x is not y:return 1 if x is None else -1
                continue
            if x!=y:return (-1 if x<y else 1)*(1 if s["direction"]=="asc" else -1)
        return (a["id"]>b["id"])-(a["id"]<b["id"])
    return sorted(rows,key=cmp_to_key(compare))

class ExportStore:
    def __init__(self,manager):self.manager=manager;self.production=ProductionStore(manager)
    def columns(self,scope):
        scope=uuid(scope)
        with self.production.read() as conn:return catalog(self.production,scope,conn)

    def collect(self,scope,config):
        scope=uuid(scope)
        expires=monotonic()+25
        def checkpoint():
            if monotonic()>expires:raise ExportLimit('export_query_deadline')
        # Read-only query may consume PG temp space under existing configured
        # temp_file_limit and infrastructure headroom; guard rejects unsafe FS.
        with self.manager.paths.open() as root,self.manager.transaction() as conn:
            self.manager._capacity(conn,root)
        with self.production.read() as conn:
            fields=catalog(self.production,scope,conn)
            cfg=normalize_config(config,fields)
            kwargs=dict(cfg["filters"])
            if not cfg["current_view"]:kwargs.setdefault("presence","all")
            from zoneinfo import ZoneInfo
            today=datetime.now(ZoneInfo("Europe/Samara")).date()
            kwargs.update(categories=cfg["categories"],selected=cfg["selected"],connection=conn,samples=False,reference_date=today)
            first=self.production.query(scope,limit=50,offset=0,**kwargs)
            if first["total"]>MAX_PRODUCTS:raise ExportLimit("too_many_products_narrow_filters")
            products=list(first["rows"])
            for offset in range(50,first["total"],50):
                checkpoint()
                products.extend(self.production.query(scope,limit=50,offset=offset,**kwargs)["rows"])
            if cfg["unit"]=="product" and len(products)*len(cfg["columns"])>MAX_CELLS:raise ExportLimit("export_cell_limit")
            rows=[];size=0;observations=0
            keys={c["key"] for c in cfg["columns"]}|{s["key"] for s in cfg["sorts"]}|set(cfg["groups"])
            for p in products:
                checkpoint()
                pid=p["product_id"]
                comment=None
                if "comment" in keys:
                    r=conn.execute("SELECT body FROM product_comments WHERE product_id=%s ORDER BY created_at DESC,id DESC LIMIT 1",(pid,)).fetchone()
                    comment=r["body"] if r else None
                local=local_cells(p,comment)
                obs=[];offset=0
                while True:
                    checkpoint()
                    page=self.production.observations(scope,pid,p["last_projection_id"],offset,5,connection=conn,section=kwargs.get("section",""))
                    if observations+page["total"]>MAX_ROWS:raise ExportLimit("too_many_observations")
                    if cfg["unit"]=="observation" and (observations+page["total"])*len(cfg["columns"])>MAX_CELLS:raise ExportLimit("export_cell_limit")
                    for o in page["observations"]:
                        cells=local|observation_cells(o)
                        cells["observation"]=typed(f"{o['sheet']}:{o['row']}")
                        cells["observation_count"]=typed("1","number")
                        cells["product_count"]=typed("1","number")
                        cells={k:v for k,v in cells.items() if k in keys}
                        size+=len(canonical(cells))
                        if size>MAX_BYTES:raise ExportLimit("export_payload_limit")
                        obs.append({"id":f"{pid}:{p['last_projection_id']}:{o['sheet']}:{o['row']}","label":f"{o['sheet']}:{o['row']}","cells":cells})
                    offset+=len(page["observations"])
                    if offset>=page["total"]:break
                observations+=len(obs)
                if cfg["unit"]=="observation":rows.extend(obs)
                else:
                    cells={k:aggregate([o["cells"].get(k,typed(None)) for o in obs],[o["label"] for o in obs]) for k in keys}
                    if "observation_count" in keys:cells["observation_count"]=typed(str(len(obs)),"number")
                    if "product_count" in keys:cells["product_count"]=typed("1","number")
                    rows.append({"id":str(pid),"order":p["order_key"],"number":p["number"],"observation_count":len(obs),"cells":cells})
            if cfg["unit"]=="order":
                by={}
                for row in rows:by.setdefault(row["order"],[]).append(row)
                rows=[]
                for key,members in by.items():
                    labels=[r["number"] for r in members]
                    cells={k:aggregate([r["cells"].get(k,typed(None)) for r in members],labels,
                                       force_context=(k=="quantity" and len(members)>1)) for k in keys}
                    if "observation_count" in keys:cells["observation_count"]=typed(str(sum(r["observation_count"] for r in members)),"number")
                    if "product_count" in keys:cells["product_count"]=typed(str(len(members)),"number")
                    rows.append({"id":key,"cells":cells})
            checkpoint()
            rows=ordered(rows,cfg)
            # Never return a preview token for text that Excel cannot represent.
            for row in rows:
                for c in cfg["columns"]:
                    value=cell_text(row["cells"].get(c["key"],typed(None)))
                    if len(value.encode("utf-16-le"))//2>32767:raise ExportLimit("xlsx_cell_text_limit_use_observation_unit")
            if len(rows)*len(cfg["columns"])>MAX_CELLS or sum(len(canonical(r["cells"])) for r in rows)>MAX_BYTES:
                raise ExportLimit("export_payload_limit")
            current=first["current"]
            meta={k:plain(v) for k,v in (current or {}).items()}
            token=sha256(canonical({"scope":str(scope),"current":meta,"policy":VERSION,"config":cfg,
                                    "rows":rows,"products":[str(p["product_id"]) for p in products]})).hexdigest()
            return {"token":token,"policy":VERSION,"current":meta,"scope":str(scope),"config":cfg,"rows":rows,
                    "product_ids":[str(p["product_id"]) for p in products],"total":len(rows)}

    def preview(self,scope,config):
        report=self.collect(scope,config)
        return {k:v for k,v in report.items() if k!="rows"}|{"rows":report["rows"][:20],
                "warning":"Выполнение определяется по явно введённой фактической дате или настроенным ручным статусам. Неизвестный статус и отсутствие не означают выполнение или невыполнение."}
