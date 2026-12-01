#!/usr/bin/env bash
# Sourced only by ubuntu-vm.sh in FINAL_ACCEPTANCE=1 on disposable guests.
set -Eeuo pipefail
[[ "$FINAL_ACCEPTANCE" == 1 ]]
remote=file:///home/ci/polygraph-mirror.git
journal=/mnt/polygraph-storage/system/updater-state.json
phase=before_update
checkpoint mount_return
vmprobe fingerprint legacy > "$tmp/before-update"
grep -Eq '^[a-f0-9]{64}$' "$tmp/before-update"

phase=update_interruption
old_boot="$(guest cat /proc/sys/kernel/random/boot_id)"
vmprobe update "$remote" "$TARGET" interrupt > "$tmp/writer.log" 2>&1 &
writer_pid=$!
# Wait for the real durable phase, never reboot merely after a fixed delay.
for i in $(seq 1 240); do
  if grep -qx FINAL_VM_SWAP_DURABLE_REBOOT_NOW "$tmp/writer.log"; then break; fi
  kill -0 "$writer_pid"
  sleep 5
done
grep -qx FINAL_VM_SWAP_DURABLE_REBOOT_NOW "$tmp/writer.log"
guest "sudo python3 -c 'import json;from pathlib import Path;v=json.load(open(\"$journal\"));assert v[\"phase\"]==\"starting\" and v[\"target\"]==\"$TARGET\" and not v[\"writes_opened\"];assert Path(\"/opt/print/config/update-in-progress\").is_file()'"
guest 'sudo bash ~/polygraph/tests/integration/final-vm-audit.sh checkpoint update_before_reboot'
guest 'sudo reboot' || true
new_boot=""
for i in $(seq 1 180); do
  new_boot="$(guest cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)"
  if [[ -n "$new_boot" && "$new_boot" != "$old_boot" ]]; then break; fi
  sleep 5
done
[[ -n "$new_boot" && "$new_boot" != "$old_boot" ]]
wait "$writer_pid" || true
writer_pid=""
echo FINAL_VM_UPDATE_BOOT_ID_CHANGED
phase=automatic_update_recovery
# No direct recover CLI here: boot-enabled updater timer must recover it.
for i in $(seq 1 120); do
  state="$(guest "sudo python3 -c 'import json;print(json.load(open(\"$journal\"))[\"phase\"])'" 2>/dev/null || true)"
  [[ "$state" != recovery_required && "$state" != forward_required ]]
  [[ "$state" == rolled_back ]] && break
  sleep 5
done
[[ "$state" == rolled_back ]]
guest "sudo python3 -c 'import json,os;from pathlib import Path;v=json.load(open(\"$journal\"));assert v[\"current\"]==\"$BASELINE\" and not v[\"writes_opened\"];assert not Path(\"/opt/print/config/update-in-progress\").exists();assert os.readlink(\"/opt/print/current\").endswith(\"/$BASELINE\")'"
vmprobe health
vmprobe fingerprint legacy > "$tmp/after-rollback"
cmp -s "$tmp/before-update" "$tmp/after-rollback"
checkpoint update_reboot_rollback
echo FINAL_VM_AUTOMATIC_ROLLBACK_DATA_SECRETS_TLS_OK

phase=update_success
vmprobe update "$remote" "$TARGET" complete
guest "sudo python3 -c 'import json,os;v=json.load(open(\"$journal\"));assert v[\"phase\"]==\"success\" and v[\"writes_opened\"] and v[\"current\"]==\"$TARGET\";assert os.readlink(\"/opt/print/current\").endswith(\"/$TARGET\")'"
vmprobe health
vmprobe fingerprint legacy > "$tmp/after-update-legacy"
cmp -s "$tmp/before-update" "$tmp/after-update-legacy"
vmprobe fingerprint > "$tmp/after-update"
checkpoint update_success
echo FINAL_VM_UPDATE_DATA_SECRETS_TLS_OK

phase=repeat_candidate_install
guest 'set -e; cd ~/polygraph; sudo env DOMAIN=localhost STORAGE_ROOT=/mnt/polygraph-storage REQUIRE_MOUNT=1 bash scripts/install.sh'
vmprobe health
vmprobe fingerprint > "$tmp/after-repeat"
cmp -s "$tmp/after-update" "$tmp/after-repeat"
checkpoint repeat_install
echo FINAL_VM_REPEAT_INSTALL_DATA_OK

