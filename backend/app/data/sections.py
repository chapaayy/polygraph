"""Bounded global section configuration, independent of production identities."""
import re
from psycopg.types.json import Jsonb
from .codec import canonical,text
from .local import RevisionConflict
from .write import admitted

DEFAULT=[
    {"id":"digital","name":"Цифра","color":"#3b82f6","operations":[]},
    {"id":"offset","name":"Офсет","color":"#8b5cf6","operations":[]},
    {"id":"postpress","name":"Постпечать","color":"#d97706","operations":[]},
]

def config(conn):
    row=conn.execute("SELECT revision,config FROM production_section_settings WHERE singleton").fetchone()
    return {"revision":row["revision"],"sections":row["config"]} if row else {"revision":0,"sections":[dict(s,operations=[]) for s in DEFAULT]}

def operations_for(conn,section):
    if not section:return None
    for s in config(conn)["sections"]:
        if s["id"]==section:return s["operations"]
    raise KeyError("section")

def validate(sections):
    if type(sections) is not list or len(sections)>24:raise ValueError("sections")
    ids=set();names=set();assigned=set()
    for s in sections:
        if type(s) is not dict or set(s)!={"id","name","color","operations"}:raise ValueError("section shape")
        if type(s["id"]) is not str or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",s["id"]) or s["id"] in ids:raise ValueError("section id")
        name=text(s["name"],100,empty=False)
        if not name.strip() or name.casefold() in names:raise ValueError("section name")
        if type(s["color"]) is not str or not re.fullmatch(r"#[0-9a-fA-F]{6}",s["color"]):raise ValueError("section color")
        ids.add(s["id"]);names.add(name.casefold())
        if type(s["operations"]) is not list or len(s["operations"])>500:raise ValueError("operations")
        for op in s["operations"]:
            text(op,300,empty=False)
            if not op.strip() or op in assigned:raise ValueError("duplicate or empty operation")
            assigned.add(op)
    if len(assigned)>500 or len(canonical(sections))>180000:raise ValueError("section settings limit")
    return sections

def inventory(manager,include_operations=False):
    from .production import ProductionStore
    with ProductionStore(manager).read() as conn:
        result=config(conn)
        if include_operations:
            rows=conn.execute("""SELECT DISTINCT ob.operation_label FROM scope_product_state st
                 JOIN operation_observations ob ON ob.product_id=st.product_id AND ob.projection_id=st.last_projection_id
                 WHERE st.presence='present' AND ob.operation_label IS NOT NULL AND btrim(ob.operation_label)<>''
                 ORDER BY ob.operation_label LIMIT 1001""").fetchall()
            result["operations"]=[r["operation_label"] for r in rows[:1000]]
            result["truncated"]=len(rows)>1000
        return result

def save(manager,sections,revision,actor):
    sections=validate(sections);text(actor,200,empty=False)
    if type(revision) is not int or revision<0:raise ValueError("revision")
    with admitted(manager,len(canonical(sections))+1024,1) as (conn,check):
        current=config(conn)
        if current["revision"]!=revision:raise RevisionConflict("section_settings_changed")
        if current["sections"]==sections:return current
        conn.execute("""INSERT INTO production_section_settings(singleton,revision,config,actor) VALUES(true,%s,%s,%s)
           ON CONFLICT(singleton) DO UPDATE SET revision=excluded.revision,config=excluded.config,actor=excluded.actor,updated_at=now()""",(revision+1,Jsonb(sections),actor))
    return {"revision":revision+1,"sections":sections}
