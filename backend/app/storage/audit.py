"""Independent bounded physical attribution across disjoint roots.

Never follow symlinks, never traverse nested mount IDs, never sum an inode
twice. Hardlinks outside coverage and shared-extent FS remain unattributed.
Logical and allocated sizes are distinct. No paths from outside the project
are returned. Live scans are explicitly non-transactional.
"""
from collections import defaultdict
from dataclasses import asdict
import os,stat,time
from .host import _open_root,_mount_id,filesystem
from .catalog import CATEGORIES

MAX_ENTRIES=50000
MAX_SECONDS=20
PREFIXES={tuple(v.path.split("/")):k for k,v in CATEGORIES.items()}

def storage_category(parts):
    if not parts or parts==(".polygraph-storage",):return "structure"
    for prefix,key in PREFIXES.items():
        if parts[:len(prefix)]==prefix:return key
    if any(prefix[:len(parts)]==parts for prefix in PREFIXES):return "structure"
    return "unknown_storage"

def audit_roots(roots,*,max_entries=MAX_ENTRIES,deadline_seconds=MAX_SECONDS):
    # roots [(canonical path, category)]; storage splits by catalog.
    if not roots or len(roots)>64:raise ValueError("audit roots")
    paths=[p for p,_ in roots]
    for i,p in enumerate(paths):
        if any(i!=j and (p==q or p.startswith(q.rstrip("/")+"/")) for j,q in enumerate(paths)):
            raise ValueError("overlapping audit roots")
    start=time.monotonic();entries=0;excluded=0;symlinks=0
    inodes={};before={};errors=[];coverage=[]
    def walk(fd,root_dev,root_mount,parts,category,depth):
        nonlocal entries,excluded,symlinks
        entries+=1
        if entries>max_entries or depth>64 or time.monotonic()-start>deadline_seconds:
            raise RuntimeError("audit scan limit")
        s=os.fstat(fd)
        if s.st_dev!=root_dev or _mount_id(fd)!=root_mount:
            excluded+=1;return
        cat=storage_category(parts) if category=="storage" else category
        key=(s.st_dev,s.st_ino)
        value=inodes.get(key)
        shape=(s.st_blocks*512,s.st_size,s.st_nlink,stat.S_ISDIR(s.st_mode),s.st_mode)
        if value is None:
            value=inodes[key]={"shape":shape,"cats":set(),"links":0,"changed":False}
        elif shape!=value["shape"]:value["changed"]=True
        value["cats"].add(cat);value["links"]+=1
        if stat.S_ISLNK(s.st_mode):symlinks+=1
        if not stat.S_ISDIR(s.st_mode):return
        directory=os.open(".",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
        try:
            with os.scandir(directory) as children:
                for entry in children:
                    child=os.open(entry.name,os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=directory)
                    try:walk(child,root_dev,root_mount,parts+(entry.name,),category,depth+1)
                    finally:os.close(child)
        finally:os.close(directory)
    for path,category in roots:
        try:
            fs=filesystem(path)
            before.setdefault(fs.device,(path,fs))
            fd=_open_root(path)
            try:walk(fd,fs.device,_mount_id(fd),(),category,0)
            finally:os.close(fd)
            coverage.append({"category":category,"status":"measured","device":fs.device})
        except (OSError,RuntimeError,ValueError) as exc:
            errors.append({"category":category,"error":type(exc).__name__})
            coverage.append({"category":category,"status":"incomplete"})
            # Partial totals must not be used as complete attribution.
            break
    groups=defaultdict(lambda:defaultdict(lambda:{"allocated":0,"logical":0,"inodes":0}))
    shared=external=changed=0
    for (dev,ino),v in inodes.items():
        allocated,logical,nlinks,isdir,_=v["shape"]
        if v["changed"]:
            cat="unstable";changed+=1
        elif not isdir and nlinks!=v["links"]:
            cat="external_hardlinks";external+=1
        elif len(v["cats"])>1:
            cat="shared_project" if "unknown_storage" not in v["cats"] else "unknown_storage";shared+=1
        else:cat=next(iter(v["cats"]))
        g=groups[dev][cat];g["allocated"]+=allocated;g["logical"]+=logical;g["inodes"]+=1
    devices=[]
    for dev,(path,old) in before.items():
        try:now=filesystem(path)
        except Exception:
            errors.append({"category":"filesystem","error":"unavailable"});continue
        cats=dict(groups[dev])
        exclusive=sum(v["allocated"] for k,v in cats.items() if k not in ("unknown_storage","external_hardlinks","unstable"))
        attributed=exclusive if now.fs_type=="ext4" and not errors and not excluded and not changed else None
        # A changing filesystem is not a comparable physical snapshot even if
        # its known category sum looks reasonable.
        stable=(old.used,old.free,old.inode_free)==(now.used,now.free,now.inode_free)
        # A compatible complete scan can provide an explicitly provisional
        # estimate even when capacity changed; never label it exact.
        other=now.used-attributed if attributed is not None else None
        discrepancy=other if other is not None and other<0 else None
        devices.append({"device":dev,"filesystem":asdict(now),"categories":cats,
            "project_allocated":attributed,"known_allocated_estimate":exclusive,
            "system_other":None if other is None or other<0 else other+now.reserved_blocks_bytes,
            "discrepancy":discrepancy,"before_after_equal":stable,
            "status":"incomplete" if errors or excluded else "unverified_live" if stable else "changed_during_scan"})
    return {"devices":devices,"coverage":coverage,"errors":errors,"entries":entries,
            "excluded_mounts":excluded,"symlinks":symlinks,"cross_category_inodes":shared,
            "external_hardlinks":external,"changed_inodes":changed,"measured_at":time.time(),
            "duration_seconds":time.monotonic()-start,"consistency":"unverified_live"}

def deleted_open(*,max_fds=30000,max_processes=4096,seconds=4):
    start=time.monotonic();seen={};n=0;denied=0;complete=True;processes=0
    for pid in os.scandir("/proc"):
        if not pid.name.isdecimal():continue
        processes+=1
        if processes>max_processes or time.monotonic()-start>seconds:complete=False;break
        try:
            with os.scandir(f"/proc/{pid.name}/fd") as fds:
                for fd in fds:
                    n+=1
                    if n>max_fds or time.monotonic()-start>seconds:complete=False;break
                    try:
                        s=os.stat(fd.path)
                        if stat.S_ISREG(s.st_mode) and s.st_nlink==0:
                            seen[(s.st_dev,s.st_ino)]=(s.st_blocks*512,s.st_size)
                    except (FileNotFoundError,ProcessLookupError):pass
                    except PermissionError:denied+=1
        except (FileNotFoundError,ProcessLookupError):pass
        except PermissionError:denied+=1
        if not complete:break
    bydev=defaultdict(lambda:{"allocated":0,"logical":0,"inodes":0})
    for (dev,_),(a,l) in seen.items():
        d=bydev[dev];d["allocated"]+=a;d["logical"]+=l;d["inodes"]+=1
    return {"devices":dict(bydev),"fd_count":n,"permission_denied":denied,
            "status":"measured" if complete and not denied else "partial",
            "note":"host-wide diagnostic; not added to project or filesystem usage"}
