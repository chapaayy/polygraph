"""Synthetic-only probes for the combined VM trial; no production CLI changes."""
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from infrastructure.host.settings import read_config
from infrastructure.host.full_backup import digest_tables
from backend.app.storage.backup_contract import SECRET_NAMES

BASE=Path("/opt/print")
CONFIG=BASE/"config/deployment.env"
c=read_config(str(CONFIG))
ROOT=Path(c["STORAGE_ROOT"])
CA=ROOT/"infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"

def run(*args,**kw):
    return subprocess.run(args,check=True,timeout=kw.pop("timeout",180),**kw)

def dc(*args,**kw):
    return run("docker","compose","--env-file",str(CONFIG),"-f",str(BASE/"current/compose.yaml"),*args,**kw)

def pg(sql):
    return dc("exec","-T","postgres","psql","-XAt","-U","postgres","-d","polygraph","-v","ON_ERROR_STOP=1","-c",sql,capture_output=True,text=True).stdout.strip()

def client(password):
    ctx=ssl.create_default_context(cafile=str(CA))
    opener=urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def req(path,data=None,status=200,raw=False):
        headers={"Origin":"https://localhost","Content-Type":"application/octet-stream" if raw else "application/json"}
        body=data if raw else json.dumps(data).encode() if data is not None else None
        with opener.open(urllib.request.Request("https://localhost/api"+path,data=body,headers=headers),timeout=45) as r:
            assert r.status==status,(r.status,status)
            return json.load(r)
    assert req("/login",{"password":password})["authenticated"]
    return req

def seed(fixture):
    password=Path("/run/polygraph-bootstrap/initial-admin-password").read_text().strip()
    req=client(password)
    source=req("/imports/sources",{"name":"VM before update","scope_key":"test"},201)
    scope=source["scope_id"]
    q=urllib.parse.urlencode(dict(source=source["source_id"],scope=scope,filename="synthetic.xlsx",source_at="2026-11-30T08:00:00Z",coverage="complete"))
    oid=req("/imports/upload?"+q,Path(fixture).read_bytes(),202,True)["id"]
    def wait(state):
        for _ in range(90):
            j=req("/imports/"+oid)
            if j["state"]==state:return
            assert j["state"] not in ("failed","expired","cancelled"),j.get("error_code")
            time.sleep(.5)
        raise RuntimeError("seed deadline")
    wait("preview")
    v=req("/imports/"+oid+"/preview")
    choices={k:x["proposal"]["candidates"][0] for k,x in v["plans"].items() if x["initial"] and x["proposal"]["kind"]=="proposal"}
    req("/imports/"+oid+"/confirm",{"token":v["token"],"choices":choices},202)
    wait("applied")
    q="/production?"+urllib.parse.urlencode({"scope":scope,"search":"000900001"})
    row=req(q)["rows"][0]
    req("/production/plans",{"items":[{"product_id":row["product_id"],"revision":row["local_revision"]}],"kind":"date","plan_date":"2026-12-11","note":None})
    req("/production/"+row["product_id"]+"/comments",{"body":"synthetic VM acceptance comment"},201)
    assert req(q)["rows"][0]["plan_date"]=="2026-12-11"
    print("FINAL_VM_BASELINE_BUSINESS_DATA_OK")

def fingerprint(legacy=False):
    os.chdir(BASE/"current")
    version=pg("SELECT version_num FROM alembic_version")
    assert version in (("0015_backup_control_constraints","0016_planning_sections","0017_import_order_name","0018_narjad_history") if legacy else ("0018_narjad_history",))
    assert pg("SELECT count(*) FROM storage_objects")=="0"
    assert pg("SELECT coalesce(sum(remaining_bytes),0) FROM storage_objects")=="0"
    h=hashlib.sha256()
    for name in SECRET_NAMES:
        h.update((BASE/"config/secrets"/name).read_bytes())
    # No secret or certificate contents (nor individual hashes) on stdout.
    p=ROOT/"infrastructure/caddy/data/caddy"
    for f in sorted(p.rglob("*")):
        if f.is_file() and f.suffix in (".crt",".key"):
            h.update(str(f.relative_to(p)).encode())
            h.update(f.read_bytes())
    assert CA.is_file()
    tables=digest_tables(str(CONFIG),"polygraph")
    if legacy:
        # Cross-version comparison only; verify new additive fields are empty and hash all original local-state fields.
        tables.pop("alembic_version",None)
        if version=="0018_narjad_history":
            assert pg("SELECT count(*) FROM narjad_history")=="0"
            tables.pop("narjad_history")
        if version in ("0016_planning_sections","0017_import_order_name","0018_narjad_history"):
            assert pg("SELECT count(*) FROM production_section_settings")=="0"
            assert pg("SELECT count(*) FROM product_local_state WHERE agreed_date IS NOT NULL OR actual_date IS NOT NULL")=="0"
            tables.pop("production_section_settings")
            raw=pg("SELECT encode(sha256(convert_to((to_jsonb(t)-'agreed_date'-'actual_date')::text,'UTF8')),'hex') FROM product_local_state t ORDER BY 1")
            rows=raw.splitlines() if raw else []
            tables["product_local_state"]={"rows":len(rows),"sha256":hashlib.sha256("".join(x+"\n" for x in rows).encode()).hexdigest()}
    state={"tables":tables,"identity_digest":h.hexdigest()}
    # A single aggregate is used only in the private CI comparison file.
    print(hashlib.sha256(json.dumps(state,sort_keys=True).encode()).hexdigest())

