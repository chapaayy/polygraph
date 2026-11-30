"""Admin read models and narrow cleanup controls.

Fresh statvfs and registry counters; independent host scan remains explicit
about coverage/time. Unknown files never become cleanup candidates.
"""
from datetime import datetime,timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import json,os,time
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from .catalog import MANAGED,CATEGORIES,MIB
from .manager import Object
from .host import filesystem
from .guard import snapshot
from .policy import validate,DEFAULT
from ..data.write import admitted
from ..data.codec import canonical,text
from ..data.local import RevisionConflict

def registry(manager):
    with psycopg.connect(manager.dsn,connect_timeout=3,row_factory=dict_row,
                         options="-c statement_timeout=5000") as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows=conn.execute("""SELECT category,state,count(*) n,sum(logical_bytes) logical,
                sum(allocated_bytes) allocated,sum(remaining_bytes) reserved_bytes,sum(remaining_inodes) reserved_inodes
                FROM storage_objects GROUP BY category,state ORDER BY category,state""").fetchall()
            active=conn.execute("""SELECT id,category,state,logical_bytes,allocated_bytes,remaining_bytes,remaining_inodes,
                updated_at,expires_at,error_code FROM storage_objects ORDER BY updated_at DESC,id LIMIT 100""").fetchall()
            control=conn.execute("SELECT * FROM storage_control WHERE singleton").fetchone()
            events=conn.execute("SELECT id,actor,category,created_at,result FROM storage_cleanup_events ORDER BY created_at DESC LIMIT 20").fetchall()
    return {"groups":rows,"objects":active,"control":control,"cleanup_history":events,
            "reserved_bytes":sum(int(x["reserved_bytes"] or 0) for x in rows),
            "reserved_inodes":sum(int(x["reserved_inodes"] or 0) for x in rows),
            "measured_at":time.time()}

def live(manager):
    host=snapshot(manager.paths.identity)
    result={"host_guard":host,"registry_status":"unavailable","filesystem":None,
            "registry":None,"categories":None,"history":None,"history_status":"unavailable"}
    try:
        from dataclasses import asdict
        with manager.paths.open(blocking=False):result["filesystem"]=asdict(filesystem(manager.paths.root))
    except Exception:pass
    try:
        result["registry"]=registry(manager);result["registry_status"]="available"
    except Exception:pass
    try:
        with open("/run/polygraph-host/metrics-history.json","rb") as stream:
            data=stream.read(256*1024+1)
        if len(data)>256*1024:raise ValueError("history bound")
        result["history"]=json.loads(data);result["history_status"]=host.get("history_status","unavailable")
    except Exception:pass
    return result

def request_refresh(manager):
    # Tiny bounded operational mailbox may work in critical mode, unlike
    # business writes. Never create it without PG or a validated data mount.
    with manager.paths.open(blocking=False) as root,manager.transaction() as conn:
        s=os.fstatvfs(root)
        if s.f_bavail*(s.f_frsize or s.f_bsize)<16*MIB or s.f_favail<32:
            from .manager import InsufficientStorage
            raise InsufficientStorage("operational metadata headroom")
        row=conn.execute("SELECT refresh_id,refresh_at,now()-refresh_at<interval '15 seconds' recent FROM storage_control WHERE singleton FOR UPDATE").fetchone()
        host=snapshot(manager.paths.identity)
        pending=row["refresh_id"] and (str(row["refresh_id"])!=host.get("refresh_id") or host.get("refresh_state")=="running")
        if row["recent"] or pending:return {"id":row["refresh_id"],"reused":True}
        uid=uuid4()
        conn.execute("UPDATE storage_control SET refresh_id=%s,refresh_at=now() WHERE singleton",(uid,))
    return {"id":uid,"reused":False}

