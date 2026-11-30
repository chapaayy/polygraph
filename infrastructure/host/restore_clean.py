"""Recover a full encrypted backup into a NEW installation only.

No overwrite of an existing deployment. Application stays closed until
fingerprints and release manifest have passed. Interrupted restore keeps
a durable marker and refuses normal startup; no automatic destructive retry.
"""
import argparse,json,os,re,stat,subprocess,sys,time
from pathlib import Path
from uuid import uuid4
from backend.app.storage.backup_contract import MAX_BUNDLE,MAX_DUMP,SECRET_NAMES
from backend.app.storage.catalog import CATEGORIES,MIB,PG_OPERATIONAL_HEADROOM
from backend.app.storage.host import _open_root,filesystem
from backend.app.storage.paths import Paths
from infrastructure.host.settings import read_config,canonical,domain
from infrastructure.host.storage_policy import read as read_policy
from infrastructure.host.preflight import check,validate_tree
from infrastructure.host.full_backup import unpack,restore_db,digest_tables,remove_tree,regular,FORMAT,KEY
from infrastructure.host.backup import pg,sync_dir,write_json
from infrastructure.host.provision import durable_write,check_mount

def cmd(args,**kw):return subprocess.run(args,check=True,timeout=kw.pop("timeout",180),**kw)

def copy_file(source,target,mode):
    s=source.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:raise RuntimeError("invalid restore input")
    if target.exists() and (target.is_symlink() or not target.is_file()):raise RuntimeError("invalid restore target")
    fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,mode)
    with os.fdopen(fd,"wb") as out,source.open("rb") as src:
        os.fchmod(out.fileno(),mode)
        while b:=src.read(MIB):out.write(b)
        out.flush();os.fsync(out.fileno())
    sync_dir(target.parent)

def new_install(base,root,require):
    if base.exists() and any(p!=root for p in base.iterdir()):raise RuntimeError("installation path not empty")
    if root.exists() and any(p.name!="lost+found" for p in root.iterdir()):raise RuntimeError("restore data root not empty")
    if require:check_mount(root)
    if Path("/etc/systemd/system/polygraph.service").exists():raise RuntimeError("existing Polygraph service")
    if subprocess.run(["sh","-c","ss -H -ltn '( sport = :80 or sport = :443 )' | grep -q ."]).returncode==0:raise RuntimeError("HTTP ports occupied")
    if subprocess.run(["sh","-c","command -v docker >/dev/null"]).returncode==0:
        ids=cmd(["docker","ps","-aq","--filter","label=com.docker.compose.project=polygraph"],capture_output=True,text=True).stdout
        if ids.strip():raise RuntimeError("existing Compose project")

