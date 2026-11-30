#!/usr/bin/env bash
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
BASE=/opt/print
CONFIG="$BASE/config/deployment.env"
dc() { sudo docker compose --env-file "$CONFIG" -f "$BASE/current/compose.yaml" "$@"; }
sudo env DOMAIN=localhost bash scripts/install.sh
sudo systemctl is-active --quiet polygraph.service
sudo systemctl is-enabled --quiet polygraph.service
dc ps
# Every long-lived service is genuinely healthy. Migration completed successfully.
for service in postgres api worker caddy; do
    id="$(dc ps -q "$service")"
    [[ -n "$id" ]]
    [[ "$(sudo docker inspect -f '{{.State.Health.Status}}' "$id")" == healthy ]]
    [[ "$(sudo docker inspect -f '{{.HostConfig.LogConfig.Type}}' "$id")" == local ]]
    sudo docker inspect -f '{{json .HostConfig.LogConfig.Config}}' "$id" | python -c 'import json,sys; v=json.load(sys.stdin); assert v.get("max-size")=="10m" and v.get("max-file")=="3"'
    [[ "$(sudo docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$id")" == true ]]
    sudo docker inspect -f '{{json .Mounts}}' "$id" | python -c 'import json,sys; assert not any(m["Type"]=="volume" for m in json.load(sys.stdin))'
done
migrate="$(dc ps -aq migrate)"
[[ "$(sudo docker inspect -f '{{.State.ExitCode}}' "$migrate")" == 0 ]]
# Real HTTPS using Caddy's local trust root (not curl -k).
CA="$BASE/storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"
sudo test -s "$CA"
sudo curl --fail --silent --show-error --cacert "$CA" https://localhost/ | grep -q '<title>Полиграфия</title>'
sudo curl --fail --silent --show-error --cacert "$CA" https://localhost/api/ready | grep -q ready
sudo python3 - "$BASE" <<'PY'
import json,ssl,urllib.request,urllib.error,http.cookiejar,sys
from pathlib import Path
base=Path(sys.argv[1])
ctx=ssl.create_default_context(cafile=str(base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"))
opener=urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def request(path,data=None,origin=None,expected=200):
    headers={"Content-Type":"application/json"}
    if origin: headers["Origin"]=origin
    r=urllib.request.Request("https://localhost"+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
    try:
        with opener.open(r,timeout=15) as result:
            assert result.status==expected
            return json.load(result)
    except urllib.error.HTTPError as e:
        assert e.code==expected,(e.code,expected)
request("/api/session",expected=401)
password=Path("/run/polygraph-bootstrap/initial-admin-password").read_text().strip()
request("/api/login",{"password":password},"https://foreign.example",403)
request("/api/login",{"password":"wrong"},"https://localhost",401)
assert request("/api/login",{"password":password},"https://localhost")["authenticated"]
assert request("/api/session")["role"]=="admin"
assert request("/api/storage")["filesystem"]["available"]>0
request("/api/logout",{},"https://localhost")
request("/api/session",expected=401)
assert not (base/"config/initial-admin-password").exists()
print("HTTPS_AUTH_OK")
PY
# Demonstrate real DB permissions and persistent data.
dc exec -T postgres psql -XAt -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "SELECT rolsuper FROM pg_roles WHERE rolname='polygraph'" | grep -qx f
dc exec -T postgres psql -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "CREATE TABLE stage1_probe(value text); INSERT INTO stage1_probe VALUES ('preserved');"
before="$(sudo find "$BASE/config/secrets" "$CA" -type f -exec sha256sum {} + | sort)"
sudo env DOMAIN=localhost bash scripts/install.sh
after="$(sudo find "$BASE/config/secrets" "$CA" -type f -exec sha256sum {} + | sort)"
[[ "$before" == "$after" ]]
dc exec -T postgres psql -XAt -U postgres -d polygraph -c 'SELECT value FROM stage1_probe' | grep -qx preserved
# Independent preflight and backup with actual verified isolated restore.
host() { sudo bash -c 'cd "$1/current"; shift; exec env PYTHONDONTWRITEBYTECODE=1 python3 "$@"' _ "$BASE" "$@"; }
host -m infrastructure.host.preflight --config "$CONFIG" --mode update
# A real committed temporary object must NOT be copied into backup.
temporary_id="$(dc exec -T api python - <<'PY'
from backend.app.config import storage
from uuid import uuid4
with storage().open_temp("uploads",uuid4(),4096) as w:
    w.write(b"synthetic temporary input")
print(w.object.id)
PY
)"
[[ "$temporary_id" =~ ^[0-9a-f-]{36}$ ]]
dc exec -T postgres psql -XAt -U postgres -d polygraph -c 'SELECT count(*) FROM storage_objects' | grep -qx 1
host -m infrastructure.host.backup --config "$CONFIG" create
id="$(sudo find "$BASE/storage/backups/scheduled" -mindepth 1 -maxdepth 1 -type d -name '????????-????-????-????-????????????' -printf '%f\n')"
host -m infrastructure.host.backup --config "$CONFIG" verify --id "$id"
dc exec -T api python - "$temporary_id" <<'PY'
from backend.app.config import storage
from backend.app.storage.manager import Object
from uuid import UUID
import sys
obj=Object(UUID(sys.argv[1]),"uploads")
m=storage()
with m.lease(obj) as f:
    assert f.read()==b"synthetic temporary input"
assert m.delete(obj)
print("BACKUP_TEMP_EXCLUSION_OK")
PY
# Verify the restored dump actually contains the test data, not just a schema.
dc exec -T postgres createdb -U postgres stage1_restore_test
trap 'dc exec -T postgres dropdb -U postgres --if-exists stage1_restore_test || true' EXIT
sudo cat "$BASE/storage/backups/scheduled/$id/database.dump" | dc exec -T postgres pg_restore -U postgres --exit-on-error -d stage1_restore_test
dc exec -T postgres psql -XAt -U postgres -d stage1_restore_test -c 'SELECT value FROM stage1_probe' | grep -qx preserved
dc exec -T postgres dropdb -U postgres stage1_restore_test
trap - EXIT
sudo systemctl restart polygraph.service
sudo curl --fail --silent --show-error --cacert "$CA" https://localhost/api/ready | grep -q ready
dc exec -T postgres psql -XAt -U postgres -d polygraph -c 'SELECT value FROM stage1_probe' | grep -qx preserved
# Additional real guard, container and failure tests.
sudo systemctl is-enabled --quiet polygraph-storage-guard.timer
sudo systemctl start polygraph-storage-guard.service
# Manual measurement shares the service lock; stop timer only for deterministic tests.
sudo systemctl stop polygraph-storage-guard.timer
host -m infrastructure.host.guard --config "$CONFIG" --force-details
sudo python3 - <<'PY'
import json
s=json.load(open("/run/polygraph-host/guard.json"))
assert s["allowed"] and s["filesystems"]["storage"]["available"]>0
assert s["details"]["pgdata"]["status"]=="measured"
assert s["details"]["wal"]["status"]=="measured"
assert s["details"]["postgres_sql"]["status"]=="measured"
assert s["details"]["postgres_sql"]["value"]["database_bytes"]>0
assert s["details"]["docker_logs"]["status"]=="measured"
PY
# Real writes through app container, not direct test harness.
dc exec -T api python - <<'PY'
from backend.app.config import storage
from uuid import uuid4
import tempfile,os
m=storage()
with m.open_temp("uploads",uuid4(),65536) as w:
    w.write(b"container storage test")
    obj=w.object
with m.lease(obj) as f: assert f.read()==b"container storage test"
assert m.delete(obj)
assert tempfile.gettempdir()=="/tmp"
with tempfile.NamedTemporaryFile() as f: f.write(b"bounded temp");f.flush()
for path in ("/app/forbidden","/storage/system/forbidden"):
    try:
        with open(path,"wb") as f: f.write(b"unexpected")
    except OSError: pass
    else: raise AssertionError("unexpected writable path")
print("CONTAINER_STORAGE_OK")
PY
for service in postgres api worker caddy; do
    id="$(dc ps -q "$service")"
    sudo docker inspect -f '{{.HostConfig.Memory}} {{.HostConfig.PidsLimit}}' "$id" | awk '{if ($1<=0 || $2<=0) exit 1}'
    sudo docker inspect -f '{{json .HostConfig.Tmpfs}}' "$id" | python -c 'import json,sys; v=json.load(sys.stdin); assert v and all("size=" in x for x in v.values())'
done
# Real PostgreSQL growth and WAL generation. Measurements stay non-additive.
before_db="$(sudo python3 -c 'import json;print(json.load(open("/run/polygraph-host/guard.json"))["details"]["postgres_sql"]["value"]["database_bytes"])')"
before_index="$(sudo python3 -c 'import json;print(json.load(open("/run/polygraph-host/guard.json"))["details"]["postgres_sql"]["value"]["index_bytes"])')"
dc exec -T postgres psql -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "CREATE TABLE stage1_growth AS SELECT g, md5(g::text) AS value FROM generate_series(1,100000) g; CREATE INDEX stage1_growth_index ON stage1_growth(value);"
host -m infrastructure.host.guard --config "$CONFIG" --force-details
sudo python3 - "$before_db" "$before_index" <<'PY'
import json,sys
s=json.load(open("/run/polygraph-host/guard.json"))
p=s["details"]["postgres_sql"]["value"]
assert p["database_bytes"]>int(sys.argv[1]) and p["index_bytes"]>int(sys.argv[2])
assert p["wal_bytes_since_reset"]>0
assert s["details"]["wal"]["value"]["allocated"]>0
print("PG_GROWTH_MEASURED_OK")
PY
# Real DB outage; independent host diagnostic must remain available, new storage writes fail.
dc stop postgres
host -m infrastructure.host.guard --config "$CONFIG" --force-details
sudo python3 - <<'PY'
import json
s=json.load(open("/run/polygraph-host/guard.json"))
assert s["filesystems"]["storage"]["available"]>0
assert s["details"]["postgres_sql"]["status"]=="unavailable"
print("HOST_GUARD_WITHOUT_PG_OK")
PY
dc exec -T api python - <<'PY'
from backend.app.config import storage
from uuid import uuid4
import psycopg
try:
    with storage().open_temp("uploads",uuid4(),4096):
        raise AssertionError("admitted without database")
except psycopg.OperationalError: pass
PY
dc up -d --no-build --wait --wait-timeout 180
sudo systemctl start polygraph-storage-guard.timer
# Fail-closed installation when required mount is absent, before any directories.
missing="/tmp/polygraph-missing-$RANDOM"
if sudo env DOMAIN=localhost INSTALL_ROOT="$missing" STORAGE_ROOT="$missing/storage" REQUIRE_MOUNT=1 bash scripts/install.sh; then
    echo "Missing mount was accepted" >&2; exit 1
fi
[[ ! -e "$missing" ]]
# Independent host preflight really refuses a separate small ext4 filesystem.
scratch="$(mktemp -d)"
truncate -s 96M "$scratch/fs.img"
mkfs.ext4 -F "$scratch/fs.img" >/dev/null
mkdir "$scratch/mnt"
sudo mount -o loop "$scratch/fs.img" "$scratch/mnt"
trap 'sudo umount "$scratch/mnt"; rm -rf "$scratch"' EXIT
host -c 'from infrastructure.host.preflight import check; import sys
try:
    check([(sys.argv[1],1,1)])
except RuntimeError as e:
    assert str(e)=="resource preflight refused", str(e)
else:
    raise AssertionError("Small filesystem was accepted")
print("HOST_PREFLIGHT_REAL_REFUSAL_OK")
' "$scratch/mnt"
sudo umount "$scratch/mnt"
rm -rf "$scratch"
trap - EXIT
sudo curl --fail --silent --show-error --cacert "$CA" https://localhost/api/ready | grep -q ready
echo STAGE1_GUARD_RUNTIME_OK

# Actual PostgreSQL temp-file spill and configured limit (non-superuser connection).
dc exec -T api python - <<'PY'
import psycopg
from backend.app.config import dsn
with psycopg.connect(dsn(),autocommit=True) as c:
    assert c.execute("SHOW temp_file_limit").fetchone()[0]=="64MB"
    assert c.execute("SHOW max_parallel_workers_per_gather").fetchone()[0]=="0"
    c.execute("SET work_mem='64kB'")
    assert c.execute("SELECT count(*) FROM (SELECT md5(g::text) v FROM generate_series(1,100000) g ORDER BY v OFFSET 0) s").fetchone()[0]==100000
    try:
        c.execute("SELECT count(*) FROM (SELECT repeat(md5(g::text),8) v FROM generate_series(1,500000) g ORDER BY v OFFSET 0) s").fetchone()
    except psycopg.errors.ConfigurationLimitExceeded as e:
        assert e.sqlstate=="53400" and "temp_file_limit" in str(e), str(e)
    else: raise AssertionError("query exceeded temp limit without refusal")
    assert c.execute("SELECT 1").fetchone()[0]==1
print("PG_TEMP_LIMIT_OK")
PY
host -m infrastructure.host.guard --config "$CONFIG" --force-details
sudo python3 - <<'PY'
import json
s=json.load(open("/run/polygraph-host/guard.json"))
assert s["details"]["postgres_sql"]["status"]=="measured"
assert s["details"]["postgres_sql"]["value"]["temp_bytes_since_reset"]>0
assert s["filesystems"]["storage"]["infrastructure_headroom"]==3*1024**3
print("PG_TEMP_ACCOUNTED_OK")
PY
# Real offline reset, old password AND previously signed cookie must fail.
# Passwords exist only inside this process and are sent via stdin; never args/logs.
sudo python3 - "$BASE" <<'PY'
import json,ssl,urllib.request,urllib.error,http.cookiejar,sys,subprocess,secrets,os
from pathlib import Path
base=Path(sys.argv[1])
config=str(base/"config/deployment.env")
ctx=ssl.create_default_context(cafile=str(base/"storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt"))
def client():
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def request(opener,path,data=None,status=200):
    req=urllib.request.Request("https://localhost"+path,data=json.dumps(data).encode() if data is not None else None,headers={"Origin":"https://localhost","Content-Type":"application/json"})
    try:
        with opener.open(req,timeout=20) as r:
            assert r.status==status
            return json.load(r)
    except urllib.error.HTTPError as e:
        assert e.code==status,(e.code,status)
old=Path("/run/polygraph-bootstrap/initial-admin-password").read_text().strip()
new=secrets.token_urlsafe(24)
old_client=client()
assert request(old_client,"/api/login",{"password":old})["authenticated"]
assert request(old_client,"/api/session")["role"]=="admin"
cmd=[sys.executable,"-m","infrastructure.host.reset_admin","--config",config]
env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1")
def reset():
    return subprocess.run(cmd,cwd=base/"current",env=env,input=new+"\n"+new+"\n",text=True,capture_output=True,start_new_session=True,timeout=60)
denied=reset()
assert denied.returncode!=0 and "stop polygraph.service first" in denied.stderr
subprocess.run(["systemctl","stop","polygraph.service"],check=True,timeout=120)
# With all application containers and PG stopped, guard runs independently.
subprocess.run(["systemctl","start","polygraph-storage-guard.service"],check=True,timeout=60)
subprocess.run([sys.executable,"-m","infrastructure.host.guard","--config",config,"--force-details"],cwd=base/"current",env=env,check=True,timeout=60)
s=json.loads(Path("/run/polygraph-host/guard.json").read_text())
assert s["filesystems"]["storage"]["available"]>0
assert s["details"]["postgres_sql"]["status"]=="unavailable"
print("HOST_GUARD_WITHOUT_APP_OK",flush=True)
done=reset()
assert done.returncode==0, "offline reset failed: "+str(done.returncode)
assert not Path("/run/polygraph-bootstrap/initial-admin-password").exists()
subprocess.run(["systemctl","start","polygraph.service"],check=True,timeout=240)
request(old_client,"/api/session",status=401)
request(client(),"/api/login",{"password":old},401)
fresh=client()
assert request(fresh,"/api/login",{"password":new})["authenticated"]
assert request(fresh,"/api/session")["role"]=="admin"
print("OFFLINE_ADMIN_RESET_OK")
PY
dc exec -T postgres psql -XAt -U postgres -d polygraph -c 'SELECT value FROM stage1_probe' | grep -qx preserved

echo STAGE1_RUNTIME_SMOKE_OK
