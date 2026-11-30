#!/usr/bin/env bash
# Real, disposable clean Ubuntu guest with separate data disk and real reboot.
set -Eeuo pipefail
tmp="$(mktemp -d)"
port=22222
pidfile="$tmp/qemu.pid"
writer_pid=""
tunnel=0
FINAL_ACCEPTANCE="${FINAL_ACCEPTANCE:-0}"
phase=setup
cleanup() {
  if [[ "$tunnel" == 1 ]]; then sudo ssh -S "$tmp/tunnel.sock" -O exit -p "$port" ci@127.0.0.1 >/dev/null 2>&1 || true; fi
  if [[ -f "$pidfile" ]]; then kill "$(cat "$pidfile")" 2>/dev/null || true; fi
  if [[ -n "$writer_pid" ]]; then kill "$writer_pid" 2>/dev/null || true; wait "$writer_pid" 2>/dev/null || true; fi
  rm -rf "$tmp"
}
trap cleanup EXIT
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends qemu-system-x86 qemu-utils cloud-image-utils openssh-client
curl --fail --retry 3 -L https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img -o "$tmp/base.img"
curl --fail --retry 3 -L https://cloud-images.ubuntu.com/noble/current/SHA256SUMS -o "$tmp/SHA256SUMS"
expected="$(awk '$2 ~ /noble-server-cloudimg-amd64.img$/ {print $1; exit}' "$tmp/SHA256SUMS")"
[[ "$expected" =~ ^[0-9a-f]{64}$ ]]
echo "$expected  $tmp/base.img" | sha256sum -c -
qemu-img create -f qcow2 -F qcow2 -b "$tmp/base.img" "$tmp/root.qcow2" 32G
qemu-img create -f qcow2 "$tmp/storage.qcow2" 20G
ssh-keygen -q -t ed25519 -N '' -f "$tmp/key"
cat > "$tmp/user-data" <<EOF
#cloud-config
users:
  - name: ci
    groups: [sudo]
    sudo: ALL=(ALL) NOPASSWD:ALL
    shell: /bin/bash
    ssh_authorized_keys:
      - $(cat "$tmp/key.pub")
