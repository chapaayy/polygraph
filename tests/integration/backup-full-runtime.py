"""Real encrypted backup + restore into a fresh deployment on same CI host.

Only synthetic fixtures; no upload-artifact, no credentials or hashes printed.
"""
from pathlib import Path
import hashlib,http.cookiejar,json,os,ssl,subprocess,sys,time,urllib.request,urllib.error,urllib.parse
from datetime import datetime,timezone,timedelta
base=Path("/opt/print")
source=Path.cwd()
archive_root=Path("/opt/polygraph-backup-test-source")
config=base/"config/deployment.env"
def dc(*args,**kw):
    return subprocess.run(["docker","compose","--env-file",str(config),"--env-file",str(base/"config/storage-policy.env"),"-f",str(base/"current/compose.yaml"),*args],check=True,timeout=240,**kw)
def pg(sql):
    return dc("exec","-T","postgres","psql","-XAt","-U","postgres","-d","polygraph","-v","ON_ERROR_STOP=1","-c",sql,capture_output=True,text=True).stdout.strip()
def host(*args):
    return subprocess.run([sys.executable,"-m",*args,"--config",str(config)],cwd=base/"current",env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"},check=True,timeout=900)
def system(*args):subprocess.run(["systemctl",*args],check=True,timeout=1800)
def client():
    ca=base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"
    ctx=ssl.create_default_context(cafile=str(ca))
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
opener=client()
def req(path,data=None,status=200,method=None,raw=False,who=None):
    headers={"Origin":"https://localhost","Content-Type":"application/octet-stream" if raw else "application/json"}
    if data is not None and not raw:data=json.dumps(data).encode()
    try:
        with (who or opener).open(urllib.request.Request("https://localhost/api"+path,data=data,headers=headers,method=method),timeout=45) as r:
            assert r.status==status,(r.status,status)
            return json.load(r)
    except urllib.error.HTTPError as e:
        assert e.code==status,(e.code,status)
password=Path("/run/polygraph-bootstrap/initial-admin-password").read_text().strip()
assert req("/login",{"password":password})["authenticated"]
system("stop","polygraph-backup.timer")
system("start","polygraph-backup.service")
source_info=req("/imports/sources",{"name":"Synthetic backup test","scope_key":"test"},201)
scope=source_info["scope_id"]
fixture=Path(sys.argv[1]).read_bytes()
def upload(at):
    q=urllib.parse.urlencode(dict(source=source_info["source_id"],scope=scope,filename="synthetic.xlsx",source_at=at,coverage="complete"))
    return req("/imports/upload?"+q,fixture,202,raw=True)["id"]
def wait(oid,state):
    for _ in range(90):
        row=req("/imports/"+oid)
        if row["state"]==state:return row
        assert row["state"] not in ("failed","expired","cancelled"),row["error_code"]
        time.sleep(.5)
    raise RuntimeError("import deadline")
oid=upload("2026-11-30T08:00:00Z");wait(oid,"preview")
preview=req("/imports/"+oid+"/preview")
choices={k:v["proposal"]["candidates"][0] for k,v in preview["plans"].items() if v["initial"] and v["proposal"]["kind"]=="proposal"}
req("/imports/"+oid+"/confirm",{"token":preview["token"],"choices":choices},202)
wait(oid,"applied")
row=req("/production?"+urllib.parse.urlencode({"scope":scope,"search":"000900001"}))["rows"][0]
pid=row["product_id"]
req("/production/plans",{"items":[{"product_id":pid,"revision":row["local_revision"]}],"kind":"date","plan_date":"2026-12-11","note":None})
req("/production/"+pid+"/comments",{"body":"synthetic restored comment"},201)
req("/accounts",{"username":"backupviewer","display_name":"Synthetic viewer","role":"viewer","password":"synthetic-backup-viewer-password"},201)
viewer=client();assert req("/login",{"username":"backupviewer","password":"synthetic-backup-viewer-password"},who=viewer)["authenticated"]
req("/backups",status=403,who=viewer)
req("/rules/versions",{"scope":scope,"name":"Synthetic rule","config":{"new_days":3,"completed_statuses":[],"incomplete_statuses":[]}},201)
p=req("/backups")["policy"]
req("/backups/policy",{"revision":p["revision"],"enabled":False,"hour_utc":0,"keep":1},method="PUT")
pending=upload("2026-12-01T08:00:00Z");wait(pending,"preview")
dc("stop","worker")
assert pg("SELECT count(*) FROM storage_objects")=="1"
def create():
    request=req("/backups/create",{},202)["id"]
    system("start","polygraph-backup.service")
    info=req("/backups")
    assert info["host"]["request_id"]==request and info["host"]["status"]=="success",info["host"].get("error")
    assert info["inventory_status"]=="available" and len(info["copies"])==1
    return info["copies"][0]
first=create()
assert pg("SELECT count(*) FROM storage_objects")=="1"
assert pg("SELECT state FROM import_jobs WHERE id='"+pending+"'")=="preview"
assert first["verified"]
req("/backups/"+first["id"]+"/download",status=403,who=viewer)
# Actual encrypted download, held in memory (small synthetic data).
with opener.open("https://localhost/api/backups/"+first["id"]+"/download",timeout=60) as r:
    cipher=r.read(8*1024**2)
    assert len(cipher)==first["bytes"] and hashlib.sha256(cipher).hexdigest()==first["sha256"]
    assert b"synthetic restored comment" not in cipher
assert len(cipher)>0
req("/backups/verify",{"id":first["id"]},202)
system("start","polygraph-backup.service")
assert req("/backups")["host"]["status"]=="success"
print("BACKUP_ENCRYPTED_DOWNLOAD_RBAC_ISOLATED_OK",flush=True)
# New successful copy rotates only the older known verified copy.
second=create()
assert second["id"]!=first["id"]
assert not (base/"storage/backups/scheduled/full"/first["id"]).exists()
assert (base/"storage/backups/scheduled/full"/second["id"]/"bundle.gpg").is_file()
print("BACKUP_RETENTION_LAST_VERIFIED_OK",flush=True)
# Real scheduling on a fixture with yesterday's successful schedule state.
# No mocking of time or backup operation, only set initial previous-day state.
policy=req("/backups")["policy"]
req("/backups/policy",{"revision":policy["revision"],"enabled":True,"hour_utc":0,"keep":1},method="PUT")
statefile=base/"storage/system/backup-state.json"
v=json.loads(statefile.read_text());v["last_schedule"]=(datetime.now(timezone.utc).date()-timedelta(days=1)).isoformat()
statefile.write_text(json.dumps(v))
system("start","polygraph-backup.service")
info=req("/backups")
assert info["host"]["status"]=="success" and info["host"]["origin"]=="schedule"
final=info["copies"][0]
assert final["id"]!=second["id"]
print("BACKUP_REAL_SCHEDULE_OK",flush=True)
# Test actual reserve refusal against the real host FS; last valid copy retained.
policyfile=base/"config/storage-policy.env";original=policyfile.read_bytes()
try:
    lines=original.decode().splitlines()
    policyfile.write_text("\n".join("POLYGRAPH_RESERVE_GIB=1024" if x.startswith("POLYGRAPH_RESERVE_GIB=") else x for x in lines)+"\n")
    req("/backups/create",{},202)
    system("start","polygraph-backup.service")
    failed=req("/backups")
    assert failed["host"]["status"]=="failed"
    assert failed["copies"][0]["id"]==final["id"]
finally:policyfile.write_bytes(original)
system("start","polygraph-storage-guard.service")
print("BACKUP_RESERVE_REFUSAL_PROTECTED_OK",flush=True)
# Preserve source fixture; remove only this test deployment's containers and
# units. Restore into an empty installation path, not over source data.
ca_before=hashlib.sha256((base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt").read_bytes()).hexdigest()
system("stop","polygraph.service")
system("stop","polygraph-storage-guard.timer","polygraph-storage-watch.service","polygraph-backup.timer","polygraph-updater.timer")
dc("down","--remove-orphans")
for name in ("polygraph.service","polygraph-storage-guard.service","polygraph-storage-guard.timer","polygraph-storage-watch.service","polygraph-backup.service","polygraph-backup.timer","polygraph-updater.service","polygraph-updater.timer"):
    system("disable",name)
    p=Path("/etc/systemd/system")/name
    if p.exists():p.unlink()
system("daemon-reload")
assert not archive_root.exists()
base.rename(archive_root)
initial=Path("/run/polygraph-bootstrap/initial-admin-password")
if initial.exists():initial.unlink()
archive=archive_root/"storage/backups/scheduled/full"/final["id"]/"bundle.gpg"
key=archive_root/"config/backup-recovery.key"
subprocess.run([sys.executable,"-m","infrastructure.host.restore_clean","--archive",str(archive),"--key",str(key),"--domain","localhost"],cwd=source,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"},check=True,timeout=1800)
opener=client()
assert req("/login",{"password":password})["authenticated"]
restored=req("/production?"+urllib.parse.urlencode({"scope":scope,"search":"000900001"}))["rows"][0]
assert restored["product_id"]==pid and restored["plan_date"]=="2026-12-11"
history=req("/production/"+pid+"/history?"+urllib.parse.urlencode({"scope":scope}))
assert any(c["body"]=="synthetic restored comment" for c in history["comments"])
assert req("/rules?scope="+scope)["saved"][0]["name"]=="Synthetic rule"
assert pg("SELECT count(*) FROM storage_objects")=="0"
assert pg("SELECT count(*) FROM import_jobs")=="0"
assert pg("SELECT count(*) FROM import_confirmations")=="0"
assert pg("SELECT count(*) FROM source_snapshots")=="1"
assert req("/backups")["policy"]["keep"]==1
assert hashlib.sha256((base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt").read_bytes()).hexdigest()==ca_before
viewer=client();assert req("/login",{"username":"backupviewer","password":"synthetic-backup-viewer-password"},who=viewer)["authenticated"]
assert pg("SELECT count(*) FROM product_comments")=="1"
assert not list((base/"storage/temporary/uploads").iterdir())
assert not list((base/"storage/temporary/updater").iterdir())
assert archive.is_file()
print("BACKUP_CLEAN_SERVER_DATA_TLS_AUTH_POLICY_OK",flush=True)
