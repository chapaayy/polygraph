"""Create installation identity and protected secrets once, never replace them."""
import argparse
import os
from pathlib import Path
import secrets
from uuid import uuid4
from backend.app.auth import password_hash
from backend.app.storage.catalog import CATEGORIES, MANAGED
from backend.app.storage.host import _open_root, _mount_id
from infrastructure.host.settings import canonical, domain, read_config
from infrastructure.host.storage_policy import NAME,ZERO,write as write_policy
from backend.app.storage.policy import DEFAULT

def durable_write(path, data, mode):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    try:
        os.fchmod(fd,mode)
        with os.fdopen(fd,"w") as stream:
            stream.write(data+"\n")
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        parent=_open_root(str(Path(path).parent))
        try: os.fsync(parent)
        finally: os.close(parent)

def check_mount(root):
    fd=_open_root(str(root))
    try:
        parent=_open_root(str(root.parent))
        try:
            if _mount_id(fd)==_mount_id(parent): raise RuntimeError("required storage mount missing")
        finally: os.close(parent)
    finally: os.close(fd)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--install",required=True)
    parser.add_argument("--storage",required=True)
    parser.add_argument("--domain",required=True)
    parser.add_argument("--release",required=True)
    parser.add_argument("--require-mount",action="store_true")
    args=parser.parse_args()
    base=Path(canonical(args.install));root=Path(canonical(args.storage))
    domain(args.domain)
    # Check before any data directories or marker are created.
    if args.require_mount: check_mount(root)
    config=base/"config"; env=config/"deployment.env"
    if env.exists():
        old=read_config(env)
        if (old["DOMAIN"],old["STORAGE_ROOT"],old["RELEASE_ID"],old["REQUIRE_MOUNT"])!=(args.domain,str(root),args.release,str(int(args.require_mount))):
            raise RuntimeError("existing deployment differs; use approved updater")
        from backend.app.storage.paths import Paths
        with Paths(str(root),identity=old["STORAGE_ID"],require_mount=args.require_mount).open(): pass
        for name in ("db_password","pg_super_password","admin_hash","session_key"):
            if not (config/"secrets"/name).is_file(): raise RuntimeError("existing secret missing")
        if not (config/NAME).exists():write_policy(old,ZERO,DEFAULT,initial=True)
        for k in ("scheduled","pre_update"):
            from infrastructure.host.full_backup import secure_dir
            secure_dir(root/CATEGORIES[k].path/"full",0o755)
            os.chmod(root/CATEGORIES[k].path/"full",0o755)
        return
    if config.exists() and any(config.iterdir()):
        raise RuntimeError("incomplete existing config; inspect manually")
    if root.exists() and any(p.name!="lost+found" for p in root.iterdir()):
        raise RuntimeError("nonempty unregistered storage root")
    base.mkdir(parents=True,exist_ok=True)
    config.mkdir(mode=0o700,exist_ok=True)
    os.chmod(config,0o700)
    secret_dir=config/"secrets";secret_dir.mkdir(mode=0o700)
    root.mkdir(parents=True,exist_ok=True)
    os.chmod(root,0o755)
    identity=str(uuid4())
    durable_write(root/".polygraph-storage",identity,0o444)
    for category,c in CATEGORIES.items():
        p=root/c.path
        p.mkdir(parents=True,exist_ok=True)
        if category in MANAGED:
            os.chown(p,10001,10001);os.chmod(p,0o700)
        else:
            os.chmod(p,0o700)
    for k in ("scheduled","pre_update"):
        (root/CATEGORIES[k].path/"full").mkdir(mode=0o755)
        os.chmod(root/CATEGORIES[k].path/"full",0o755)
    # Traversable parents for explicitly mounted managed directories; private children.
    for parent in ("app","temporary"):
        os.chmod(root/parent,0o755)
    # PostgreSQL parent and Caddy parent must not expose contents to app UID.
    os.chmod(root/"infrastructure",0o700)
    os.chmod(root/"backups",0o700)
    os.chmod(root/"system",0o700)
    for leaf in ("data","config"):
        (root/"infrastructure/caddy"/leaf).mkdir(mode=0o700)
    initial=secrets.token_urlsafe(24)
    values={"db_password":secrets.token_hex(32),"pg_super_password":secrets.token_hex(32),
            "admin_hash":password_hash(initial),"session_key":secrets.token_hex(32)}
    for name,value in values.items():
        # Host directory 0700; only necessary individual files mounted in containers.
        durable_write(secret_dir/name,value,0o444)
    bootstrap=Path("/run/polygraph-bootstrap")
    bootstrap.mkdir(mode=0o700,exist_ok=True)
    if bootstrap.is_symlink() or bootstrap.stat().st_uid!=0 or bootstrap.stat().st_mode & 0o077:
        raise RuntimeError("unsafe bootstrap directory")
    durable_write(bootstrap/"initial-admin-password",initial,0o400)
    values={"DOMAIN":args.domain,"STORAGE_ROOT":str(root),"CONFIG_ROOT":str(config),
            "STORAGE_ID":identity,"RELEASE_ID":args.release,"REQUIRE_MOUNT":str(int(args.require_mount))}
    durable_write(env,"\n".join(f"{k}={v}" for k,v in values.items()),0o600)
    write_policy(values,ZERO,DEFAULT,initial=True)
    print("New administrator password: read root-only",bootstrap/"initial-admin-password")

if __name__=="__main__": main()
