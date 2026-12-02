"""Independent, bounded host resource measurements. No dependency on app or PG.

Physical PGDATA includes WAL and indexes; component measurements are diagnostic
and must never be added to the total. Docker attribution is incomplete.
"""
import argparse
import fcntl
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import stat
import time
from backend.app.storage.host import filesystem,measure_tree,GIB,_open_root
from backend.app.storage.catalog import CATEGORIES, PG_OPERATIONAL_HEADROOM
from backend.app.storage.audit import audit_roots,deleted_open
from backend.app.storage.paths import Paths
from infrastructure.host.settings import read_config
from infrastructure.host.preflight import docker_root,validate_tree
from infrastructure.host.storage_policy import read as read_policy,write as write_policy
from backend.app.storage.policy import reserve_for,validate as validate_policy
from infrastructure.host.storage_history import update as history_update

OUT=Path("/run/polygraph-host")
MAX_SNAPSHOT=64*1024

def command(args,timeout=10):
    return subprocess.run(args,capture_output=True,text=True,check=True,timeout=timeout).stdout.strip()

def entry(fn):
    try: return {"status":"measured","value":fn()}
    except Exception as exc: return {"status":"unavailable","error":type(exc).__name__}

def resources(c,policy=None):
    if policy is None:policy=read_policy(c)[1]
    root=c["STORAGE_ROOT"]
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False) as fd:
        validate_tree(fd,root)
    targets={"os":"/","storage":root,"deployment":str(Path(c["CONFIG_ROOT"]).parent),"docker":docker_root()}
    if os.path.isdir("/var/lib/containerd"): targets["containerd"]="/var/lib/containerd"
    result={}
    storage_device=filesystem(root).device
    for name,path in targets.items():
        fs=filesystem(path)
        rb=reserve_for(fs.total,policy);ri=max(1024,(fs.inode_total+19)//20)
        headroom=PG_OPERATIONAL_HEADROOM if fs.device==storage_device else 0
        result[name]={**asdict(fs),"reserve":rb,"inode_reserve":ri,
                      "infrastructure_headroom":headroom,
                      "allowed":fs.available>=rb+headroom and fs.inode_available>=ri,
                      "warning":fs.available<2*rb+headroom or fs.inode_available<2*ri}
    return result

def control(config):
    # PG may be stopped or not migrated; host measurements still work.
    try:
        raw=command(["docker","compose","--env-file",config,"exec","-T","postgres","psql","-XAt","-U","postgres","-d","polygraph","-v","ON_ERROR_STOP=1",
            "-c","SELECT row_to_json(c) FROM storage_control c WHERE singleton"],timeout=4)
        return json.loads(raw) if raw else {}
    except Exception:return {}

def log_settings():
    ids=command(["docker","ps","-aq","--filter","label=com.docker.compose.project=polygraph"]).splitlines()
    if len(ids)>32:raise RuntimeError("container bound")
    rows=[]
    for cid in ids:
        v=json.loads(command(["docker","inspect","--format","{{json .HostConfig.LogConfig}}",cid]))
        rows.append({"driver":v.get("Type"),"max_size":v.get("Config",{}).get("max-size"),"max_file":v.get("Config",{}).get("max-file")})
    return rows

def pg_diagnostics(config):
    sql="""SELECT json_build_object(
        'database_bytes',pg_database_size(current_database()),
        'index_bytes',(SELECT coalesce(sum(pg_relation_size(indexrelid)),0) FROM pg_stat_user_indexes),
        'temp_bytes_since_reset',(SELECT temp_bytes FROM pg_stat_database WHERE datname=current_database()),
        'wal_bytes_since_reset',(SELECT wal_bytes FROM pg_stat_wal),
        'longest_transaction_seconds',(SELECT coalesce(max(extract(epoch from now()-xact_start)),0) FROM pg_stat_activity WHERE xact_start IS NOT NULL AND pid<>pg_backend_pid())
    )"""
    raw=command(["docker","compose","--env-file",config,"exec","-T","postgres","psql","-XAt","-U","postgres","-d","polygraph","-v","ON_ERROR_STOP=1","-c",sql])
    return json.loads(raw)

def docker_logs():
    ids=command(["docker","ps","-aq","--filter","label=com.docker.compose.project=polygraph"]).splitlines()
    if len(ids)>32: raise RuntimeError("unexpected project container count")
    result=[]
    for cid in ids:
        value=json.loads(command(["docker","inspect","--format","{{json .LogPath}}",cid]))
        if not value:
            result.append({"status":"unavailable"});continue
        parent=str(Path(value).parent)
        tree=measure_tree(parent,max_entries=512,max_depth=8)
        result.append({"status":"measured","allocated":tree.allocated,"logical":tree.logical,"consistency":tree.consistency})
    return {"containers":result,"scope":"log directories; Docker image/layer ownership not attributed"}

def project_audit(c):
    root=c["STORAGE_ROOT"];base=Path(c["CONFIG_ROOT"]).parent
    roots=[(root,"storage"),(c["CONFIG_ROOT"],"config"),(str(base/"releases"),"releases")]
    docker=docker_root()
    ids=command(["docker","ps","-aq","--filter","label=com.docker.compose.project=polygraph"]).splitlines()
    if len(ids)>32:raise RuntimeError("project container limit")
    for cid in ids:
        log=json.loads(command(["docker","inspect","--format","{{json .LogPath}}",cid]))
        if log:
            parent=str(Path(log).parent)
            if not parent.startswith(docker.rstrip("/")+"/") or os.path.realpath(parent)!=parent:
                raise RuntimeError("unexpected log path")
            if not any(p==parent for p,_ in roots):roots.append((parent,"docker_logs"))
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(blocking=False) as fd:
        validate_tree(fd,root)
        return audit_roots(roots)

def current_pg_temp(pgroot):
    base=pgroot/"base";fd=_open_root(str(base));os.close(fd)
    if list((pgroot/"pg_tblspc").iterdir()):
        # External tablespaces require an explicit accounting contract.
        raise RuntimeError("external postgres tablespaces")
    p=base/"pgsql_tmp"
    try:return asdict(measure_tree(str(p),max_entries=10000))
    except FileNotFoundError:
        # Verified base exists; absent temp directory is an observed zero,
        # not a failed SQL or unavailable measurement.
        return {"allocated":0,"logical":0,"consistency":"directory_absent"}

def journal_details():
    result={}
    for path,key in (("/var/log/journal","persistent"),("/run/log/journal","runtime")):
        try:result[key]=entry(lambda p=path:asdict(measure_tree(p,max_entries=4096)))
        except Exception:result[key]={"status":"unavailable"}
    return result

def docker_layers():
    # Content IDs give shared-layer relationships, not exclusive disk bytes.
    ids=command(["docker","image","ls","-aq","--no-trunc"]).splitlines()
    ids=list(dict.fromkeys(ids))
    containers=command(["docker","ps","-aq","--no-trunc"]).splitlines()
    if len(ids)>256 or len(containers)>256:raise RuntimeError("docker inventory bound")
    project=set();other=set();writable=[]
    if containers:
        raw=command(["docker","inspect","--size","--format",'{{json .Image}}\t{{json (index .Config.Labels "com.docker.compose.project")}}\t{{json .SizeRw}}',*containers],timeout=20)
        for line in raw.splitlines():
            image,owner,size=map(json.loads,line.split("\t"))
            if owner=="polygraph":
                project.add(image);writable.append(size)
            else:other.add(image)
    p_layers=set();o_layers=set()
    if ids:
        raw=command(["docker","image","inspect","--format","{{json .Id}}\t{{json .RootFS.Layers}}",*ids],timeout=20)
        for line in raw.splitlines():
            image,layer_ids=map(json.loads,line.split("\t"))
            layers=set(layer_ids or [])
            if image in project:p_layers.update(layers)
            if image not in project or image in other:o_layers.update(layers)
    return {"project_layer_ids":len(p_layers),"shared_layer_ids":len(p_layers&o_layers),
            "project_only_referenced_layer_ids":len(p_layers-o_layers),"other_layer_ids":len(o_layers),
            "project_writable_logical_sizes":writable,
            "exclusive_allocated":None,"note":"content IDs and logical sizes, not physical attribution"}

def publish(snapshot):
    payload=json.dumps(snapshot,separators=(",",":"),allow_nan=False).encode()
    if len(payload)>MAX_SNAPSHOT: raise RuntimeError("snapshot size limit")
    tmp=OUT/"guard.json.new";final=OUT/"guard.json"
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o644)
    with os.fdopen(fd,"wb") as stream:
        os.fchmod(stream.fileno(),0o644)
        stream.write(payload)
    os.replace(tmp,final)

