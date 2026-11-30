"""Independent stable deployed ext4 accounting, no production data.
Run after stopping all test services and timers. GNU du is the independent
allocated-block oracle; df verifies capacity arithmetic on the separate FS.
"""
import json,os,subprocess
from pathlib import Path
from backend.app.storage.audit import audit_roots
from infrastructure.host.settings import read_config

BASE=Path("/opt/print")
c=read_config(str(BASE/"config/deployment.env"))
root=Path(c["STORAGE_ROOT"])
assert c["REQUIRE_MOUNT"]=="1" and os.path.ismount(root)
roots=[(str(root),"storage"),(str(BASE/"config"),"config"),(str(BASE/"releases"),"releases")]
def command(*args):
    return subprocess.check_output(args,text=True,timeout=60).strip()

docker=command("docker","info","--format","{{.DockerRootDir}}")
ids=command("docker","ps","-aq","--filter","label=com.docker.compose.project=polygraph").splitlines()
assert 4<=len(ids)<=5
for cid in ids:
    info=json.loads(command("docker","inspect","--format","{{json .}}",cid))
    assert not info["State"]["Running"]
    assert info["HostConfig"]["ReadonlyRootfs"]
    assert info["HostConfig"]["LogConfig"]["Type"]=="local"
    assert info["HostConfig"]["LogConfig"]["Config"]["max-size"]=="10m"
    assert info["HostConfig"]["LogConfig"]["Config"]["max-file"]=="3"
    assert all(m["Type"]!="volume" for m in info["Mounts"])
    if info["LogPath"]:
        p=str(Path(info["LogPath"]).parent)
        assert p.startswith(docker.rstrip("/")+"/") and os.path.realpath(p)==p
        if not any(path==p for path,_ in roots):roots.append((p,"docker_logs"))
os.sync()
def independent():
    output=command("du","-x","-B1","-s","--",*[p for p,_ in roots])
    result={}
    for line in output.splitlines():
        count,path=line.split("\t",1)
        dev=os.stat(path).st_dev
        result[dev]=result.get(dev,0)+int(count)
    return result

before=independent()
result=audit_roots(roots)
after=independent()
assert before==after, "project roots changed during stable scan"
assert not result["errors"] and not result["excluded_mounts"]
assert not result["changed_inodes"] and not result["external_hardlinks"]
total_diff=0
for d in result["devices"]:
    allocated=sum(v["allocated"] for v in d["categories"].values())
    assert d["device"] in before
    diff=allocated-before[d["device"]]
    total_diff+=abs(diff)
    print("FINAL_TREE_BYTES",d["device"],allocated,before[d["device"]],diff)
    assert diff==0
    if d["device"]==root.stat().st_dev:
        assert d["filesystem"]["fs_type"]=="ext4" and d["before_after_equal"]
        # mkfs.ext4 creates its own recovery directory. The current audit
        # deliberately classifies it as unowned, not as app consumption.
        lost=root/"lost+found"
        known_fs_recovery=int(command("du","-x","-B1","-s","--",str(lost)).split("\t")[0]) if lost.exists() else 0
        unknown=d["categories"].get("unknown_storage",{}).get("allocated",0)
        assert unknown==known_fs_recovery, "unexpected unowned data on isolated storage"
        fs=d["filesystem"]
        size,used,avail=map(int,command("df","-B1","--output=size,used,avail",str(root)).splitlines()[-1].split())
        assert (fs["total"],fs["used"],fs["available"])==(size,used,avail)
        assert d["project_allocated"]+d["system_other"]+avail==size
        print("FINAL_EXT4_CAPACITY",size,used,avail,"filesystem_recovery_bytes",known_fs_recovery)
    else:
        assert not d["categories"].get("unknown_storage")
assert total_diff==0
# No XLSX artifacts in any persistent managed app/config/release tree.
for p in (root,BASE/"config",BASE/"releases"):
    for path in p.rglob("*"):
        assert not (path.is_file() and path.suffix.lower() in (".xlsx",".xlsm",".xls",".part")), "persistent workbook or partial"
for path in ("temporary/uploads","temporary/import","temporary/exports","temporary/updater"):
    assert not any((root/path).iterdir()),"remaining temporary file"
print("FINAL_STABLE_PHYSICAL_ACCOUNTING_ZERO_DIFF_OK")