phase=browser
# Host Chromium uses a tunnel to the actual guest HTTPS service; no API mocks.
sudo ssh "${sshopts[@]}" -o ExitOnForwardFailure=yes -M -S "$tmp/tunnel.sock" -fN -L 127.0.0.1:443:127.0.0.1:443 ci@127.0.0.1
tunnel=1
guest 'sudo cat /mnt/polygraph-storage/infrastructure/caddy/data/caddy/pki/authorities/local/root.crt' > "$tmp/ca.crt"
curl --fail --silent --show-error --cacert "$tmp/ca.crt" https://localhost/api/ready | grep -q ready
export POLYGRAPH_TEST_ADMIN_PASSWORD="$(cat "$tmp/test-admin")"
export POLYGRAPH_TEST_EXPORT="$tmp/generated.xlsx"
node tests/integration/final-browser.mjs
unset POLYGRAPH_TEST_ADMIN_PASSWORD
sudo ssh -S "$tmp/tunnel.sock" -O exit -p "$port" ci@127.0.0.1 >/dev/null
tunnel=0
python - <<'PY'
from openpyxl import load_workbook
import os
p=os.environ["POLYGRAPH_TEST_EXPORT"]
assert os.stat(p).st_size <= 8*1024**2
b=load_workbook(p,read_only=True,data_only=False)
try:
    rows=list(b.active.values)
    assert len(rows)==34
    assert any("000900001" in r for r in rows[1:])
finally:b.close()
os.unlink(p)
print("FINAL_INDEPENDENT_XLSX_OK")
PY
checkpoint browser_error_export
sleep 5
checkpoint idle

phase=backup
# Wait for any real timer job to finish before requesting a fresh full backup.
guest 'sudo systemctl stop polygraph-backup.timer; for i in $(seq 1 120); do case "$(sudo systemctl show polygraph-backup.service -p ActiveState --value)" in active|activating) sleep 2;; *) exit 0;; esac; done; exit 1'
vmprobe fingerprint > "$tmp/before-restore"
guest 'cd /opt/print/current && sudo env PYTHONDONTWRITEBYTECODE=1 python3 -m infrastructure.host.full_backup --config /opt/print/config/deployment.env create' > "$tmp/backup-meta"
backup_id="$(python - "$tmp/backup-meta" <<'PY'
import json,sys,uuid
d=json.load(open(sys.argv[1]))
assert d["verified"] and 0<d["bytes"]<=8*1024**2
print(uuid.UUID(d["id"]))
PY
)"
archive="/mnt/polygraph-storage/backups/scheduled/full/$backup_id/bundle.gpg"
(umask 077; guest "sudo cat $archive" > "$tmp/bundle.gpg")
(umask 077; guest 'sudo cat /opt/print/config/backup-recovery.key' > "$tmp/recovery.key")
python - "$tmp" <<'PY'
import hashlib,json,os,sys
from pathlib import Path
p=Path(sys.argv[1])
d=json.loads((p/"backup-meta").read_text())
assert (p/"bundle.gpg").stat().st_size==d["bytes"]<=8*1024**2
assert hashlib.sha256((p/"bundle.gpg").read_bytes()).hexdigest()==d["sha256"]
assert (p/"recovery.key").stat().st_size==65
assert not (p/"recovery.key").stat().st_mode&0o077
print("FINAL_VM_EXTERNAL_ENCRYPTED_COPY_CHECKSUM_OK")
PY
guest 'sudo systemctl start polygraph-storage-guard.service'
checkpoint backup_verified
phase=physical_source
guest 'set -e; sudo systemctl stop polygraph-backup.timer polygraph-updater.timer polygraph-storage-guard.timer polygraph-storage-watch.service; sudo systemctl stop polygraph-backup.service polygraph-updater.service polygraph-storage-guard.service; sudo systemctl stop polygraph.service; sudo env PYTHONPATH=/opt/print/current PYTHONDONTWRITEBYTECODE=1 python3 ~/polygraph/tests/integration/final-physical-audit.py'
guest 'sudo bash ~/polygraph/tests/integration/final-vm-audit.sh checkpoint source_stopped'
source_machine="$(guest cat /etc/machine-id)"

