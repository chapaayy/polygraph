"""Actual pinned two-release update, SQL migration failure and process kill.

The remote for this isolated harness is a root-owned Git mirror of actual
published main commits plus one ephemeral failing migration fixture. It is
never an API/CLI configurable production source. No artifacts uploaded.
"""
import json,os,signal,subprocess,sys,time,ssl,http.cookiejar,urllib.request,urllib.error,urllib.parse
from pathlib import Path
from uuid import uuid4
base=Path("/opt/print");config=base/"config/deployment.env"
remote,target,failing,fixture=sys.argv[1:]
def run(args,**kw):return subprocess.run(args,check=True,timeout=kw.pop("timeout",300),**kw)
def dc(*args,**kw):
    return run(["docker","compose","--env-file",str(config),"--env-file",str(base/"config/storage-policy.env"),"-f",str(base/"current/compose.yaml"),*args],**kw)
def pg(sql,db="polygraph"):
    return dc("exec","-T","postgres","psql","-XAt","-U","postgres","-d",db,"-v","ON_ERROR_STOP=1","-c",sql,capture_output=True,text=True).stdout.strip()
def system(*args):run(["systemctl",*args],timeout=600)
def ids():
    return {s:dc("ps","-q",s,capture_output=True,text=True).stdout.strip() for s in ("api","worker","postgres","caddy")}
def client():
    ca=base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"
    ctx=ssl.create_default_context(cafile=str(ca))
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
opener=client()
def req(path,data=None,status=200,raw=False,who=None):
    if data is not None and not raw:data=json.dumps(data).encode()
    h={"Origin":"https://localhost","Content-Type":"application/octet-stream" if raw else "application/json"}
    try:
        with (who or opener).open(urllib.request.Request("https://localhost/api"+path,data=data,headers=h),timeout=45) as r:
            assert r.status==status,(r.status,status)
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:detail=json.loads(e.read(4096)).get('detail')
        except Exception:detail=None
        assert e.code==status,(path.split('?')[0],e.code,status,detail if isinstance(detail,str) else None)
password=Path("/run/polygraph-bootstrap/initial-admin-password").read_text().strip()
assert req("/login",{"password":password})["authenticated"]
system("stop","polygraph-updater.timer","polygraph-backup.timer")
source=req("/imports/sources",{"name":"Updater synthetic test","scope_key":"test"},201)
scope=source["scope_id"]
q=urllib.parse.urlencode(dict(source=source["source_id"],scope=scope,filename="synthetic.xlsx",source_at="2026-11-30T08:00:00Z",coverage="complete"))
oid=req("/imports/upload?"+q,Path(fixture).read_bytes(),202,True)["id"]
for _ in range(90):
    j=req("/imports/"+oid)
    if j["state"]=="preview":break
    time.sleep(.5)
assert j["state"]=="preview"
v=req("/imports/"+oid+"/preview")
choices={k:x["proposal"]["candidates"][0] for k,x in v["plans"].items() if x["initial"] and x["proposal"]["kind"]=="proposal"}
req("/imports/"+oid+"/confirm",{"token":v["token"],"choices":choices},202)
for _ in range(90):
    j=req("/imports/"+oid)
    if j["state"]=="applied":break
    time.sleep(.5)
