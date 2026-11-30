#!/usr/bin/env bash
# Only inside disposable acceptance guests. Do not install audit rules on a VPS.
set -euo pipefail
[[ $EUID == 0 ]]
case "$1" in
  setup)
    mountpoint -q /mnt/polygraph-storage
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends auditd
    # Retain bounded, private kernel event data, never upload raw records.
    sed -i -E 's/^[[:space:]]*max_log_file[[:space:]]*=.*/max_log_file = 256/; s/^[[:space:]]*num_logs[[:space:]]*=.*/num_logs = 2/; s/^[[:space:]]*max_log_file_action[[:space:]]*=.*/max_log_file_action = ROTATE/' /etc/audit/auditd.conf
    systemctl is-active --quiet auditd
    auditctl --signal reload
    rules=/etc/audit/rules.d/99-polygraph-ci.rules
    umask 077
    {
      echo '-b 8192'
      for p in /opt /var/lib /var/cache /var/log /etc /usr /home/ci /root /tmp /var/tmp /run; do
        [[ -d "$p" ]]
        printf '%s\n' "-w $p -p wa -k pgci_host"
      done
      printf '%s\n' '-w /mnt/polygraph-storage -p wa -k pgci_storage'
    } > "$rules"
    augenrules --load
    auditctl -l | grep -q pgci_storage
    auditctl -l | grep -q pgci_host
    ;;
  checkpoint)
    # No path, command line or record payload printed. Rotation/lost kernel
    # records are failures, not an accepted partial trace.
    auditctl -l | grep -q pgci_storage
    auditctl -l | grep -q pgci_host
    auditctl -s | awk '$1=="lost"{found=1;if($2!=0)exit 1}END{if(!found)exit 1}'
    test ! -e /var/log/audit/audit.log.1
    auditctl -m "POLYGRAPH_CI_PHASE_$2" >/dev/null
    python3 - "$2" <<'PY'
import os,re,sys
from collections import Counter
sys.path.insert(0,"/home/ci/polygraph")
from backend.app.storage.audit import storage_category
p="/var/log/audit/audit.log"
assert os.stat(p).st_size <= 257*1024**2
counts=Counter()
prefixes=("/mnt/polygraph-storage","/storage")
host={"deployment":("/opt/print",),"docker":("/var/lib/docker",),"containerd":("/var/lib/containerd",),
      "journal":("/var/log/journal","/run/log/journal"),"host_runtime":("/run","/tmp","/var/tmp"),
      "systemd":("/etc/systemd/system",),"packages_os":("/usr","/etc","/var/lib","/var/cache","/var/log","/root","/bin","/sbin","/lib","/lib64","/boot","/var/spool","/var/backups","/var/opt","/var/mail"),
      "ci_checkout":("/home/ci",)}
aliases={"postgres":("/var/lib/postgresql/data",),"caddy":("/data","/config"),"app_runtime":("/app","/srv","/backup-downloads","/dev","/proc","/sys")}
def below(path,root):return path==root or path.startswith(root+"/")
def classify(path,key):
    for root in prefixes:
        if below(path,root):
            suffix=path[len(root):].lstrip("/")
            if suffix=="lost+found":return "storage_filesystem_recovery"
            category=storage_category(tuple(suffix.split("/")) if suffix else ())
            return "storage_unknown" if category=="unknown_storage" else "storage_"+category
    for group,paths in aliases.items():
        if any(below(path,r) for r in paths):return group
    for group,paths in host.items():
        if any(below(path,r) for r in paths):return group
    if path in ("/","/mnt","/opt","/var","/home"):return "parent"
    return "absolute_unresolved"
serial=None;key=None
with open(p,errors="replace") as f:
    for line in f:
        m=re.search(r'msg=audit\([^:]+:(\d+)\)',line)
        if not m:continue
        if serial!=m.group(1):serial=m.group(1);key=None
        if line.startswith("type=SYSCALL "):
            k=re.search(r'\bkey="?(pgci_host|pgci_storage)"?(?:\s|$)',line)
            if k:key=k.group(1);counts[key]+=1
        if key and line.startswith("type=PATH "):
            n=re.search(r'\bname=(?:"([^"]*)"|([^\s]+))',line)
            if not n:counts["unresolved_name"]+=1;continue
            name=n.group(1)
            if name is None:
                raw=n.group(2)
                if re.fullmatch(r"[a-fA-F0-9]+",raw) and len(raw)%2==0:
                    try:name=bytes.fromhex(raw).decode("utf-8","replace")
                    except ValueError:name=raw
                else:name=raw
            if not name.startswith("/"):
                # Descriptor-relative operations are covered by the watched
                # inode tree, but this record alone does not identify a path.
                counts["relative_or_fd_path"]+=1;continue
            counts[classify(os.path.normpath(name),key)]+=1
assert counts["pgci_host"]>0
assert counts["pgci_storage"]>0
assert counts["storage_unknown"]==0, "observed unexpected absolute path in storage"
assert counts["absolute_unresolved"]==0, "observed absolute path outside classified scopes"
print("FINAL_VM_AUDIT_COUNTS",sys.argv[1],dict(sorted(counts.items())))
PY
    ;;
  *) exit 2 ;;
esac