def expire_bootstrap():
    # The sole plaintext bootstrap credential lives in tmpfs for at most 1h.
    p=Path("/run/polygraph-bootstrap/initial-admin-password")
    try:
        parent=p.parent.lstat()
        s=p.lstat()
        if (stat.S_ISDIR(parent.st_mode) and parent.st_uid==0 and not parent.st_mode & 0o077
            and stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and not s.st_mode & 0o077
            and time.time()-s.st_mtime>=3600):
            p.unlink()
    except FileNotFoundError:
        pass

def watcher(c):
    try:
        with open("/run/polygraph-watch/watch.json","rb") as stream:data=stream.read(4097)
        if len(data)>4096:raise ValueError("watch size")
        v=json.loads(data)
        if v["storage_id"]!=c["STORAGE_ID"] or v["boot_id"]!=Path("/proc/sys/kernel/random/boot_id").read_text().strip():
            raise ValueError("watch identity")
        if not 0<=time.monotonic()-v["measured_monotonic"]<=90:raise ValueError("watch stale")
        return v
    except Exception:return {"status":"unavailable"}

def collect():
    expire_bootstrap()
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    parser.add_argument("--force-details",action="store_true")
    args=parser.parse_args()
    c=read_config(args.config);root=c["STORAGE_ROOT"]
    current={"storage_id":c["STORAGE_ID"],"boot_id":Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
             "measured_monotonic":time.monotonic(),"measured_at":time.time()}
    request=control(args.config)
    # Capture diagnostic history before publishing the fail-closed policy
    # transition. Reading guard.json afterwards would read our own short
    # "applying" marker and discard the last completed measurement/refresh.
    old={}
    try:
        with (OUT/"guard.json").open("rb") as stream:
            raw=stream.read(MAX_SNAPSHOT+1)
        if len(raw)<=MAX_SNAPSHOT:old=json.loads(raw)
        if not isinstance(old,dict):old={}
    except (OSError,ValueError):pass
    try:
        policy_id,policy=read_policy(c)
        if request.get("policy_id") and request["policy_id"]!=policy_id:
            try:
                if request.get("policy_expected_id")!=policy_id:raise RuntimeError("policy compare-and-swap conflict")
                desired=validate_policy(request["policy_config"])
                with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(exclusive=True,blocking=False) as fd:
                    validate_tree(fd,root)
                    # No managed writer can start on the old policy after this point.
                    # Re-read mailbox after acquiring root lock: API policy
                    # changes also hold this lock, so the request cannot be superseded.
                    latest=control(args.config)
                    if latest.get("policy_id")!=request["policy_id"] or latest.get("policy_expected_id")!=policy_id:
                        raise RuntimeError("policy request superseded")
                    publish({**current,"allowed":False,"policy_state":"applying"})
                    write_policy(c,request["policy_id"],desired)
                policy_id,policy=read_policy(c)
            except Exception as exc:
                current["policy_error"]=type(exc).__name__
                current["policy_request_id"]=request["policy_id"]
        current["policy_id"]=policy_id;current["policy"]=policy
        current["filesystems"]=resources(c,policy)
        current["allowed"]=all(fs["allowed"] for fs in current["filesystems"].values())
    except Exception as exc:
        current["allowed"]=False;current["error"]=type(exc).__name__
    if old.get("boot_id")==current["boot_id"] and old.get("storage_id")==current["storage_id"]:
        for key in ("details","details_at","details_monotonic","refresh_id","refresh_state","history_status","watch_reconciled"):
            if key in old: current[key]=old[key]
    current["watcher"]=watcher(c)
    observed=current["watcher"]
    previous=current.get("watch_reconciled",{})
    dirty=observed.get("run") is not None and (observed.get("run"),observed.get("generation"))!=(previous.get("run"),previous.get("generation"))
    overflow=dirty and (observed.get("run")!=previous.get("run") or observed.get("overflow_count",0)>previous.get("overflow_count",0))
    refresh=request.get("refresh_id")
    forced=bool(refresh and (refresh!=current.get("refresh_id") or current.get("refresh_state")=="running"))
    if forced:current.update(refresh_id=refresh,refresh_state="running")
    # Publish fast resource decision before potentially slow diagnostic scans.
    publish(current)
    if args.force_details or forced or overflow or (dirty and time.monotonic()-current.get("details_monotonic",-1000)>=60) or time.monotonic()-current.get("details_monotonic",-1000)>=300:
        if current.get("error"):
            if forced:current["refresh_state"]="error";publish(current)
            return
        pgroot=Path(root)/CATEGORIES["postgres"].path
        current["details"]={
            "pgdata":entry(lambda:asdict(measure_tree(str(pgroot)))),
            "wal":entry(lambda:asdict(measure_tree(str(pgroot/"pg_wal")))),
            "postgres_sql":entry(lambda:pg_diagnostics(args.config)),
            "postgres_temp":entry(lambda:current_pg_temp(pgroot)),
            "journald":entry(journal_details),
            "caddy":entry(lambda:asdict(measure_tree(str(Path(root)/CATEGORIES["caddy"].path)))),
            "docker_logs":entry(docker_logs),
            "docker_layers":"shared/unattributed; filesystem capacity includes actual usage",
            "project_audit":entry(lambda:project_audit(c)),
            "layer_inventory":entry(docker_layers),
            "deleted_open":entry(deleted_open),
            "log_settings":entry(log_settings),
        }
        current["details_at"]=time.time()
        current["details_monotonic"]=time.monotonic()
        if observed.get("run") and current["details"]["project_audit"]["status"]=="measured" and not current["details"]["project_audit"]["value"]["errors"]:
            current["watch_reconciled"]={k:observed[k] for k in ("run","generation","overflow_count")}
        if forced:current["refresh_state"]="complete" if current["details"]["project_audit"]["status"]=="measured" and not current["details"]["project_audit"]["value"]["errors"] and not current["details"]["project_audit"]["value"]["excluded_mounts"] else "error"
        publish(current)
    try:current["history_status"]=history_update(c,current,OUT)
    except Exception as exc:current["history_status"]="unavailable";current["history_error"]=type(exc).__name__
    publish(current)

def main():
    # systemd and manual force-details share the same lock, with no persistent lock file.
    fd=_open_root(str(OUT))
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        collect()
    finally:
        os.close(fd)

if __name__=="__main__": main()