ssh_pwauth: false
disable_root: true
EOF
printf 'instance-id: polygraph-stage1\nlocal-hostname: polygraph-stage1\n' > "$tmp/meta-data"
cloud-localds "$tmp/seed.iso" "$tmp/user-data" "$tmp/meta-data"
[[ "$(git rev-parse --is-shallow-repository)" == false ]]
git bundle create "$tmp/source.bundle" HEAD
git bundle verify "$tmp/source.bundle"
# A hosted runner may expose KVM only to root/group kvm. Grant the
# disposable runner's group access, never modify a production host.
if [[ -c /dev/kvm ]] && [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  sudo chgrp "$(id -g)" /dev/kvm
  sudo chmod g+rw /dev/kvm
fi
sshopts=(-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o LogLevel=ERROR -i "$tmp/key" -p "$port")
guest() { ssh "${sshopts[@]}" ci@127.0.0.1 "$@"; }
diagnose() {
  local rc="$1" line="$2"
  trap - ERR
  echo "VM_ASSERTION_FAILED phase=$phase line=$line status=$rc"
  if [[ -f "$tmp/writer.log" ]]; then
    echo "Synthetic writer output:"
    tail -20 "$tmp/writer.log"
  fi
  timeout 35s ssh "${sshopts[@]}" ci@127.0.0.1 'sudo systemctl show polygraph.service polygraph-storage-guard.service polygraph-storage-guard.timer polygraph-storage-watch.service polygraph-backup.service polygraph-updater.service -p Id -p ActiveState -p SubState -p Result -p ExecMainStatus -p ExecStartPre; sudo docker ps -a --filter label=com.docker.compose.project=polygraph --format "{{.Names}} {{.Status}}"; mountpoint /mnt/polygraph-storage; cat /proc/sys/kernel/random/boot_id' || true
  timeout 30s ssh "${sshopts[@]}" ci@127.0.0.1 'sudo python3 -' <<'PY' || true
import json,time
try:
    with open("/run/polygraph-host/guard.json","rb") as f:
        raw=f.read(65537)
    if len(raw)>65536:raise ValueError("guard bound")
    d=json.loads(raw)
    print("VM_GUARD", {k:d.get(k) for k in ("allowed","error","policy_error","measured_at","boot_id")})
    print("VM_GUARD_AGE", round(time.monotonic()-d["measured_monotonic"],2))
    print("VM_GUARD_FILESYSTEMS", {name:{k:fs.get(k) for k in ("allowed","available","reserve","infrastructure_headroom","inode_available","inode_reserve")} for name,fs in d.get("filesystems",{}).items()})
except Exception as exc:
    print("VM_GUARD_UNAVAILABLE",type(exc).__name__)
PY
  timeout 30s ssh "${sshopts[@]}" ci@127.0.0.1 'sudo python3 -' <<'PY' || true
import json,subprocess
for name in ("postgres","api","worker","caddy","migrate"):
    try:
        ids=subprocess.check_output(["docker","ps","-aq","--filter","label=com.docker.compose.project=polygraph","--filter","label=com.docker.compose.service="+name],text=True,timeout=5).splitlines()
        for cid in ids[:2]:
            state=json.loads(subprocess.check_output(["docker","inspect","--format","{{json .State}}",cid],text=True,timeout=5))
            health=state.get("Health",{})
            reasons=[]
            for check in health.get("Log",[])[-5:]:
                msg=check.get("Output","").lower()
                reason=next((x for x in ("timed out","timeout","http error 503","connection refused","no route","permission denied","traceback") if x in msg),"other")
                reasons.append({"exit":check.get("ExitCode"),"reason":reason})
            print("VM_SERVICE",name,{"state":state.get("Status"),"exit":state.get("ExitCode"),"oom":state.get("OOMKilled"),"health":health.get("Status"),"checks":reasons})
    except Exception as exc:print("VM_SERVICE_UNAVAILABLE",name,type(exc).__name__)
PY
  # Probe API dependencies separately, even if the HTTP server is unavailable.
  timeout 35s ssh "${sshopts[@]}" ci@127.0.0.1 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T api python -' <<'PY' || true
import time,os
def probe(name,action):
    start=time.monotonic()
    try:action();print("VM_API_PROBE",name,"ok",round(time.monotonic()-start,3),flush=True)
    except Exception as e:print("VM_API_PROBE",name,type(e).__name__,getattr(e,"sqlstate",None),round(time.monotonic()-start,3),flush=True)
def mount_check():
    from backend.app.config import storage
    from backend.app.storage.catalog import MANAGED
    p=storage().paths
    with p.open(blocking=False) as root:
        for name in MANAGED:
            with p.category(root,name,blocking=False):pass
def db_check():
    import psycopg
    from backend.app.config import dsn
    with psycopg.connect(dsn()) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone()
        conn.execute("SELECT count(*) FROM storage_objects").fetchone()
def http_check():
    import urllib.request
    with urllib.request.urlopen("http://127.0.0.1:8000/api/live",timeout=4) as r:assert r.status==200
probe("storage_mount_identity_locks",mount_check)
probe("postgres_login_migrations",db_check)
probe("http_live",http_check)
for n in ("memory.events","cpu.stat","pids.current"):
    try:
        with open("/sys/fs/cgroup/"+n) as f: print("VM_API_RESOURCE",n,f.read(1024).strip(),flush=True)
    except OSError:pass
PY
  timeout 25s ssh "${sshopts[@]}" ci@127.0.0.1 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "SELECT state,count(*),coalesce(sum(remaining_bytes),0),coalesce(sum(remaining_inodes),0) FROM storage_objects GROUP BY state ORDER BY state"' || true
  return "$rc"
}
trap 'diagnose "$?" "$LINENO"' ERR
boot() {
  local data="$1"
  local accel=(-accel tcg -cpu max)
  if [[ -r /dev/kvm && -w /dev/kvm ]]; then accel=(-accel kvm -cpu host); fi
  echo "VM_ACCELERATOR: ${accel[*]}"
  local disk=()
  if [[ "$data" == yes ]]; then disk=(-drive "file=$tmp/storage.qcow2,if=virtio,format=qcow2"); fi
  qemu-system-x86_64 "${accel[@]}" -m 4096 -smp 4 -display none -daemonize -pidfile "$pidfile" \
      -serial "file:$tmp/serial.log" -drive "file=$tmp/root.qcow2,if=virtio,format=qcow2" "${disk[@]}" \
      -drive "file=$tmp/seed.iso,if=virtio,format=raw,readonly=on" \
      -nic "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:$port-:22"
  for i in $(seq 1 180); do if guest 'true' 2>/dev/null; then return; fi; sleep 5; done
  tail -100 "$tmp/serial.log"; return 1
}
wait_poweroff() {
  for i in $(seq 1 90); do
    if [[ ! -f "$pidfile" ]] || ! kill -0 "$(cat "$pidfile")" 2>/dev/null; then return; fi
    sleep 3
  done
  echo "Guest did not power off";return 1
}
phase=clean_install
boot yes
guest 'set -e; cloud-init status --wait; test "$(lsb_release -rs)" = 24.04; if command -v docker; then echo "Docker was preinstalled"; exit 1; fi; sudo mkfs.ext4 -F /dev/vdb; sudo mkdir -p /mnt/polygraph-storage; uuid=$(sudo blkid -s UUID -o value /dev/vdb); echo "UUID=$uuid /mnt/polygraph-storage ext4 defaults,nofail,x-systemd.device-timeout=8s 0 2" | sudo tee -a /etc/fstab; sudo mount /mnt/polygraph-storage; mountpoint -q /mnt/polygraph-storage'
scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "$tmp/key" -P "$port" "$tmp/source.bundle" ci@127.0.0.1:/tmp/source.bundle
guest 'set -e; git init -b main ~/polygraph; git -C ~/polygraph fetch /tmp/source.bundle HEAD; git -C ~/polygraph checkout -B main FETCH_HEAD'
if [[ "$FINAL_ACCEPTANCE" == 1 ]]; then
  BASELINE=87b88cb5bea95f125b00de37fcd9ee09f5e293c6
  TARGET="$(git rev-parse HEAD)"
  git merge-base --is-ancestor "$BASELINE" "$TARGET"
  [[ "$BASELINE" != "$TARGET" ]]
  guest "set -e; git -C ~/polygraph worktree add --detach ~/polygraph-baseline $BASELINE; sudo git -c safe.directory=/home/ci/polygraph clone --bare --no-hardlinks /home/ci/polygraph /home/ci/polygraph-mirror.git"
  guest 'sudo bash ~/polygraph/tests/integration/final-vm-audit.sh setup'
  guest 'set -e; cd ~/polygraph-baseline; sudo env DOMAIN=localhost STORAGE_ROOT=/mnt/polygraph-storage REQUIRE_MOUNT=1 bash scripts/install.sh'
  (umask 077; guest 'sudo cat /run/polygraph-bootstrap/initial-admin-password' > "$tmp/test-admin")
  test -s "$tmp/test-admin"
  scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "$tmp/key" -P "$port" "$POLYGRAPH_TEST_XLSX" ci@127.0.0.1:/home/ci/synthetic.xlsx
  vmprobe(){ guest "sudo env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/print/current python3 /home/ci/polygraph/tests/integration/final-vm-state.py $*"; }
  checkpoint(){ guest "sudo bash /home/ci/polygraph/tests/integration/final-vm-audit.sh checkpoint $1"; vmprobe observe "$1"; }
  vmprobe health
  checkpoint installed
  vmprobe seed /home/ci/synthetic.xlsx
  checkpoint seeded
else
  guest 'set -e; cd ~/polygraph; sudo env DOMAIN=localhost STORAGE_ROOT=/mnt/polygraph-storage REQUIRE_MOUNT=1 bash scripts/install.sh'
fi
guest 'set -e; sudo systemctl is-active --quiet polygraph.service; sudo systemctl is-enabled --quiet polygraph.service; sudo systemctl is-enabled --quiet polygraph-storage-guard.timer; sudo systemctl start polygraph-storage-guard.service; sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "CREATE TABLE vm_probe(value text); INSERT INTO vm_probe VALUES (123);"'
# Observe the real writer instead of losing errors from detached docker exec.
phase=inflight
ssh "${sshopts[@]}" ci@127.0.0.1 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T api python -u -' >"$tmp/writer.log" 2>&1 <<'PY' &
from backend.app.config import storage
from backend.app.storage.guard import snapshot
from uuid import UUID
import os,time
try:
    m=storage()
    with m.open_temp("uploads",UUID("11111111-1111-4111-8111-111111111111"),1048576) as w:
        w.write(b"inflight"*1024)
        print("VM_WRITER_STAGING",flush=True)
        time.sleep(600)
except Exception as exc:
    print("VM_WRITER_ERROR",type(exc).__name__,flush=True)
    s=snapshot(os.environ["STORAGE_ID"])
    print("VM_WRITER_GUARD",{k:s.get(k) for k in ("status","allowed","error")},flush=True)
    raise SystemExit(1) from None
PY
writer_pid=$!
for i in $(seq 1 20); do
  if ! kill -0 "$writer_pid" 2>/dev/null; then
    writer_rc=0
    wait "$writer_pid" || writer_rc=$?
    echo "VM_WRITER_EXIT_BEFORE_REBOOT status=$writer_rc"
    false
  fi
  n="$(guest "sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -v ON_ERROR_STOP=1 -c \"SELECT count(*) FROM storage_objects WHERE task_id='11111111-1111-4111-8111-111111111111' AND state='staging' AND remaining_bytes>0\"" || true)"
  if [[ "$n" = 1 ]] && grep -qx VM_WRITER_STAGING "$tmp/writer.log"; then break; fi
  sleep 1