def health():
    run("systemctl","is-active","--quiet","polygraph.service")
    for s in ("postgres","api","worker","caddy"):
        cid=dc("ps","-q",s,capture_output=True,text=True).stdout.strip()
        assert cid
        assert run("docker","inspect","-f","{{.State.Health.Status}}",cid,capture_output=True,text=True).stdout.strip()=="healthy",s
    mid=dc("ps","-aq","migrate",capture_output=True,text=True).stdout.strip()
    assert mid and run("docker","inspect","-f","{{.State.Status}}:{{.State.ExitCode}}",mid,capture_output=True,text=True).stdout.strip()=="exited:0"
    run("curl","--fail","--silent","--show-error","--cacert",str(CA),"https://localhost/api/ready",stdout=subprocess.DEVNULL)
    print("FINAL_VM_SERVICES_HEALTHY_OK")

def update(remote,target,interrupt):
    # The existing private integration seam uses the actual main Git object;
    # neither production discovery nor publication is bypassed by an API route.
    from infrastructure.host.updater import Updater,lock
    assert target!=c["RELEASE_ID"]
    assert remote.startswith("file:///home/ci/")
    class AcceptanceUpdater(Updater):
        def phase(self,value,**fields):
            super().phase(value,**fields)
            if interrupt and value=="starting":
                print("FINAL_VM_SWAP_DURABLE_REBOOT_NOW",flush=True)
                # The outer disposable VM harness performs a REAL reboot.
                time.sleep(600)
                raise RuntimeError("reboot was not performed")
    with lock():
        u=AcceptanceUpdater(str(CONFIG))
        u.apply(target,remote=remote,verified_offer={"sha":target,"update":True,"checked_at":time.time(),"published_at":"CI pinned main candidate"})
    print("FINAL_VM_UPDATE_SUCCESS_OK")

def observe(phase):
    from infrastructure.host.guard import docker_layers,pg_diagnostics,journal_details
    from backend.app.storage.host import filesystem,measure_tree
    os.chdir(BASE/"current")
    print("FINAL_VM_PHASE",phase)
    for name,path in {"data":ROOT,"config":BASE/"config","releases":BASE/"releases","docker":Path(run("docker","info","--format","{{.DockerRootDir}}",capture_output=True,text=True).stdout.strip()),"containerd":Path("/var/lib/containerd")}.items():
        if not path.exists():
            print("FINAL_VM_FS_ABSENT",name);continue
        fs=filesystem(str(path))
        print("FINAL_VM_FS",name,fs.total,fs.used,fs.available,fs.inode_available)
    print("FINAL_VM_LAYER_INVENTORY",docker_layers())
    print("FINAL_VM_PG_DIAGNOSTICS",pg_diagnostics(str(CONFIG)))
    for label,path in (("pgdata",ROOT/"infrastructure/postgres/data"),("wal",ROOT/"infrastructure/postgres/data/pg_wal"),("caddy",ROOT/"infrastructure/caddy"),("temp",ROOT/"temporary")):
        t=measure_tree(str(path))
        print("FINAL_VM_TREE",label,t.allocated,t.logical,t.entries,t.excluded_mounts)
        assert t.excluded_mounts==0
    print("FINAL_VM_JOURNAL",journal_details())
    with open("/run/polygraph-host/guard.json","rb") as f:raw=f.read(65537)
    assert len(raw)<=65536
    v=json.loads(raw)
    assert v["storage_id"]==c["STORAGE_ID"]
    print("FINAL_VM_WATCHER", {k:v.get("watcher",{}).get(k) for k in ("generation","overflow_count","status")})

if __name__=="__main__":
    action=sys.argv[1]
    if action=="seed":seed(sys.argv[2])
    elif action=="fingerprint":fingerprint(len(sys.argv)>2 and sys.argv[2]=="legacy")
    elif action=="health":health()
    elif action=="update":update(sys.argv[2],sys.argv[3],sys.argv[4]=="interrupt")
    elif action=="observe":observe(sys.argv[2])
    else:raise ValueError("unknown probe")
