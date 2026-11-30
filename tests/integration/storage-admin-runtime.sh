#!/usr/bin/env bash
set -euo pipefail
BASE=/opt/print
dc(){ sudo docker compose --env-file "$BASE/config/deployment.env" --env-file "$BASE/config/storage-policy.env" -f "$BASE/current/compose.yaml" "$@"; }
sudo systemctl is-active --quiet polygraph-storage-watch.service
sudo systemctl is-enabled --quiet polygraph-storage-watch.service
dc stop worker
foreign="$(sudo docker create --label com.docker.compose.project=stage7-foreign --tmpfs /var/lib/postgresql/data "$(sudo docker inspect -f '{{.Config.Image}}' "$(dc ps -q postgres)")")"
trap 'sudo docker rm "$foreign" >/dev/null || true' EXIT
export TEST_STORAGE_OBJECT="$(dc exec -T api python - <<'PY'
from backend.app.config import storage
from uuid import uuid4
with storage().open_temp("uploads",uuid4(),4096) as w:
    w.write(b"stage7 expired fixture")
print(w.object.id)
PY
)"
[[ "$TEST_STORAGE_OBJECT" =~ ^[0-9a-f-]{36}$ ]]
dc exec -T postgres psql -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "UPDATE storage_objects SET expires_at=now()-interval '1 minute' WHERE id='$TEST_STORAGE_OBJECT'"
printf 'unknown-stage7-fixture' | sudo tee "$BASE/storage/temporary/uploads/unknown-stage7-test" >/dev/null
export POLYGRAPH_TEST_ADMIN_PASSWORD="$(sudo cat /run/polygraph-bootstrap/initial-admin-password)"
node tests/integration/storage-admin-browser.mjs
[[ "$(sudo cat "$BASE/storage/temporary/uploads/unknown-stage7-test")" == unknown-stage7-fixture ]]
sudo test ! -e "$BASE/storage/temporary/uploads/$TEST_STORAGE_OBJECT"
dc exec -T postgres psql -XAt -U postgres -d polygraph -c 'SELECT count(*) FROM storage_objects' | grep -qx 0
dc exec -T api python - <<'PY'
from backend.app.config import storage
from backend.app.storage.manager import InsufficientStorage
from uuid import uuid4
try:
    with storage().open_temp("exports",uuid4(),70*1024**2):raise AssertionError("admitted above pool")
except InsufficientStorage as e:
    assert "budget" in str(e)
print("STORAGE_RUNTIME_DYNAMIC_POOL_OK")
PY
sudo systemctl restart polygraph.service
for service in postgres api worker caddy; do
  id="$(dc ps -q "$service")"
  sudo docker inspect -f '{{json .HostConfig.LogConfig.Config}}' "$id" | python -c 'import json,sys; v=json.load(sys.stdin); assert v.get("max-size")=="5m" and v.get("max-file")=="2"'
done
sudo test -s "$BASE/storage/system/metrics-history.json"
sudo docker inspect "$foreign" >/dev/null
[[ "$(sudo cat "$BASE/storage/temporary/uploads/unknown-stage7-test")" == unknown-stage7-fixture ]]
sudo rm "$BASE/storage/temporary/uploads/unknown-stage7-test"
echo STORAGE_RUNTIME_POLICY_RECREATE_FOREIGN_PRESERVED_OK
