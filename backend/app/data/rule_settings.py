"""Small typed rule vocabulary. Unknown remains unknown by default."""
from uuid import uuid4
from .codec import canonical,text
from .snapshots import uuid
from .normalize import RULE
from .write import admitted
from psycopg.types.json import Jsonb
DEFAULT={"new_days":0,"completed_statuses":[],"incomplete_statuses":[]}
MAX_VERSIONS=32

def validate(config):
    if type(config) is not dict or set(config)!=set(DEFAULT):raise ValueError("rule settings")
    n=config["new_days"]
    if type(n) is not int or not 0<=n<=30:raise ValueError("new days")
    result={"new_days":n}
    for key in ("completed_statuses","incomplete_statuses"):
        v=config[key]
        if type(v) is not list or len(v)>20:raise ValueError("status list")
        values=[text(x,100,empty=False) for x in v]
        if any(not x.strip() for x in values) or len(set(values))!=len(values):raise ValueError("status list")
        result[key]=sorted(values)
    if set(result["completed_statuses"])&set(result["incomplete_statuses"]):raise ValueError("overlapping statuses")
    return result

def get_settings(conn,scope,uid):
    if uid is None:return DEFAULT.copy()
    row=conn.execute("SELECT config FROM rule_settings WHERE scope_id=%s AND id=%s",(scope,uuid(uid))).fetchone()
    if not row:raise KeyError("rule settings")
    return validate(row["config"])

def active(conn,scope):
    row=conn.execute("SELECT settings_id FROM scope_rule_current WHERE scope_id=%s",(scope,)).fetchone()
    return row["settings_id"] if row else None

def rule_for(uid):
    return RULE.copy() if uid is None else {**RULE,"status_version":"settings-"+str(uuid(uid))}

def classify(status,config):
    if status in config["completed_statuses"]:return "completed"
    if status in config["incomplete_statuses"]:return "incomplete"
    return "unknown"

def save(manager,scope,name,config,actor):
    scope=uuid(scope);text(name,100,empty=False);text(actor,200,empty=False)
    config=validate(config)
    with admitted(manager,len(canonical(config))+1024,1) as (conn,check):
        if not conn.execute("SELECT 1 FROM source_scopes WHERE id=%s",(scope,)).fetchone():raise KeyError("scope")
        rows=conn.execute("SELECT id,config FROM rule_settings WHERE scope_id=%s",(scope,)).fetchall()
        for row in rows:
            if row["config"]==config:return {"id":row["id"],"reused":True}
        if len(rows)>=MAX_VERSIONS:raise ValueError("rule_version_limit")
        uid=uuid4()
        conn.execute("INSERT INTO rule_settings(id,scope_id,name,config,actor) VALUES(%s,%s,%s,%s,%s)",(uid,scope,name,Jsonb(config),actor))
        return {"id":uid,"reused":False}