assert j["state"]=="applied"
query="/production?"+urllib.parse.urlencode({"scope":scope,"search":"000900001"})
row=req(query)["rows"][0];pid=row["product_id"]
req("/production/plans",{"items":[{"product_id":pid,"revision":row["local_revision"]}],"kind":"date","plan_date":"2026-12-11","note":None})
req("/production/"+pid+"/comments",{"body":"synthetic update history"},201)
req("/accounts",{"username":"updateviewer","display_name":"Synthetic viewer","role":"viewer","password":"synthetic-update-viewer-password"},201)
viewer=client();assert req("/login",{"username":"updateviewer","password":"synthetic-update-viewer-password"},who=viewer)["authenticated"]
req("/updates",status=403,who=viewer)
req("/updates/apply",{"release":target},409)
baseline=Path(os.readlink(base/"current")).name
initial=ids()
assert pg("SELECT version_num FROM alembic_version")=="0015_backup_control_constraints"
pg_image=run(["docker","inspect","--format","{{.Config.Image}}",initial["postgres"]],capture_output=True,text=True).stdout.strip()
assert "@sha256:" in pg_image
# A foreign container shares a PostgreSQL image but is never stopped/deleted.
foreign=run(["docker","create","--label","com.docker.compose.project=update-foreign","--tmpfs","/var/lib/postgresql/data",pg_image],capture_output=True,text=True).stdout.strip()
journal=base/"storage/system/updater-state.json"
def updater(sha,crash=False,expect_failure=False):
    # Load actual installed release. The harness injects only the source and,
    # for the crash case, SIGKILL after the real persisted swap phase.
    code="""import os,sys,signal,time
from infrastructure.host.updater import Updater,lock
class Harness(Updater):
    def phase(self,value,**fields):
        super().phase(value,**fields)
        if sys.argv[3]=='1' and value=='starting':
            os.kill(os.getpid(),signal.SIGKILL)
with lock():
    u=Harness(sys.argv[1])
    u.apply(sys.argv[2],remote=sys.argv[4],verified_offer={'sha':sys.argv[2],'update':True,'checked_at':time.time(),'published_at':'synthetic harness pinned Git object'})
"""
    result=subprocess.run([sys.executable,"-c",code,str(config),sha,"1" if crash else "0",remote],cwd=base/"current",env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"},timeout=1200)
    if crash:assert result.returncode==-signal.SIGKILL,result.returncode
    elif expect_failure:assert result.returncode!=0
    else:assert result.returncode==0
    return json.loads(journal.read_text())
try:
    # Real free-space policy refusal, no process stop or recreation.
    policy=base/"config/storage-policy.env";old=policy.read_bytes()
    try:
        policy.write_text("\n".join("POLYGRAPH_RESERVE_GIB=1024" if x.startswith("POLYGRAPH_RESERVE_GIB=") else x for x in old.decode().splitlines())+"\n")
        s=updater(target,expect_failure=True)
        assert s["phase"]=="failed" and not s["downtime_started"]
        assert ids()==initial
    finally:policy.write_bytes(old)
    system("start","polygraph-storage-guard.service")
    print("UPDATE_REAL_LOW_SPACE_NO_DOWNTIME_OK",flush=True)
    s=updater(failing,expect_failure=True)
    assert s["phase"]=="rolled_back" and not s["writes_opened"],s["phase"]
    assert s["backup"]
    assert Path(os.readlink(base/"current")).name==baseline
    assert req(query)["rows"][0]["plan_date"]=="2026-12-11"
    assert pg("SELECT version_num FROM alembic_version")=="0015_backup_control_constraints"
    print("UPDATE_REAL_SQL_MIGRATION_FAILURE_ROLLBACK_OK",flush=True)
    s=updater(target,crash=True)
    assert s["phase"]=="starting" and not s["writes_opened"]
    assert (base/"config/update-in-progress").exists()
    assert Path(os.readlink(base/"current")).name==target
    # Actual independent CLI recovery from the new installed release.
    run([sys.executable,"-m","infrastructure.host.updater","--config",str(config),"recover"],cwd=base/"current",env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"},timeout=600)
    s=json.loads(journal.read_text())
    assert s["phase"]=="rolled_back" and not s["writes_opened"],s["phase"]
    assert Path(os.readlink(base/"current")).name==baseline
    assert req(query)["rows"][0]["product_id"]==pid
    assert not (base/"config/update-in-progress").exists()
    print("UPDATE_REAL_SIGKILL_SWAP_RECOVERY_OK",flush=True)
    s=updater(target)
    assert s["phase"]=="success" and s["writes_opened"]
    assert Path(os.readlink(base/"current")).name==target
    assert pg("SELECT version_num FROM alembic_version")=="0016_planning_sections"
    assert pg("SELECT count(*) FROM source_snapshots")=="1"
    assert pg("SELECT count(*) FROM product_comments")=="1"
    row=req(query)["rows"][0]
    assert row["product_id"]==pid and row["plan_date"]=="2026-12-11"
    req("/production/plans",{"items":[{"product_id":pid,"revision":row["local_revision"]}],"kind":"date","plan_date":"2026-12-18","note":None})
    # Explicitly exercise real rollback guard after opening new business writes.
    code="""from infrastructure.host.updater import Updater
import sys
u=Updater(sys.argv[1])
try:u.rollback()
except RuntimeError as e:assert 'forbidden' in str(e)
else:raise AssertionError('destructive rollback admitted')"""
    run([sys.executable,"-c",code,str(config)],cwd=base/"current",env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"})
    assert req(query)["rows"][0]["plan_date"]=="2026-12-18"
    assert pg("SELECT count(*) FROM pg_database WHERE datname LIKE 'polygraph_candidate_%' OR datname LIKE 'polygraph_rollback_%'")=="0"
    assert (base/"storage/backups/pre-update/full"/s["backup"]/"bundle.gpg").is_file()
    assert (base/"releases"/baseline).is_dir()
    run(["docker","inspect",foreign],stdout=subprocess.DEVNULL)
    print("UPDATE_REAL_TWO_RELEASES_POST_WRITE_PROTECTION_OK",flush=True)
finally:run(["docker","rm",foreign],stdout=subprocess.DEVNULL)
