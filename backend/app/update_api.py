"""Fixed typed update requests. Web app never executes host commands."""
import json,os,re
from uuid import uuid4
from fastapi import APIRouter,Request
from pydantic import BaseModel,Field
from .production_api import errors
from .data.local import RevisionConflict
from .storage.manager import InsufficientStorage
from .storage.catalog import MIB
TERMINAL={"idle","checked","success","rolled_back","failed","forward_required","recovery_required"}
def read_state(manager):
    try:
        with open("/run/polygraph-host/updater-state.json","rb") as f:b=f.read(65537)
        if len(b)>65536:raise ValueError("state bound")
        state=json.loads(b)
        if state["storage_id"]!=manager.paths.identity:raise ValueError("state identity")
        return state
    except Exception:return {"phase":"unavailable","history":[]}
def status(manager):
    import psycopg
    from psycopg.rows import dict_row
    result={"host":read_state(manager),"current":os.environ.get("RELEASE_ID"),"request":None}
    try:
        with psycopg.connect(manager.dsn,connect_timeout=3,row_factory=dict_row,options="-c statement_timeout=5000") as c:
            result["request"]=c.execute("SELECT * FROM update_control WHERE singleton").fetchone()
    except psycopg.Error:pass
    return result
def queue(manager,action,target,actor):
    h=read_state(manager)
    if h["phase"] not in TERMINAL or h["phase"] in ("forward_required","recovery_required"):raise RevisionConflict("updater_not_idle")
    if action=="apply" and ((h.get("available") or {}).get("channel")=="test" or not target or not re.fullmatch("[a-f0-9]{40}",target) or target!=(h.get("available") or {}).get("sha") or not (h.get("available") or {}).get("update")):raise RevisionConflict("release_not_checked")
    with manager.paths.open(blocking=False) as root,manager.transaction() as conn:
        s=os.fstatvfs(root)
        if s.f_bavail*(s.f_frsize or s.f_bsize)<16*MIB or s.f_favail<32:raise InsufficientStorage("update mailbox headroom")
        r=conn.execute("SELECT request_id FROM update_control WHERE singleton FOR UPDATE").fetchone()
        if r["request_id"] and str(r["request_id"])!=h.get("request_id"):raise RevisionConflict("update_pending")
        uid=uuid4()
        conn.execute("UPDATE update_control SET request_id=%s,action=%s,release=%s,actor=%s,requested_at=now() WHERE singleton",(uid,action,target,actor))
    return {"id":uid}
class Apply(BaseModel):
    release:str=Field(pattern="^[a-f0-9]{40}$")
def router(admin,same_origin,storage):
    api=APIRouter(prefix="/api/updates")
    @api.get("")
    def get(request:Request):
        admin(request);return status(storage())
    @api.post("/check",status_code=202)
    def check(request:Request):
        user=admin(request);same_origin(request)
        with errors():return queue(storage(),"check",None,user["actor"])
    @api.post("/apply",status_code=202)
    def apply(body:Apply,request:Request):
        user=admin(request);same_origin(request)
        with errors():return queue(storage(),"apply",body.release,user["actor"])
    return api
