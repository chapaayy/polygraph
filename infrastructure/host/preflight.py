"""Independent host resource preflight. No DB connection or Docker socket in API.

A successful check is not a reservation after this process exits. Actual updater
must hold the same exclusive root flock through the write/rollback window.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
from collections import defaultdict
from backend.app.storage.host import filesystem, _open_root, _mount_id, GIB
from backend.app.storage.paths import Paths
from backend.app.storage.catalog import CATEGORIES, MIB, PG_OPERATIONAL_HEADROOM
from infrastructure.host.settings import read_config
from backend.app.storage.policy import DEFAULT,reserve_for
from infrastructure.host.storage_policy import read as read_policy

def docker_root():
    result=subprocess.run(["docker","info","--format","{{.DockerRootDir}}"],capture_output=True,text=True,timeout=20,check=True)
    path=result.stdout.strip()
    if not path.startswith("/") or not os.path.isdir(path): raise RuntimeError("Docker root unknown")
    return os.path.realpath(path)

def check(paths,policy=None):
    """Sum peak growth across targets on the same device, reserve only once."""
    groups=defaultdict(lambda:{"bytes":0,"inodes":0,"paths":[]})
    for path,b,i in paths:
        if b<0 or i<0: raise ValueError("negative growth")
        m=filesystem(path)
        g=groups[m.device]
        g["bytes"]+=b;g["inodes"]+=i;g["paths"].append(path)
        if "fs" not in g or m.available<g["fs"].available: g["fs"]=m
    out=[]
    for g in groups.values():
        m=g["fs"]
        rb=reserve_for(m.total,policy or DEFAULT);ri=max(1024,(m.inode_total+19)//20)
        ok=m.available-rb-g["bytes"]>=0 and m.inode_available-ri-g["inodes"]>=0
        out.append({"paths":g["paths"],"available":m.available,"inode_available":m.inode_available,
                    "reserve":rb,"peak_growth":g["bytes"],"inode_reserve":ri,"peak_inodes":g["inodes"],"allowed":ok})
    if not all(r["allowed"] for r in out):
        print(json.dumps(out))
        raise RuntimeError("resource preflight refused")
    return out

def validate_tree(root_fd,root):
    for c in CATEGORIES.values():
        fd=_open_root(str(Path(root)/c.path))
        try:
            if _mount_id(fd)!=_mount_id(root_fd) or os.fstat(fd).st_dev!=os.fstat(root_fd).st_dev:
                raise RuntimeError("unexpected nested storage mount")
        finally: os.close(fd)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    parser.add_argument("--mode",choices=("start","install","update"),required=True)
    args=parser.parse_args()
    c=read_config(args.config);root=c["STORAGE_ROOT"]
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(exclusive=True,blocking=False) as fd:
        validate_tree(fd,root)
        docker=docker_root()
        # Standard Docker/containerd layout only. Nonstandard external mounts
        # require explicit reviewed configuration before update.
        targets=[(root,PG_OPERATIONAL_HEADROOM+(512*MIB if args.mode=="start" else 2*GIB),4096),
                 (str(Path(c["CONFIG_ROOT"]).parent),128*MIB,2048),
                 ("/",128*MIB,2048),
                 (docker,128*MIB if args.mode=="start" else 4*GIB,50000)]
        if os.path.isdir("/var/lib/containerd"):
            targets.append(("/var/lib/containerd",128*MIB if args.mode=="start" else 2*GIB,50000))
        print(json.dumps(check(targets,read_policy(c)[1])))
    print("HOST_PREFLIGHT_OK")

if __name__=="__main__": main()
