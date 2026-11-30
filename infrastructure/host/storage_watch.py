"""Low-cost independent host watcher for project tree changes.

Do not watch PGDATA/WAL or Docker layers recursively; they are separately
measured infrastructure. Hints coalesce, no per-file event persistence.
"""
import argparse,json,os,select,signal,time,stat
from pathlib import Path
from uuid import uuid4
from backend.app.storage.watcher import Watch
from backend.app.storage.catalog import CATEGORIES,MANAGED
from backend.app.storage.paths import Paths
from backend.app.storage.host import _open_root,_mount_id
from infrastructure.host.settings import read_config
OUT=Path("/run/polygraph-watch")
MAX_WATCHES=2048
stop=False

def publish(value):
    data=json.dumps(value,separators=(",",":")).encode()
    if len(data)>4096:raise RuntimeError("watch snapshot bound")
    fd=_open_root(str(OUT))
    try:
        tmp="watch.json.new"
        try:
            s=os.stat(tmp,dir_fd=fd,follow_symlinks=False)
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1:raise RuntimeError("unsafe watcher staging")
            os.unlink(tmp,dir_fd=fd)
        except FileNotFoundError:pass
        f=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644,dir_fd=fd)
        with os.fdopen(f,"wb") as stream:stream.write(data)
        os.replace(tmp,"watch.json",src_dir_fd=fd,dst_dir_fd=fd)
    finally:os.close(fd)

def targets(c):
    root=c["STORAGE_ROOT"]
    # Watch managed dirs + their parents, and config/releases top-level.
    # Unknown subdirs still cause a dirty hint on parent change and are
    # discovered by the independent full scan; not recursively trusted.
    paths={root,c["CONFIG_ROOT"],str(Path(c["CONFIG_ROOT"]).parent/"releases")}
    for k in MANAGED:
        p=Path(root)/CATEGORIES[k].path
        paths.update([str(p),str(p.parent)])
    return sorted(paths)

def build(c):
    w=Watch()
    try:
        with Paths(c["STORAGE_ROOT"],identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False) as root:
            for p in targets(c):
                if w.count>=MAX_WATCHES:raise RuntimeError("watch count")
                if p.startswith(c["STORAGE_ROOT"]+"/") or p==c["STORAGE_ROOT"]:
                    fd=_open_root(p)
                    try:
                        if _mount_id(fd)!=_mount_id(root):raise RuntimeError("nested watch mount")
                    finally:os.close(fd)
                w.add(p)
        return w
    except BaseException:w.close();raise

def main():
    parser=argparse.ArgumentParser();parser.add_argument("--config",required=True);args=parser.parse_args()
    c=read_config(args.config);boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    run=str(uuid4());generation=0;overflow=0;events=0;watch=None;last=0;status="unavailable"
    def shutdown(*_):
        global stop
        stop=True
    signal.signal(signal.SIGTERM,shutdown);signal.signal(signal.SIGINT,shutdown)
    try:
        while not stop:
            changed=False
            try:
                if watch is None:
                    watch=build(c);generation+=1;changed=True;status="measured"
                if select.select([watch.fd],[],[],2)[0]:
                    d=watch.drain();events+=d["events"];overflow+=d["overflow"]
                    if d["events"] or d["backlog"]:generation+=1;changed=True
                    if d["rebuild"] or d["backlog"]:
                        watch.close();watch=None;status="rescan_required"
                # Mount/identity validation periodically even if no events.
                with Paths(c["STORAGE_ROOT"],identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False):pass
            except Exception:
                if watch:watch.close();watch=None
                status="unavailable";generation+=1;changed=True
                time.sleep(2)
            now=time.monotonic()
            if (changed and now-last>=2) or now-last>=30 or status=="rescan_required":
                publish({"storage_id":c["STORAGE_ID"],"boot_id":boot,"run":run,"generation":generation,
                         "overflow_count":overflow,"event_count":events,"status":status,
                         "watch_count":watch.count if watch else 0,"measured_monotonic":now})
                last=now
    finally:
        if watch:watch.close()
if __name__=="__main__":main()
