"""Root-only persistent policy. One bounded env file is also Compose input.

The DB mailbox is untrusted. Only numeric allowlisted settings and a UUID
may enter this file. No commands, paths or arbitrary environment variables.
"""
import os,stat
from pathlib import Path
from uuid import UUID
from backend.app.storage.policy import DEFAULT,validate,reserve_for
from backend.app.storage.host import filesystem,_open_root
from backend.app.storage.catalog import MIB,PG_OPERATIONAL_HEADROOM

NAME="storage-policy.env"
ZERO="00000000-0000-0000-0000-000000000000"
KEYS={"POLYGRAPH_RESERVE_GIB","POLYGRAPH_TEMP_POOL_MIB","POLYGRAPH_LOG_MAX_SIZE","POLYGRAPH_LOG_MAX_FILE","POLYGRAPH_POLICY_ID"}

def read(c):
    p=Path(c["CONFIG_ROOT"])/NAME
    try:fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    except FileNotFoundError:return ZERO,DEFAULT.copy()
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0 or s.st_mode&0o077:raise RuntimeError("unsafe policy file")
        data=os.read(fd,2049)
        if len(data)>2048:raise ValueError("policy size")
    finally:os.close(fd)
    values={}
    for line in data.decode("ascii").splitlines():
        k,sep,v=line.partition("=")
        if not sep or k not in KEYS or k in values:raise ValueError("policy format")
        values[k]=v
    if set(values)!=KEYS:raise ValueError("policy keys")
    size=values["POLYGRAPH_LOG_MAX_SIZE"]
    if not size.endswith("m"):raise ValueError("log size")
    return str(UUID(values["POLYGRAPH_POLICY_ID"])),validate({
        "reserve_gib":int(values["POLYGRAPH_RESERVE_GIB"]),"temp_pool_mib":int(values["POLYGRAPH_TEMP_POOL_MIB"]),
        "log_mib":int(size[:-1]),"log_files":int(values["POLYGRAPH_LOG_MAX_FILE"])})

def write(c,uid,value,*,initial=False):
    uid=str(UUID(str(uid)));p=validate(value);root=c["CONFIG_ROOT"]
    fs=filesystem(root);sf=filesystem(c["STORAGE_ROOT"])
    _,old=read(c)
    recovery=p["reserve_gib"]<old["reserve_gib"]
    floor=16*MIB if recovery else reserve_for(fs.total,old)+(PG_OPERATIONAL_HEADROOM if fs.device==sf.device else 0)+MIB
    inode_floor=32 if recovery else max(1024,(fs.inode_total+19)//20)+2
    if fs.available<floor or fs.inode_available<inode_floor:
        raise RuntimeError("policy storage reserve")
    data=(f"POLYGRAPH_RESERVE_GIB={p['reserve_gib']}\nPOLYGRAPH_TEMP_POOL_MIB={p['temp_pool_mib']}\n"
          f"POLYGRAPH_LOG_MAX_SIZE={p['log_mib']}m\nPOLYGRAPH_LOG_MAX_FILE={p['log_files']}\nPOLYGRAPH_POLICY_ID={uid}\n").encode("ascii")
    dirfd=_open_root(root)
    tmp=NAME+".new"
    try:
        # Only the single known root-owned policy staging file is eligible.
        try:
            s=os.stat(tmp,dir_fd=dirfd,follow_symlinks=False)
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1 or s.st_mode&0o077:raise RuntimeError("unsafe policy staging")
            os.unlink(tmp,dir_fd=dirfd)
        except FileNotFoundError:pass
        fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dirfd)
        with os.fdopen(fd,"wb") as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,NAME,src_dir_fd=dirfd,dst_dir_fd=dirfd)
        os.fsync(dirfd)
    finally:os.close(dirfd)
