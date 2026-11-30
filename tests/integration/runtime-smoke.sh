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
password=(base/"config/initial-admin-password").read_text().strip()
request("/api/login",{"password":password},"https://foreign.example",403)
request("/api/login",{"password":"wrong"},"https://localhost",401)
assert request("/api/login",{"password":password},"https://localhost")["authenticated"]
assert request("/api/session")["role"]=="admin"
assert request("/api/storage")["filesystem"]["available"]>0
request("/api/logout",{},"https://localhost")
request("/api/session",expected=401)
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
host -m infrastructure.host.backup --config "$CONFIG" create
id="$(sudo find "$BASE/storage/backups/scheduled" -mindepth 1 -maxdepth 1 -type d -printf '%f\n')"
host -m infrastructure.host.backup --config "$CONFIG" verify --id "$id"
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
echo STAGE1_RUNTIME_SMOKE_OK
