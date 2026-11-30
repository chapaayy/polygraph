"""Independent systemd timer; fixed mailbox, bounded durable results."""
import argparse,json,os,time,subprocess,sys
from datetime import datetime,timezone
from pathlib import Path
from uuid import UUID,uuid4
from backend.app.storage.backup_contract import DEFAULT,policy
from backend.app.storage.catalog import CATEGORIES,MIB,PG_OPERATIONAL_HEADROOM
from backend.app.storage.host import _open_root,filesystem,_mount_id
from backend.app.storage.paths import Paths
from backend.app.storage.policy import reserve_for
from infrastructure.host.settings import read_config
from infrastructure.host.storage_policy import read as read_policy
from infrastructure.host.full_backup import run,inventory,folder,read_json
from infrastructure.host.backup import pg
OUT=Path("/run/polygraph-host")
NAME="backup-state.json"
MAX=64*1024

def replace(p,value,mode):
    data=json.dumps(value,separators=(",",":"),allow_nan=False).encode()
    if len(data)>MAX:raise RuntimeError("backup state bound")
    fd=_open_root(str(p.parent));tmp=p.name+".new"
    try:
        try:
            import stat
            s=os.stat(tmp,dir_fd=fd,follow_symlinks=False)
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0:raise RuntimeError("unsafe state staging")
            os.unlink(tmp,dir_fd=fd)
        except FileNotFoundError:pass
        x=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode,dir_fd=fd)
        with os.fdopen(x,"wb") as stream:
            os.fchmod(stream.fileno(),mode);stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,p.name,src_dir_fd=fd,dst_dir_fd=fd);os.fsync(fd)
    finally:os.close(fd)

def mailbox(config):
    sql="""SELECT json_build_object('policy',(SELECT row_to_json(p) FROM backup_policy p WHERE singleton),
       'request',(SELECT row_to_json(c) FROM backup_control c WHERE singleton))"""
    return json.loads(pg(config,"psql","-XAt","-U","postgres","-d","polygraph","-v","ON_ERROR_STOP=1","-c",sql,capture_output=True,text=True).stdout)

def persist(c,state):
    root=c["STORAGE_ROOT"];p=Path(root)/CATEGORIES["system"].path/NAME
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False) as rootfd:
        fd=_open_root(str(p.parent))
        try:
            if _mount_id(fd)!=_mount_id(rootfd):raise RuntimeError("system mount")
        finally:os.close(fd)
        fs=filesystem(str(p.parent))
        if fs.available<16*MIB or fs.inode_available<32:
            raise RuntimeError("backup state reserve")
        replace(p,state,0o600)
    replace(OUT/NAME,state,0o644)

def tick(config):
    c=read_config(config)
    root=c["STORAGE_ROOT"];path=Path(root)/CATEGORIES["system"].path/NAME
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False):
        try:state=read_json(path)
        except FileNotFoundError:state={"history":[],"last_schedule":datetime.now(timezone.utc).date().isoformat(),"request_id":None,"status":"idle"}
    state["storage_id"]=c["STORAGE_ID"]
    try:box=mailbox(config)
    except Exception:
        replace(OUT/NAME,{**state,"status":"unavailable"},0o644);return
    p=box["policy"];settings=policy({k:p[k] for k in DEFAULT})
    r=box["request"];request=r.get("request_id")
    now=datetime.now(timezone.utc);day=now.date().isoformat()
    manual=bool(request and (request!=state.get("request_id") or state.get("status")=="running" and state.get("origin")=="manual"))
    due=settings["enabled"] and now.hour>=settings["hour_utc"] and state.get("last_schedule")!=day
    if not manual and not due:
        if not path.exists():persist(c,state)
        else:replace(OUT/NAME,state,0o644)
        return
    action=r["action"] if manual else "create"
    if action not in ("create","verify"):raise RuntimeError("invalid backup action")
    uid=str(UUID(r["backup_id"])) if action=="verify" else None
    if manual:operation=str(UUID(request))
    elif state.get("status")=="running" and state.get("schedule_day")==day:operation=state["operation_id"]
    else:operation=str(uuid4())
    state.update(status="running",origin="manual" if manual else "schedule",operation_id=operation,action=action,backup_id=uid,actor=r.get("actor") if manual else "scheduler",started_at=time.time())
    if manual:state["request_id"]=request
    else:state["schedule_day"]=day
    persist(c,state)
    try:
        result=run(config,action,uid,settings["keep"],operation_id=operation)
        state.update(status="success",result=result,error=None)
    except BlockingIOError:
        # Keep running state and retry later, never treat active downloads or
        # imports as failed backups. Bounded by schedule/manual request.
        return
    except Exception as exc:
        state.update(status="failed",error=type(exc).__name__,result=None)
    # An independent guard may have observed our exclusive root lock and
    # refused writes. Refresh AFTER the lock has been released, before
    # reporting the operation complete. Preserve real backup result.
    try:
        subprocess.run([sys.executable,"-m","infrastructure.host.guard","--config",config],check=True,timeout=60,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        state["guard_refresh"]="complete"
    except Exception:state["guard_refresh"]="unavailable"
    if not manual:state["last_schedule"]=day
    state["finished_at"]=time.time()
    state["history"]=(state.get("history",[])+[{k:state.get(k) for k in ("operation_id","action","status","error","finished_at","result","backup_id","actor","origin")}])[-16:]
    persist(c,state)

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--config",required=True);a=parser.parse_args()
    # Timer and manual systemctl start are serialized by systemd. Root
    # flock in run also excludes standalone CLI and updater.
    if os.geteuid()!=0:raise RuntimeError("root required")
    try:tick(a.config)
    except BlockingIOError:pass
if __name__=="__main__":main()