done
[[ "$n" = 1 ]]
guest 'sudo find /mnt/polygraph-storage/temporary/uploads -type f | grep -q .'
grep -qx VM_WRITER_STAGING "$tmp/writer.log"
kill -0 "$writer_pid"
echo STAGE1_VM_INFLIGHT_OK
if [[ "$FINAL_ACCEPTANCE" == 1 ]]; then guest 'sudo bash ~/polygraph/tests/integration/final-vm-audit.sh checkpoint inflight_before_reboot'; fi
phase=reboot
old="$(guest cat /proc/sys/kernel/random/boot_id)"
guest 'sudo reboot' || true
# Wait until SSH reports a different boot ID, not merely a running service.
new=""
for i in $(seq 1 180); do
  new="$(guest cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)"
  if [[ -n "$new" && "$new" != "$old" ]]; then break; fi
  sleep 5
done
[[ -n "$new" && "$new" != "$old" ]]
echo STAGE1_VM_BOOT_ID_CHANGED
wait "$writer_pid" || true
writer_pid=""
phase=reboot_service_health
guest 'set -e; for i in $(seq 1 90); do sudo systemctl is-active --quiet polygraph.service && break; sleep 2; done; sudo systemctl is-active --quiet polygraph.service; mountpoint -q /mnt/polygraph-storage; sudo systemctl is-enabled --quiet polygraph-storage-guard.timer; sudo systemctl is-active --quiet polygraph-storage-guard.timer; for name in postgres api worker caddy; do id=$(sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml ps -q "$name"); test -n "$id"; test "$(sudo docker inspect -f "{{.State.Health.Status}}" "$id")" = healthy; done; sudo curl --fail --silent --show-error --cacert /mnt/polygraph-storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt https://localhost/api/ready | grep -q ready'
echo STAGE1_VM_REBOOT_SERVICES_HEALTHY
phase=reboot_data_and_cleanup
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT value FROM vm_probe"' | grep -qx 123
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT count(*) FROM storage_objects"' | grep -qx 0
guest 'set -e; files=$(sudo find /mnt/polygraph-storage/temporary/uploads -type f -print -quit); test -z "$files"'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T api python -c "from backend.app.config import storage; from uuid import uuid4; m=storage(); cm=m.open_temp(\"uploads\",uuid4(),4096); w=cm.__enter__(); w.write(b\"after reboot\"); cm.__exit__(None,None,None); assert m.delete(w.object)"'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT coalesce(sum(remaining_bytes),0),coalesce(sum(remaining_inodes),0) FROM storage_objects"' | grep -qx '0|0'
echo STAGE1_VM_REBOOT_RECOVERY_OK
if [[ "$FINAL_ACCEPTANCE" == 1 ]]; then checkpoint inflight_reboot; fi
# Boot the same OS without the required storage disk. No fallback to root FS.
phase=missing_mount
guest 'sudo poweroff' || true
wait_poweroff
boot no
guest 'set -e; for i in $(seq 1 60); do if sudo systemctl is-failed --quiet polygraph.service; then break; fi; sleep 2; done; if mountpoint -q /mnt/polygraph-storage; then echo "unexpected mount"; exit 1; fi; if sudo systemctl is-active --quiet polygraph.service; then echo "unexpected active service"; exit 1; fi; files=$(sudo find /mnt/polygraph-storage -mindepth 1 -print -quit); test -z "$files"; containers=$(sudo docker ps --filter label=com.docker.compose.project=polygraph --format "{{.ID}}"); test -z "$containers"; sudo systemctl start polygraph-storage-guard.service; sudo python3 -c "import json; s=json.load(open(\"/run/polygraph-host/guard.json\")); assert s[\"allowed\"] is False"; echo "no root fallback verified"'
echo STAGE1_VM_MISSING_MOUNT_OK
phase=return_mount
guest 'sudo poweroff' || true
wait_poweroff
boot yes
guest 'set -e; for i in $(seq 1 90); do sudo systemctl is-active --quiet polygraph.service && break; sleep 2; done; sudo systemctl is-active --quiet polygraph.service; mountpoint -q /mnt/polygraph-storage; sudo systemctl is-enabled --quiet polygraph-storage-guard.timer; sudo systemctl is-active --quiet polygraph-storage-guard.timer; for name in postgres api worker caddy; do id=$(sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml ps -q "$name"); test -n "$id"; test "$(sudo docker inspect -f "{{.State.Health.Status}}" "$id")" = healthy; done; sudo curl --fail --silent --show-error --cacert /mnt/polygraph-storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt https://localhost/api/ready | grep -q ready'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT value FROM vm_probe"' | grep -qx 123
echo STAGE1_CLEAN_UBUNTU_VM_OK
if [[ "$FINAL_ACCEPTANCE" == 1 ]]; then
  source tests/integration/final-vm-scenarios.sh
fi
