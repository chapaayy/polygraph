#!/usr/bin/env bash
# Real, disposable clean Ubuntu guest with separate data disk and real reboot.
set -Eeuo pipefail
tmp="$(mktemp -d)"
port=22222
pidfile="$tmp/qemu.pid"
cleanup() {
  if [[ -f "$pidfile" ]]; then kill "$(cat "$pidfile")" 2>/dev/null || true; fi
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
sshopts=(-o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -i "$tmp/key" -p "$port")
guest() { ssh "${sshopts[@]}" ci@127.0.0.1 "$@"; }
diagnose() {
  local rc="$1" line="$2"
  trap - ERR
  echo "VM_ASSERTION_FAILED line=$line status=$rc"
  guest 'sudo systemctl show polygraph.service polygraph-storage-guard.service polygraph-storage-guard.timer -p Id -p ActiveState -p SubState -p Result -p ExecMainStatus; sudo docker ps -a --filter label=com.docker.compose.project=polygraph --format "{{.Names}} {{.Status}}"; mountpoint /mnt/polygraph-storage; sudo python3 -c "import json; d=json.load(open(\"/run/polygraph-host/guard.json\")); print({k:d.get(k) for k in (\"allowed\",\"reason\",\"error\",\"measured_at\")})"' || true
  return "$rc"
}
trap 'diagnose "$?" "$LINENO"' ERR
boot() {
  local data="$1"
  local accel=(-accel tcg -cpu max)
  if [[ -r /dev/kvm && -w /dev/kvm ]]; then accel=(-accel kvm -cpu host); fi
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
boot yes
guest 'set -e; cloud-init status --wait; test "$(lsb_release -rs)" = 24.04; if command -v docker; then echo "Docker was preinstalled"; exit 1; fi; sudo mkfs.ext4 -F /dev/vdb; sudo mkdir -p /mnt/polygraph-storage; uuid=$(sudo blkid -s UUID -o value /dev/vdb); echo "UUID=$uuid /mnt/polygraph-storage ext4 defaults,nofail,x-systemd.device-timeout=8s 0 2" | sudo tee -a /etc/fstab; sudo mount /mnt/polygraph-storage; mountpoint -q /mnt/polygraph-storage'
scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "$tmp/key" -P "$port" "$tmp/source.bundle" ci@127.0.0.1:/tmp/source.bundle
guest 'set -e; git init -b main ~/polygraph; git -C ~/polygraph fetch /tmp/source.bundle HEAD; git -C ~/polygraph checkout -B main FETCH_HEAD; cd ~/polygraph; sudo env DOMAIN=localhost STORAGE_ROOT=/mnt/polygraph-storage REQUIRE_MOUNT=1 bash scripts/install.sh'
guest 'set -e; sudo systemctl is-active --quiet polygraph.service; sudo systemctl is-enabled --quiet polygraph.service; sudo systemctl is-enabled --quiet polygraph-storage-guard.timer; sudo systemctl start polygraph-storage-guard.service; sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -U postgres -d polygraph -v ON_ERROR_STOP=1 -c "CREATE TABLE vm_probe(value text); INSERT INTO vm_probe VALUES (123);"'
# Start a real in-flight storage writer; it will be terminated during guest reboot.
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -d api python -c "from backend.app.config import storage; from uuid import uuid4; import time; m=storage(); cm=m.open_temp(\"uploads\",uuid4(),1048576); w=cm.__enter__(); w.write(b\"inflight\"*1024); time.sleep(600)"'
for i in $(seq 1 20); do
  n="$(guest "sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c \"SELECT count(*) FROM storage_objects WHERE state='staging' AND remaining_bytes>0\"" || true)"
  [[ "$n" = 1 ]] && break
  sleep 1
done
[[ "$n" = 1 ]]
guest 'sudo find /mnt/polygraph-storage/temporary/uploads -type f | grep -q .'
echo STAGE1_VM_INFLIGHT_OK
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
guest 'set -e; for i in $(seq 1 90); do sudo systemctl is-active --quiet polygraph.service && break; sleep 2; done; sudo systemctl is-active --quiet polygraph.service; mountpoint -q /mnt/polygraph-storage; sudo systemctl is-enabled --quiet polygraph-storage-guard.timer; sudo systemctl is-active --quiet polygraph-storage-guard.timer; for name in postgres api worker caddy; do id=$(sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml ps -q "$name"); test -n "$id"; test "$(sudo docker inspect -f "{{.State.Health.Status}}" "$id")" = healthy; done; sudo curl --fail --silent --show-error --cacert /mnt/polygraph-storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt https://localhost/api/ready | grep -q ready'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT value FROM vm_probe"' | grep -qx 123
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT count(*) FROM storage_objects"' | grep -qx 0
guest 'set -e; files=$(sudo find /mnt/polygraph-storage/temporary/uploads -type f -print -quit); test -z "$files"'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T api python -c "from backend.app.config import storage; from uuid import uuid4; m=storage(); cm=m.open_temp(\"uploads\",uuid4(),4096); w=cm.__enter__(); w.write(b\"after reboot\"); cm.__exit__(None,None,None); assert m.delete(w.object)"'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT coalesce(sum(remaining_bytes),0),coalesce(sum(remaining_inodes),0) FROM storage_objects"' | grep -qx '0|0'
echo STAGE1_VM_REBOOT_RECOVERY_OK
# Boot the same OS without the required storage disk. No fallback to root FS.
guest 'sudo poweroff' || true
wait_poweroff
boot no
guest 'set -e; for i in $(seq 1 60); do if sudo systemctl is-failed --quiet polygraph.service; then break; fi; sleep 2; done; if mountpoint -q /mnt/polygraph-storage; then echo "unexpected mount"; exit 1; fi; if sudo systemctl is-active --quiet polygraph.service; then echo "unexpected active service"; exit 1; fi; files=$(sudo find /mnt/polygraph-storage -mindepth 1 -print -quit); test -z "$files"; containers=$(sudo docker ps --filter label=com.docker.compose.project=polygraph --format "{{.ID}}"); test -z "$containers"; sudo systemctl start polygraph-storage-guard.service; sudo python3 -c "import json; s=json.load(open(\"/run/polygraph-host/guard.json\")); assert s[\"allowed\"] is False"; echo "no root fallback verified"'
echo STAGE1_VM_MISSING_MOUNT_OK
guest 'sudo poweroff' || true
wait_poweroff
boot yes
guest 'set -e; for i in $(seq 1 90); do sudo systemctl is-active --quiet polygraph.service && break; sleep 2; done; sudo systemctl is-active --quiet polygraph.service; mountpoint -q /mnt/polygraph-storage; sudo systemctl is-enabled --quiet polygraph-storage-guard.timer; sudo systemctl is-active --quiet polygraph-storage-guard.timer; for name in postgres api worker caddy; do id=$(sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml ps -q "$name"); test -n "$id"; test "$(sudo docker inspect -f "{{.State.Health.Status}}" "$id")" = healthy; done; sudo curl --fail --silent --show-error --cacert /mnt/polygraph-storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt https://localhost/api/ready | grep -q ready'
guest 'sudo docker compose --env-file /opt/print/config/deployment.env -f /opt/print/current/compose.yaml exec -T postgres psql -XAt -U postgres -d polygraph -c "SELECT value FROM vm_probe"' | grep -qx 123
echo STAGE1_CLEAN_UBUNTU_VM_OK