def run(archive,key,base,root,require,source,requested_domain):
    started=time.monotonic()
    if os.geteuid()!=0:raise RuntimeError("root required")
    archive=Path(canonical(str(archive)));key=Path(canonical(str(key)))
    base=Path(canonical(str(base)));root=Path(canonical(str(root)))
    if not 0<regular(archive).st_size<=MAX_BUNDLE:raise RuntimeError("archive size")
    ks=regular(key)
    if ks.st_mode&0o077 or ks.st_size!=65 or not re.fullmatch(r"[a-f0-9]{64}\n",key.read_text()):raise RuntimeError("invalid recovery key")
    for p in (base.parent,root.parent if root.parent.exists() else base.parent):
        fd=_open_root(str(p));os.close(fd)
    new_install(base,root,require)
    # On a truly fresh server install the required tools only after OS preflight.
    check([("/",2*1024**3,50000),(str(base.parent),5*MAX_BUNDLE+3*MAX_DUMP,8192)])
    if require:check([(str(root),PG_OPERATIONAL_HEADROOM+5*MAX_BUNDLE+3*MAX_DUMP,8192)])
    if subprocess.run(["sh","-c","command -v gpg >/dev/null"]).returncode:
        cmd(["apt-get","update"],timeout=300);cmd(["apt-get","install","-y","gnupg"],timeout=300)
    # Restore uses the exact trusted checkout revision, not executable files
    # provided by the archive. User specifies domain (same domain required
    # to retain original TLS; different domain is a separate migration).
    sha=cmd(["git","-c","safe.directory="+str(source),"rev-parse","HEAD"],cwd=source,capture_output=True,text=True).stdout.strip()
    if not re.fullmatch("[a-f0-9]{40}",sha):raise RuntimeError("release SHA")
    domain(requested_domain)
    args=[sys.executable,"-m","infrastructure.host.provision","--install",str(base),"--storage",str(root),"--domain",requested_domain,"--release",sha]
    if require:args.append("--require-mount")
    cmd(args,cwd=source,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"})
    config=base/"config/deployment.env";c=read_config(config)
    marker=base/"config/restore-in-progress";identity=uuid4()
    write_json(marker,{"id":str(identity),"phase":"restore","release":sha})
    work=root/CATEGORIES["updater"].path/"restore"
    with Paths(str(root),identity=c["STORAGE_ID"],require_mount=require).open(exclusive=True,blocking=False) as fd:
        validate_tree(fd,str(root));work.mkdir(mode=0o700)
        def guard(n):check([(str(root),PG_OPERATIONAL_HEADROOM+3*MAX_DUMP+n+128*MIB,4096)],read_policy(c)[1])
        meta=unpack(archive,key,work,guard)
        if meta["format"]!=FORMAT or meta["release"]!=sha:raise RuntimeError("backup release does not match trusted checkout")
        old=read_config(work/"config/deployment.env")
        if old["DOMAIN"]!=requested_domain or old["RELEASE_ID"]!=sha:raise RuntimeError("restore domain/release mismatch")
        for name in ("compose.yaml","infrastructure/caddy/Caddyfile","backend/alembic.ini"):
            trusted=cmd(["git","-c","safe.directory="+str(source),"show",sha+":"+name],cwd=source,capture_output=True).stdout
            if (work/"release"/name).read_bytes()!=trusted:raise RuntimeError("release manifest mismatch")
        # No app or PG service has started yet. Original DB credentials are
        # installed before initdb creates the roles on this empty server.
        for name in SECRET_NAMES:copy_file(work/"config/secrets"/name,base/"config/secrets"/name,0o444)
        copy_file(work/"config/storage-policy.env",base/"config/storage-policy.env",0o600)
        copy_file(key,base/"config"/KEY,0o400)
        read_policy(c)
        caddy=root/CATEGORIES["caddy"].path
        if (work/"caddy").exists():
            for p in (work/"caddy").rglob("*"):
                if p.is_file():
                    target=caddy/p.relative_to(work/"caddy");target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                    copy_file(p,target,0o600)
    env={**os.environ,"DOMAIN":requested_domain,"INSTALL_ROOT":str(base),"STORAGE_ROOT":str(root),"REQUIRE_MOUNT":str(int(require)),"RESTORE_PREPARE":"1","PYTHONDONTWRITEBYTECODE":"1"}
    cmd(["bash","scripts/install.sh"],cwd=source,env=env,timeout=1200)
    # Only PostgreSQL; no Caddy/API/worker is allowed before verified restore.
    release=base/"current"
    compose=["docker","compose","--env-file",str(config),"--env-file",str(base/"config/storage-policy.env"),"-f",str(release/"compose.yaml")]
    cmd(compose+["up","-d","--no-build","--wait","--wait-timeout","180","postgres"],timeout=240)
    previous=os.getcwd();os.chdir(release)
    try:
        with Paths(str(root),identity=c["STORAGE_ID"],require_mount=require).open(exclusive=True,blocking=False):
            def sql(db,statement):return pg(str(config),"psql","-XAt","-U","postgres","-d",db,"-v","ON_ERROR_STOP=1","-c",statement,capture_output=True,text=True).stdout.strip()
            if sql("polygraph","SELECT count(*) FROM pg_tables WHERE schemaname='public'")!="0":raise RuntimeError("restore target is not empty")
            target="polygraph_verify_"+identity.hex
            restore_db(str(config),work/"database.dump",target,meta["tables"])
            # Retain exact data; initialize only excluded operational mailbox rows.
            sql(target,"SET ROLE polygraph; INSERT INTO storage_control(singleton) VALUES(true); INSERT INTO backup_control(singleton) VALUES(true); INSERT INTO update_control(singleton) VALUES(true)")
            if digest_tables(str(config),target)!=meta["tables"]:raise RuntimeError("restored canonical data changed")
            pg(str(config),"dropdb","-U","postgres","polygraph")
            sql("postgres",f"ALTER DATABASE {target} RENAME TO polygraph")
            if digest_tables(str(config),"polygraph")!=meta["tables"]:raise RuntimeError("final database mismatch")
            remove_tree(work)
            # Original bootstrap password is not meaningful; never leave the
            # randomly generated fresh password next to restored credentials.
            initial=Path("/run/polygraph-bootstrap/initial-admin-password")
            if initial.exists() and not initial.is_symlink():initial.unlink()
            marker.unlink();sync_dir(marker.parent)
    finally:os.chdir(previous)
    # As with initial installation, enabling a unit is not evidence that
    # startup succeeded. Check the actual restored deployment before success.
    cmd(["systemctl","start","polygraph-storage-guard.service"],timeout=90)
    cmd(["systemctl","enable","polygraph.service"],timeout=60)
    cmd(["systemctl","start","polygraph.service"],timeout=300)
    cmd(["systemctl","is-active","--quiet","polygraph.service"])
    for name in ("postgres","api","worker","caddy"):
        cid=cmd(compose+["ps","-q",name],capture_output=True,text=True).stdout.strip()
        if not cid or cmd(["docker","inspect","-f","{{.State.Health.Status}}",cid],capture_output=True,text=True).stdout.strip()!="healthy":
            raise RuntimeError("restored service unhealthy: "+name)
    cid=cmd(compose+["ps","-aq","migrate"],capture_output=True,text=True).stdout.strip()
    if not cid or cmd(["docker","inspect","-f","{{.State.Status}}:{{.State.ExitCode}}",cid],capture_output=True,text=True).stdout.strip()!="exited:0":
        raise RuntimeError("restored migration failed")
    curl=["curl","--fail","--silent","--show-error","--max-time","20","--resolve",requested_domain+":443:127.0.0.1"]
    if requested_domain=="localhost":
        curl+=["--cacert",str(root/CATEGORIES["caddy"].path/"data/caddy/pki/authorities/local/root.crt")]
    result=cmd(curl+["https://"+requested_domain+"/api/ready"],capture_output=True,text=True).stdout
    if json.loads(result).get("status")!="ready":raise RuntimeError("restored HTTPS not ready")
    cmd(["systemctl","enable","--now","polygraph-backup.timer","polygraph-updater.timer"],timeout=60)
    for name in ("polygraph-backup.timer","polygraph-updater.timer"):
        cmd(["systemctl","is-active","--quiet",name])
    print("CLEAN_RESTORE_OK",round(time.monotonic()-started,3))

def main():
    a=argparse.ArgumentParser()
    a.add_argument("--archive",required=True);a.add_argument("--key",required=True)
    a.add_argument("--domain",required=True);a.add_argument("--install",default="/opt/print")
    a.add_argument("--storage");a.add_argument("--require-mount",action="store_true")
    x=a.parse_args();source=Path.cwd()
    run(x.archive,x.key,x.install,x.storage or x.install+"/storage",x.require_mount,source,x.domain)
if __name__=="__main__":main()