phase=separate_clean_restore
guest 'sudo poweroff' || true
wait_poweroff
# A different root and data disk, not a renamed deployment on the source OS.
mv "$tmp/root.qcow2" "$tmp/source-root.qcow2"
mv "$tmp/storage.qcow2" "$tmp/source-storage.qcow2"
qemu-img create -f qcow2 -F qcow2 -b "$tmp/base.img" "$tmp/root.qcow2" 32G
qemu-img create -f qcow2 "$tmp/storage.qcow2" 20G
printf 'instance-id: polygraph-final-restore\nlocal-hostname: polygraph-final-restore\n' > "$tmp/meta-data"
cloud-localds "$tmp/restore-seed.iso" "$tmp/user-data" "$tmp/meta-data"
mv "$tmp/restore-seed.iso" "$tmp/seed.iso"
boot yes
guest 'set -e; cloud-init status --wait; test "$(lsb_release -rs)" = 24.04; ! command -v docker; test ! -e /opt/print; sudo mkfs.ext4 -F /dev/vdb; sudo mkdir -p /mnt/polygraph-storage; uuid=$(sudo blkid -s UUID -o value /dev/vdb); echo "UUID=$uuid /mnt/polygraph-storage ext4 defaults,nofail,x-systemd.device-timeout=8s 0 2" | sudo tee -a /etc/fstab; sudo mount /mnt/polygraph-storage; mountpoint -q /mnt/polygraph-storage'
[[ "$(guest cat /etc/machine-id)" != "$source_machine" ]]
scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i "$tmp/key" -P "$port" "$tmp/source.bundle" "$tmp/bundle.gpg" "$tmp/recovery.key" ci@127.0.0.1:/home/ci/
guest "set -e; git init -b main ~/polygraph; git -C ~/polygraph fetch ~/source.bundle HEAD; git -C ~/polygraph checkout -B main FETCH_HEAD; test \"\$(git -C ~/polygraph rev-parse HEAD)\" = $TARGET"
guest 'sudo bash ~/polygraph/tests/integration/final-vm-audit.sh setup'
guest 'set -e; sudo install -d -m 0700 /root/polygraph-ci-restore; sudo install -m 0400 ~/recovery.key /root/polygraph-ci-restore/recovery.key; sudo install -m 0400 ~/bundle.gpg /root/polygraph-ci-restore/bundle.gpg; rm ~/recovery.key ~/bundle.gpg; cd ~/polygraph; sudo env PYTHONDONTWRITEBYTECODE=1 python3 -m infrastructure.host.restore_clean --archive /root/polygraph-ci-restore/bundle.gpg --key /root/polygraph-ci-restore/recovery.key --domain localhost --storage /mnt/polygraph-storage --require-mount'
vmprobe health
vmprobe fingerprint > "$tmp/after-restore"
cmp -s "$tmp/before-restore" "$tmp/after-restore"
# Actual authenticated request with the original synthetic admin credential.
guest 'sudo env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/opt/print/current python3 -c "import runpy,sys; p=runpy.run_path(\"/home/ci/polygraph/tests/integration/final-vm-state.py\"); p[\"client\"](sys.stdin.read().strip())"' < "$tmp/test-admin"
checkpoint clean_restore
echo FINAL_VM_SEPARATE_CLEAN_RESTORE_DATA_SECRETS_TLS_AUTH_OK
phase=physical_restored
guest 'set -e; sudo systemctl stop polygraph-backup.timer polygraph-updater.timer polygraph-storage-guard.timer polygraph-storage-watch.service; sudo systemctl stop polygraph-backup.service polygraph-updater.service polygraph-storage-guard.service; sudo systemctl stop polygraph.service; sudo env PYTHONPATH=/opt/print/current PYTHONDONTWRITEBYTECODE=1 python3 ~/polygraph/tests/integration/final-physical-audit.py'
guest 'sudo bash ~/polygraph/tests/integration/final-vm-audit.sh checkpoint restored_stopped'
echo FINAL_VM_COMBINED_ACCEPTANCE_OK