def request_policy(manager,value,actor,expected,replace_pending=None):
    value=validate(value);text(actor,200,empty=False)
    host=snapshot(manager.paths.identity)
    if host.get("status")!="measured" or not host.get("policy_id"):raise RevisionConflict("host_policy_unavailable")
    if str(expected)!=host["policy_id"]:raise RevisionConflict("storage_policy_changed")
    # Reject impossible configured floors before queuing. Increasing a
    # feasible reserve may intentionally put the app into read-only mode.
    from .policy import reserve_for
    for fs in host.get("filesystems",{}).values():
        if reserve_for(fs["total"],value)+fs.get("infrastructure_headroom",0)+64*MIB>=fs["total"]:
            raise ValueError("reserve exceeds filesystem capacity")
    # Same small operational mailbox, permitting recovery from an excessive
    # configured reserve without weakening the absolute metadata floor.
    with manager.paths.open(blocking=False) as root,manager.transaction() as conn:
        s=os.fstatvfs(root)
        if s.f_bavail*(s.f_frsize or s.f_bsize)<16*MIB or s.f_favail<32:
            from .manager import InsufficientStorage
            raise InsufficientStorage("operational metadata headroom")
        row=conn.execute("SELECT policy_id FROM storage_control WHERE singleton FOR UPDATE").fetchone()
        pending=row["policy_id"] and str(row["policy_id"])!=host["policy_id"]
        if pending and str(row["policy_id"])!=str(replace_pending):raise RevisionConflict("storage_policy_pending")
        if not pending and value==host.get("policy"):return {"id":host["policy_id"],"unchanged":True}
        uid=uuid4()
        conn.execute("UPDATE storage_control SET policy_id=%s,policy_config=%s,policy_actor=%s,policy_expected_id=%s,policy_at=now() WHERE singleton",(uid,Jsonb(value),actor,expected))
    return {"id":uid,"unchanged":False}

def candidates(manager,category):
    # Caller holds the category exclusive flock. Existing leases/writers
    # prevent this acquisition. Only known expired or abandoned intents.
    with manager.transaction() as conn:
        return conn.execute("""SELECT id,state,inode,allocated_bytes,logical_bytes,updated_at,expires_at
            FROM storage_objects WHERE category=%s AND
            (expires_at<=now() OR state IN ('reserved','staging','deleting'))
            ORDER BY expires_at,id LIMIT 128""",(category,)).fetchall()

def descriptor(rows,category):
    values=[{k:str(v) if k in ("id","updated_at","expires_at") else v for k,v in row.items()} for row in rows]
    return {"category":category,"count":len(rows),"estimated_allocated":sum(row["allocated_bytes"] for row in rows),
            "items":[{"id":str(r["id"]),"state":r["state"],"reason":"abandoned_intent" if r["state"] in ("reserved","staging","deleting") else "expired"} for r in rows],
            "token":sha256(canonical([category,values])).hexdigest()}

def cleanup_preview(manager,category):
    if category not in MANAGED:raise ValueError("managed category")
    try:
        with manager.paths.open(blocking=False) as root,manager.paths.category(root,category,exclusive=True,blocking=False):
            return {**descriptor(candidates(manager,category),category),"status":"ready"}
    except BlockingIOError:return {"category":category,"status":"busy","token":None}

def cleanup_apply(manager,category,token,actor):
    if category not in MANAGED:raise ValueError("managed category")
    text(actor,200,empty=False)
    try:
        with manager.paths.open(blocking=False) as root,manager.paths.category(root,category,exclusive=True,blocking=False) as directory:
            rows=candidates(manager,category);view=descriptor(rows,category)
            if view["token"]!=token:raise RevisionConflict("cleanup_preview_changed")
            before=os.fstatvfs(directory);deleted=0;errors=0
            for row in rows:
                try:deleted+=int(manager._remove(directory,Object(row["id"],category),expired_only=False))
                except OSError:errors+=1
                except Exception as exc:
                    from .paths import UnsafeStorage
                    if isinstance(exc,UnsafeStorage):errors+=1
                    else:raise
            after=os.fstatvfs(directory)
            unit=after.f_frsize or after.f_bsize
            result={"deleted":deleted,"errors":errors,"estimated_allocated":view["estimated_allocated"],
                 "available_before":before.f_bavail*(before.f_frsize or before.f_bsize),
                 "available_after":after.f_bavail*unit,
                 "available_delta":after.f_bavail*unit-before.f_bavail*(before.f_frsize or before.f_bsize)}
            # Each physical unlink already uses durable intent. Technical log
            # is bounded; do not prevent emergency cleanup due to disk guard.
            try:
                with manager.transaction() as conn:
                    conn.execute("INSERT INTO storage_cleanup_events(id,actor,category,result) VALUES(%s,%s,%s,%s)",(uuid4(),actor,category,Jsonb(result)))
                    conn.execute("DELETE FROM storage_cleanup_events WHERE id IN (SELECT id FROM storage_cleanup_events ORDER BY created_at DESC,id DESC OFFSET 100)")
                result["audit"]="recorded"
            except psycopg.Error:result["audit"]="unavailable"
            return result
    except BlockingIOError:raise RevisionConflict("cleanup_category_busy")
