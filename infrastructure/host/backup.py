"""Initial bounded PostgreSQL backup and isolated restore verification.

Does not yet provide whole-system disaster recovery (config/TLS/external copy
are stage 8). Never restore into live DB or delete last verified backup.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import time
import stat
import subprocess
from uuid import uuid4,UUID

from backend.app.storage.paths import Paths
from backend.app.storage.catalog import CATEGORIES, MIB, PG_OPERATIONAL_HEADROOM
from backend.app.storage.host import _open_root, _mount_id, GIB
from infrastructure.host.settings import read_config
from infrastructure.host.storage_policy import read as read_policy
from infrastructure.host.preflight import check,validate_tree

MAX_DUMP=512*MIB
MAX_LOCAL=1536*MIB
MAX_BACKUPS=3

def sync_dir(p):
    fd=_open_root(str(p))
    try: os.fsync(fd)
    finally: os.close(fd)

def write_json(p,value):
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w") as f:
        json.dump(value,f,separators=(",",":"))
        f.flush();os.fsync(f.fileno())
    sync_dir(p.parent)

def pg(config,*args,**kw):
    cmd=["docker","compose","--env-file",config,"exec","-T","postgres",*args]
    return subprocess.run(cmd,check=True,timeout=180,**kw)

def dbsize(config):
    out=pg(config,"psql","-XAt","-U","postgres","-d","postgres","-v","ON_ERROR_STOP=1",
           "-c","SELECT pg_database_size('polygraph')",capture_output=True,text=True)
    return int(out.stdout.strip())

def verify(config, dump, target):
    # UUID-derived, never an externally chosen database or the live database.
    if not target.startswith("polygraph_verify_") or len(target)!=49 or not all(c in "0123456789abcdef" for c in target[17:]):
        raise ValueError("invalid isolated restore target")
    created=False
    try:
        pg(config,"createdb","-U","postgres","--template=template0",target)
        created=True
        with open(dump,"rb") as f:
            pg(config,"pg_restore","-U","postgres","--exit-on-error","--no-owner","--no-acl","-d",target,stdin=f,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        result=pg(config,"psql","-XAt","-U","postgres","-d",target,"-v","ON_ERROR_STOP=1",
                  "-c","SELECT count(*) FROM storage_objects",capture_output=True,text=True)
        if result.stdout.strip()!="0":
            raise RuntimeError("temporary storage registry data present in backup")
        exists=pg(config,"psql","-XAt","-U","postgres","-d",target,"-v","ON_ERROR_STOP=1",
                  "-c","SELECT to_regclass('public.import_confirmations') IS NOT NULL",capture_output=True,text=True)
        if exists.stdout.strip()=="t":
            confirmations=pg(config,"psql","-XAt","-U","postgres","-d",target,"-v","ON_ERROR_STOP=1",
                             "-c","SELECT count(*) FROM import_confirmations",capture_output=True,text=True)
            if confirmations.stdout.strip()!="0": raise RuntimeError("temporary confirmation data present in backup")
        # Verify migration metadata survived.
        pg(config,"psql","-XAt","-U","postgres","-d",target,"-v","ON_ERROR_STOP=1",
           "-c","SELECT version_num FROM alembic_version",stdout=subprocess.DEVNULL)
    finally:
        if created:
            pg(config,"dropdb","-U","postgres","--if-exists",target)

def checksum(path):
    h=hashlib.sha256()
    with open(path,"rb") as f:
        while chunk:=f.read(MIB): h.update(chunk)
    return h.hexdigest()

def validate_backup(folder):
    # Root-only directory; never follow externally supplied paths.
    if folder.is_symlink() or not folder.is_dir(): raise RuntimeError("invalid backup folder")
    for name in ("manifest.json","database.dump"):
        st=(folder/name).lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1: raise RuntimeError("invalid backup file")
    manifest=json.loads((folder/"manifest.json").read_text())
    dump=folder/"database.dump"
    if not manifest.get("verified") or dump.stat().st_size!=manifest["bytes"] or checksum(dump)!=manifest["sha256"]:
        raise RuntimeError("backup verification failed")
    return dump

def recover(config,pending):
    if not pending.exists(): return
    if pending.is_symlink() or not pending.is_dir(): raise RuntimeError("unexpected pending backup")
    if not (pending/"intent.json").is_file() or (pending/"intent.json").is_symlink():
        raise RuntimeError("unidentified pending backup; manual investigation required")
    meta=json.loads((pending/"intent.json").read_text())
    target="polygraph_verify_"+UUID(meta["id"]).hex
    if any(p.name not in {"intent.json","database.dump","manifest.json"} or p.is_symlink() or not p.is_file() for p in pending.iterdir()):
        raise RuntimeError("unknown pending backup content")
    pg(config,"dropdb","-U","postgres","--if-exists",target)
    for p in pending.iterdir(): p.unlink()
    pending.rmdir();sync_dir(pending.parent)

def run(config,action,backup_id=None):
    c=read_config(config);root=c["STORAGE_ROOT"];policy=read_policy(c)[1]
    if (Path(c["CONFIG_ROOT"])/"update-in-progress").exists():raise RuntimeError("update maintenance active")
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(exclusive=True,blocking=False) as fd:
        validate_tree(fd,root)
        directory=Path(root)/CATEGORIES["scheduled"].path
        pending=directory/".pending"
        if action=="recover":
            recover(config,pending);return
        if action=="verify":
            recover(config,pending)
            folder=directory/str(UUID(backup_id))
            dump=validate_backup(folder)
            # A previous backup can be larger than the current live database.
            meta=json.loads((folder/"manifest.json").read_text())
            original_size=meta.get("database_bytes",MAX_DUMP)
            if type(original_size) is not int or not 0<original_size<=MAX_DUMP:
                raise RuntimeError("invalid backup database size metadata")
            check([(root,PG_OPERATIONAL_HEADROOM+3*max(dbsize(config),original_size)+128*MIB,4096)],policy)
            identity=uuid4()
            pending.mkdir(mode=0o700);sync_dir(directory)
            write_json(pending/"intent.json",{"id":str(identity)})
            try:
                verify(config,dump,"polygraph_verify_"+identity.hex)
            finally:
                recover(config,pending)
            print("ISOLATED_RESTORE_OK")
            return
        recover(config,pending)
        # Fail closed on unknown entries; retention is explicit, never delete verified copies here.
        existing=[]
        for p in directory.iterdir():
            if p.name=='full':
                # Stage8 encrypted copies have their own bounded pool and retention.
                continue
            UUID(p.name)
            existing.append(validate_backup(p))
        if len(existing)>=MAX_BACKUPS or sum(p.stat().st_size for p in existing)+MAX_DUMP>MAX_LOCAL:
            raise RuntimeError("local backup retention budget full")
        size=dbsize(config)
        if size>MAX_DUMP: raise RuntimeError("database exceeds initial backup budget")
        check([(root,PG_OPERATIONAL_HEADROOM+MAX_DUMP+3*size+128*MIB,8192)],policy)
        identity=uuid4()
        pending.mkdir(mode=0o700)
        sync_dir(directory)
        write_json(pending/"intent.json",{"id":str(identity)})
        dump=pending/"database.dump"
        target="polygraph_verify_"+identity.hex
        # The child can never write directly to disk beyond this bounded sink.
        proc=subprocess.Popen(["docker","compose","--env-file",config,"exec","-T","postgres",
              "pg_dump","-U","postgres","-d","polygraph","-Fc","--no-owner","--no-acl",
              "--exclude-table-data=public.storage_objects","--exclude-table-data=public.import_confirmations"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        try:
            total=0
            deadline=time.monotonic()+180
            with open(dump,"xb") as f, selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ)
                while True:
                    remaining=deadline-time.monotonic()
                    if remaining<=0 or not selector.select(remaining): raise TimeoutError("pg_dump timeout")
                    chunk=os.read(proc.stdout.fileno(),MIB)
                    if not chunk: break
                    total+=len(chunk)
                    if total>MAX_DUMP: raise RuntimeError("dump exceeds byte budget")
                    # Re-evaluate free space during stream, including restore peak.
                    check([(root,PG_OPERATIONAL_HEADROOM+len(chunk)+3*size+128*MIB,4096)],policy)
                    f.write(chunk)
                f.flush();os.fsync(f.fileno())
            if proc.wait(timeout=180)!=0: raise RuntimeError("pg_dump failed")
            verify(config,dump,target)
            write_json(pending/"manifest.json",{"id":str(identity),"bytes":total,"database_bytes":size,"sha256":checksum(dump),"verified":True})
            os.rename(pending,directory/str(identity))
            sync_dir(directory)
            print("BACKUP_VERIFIED",identity)
        except BaseException:
            if proc.poll() is None: proc.kill();proc.wait()
            # If DB is unavailable, durable intent remains. Never clean verified copies.
            try: recover(config,pending)
            except Exception: pass
            raise
        finally:
            proc.stdout.close()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    parser.add_argument("action",choices=("create","verify","recover"))
    parser.add_argument("--id")
    args=parser.parse_args()
    if args.action=="verify" and not args.id: parser.error("--id required")
    run(args.config,args.action,args.id)

if __name__=="__main__": main()
