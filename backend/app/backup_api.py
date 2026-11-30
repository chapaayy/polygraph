"""Admin-only encrypted backup download and bounded host requests."""
from contextlib import ExitStack
from pathlib import Path
from uuid import UUID,uuid4
import json,os,stat,threading,time
from fastapi import APIRouter,HTTPException,Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel
from .production_api import errors
from .data.local import RevisionConflict
from .data.write import admitted
from .storage.backup_contract import MAX_BUNDLE,policy,DEFAULT
from .storage.host import _open_root,_mount_id
from .storage.manager import InsufficientStorage
from .storage.catalog import MIB

DIRECTORY="/backup-downloads"
DOWNLOAD=threading.Lock()

def state(manager):
    try:
        with open("/run/polygraph-host/backup-state.json","rb") as f:b=f.read(65537)
        if len(b)>65536:raise ValueError("state bound")
        result=json.loads(b)
        if result["storage_id"]!=manager.paths.identity:raise ValueError("state identity")
        return result
    except Exception:return {"status":"unavailable","history":[]}

def read_manifest(directory,uid):
    fd=os.open(str(uid),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=directory)
    try:
        if _mount_id(fd)!=_mount_id(directory):raise ValueError("nested backup mount")
        f=os.open("manifest.json",os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
        with os.fdopen(f,"rb") as stream:
            s=os.fstat(stream.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1 or s.st_size>65536:raise ValueError("manifest")
            m=json.load(stream)
        if m["format"]!="polygraph-full-v1" or m["id"]!=str(uid) or not m["verified"] or not 0<m["bytes"]<=MAX_BUNDLE:raise ValueError("backup metadata")
        return m
    finally:os.close(fd)

def copies():
    fd=_open_root(DIRECTORY)
    try:
        rows=[]
        with os.scandir(fd) as entries:
            for e in entries:
                if e.name in (".pending",".deleting"):continue
                if len(rows)>=4:raise ValueError("backup count bound")
                uid=UUID(e.name)
                if str(uid)!=e.name:raise ValueError("backup id")
                rows.append(read_manifest(fd,uid))
        return sorted(rows,key=lambda m:m["created_at"],reverse=True)
    finally:os.close(fd)

def read(manager):
    import psycopg
    from psycopg.rows import dict_row
    result={"host":state(manager),"copies":[],"inventory_status":"unavailable","policy":None,"request":None}
    try:result["copies"]=copies();result["inventory_status"]="available"
    except Exception:pass
    try:
        with psycopg.connect(manager.dsn,connect_timeout=3,row_factory=dict_row,options="-c statement_timeout=5000") as c:
            result["policy"]=c.execute("SELECT * FROM backup_policy WHERE singleton").fetchone()
            result["request"]=c.execute("SELECT * FROM backup_control WHERE singleton").fetchone()
    except psycopg.Error:pass
    return result

class Settings(BaseModel):
    revision:int
    enabled:bool
    hour_utc:int
    keep:int

class Verify(BaseModel):
    id:UUID

def queue(manager,action,uid,actor):
    # bounded metadata writes; a backup itself checks full reserve on host.
    with manager.paths.open(blocking=False) as root,manager.transaction() as conn:
        s=os.fstatvfs(root)
        if s.f_bavail*(s.f_frsize or s.f_bsize)<16*MIB or s.f_favail<32:raise InsufficientStorage("backup mailbox")
        row=conn.execute("SELECT * FROM backup_control WHERE singleton FOR UPDATE").fetchone()
        h=state(manager)
        if row["request_id"] and (h.get("request_id")!=str(row["request_id"]) or h.get("status")=="running"):raise RevisionConflict("backup_pending")
        if action=="verify" and not any(m["id"]==str(uid) for m in copies()):raise KeyError("backup")
        request=uuid4()
        conn.execute("UPDATE backup_control SET request_id=%s,action=%s,backup_id=%s,actor=%s,requested_at=now() WHERE singleton",(request,action,uid,actor))
    return {"id":request}

def download(manager,uid):
    if not DOWNLOAD.acquire(blocking=False):raise HTTPException(409,"backup_download_busy")
    stack=ExitStack()
    try:
        stack.callback(DOWNLOAD.release)
        stack.enter_context(manager.paths.open(blocking=False))
        root=_open_root(DIRECTORY);stack.callback(os.close,root)
        m=read_manifest(root,uid)
        folder=os.open(str(uid),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=root);stack.callback(os.close,folder)
        if _mount_id(folder)!=_mount_id(root):raise ValueError("nested backup mount")
        fd=os.open("bundle.gpg",os.O_RDONLY|os.O_NOFOLLOW,dir_fd=folder)
        stream=stack.enter_context(os.fdopen(fd,"rb"))
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1 or s.st_size!=m["bytes"] or _mount_id(fd)!=_mount_id(root):raise ValueError("bundle identity")
        def chunks():
            deadline=time.monotonic()+600
            try:
                while b:=stream.read(MIB):
                    if time.monotonic()>deadline:raise TimeoutError("backup download deadline")
                    yield b
            finally:stack.close()
        return StreamingResponse(chunks(),media_type="application/octet-stream",headers={"Content-Disposition":f'attachment; filename="polygraph-{uid}.tar.gpg"',"Content-Length":str(s.st_size),"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","X-Backup-SHA256":m["sha256"]},background=BackgroundTask(stack.close))
    except BaseException:stack.close();raise

def router(admin,same_origin,storage):
    api=APIRouter(prefix="/api/backups")
    @api.get("")
    def status(request:Request):
        admin(request)
        return read(storage())
    @api.put("/policy")
    def update(body:Settings,request:Request):
        admin(request);same_origin(request)
        with errors(),admitted(storage(),1024,1) as (conn,check):
            value=policy({"enabled":body.enabled,"hour_utc":body.hour_utc,"keep":body.keep})
            row=conn.execute("UPDATE backup_policy SET enabled=%s,hour_utc=%s,keep=%s,revision=revision+1 WHERE singleton AND revision=%s RETURNING revision",(value["enabled"],value["hour_utc"],value["keep"],body.revision)).fetchone()
            if not row:raise RevisionConflict("backup_policy_changed")
            return row
    @api.post("/create",status_code=202)
    def create(request:Request):
        user=admin(request);same_origin(request)
        with errors():return queue(storage(),"create",None,user["actor"])
    @api.post("/verify",status_code=202)
    def verify(body:Verify,request:Request):
        user=admin(request);same_origin(request)
        with errors():return queue(storage(),"verify",body.id,user["actor"])
    @api.get("/{uid}/download")
    def get(uid:UUID,request:Request):
        admin(request)
        with errors():return download(storage(),uid)
    return api
