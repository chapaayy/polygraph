"""Hourly/daily bounded independent telemetry, no business data.

Stored in the existing system category; current display copy is /run. Both
are atomically replaced, never create a missing root or follow symlinks.
"""
import json,os,stat,time
from pathlib import Path
from backend.app.storage.host import _open_root,filesystem,_mount_id
from backend.app.storage.catalog import CATEGORIES,PG_OPERATIONAL_HEADROOM,MIB
from backend.app.storage.policy import reserve_for
from backend.app.storage.paths import Paths
NAME="metrics-history.json"
MAX=256*1024

def read_at(fd,name=NAME):
    try:f=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
    except FileNotFoundError:return {"hourly":[],"daily":[]}
    try:
        s=os.fstat(f)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0:raise ValueError("unsafe history")
        with os.fdopen(f,"rb",closefd=False) as stream:data=stream.read(MAX+1)
        if len(data)>MAX:raise ValueError("history bound")
        result=json.loads(data)
        if set(result)!={"hourly","daily"} or not isinstance(result["hourly"],list) or not isinstance(result["daily"],list) or len(result["hourly"])>168 or len(result["daily"])>30:
            raise ValueError("history structure")
        return result
    finally:os.close(f)

def replace_at(fd,value,mode=0o600):
    data=json.dumps(value,separators=(",",":"),allow_nan=False).encode()
    if len(data)>MAX:raise RuntimeError("history byte limit")
    tmp=NAME+".new"
    try:
        s=os.stat(tmp,dir_fd=fd,follow_symlinks=False)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1:raise RuntimeError("unsafe history staging")
        os.unlink(tmp,dir_fd=fd)
    except FileNotFoundError:pass
    f=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode,dir_fd=fd)
    with os.fdopen(f,"wb") as stream:
        os.fchmod(stream.fileno(),mode);stream.write(data);stream.flush();os.fsync(stream.fileno())
    os.replace(tmp,NAME,src_dir_fd=fd,dst_dir_fd=fd);os.fsync(fd)

def sample(current):
    audit=current.get("details",{}).get("project_audit",{}).get("value",{})
    # Attribute only if scan and fast resource readings are contemporaneous.
    recent=abs(current["measured_at"]-current.get("details_at",0))<=60
    bydev={x["device"]:x for x in audit.get("devices",[])} if recent else {}
    values=[]
    seen=set()
    for name,fs in current.get("filesystems",{}).items():
        if fs["device"] in seen:continue
        seen.add(fs["device"]);a=bydev.get(fs["device"],{})
        values.append({"device":fs["device"],"total":fs["total"],"used":fs["used"],"available":fs["available"],
           "inode_available":fs["inode_available"],"project":a.get("project_allocated"),
           "project_estimate":a.get("known_allocated_estimate"),"reserve":fs["reserve"],
           "status":a.get("status","not_measured")})
    return {"at":int(current["measured_at"]),"filesystems":values}

def append(history,point):
    result={k:list(history[k]) for k in ("hourly","daily")}
    for k,period,limit in (("hourly",3600,168),("daily",86400,30)):
        rows=result[k];bucket=point["at"]//period
        if not rows or rows[-1]["at"]//period<bucket:
            rows.append(point)
            result[k]=rows[-limit:]
    return result

def update(c,current,out):
    if not current.get("filesystems"):return "unavailable"
    root=c["STORAGE_ROOT"]
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False) as rootfd:
        folder=str(Path(root)/CATEGORIES["system"].path)
        fd=_open_root(folder)
        try:
            s=os.fstat(fd)
            if _mount_id(fd)!=_mount_id(rootfd) or s.st_dev!=os.fstat(rootfd).st_dev or s.st_uid!=0 or s.st_mode&0o022:
                raise RuntimeError("unsafe history directory")
            old=read_at(fd);new=append(old,sample(current))
            if new!=old:
                fs=filesystem(folder)
                if fs.available<reserve_for(fs.total,current["policy"])+PG_OPERATIONAL_HEADROOM+2*MAX or fs.inode_available<max(1024,(fs.inode_total+19)//20)+2:
                    return "reserve_refused"
                replace_at(fd,new)
            # Avoid writes each timer tick; hydrate /run on reboot or new bucket.
            dest=_open_root(str(out))
            try:
                if new!=read_at(dest):replace_at(dest,new,0o644)
            finally:os.close(dest)
        finally:os.close(fd)
    return "available"
