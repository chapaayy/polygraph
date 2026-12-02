"""Real TLS and worker, backup while confirmation is waiting, restore excludes staging."""
from pathlib import Path
import http.cookiejar,json,ssl,subprocess,sys,time,urllib.request,urllib.error,urllib.parse
base=Path("/opt/print")
ctx=ssl.create_default_context(cafile=str(base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"))
opener=urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def request(path,data=None,expected=200,raw=False):
    headers={"Origin":"https://localhost","Content-Type":"application/octet-stream" if raw else "application/json"}
    if data is not None and not raw:data=json.dumps(data).encode()
    with opener.open(urllib.request.Request("https://localhost"+path,data=data,headers=headers),timeout=30) as r:
        assert r.status==expected
        return json.load(r)
def dc(*args):
    return subprocess.check_output(["docker","compose","--env-file",str(base/"config/deployment.env"),"-f",str(base/"current/compose.yaml"),*args],text=True).strip()
def pg(sql):
    return dc("exec","-T","postgres","psql","-XAt","-U","postgres","-d","polygraph","-v","ON_ERROR_STOP=1","-c",sql)
def await_state(oid,state):
    for _ in range(60):
        j=request("/api/imports/"+oid)
        if j["state"]==state:return j
        assert j["state"] not in ("failed","expired","cancelled"),j["error_code"]
        time.sleep(1)
    raise RuntimeError("job state deadline")
password=Path("/run/polygraph-bootstrap/initial-admin-password").read_text().strip()
assert request("/api/login",{"password":password})["authenticated"]
assert pg("SELECT count(*) FROM narjad_history WHERE state IN ('applied','noop','failed')")=="3"
s=request("/api/imports/sources",{"name":"Backup lifecycle","scope_key":"test"},201)
data=Path(sys.argv[1]).read_bytes()
assert len(data)>1024**2
query=urllib.parse.urlencode(dict(source=s["source_id"],scope=s["scope_id"],filename="synthetic.xlsx",
                                source_at="2026-11-30T08:00:00Z",coverage="complete"))
oid=request("/api/imports/upload?"+query,data,202,True)["id"]
await_state(oid,"preview")
view=request(f"/api/imports/{oid}/preview")
choices={k:v["proposal"]["candidates"][0] for k,v in view["plans"].items() if v["initial"] and v["proposal"]["kind"]=="proposal"}
dc("stop","worker")
try:
    assert request(f"/api/imports/{oid}/confirm",{"token":view["token"],"choices":choices},202)["state"]=="confirmed"
    assert pg("SELECT count(*) FROM import_confirmations")=="1"
    assert pg("SELECT count(*) FROM storage_objects")=="1"
    subprocess.run([sys.executable,"-m","infrastructure.host.backup","--config",str(base/"config/deployment.env"),"create"],cwd=base/"current",check=True,timeout=240)
    # Host backup verifier really restored the dump and checked both tables.
    # It must not change the live pending upload/confirmation.
    assert pg("SELECT count(*) FROM import_confirmations")=="1"
    assert pg("SELECT count(*) FROM storage_objects")=="1"
    assert pg("SELECT count(*) FROM narjad_history WHERE state IN ('applied','noop','failed')")=="3"
    print("IMPORT_BACKUP_STAGING_EXCLUDED_OK",flush=True)
finally: dc("up","-d","--no-build","worker")
await_state(oid,"applied")
for _ in range(20):
    if pg("SELECT count(*) FROM storage_objects")=="0":break
    time.sleep(.5)
assert pg("SELECT count(*) FROM storage_objects")=="0"
assert pg("SELECT count(*) FROM import_confirmations")=="0"
assert not list((base/"storage/temporary/uploads").iterdir())
assert not list((base/"storage/temporary/import").iterdir())
print("IMPORT_TLS_WORKER_PHYSICAL_CLEANUP_OK")
