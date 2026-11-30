"""Atomic plan-only bulk edits; preserve other local fields and audit."""
from datetime import date
from psycopg.types.json import Jsonb
from .codec import canonical,text
from .snapshots import uuid
from .local import RevisionConflict
from .write import admitted

def set_plans(manager,items,*,actor,kind,plan_date=None,note=None):
    text(actor,200,empty=False)
    if kind=="date":
        if type(plan_date) is not date or note is not None: raise ValueError("exact date required")
    elif kind=="note":
        if plan_date is not None:raise ValueError("note is not date")
        text(note,2000,empty=False)
    elif kind=="cleared":
        if plan_date is not None or note is not None:raise ValueError("clear has no value")
    else:raise ValueError("plan kind")
    if type(items) is not list or not 1<=len(items)<=100:raise ValueError("bulk limit")
    selected={}
    for item in items:
        if type(item) is not dict or set(item)!={"product_id","revision"}:raise ValueError("item")
        pid=uuid(item["product_id"]);rev=item["revision"]
        if pid in selected or type(rev) is not int or rev<0:raise ValueError("duplicate or invalid revision")
        selected[pid]=rev
    with admitted(manager,len(canonical({"kind":kind,"date":plan_date.isoformat() if plan_date else None,"note":note}))*len(selected)+1024,len(selected)*2) as (conn,check):
        existing=conn.execute("SELECT id FROM products WHERE id=ANY(%s) ORDER BY id FOR UPDATE",(list(selected),)).fetchall()
        if len(existing)!=len(selected):raise KeyError("product_not_found")
        states={r["product_id"]:r for r in conn.execute("SELECT * FROM product_local_state WHERE product_id=ANY(%s) FOR UPDATE",(list(selected),))}
        if any((states[pid]["revision"] if pid in states else 0)!=rev for pid,rev in selected.items()):
            raise RevisionConflict("local_state_revision_changed")
        results=[]
        for i,pid in enumerate(sorted(selected)):
            old=states.get(pid);revision=selected[pid]+1
            if old and (old["plan_kind"],old["plan_date"],old["plan_note"])==(kind,plan_date,note):
                results.append({"product_id":pid,"revision":selected[pid]});continue
            state={"plan_kind":kind,"plan_date":plan_date.isoformat() if plan_date else None,"plan_note":note,
                   **{k:old[k] if old else None for k in ("priority","manual_status","assignment")}}
            if old:conn.execute("UPDATE product_local_state SET revision=%s,plan_kind=%s,plan_date=%s,plan_note=%s WHERE product_id=%s",(revision,kind,plan_date,note,pid))
            else:conn.execute("INSERT INTO product_local_state(product_id,revision,plan_kind,plan_date,plan_note) VALUES(%s,%s,%s,%s,%s)",(pid,revision,kind,plan_date,note))
            conn.execute("INSERT INTO product_local_history(product_id,revision,actor,state) VALUES(%s,%s,%s,%s)",(pid,revision,actor,Jsonb(state)))
            results.append({"product_id":pid,"revision":revision})
            if i%16==0:check()
        return results

def preferences(manager,actor,settings=None,revision=None):
    from .production import COLUMNS,GROUPS
    from psycopg.rows import dict_row
    import psycopg
    text(actor,200,empty=False)
    if settings is None:
        with psycopg.connect(manager.dsn,connect_timeout=5,row_factory=dict_row) as conn:
            row=conn.execute("SELECT revision,settings FROM user_preferences WHERE actor=%s",(actor,)).fetchone()
            return row or {"revision":0,"settings":None}
    if type(settings) is not dict or set(settings)!={"columns","sort","direction","group","scope"}:raise ValueError("preferences shape")
    allowed=set(dict(COLUMNS))
    cols=settings["columns"]
    if type(cols) is not list or not 1<=len(cols)<=len(allowed):raise ValueError("columns")
    seen=set()
    for c in cols:
        if type(c) is not dict or set(c)!={"key","width","visible"} or c["key"] not in allowed or c["key"] in seen or type(c["visible"]) is not bool or type(c["width"]) is not int or not 70<=c["width"]<=600:raise ValueError("column preferences")
        seen.add(c["key"])
    if not any(c["visible"] for c in cols):raise ValueError("at least one visible column")
    if settings["sort"] not in allowed or settings["direction"] not in ("asc","desc") or settings["group"] not in GROUPS:raise ValueError("sort/group preferences")
    if settings["scope"] is not None:uuid(settings["scope"])
    if type(revision) is not int or revision<0 or len(canonical(settings))>8192:raise ValueError("preference revision")
    with admitted(manager,8192,1) as (conn,check):
        old=conn.execute("SELECT revision FROM user_preferences WHERE actor=%s FOR UPDATE",(actor,)).fetchone()
        if (old["revision"] if old else 0)!=revision:raise RevisionConflict("preferences_changed")
        conn.execute("""INSERT INTO user_preferences(actor,revision,settings) VALUES(%s,%s,%s)
           ON CONFLICT(actor) DO UPDATE SET revision=excluded.revision,settings=excluded.settings,updated_at=now()""",(actor,revision+1,Jsonb(settings)))
    return {"revision":revision+1,"settings":settings}
