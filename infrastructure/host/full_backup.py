"""Root-only, bounded encrypted full backup. No plaintext archive is published.

The independent host holds the storage root exclusively throughout capture,
verification and retention. The download mount contains ciphertext only.
"""
import argparse,hashlib,json,os,re,secrets,selectors,stat,subprocess,tarfile,time
from pathlib import Path
from uuid import uuid4,UUID
from backend.app.storage.backup_contract import MAX_DUMP,MAX_CONFIG,MAX_BUNDLE,MAX_POOL,MAX_FILES,SECRET_NAMES,EXCLUDED,DEFAULT,policy,backup_id
from backend.app.storage.catalog import CATEGORIES,MIB,PG_OPERATIONAL_HEADROOM
from backend.app.storage.host import _open_root,_mount_id,filesystem
from backend.app.storage.paths import Paths
from infrastructure.host.settings import read_config
from infrastructure.host.storage_policy import read as read_policy
from infrastructure.host.preflight import check,validate_tree
from infrastructure.host.backup import pg,dbsize,sync_dir,write_json,checksum

KEY="backup-recovery.key"
FORMAT="polygraph-full-v1"
ROOTNAME="full"
HISTORY_LIMIT=16

def secure_dir(p,mode=0o700):
    p.mkdir(mode=mode,exist_ok=True)
    s=p.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid!=0 or s.st_mode&0o022:raise RuntimeError("unsafe backup directory")

def key_file(c,create=False):
    p=Path(c["CONFIG_ROOT"])/KEY
    if create and not p.exists():
        from infrastructure.host.provision import durable_write
        durable_write(p,secrets.token_hex(32),0o400)
    s=p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0 or s.st_mode&0o077 or s.st_size!=65:raise RuntimeError("invalid recovery key")
    if not re.fullmatch(r"[a-f0-9]{64}\n",p.read_text()):raise RuntimeError("invalid recovery key")
    return p

def gpg(key,operation):
    # No key in process arguments, logs, environment or backup. No persistent
    # GnuPG keyring: private bounded runtime directory on /run.
    home=Path("/run/polygraph-backup-crypto")
    secure_dir(home)
    return ["gpg","--no-options","--homedir",str(home),"--batch","--no-tty","--pinentry-mode","loopback",
            "--passphrase-file",str(key),"--no-symkey-cache","--output","-"]+(
            ["--symmetric","--cipher-algo","AES256","--compress-algo","none","--force-mdc"] if operation=="encrypt" else ["--decrypt"])

def read_json(p,maximum=65536):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0 or s.st_size>maximum:raise RuntimeError("unsafe backup metadata")
        return json.load(f)

def regular(p):
    s=p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0:raise RuntimeError("unsafe backup file")
    return s

def folder(c,kind="scheduled"):
    if kind not in ("scheduled","pre_update"):raise ValueError("backup kind")
    return Path(c["STORAGE_ROOT"])/CATEGORIES[kind].path/ROOTNAME

def inventory(directory):
    result=[]
    if not directory.exists():return result
    secure_dir(directory,0o755)
    for p in directory.iterdir():
        if p.name in (".pending",".deleting"):continue
        uid=backup_id(p.name)
        if uid!=p.name:raise RuntimeError("noncanonical backup id")
        secure_dir(p,0o755)
        if {x.name for x in p.iterdir()}!={"manifest.json","bundle.gpg"}:raise RuntimeError("unknown backup contents")
        m=read_json(p/"manifest.json");s=regular(p/"bundle.gpg")
        if m["format"]!=FORMAT or m["id"]!=uid or not 0<s.st_size<=MAX_BUNDLE or s.st_size!=m["bytes"]:raise RuntimeError("invalid backup metadata")
        result.append(m)
    return sorted(result,key=lambda m:(m["created_at"],m["id"]),reverse=True)

def write_stream(proc,destination,limit,guard,seconds=300):
    deadline=time.monotonic()+seconds;total=0
    try:
        with destination.open("xb") as out,selectors.DefaultSelector() as selector:
            os.chmod(destination,0o600)
            selector.register(proc.stdout,selectors.EVENT_READ)
            while True:
                left=deadline-time.monotonic()
                if left<=0 or not selector.select(left):raise TimeoutError("backup stream deadline")
                chunk=os.read(proc.stdout.fileno(),MIB)
                if not chunk:break
                total+=len(chunk)
                if total>limit:raise RuntimeError("backup byte limit")
                guard(len(chunk));out.write(chunk)
            out.flush();os.fsync(out.fileno())
        if proc.wait(timeout=max(1,deadline-time.monotonic())):raise RuntimeError("backup child failed")
        return total
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
        proc.stdout.close()

def digest_tables(config,database):
    # One row hash per row, deterministic sorted order. No row contents/logs
    # leave PG, including password hashes. Independent restoration comparison.
    names=pg(config,"psql","-XAt","-U","postgres","-d",database,"-v","ON_ERROR_STOP=1","-c",
        "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename",capture_output=True,text=True).stdout.splitlines()
    if len(names)>128:raise RuntimeError("table bound")
    result={}
    for name in names:
        if not re.fullmatch("[a-z_][a-z0-9_]*",name):raise RuntimeError("unexpected table name")
        if name in EXCLUDED:continue
        sql=f"SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM public.{name} t ORDER BY 1"
        p=subprocess.Popen(["docker","compose","--env-file",config,"exec","-T","postgres","psql","-XAt","-U","postgres","-d",database,"-v","ON_ERROR_STOP=1","-c",sql],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        h=hashlib.sha256();n=0;deadline=time.monotonic()+180
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(p.stdout,selectors.EVENT_READ)
                while True:
                    left=deadline-time.monotonic()
                    if left<=0 or not sel.select(left):raise TimeoutError("fingerprint deadline")
                    b=os.read(p.stdout.fileno(),65536)
                    if not b:break
                    n+=b.count(b"\n");h.update(b)
                    if n>5_000_000:raise RuntimeError("fingerprint row bound")
            if p.wait(timeout=10):raise RuntimeError("fingerprint failed")
        finally:
            if p.poll() is None:p.kill();p.wait()
            p.stdout.close()
        result[name]={"rows":n,"sha256":h.hexdigest()}
    return result

def inputs(c):
    root=Path(c["STORAGE_ROOT"]);config=Path(c["CONFIG_ROOT"])
    yield "config/deployment.env",config/"deployment.env"
    yield "config/storage-policy.env",config/"storage-policy.env"
    for name in SECRET_NAMES:yield "config/secrets/"+name,config/"secrets"/name
    # Caddy is the only persistent non-DB data. Copy regular files only,
    # compare inode/mtime/size around reads and reject mount crossings.
    caddy=root/CATEGORIES["caddy"].path
    rootfd=_open_root(str(caddy))
    try:mount=_mount_id(rootfd);dev=os.fstat(rootfd).st_dev
    finally:os.close(rootfd)
    for base,dirs,files in os.walk(caddy,followlinks=False):
        for name in dirs:
            p=Path(base)/name;s=p.lstat()
            if not stat.S_ISDIR(s.st_mode) or s.st_dev!=dev:raise RuntimeError("unsafe Caddy tree")
            child=_open_root(str(p))
            try:
                if _mount_id(child)!=mount:raise RuntimeError("Caddy nested mount")
            finally:os.close(child)
        for name in files:
            p=Path(base)/name
            child=os.open(p,os.O_PATH|os.O_NOFOLLOW)
            try:
                if _mount_id(child)!=mount or os.fstat(child).st_dev!=dev:raise RuntimeError("Caddy nested file mount")
            finally:os.close(child)
            yield "caddy/"+p.relative_to(caddy).as_posix(),p
    release=config.parent/"releases"/c["RELEASE_ID"]
    for name in ("compose.yaml","infrastructure/caddy/Caddyfile","backend/alembic.ini"):
        yield "release/"+name,release/name

def allowed(name):
    if name in ("database.dump","content.json","config/deployment.env","config/storage-policy.env"):return True
    if name in {"config/secrets/"+s for s in SECRET_NAMES}:return True
    if name in ("release/compose.yaml","release/infrastructure/caddy/Caddyfile","release/backend/alembic.ini"):return True
    parts=name.split("/")
    return len(parts)>=3 and parts[0]=="caddy" and parts[1] in ("data","config") and all(re.fullmatch(r"[A-Za-z0-9_.@-]{1,255}",p) and p not in (".","..") for p in parts) and len(name)<=1024

def add_file(tar,name,path,limit):
    if not allowed(name):raise RuntimeError("unapproved archive member")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_size>limit:raise RuntimeError("archive input bound")
        info=tarfile.TarInfo(name);info.size=s.st_size;info.mode=0o600;info.uid=s.st_uid;info.gid=s.st_gid
        tar.addfile(info,f)
        end=os.fstat(f.fileno())
        if (s.st_size,s.st_mtime_ns,s.st_ino)!=(end.st_size,end.st_mtime_ns,end.st_ino):raise RuntimeError("archive input changed")
        return s.st_size

def pack(c,pending,key,guard):
    # Tar in a private bounded staging file, encrypted before publication.
    plain=pending/"bundle.tar"
    with tarfile.open(plain,"x",format=tarfile.PAX_FORMAT) as tar:
        os.chmod(plain,0o600)
        add_file(tar,"database.dump",pending/"database.dump",MAX_DUMP)
        add_file(tar,"content.json",pending/"content.json",MIB)
        used=0;count=0
        for name,p in inputs(c):
            count+=1
            if count>MAX_FILES:raise RuntimeError("archive member limit")
            guard(min(MAX_CONFIG-used,MIB))
            used+=add_file(tar,name,p,MAX_CONFIG-used)
    if plain.stat().st_size>MAX_BUNDLE:raise RuntimeError("tar bound")
    with plain.open("rb") as f:
        proc=subprocess.Popen(gpg(key,"encrypt"),stdin=f,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        write_stream(proc,pending/"bundle.gpg",MAX_BUNDLE,guard)
    plain.unlink()

def unpack(bundle,key,work,guard):
    # Authenticate before extracting any content. Decrypted data remains
    # private, bounded and never mounted in the web container.
    with bundle.open("rb") as f:
        proc=subprocess.Popen(gpg(key,"decrypt"),stdin=f,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        write_stream(proc,work/"decoded.tar",MAX_BUNDLE,guard)
    seen=set();total=0
    with tarfile.open(work/"decoded.tar","r:") as tar:
        for m in tar:
            if not m.isfile() or not allowed(m.name) or m.name in seen or len(seen)>=MAX_FILES+2:raise RuntimeError("invalid archive member")
            seen.add(m.name);total+=m.size
            limit=MAX_DUMP if m.name=="database.dump" else MAX_CONFIG
            if not 0<=m.size<=limit or total>MAX_BUNDLE:raise RuntimeError("archive expansion limit")
            target=work/m.name
            target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            guard(m.size)
            with target.open("xb") as out,tar.extractfile(m) as source:
                os.chmod(target,0o600)
                while b:=source.read(MIB):out.write(b)
                out.flush();os.fsync(out.fileno())
    (work/"decoded.tar").unlink()
    required={"database.dump","content.json","config/deployment.env","config/storage-policy.env","release/compose.yaml","release/infrastructure/caddy/Caddyfile","release/backend/alembic.ini"}|{"config/secrets/"+s for s in SECRET_NAMES}
    if not required<=seen:raise RuntimeError("incomplete bundle")
    return read_json(work/"content.json",MIB)

def restore_db(config,dump,target,expected):
    pg(config,"createdb","-U","postgres","--template=template0","--owner=polygraph",target)
    try:
        with dump.open("rb") as f:
            pg(config,"pg_restore","-U","postgres","--role=polygraph","--no-owner","--no-acl","--exit-on-error","-d",target,stdin=f,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if digest_tables(config,target)!=expected:raise RuntimeError("restored database fingerprint mismatch")
        for name in EXCLUDED:
            n=pg(config,"psql","-XAt","-U","postgres","-d",target,"-c",f"SELECT count(*) FROM public.{name}",capture_output=True,text=True).stdout.strip()
            if n!="0":raise RuntimeError("temporary rows restored")
    except BaseException:
        pg(config,"dropdb","-U","postgres","--if-exists",target)
        raise

def remove_tree(p,allowed_names=None):
    # Private known staging only. No symlink, hardlink or mount traversal.
    rootfd=_open_root(str(p));dev=os.fstat(rootfd).st_dev;mount=_mount_id(rootfd)
    def clean(fd):
        with os.scandir(fd) as entries:
            for e in entries:
                child=os.open(e.name,os.O_PATH|os.O_NOFOLLOW,dir_fd=fd)
                try:
                    s=os.fstat(child)
                    if s.st_dev!=dev or _mount_id(child)!=mount:raise RuntimeError("staging mount")
                    if stat.S_ISDIR(s.st_mode):
                        d=os.open(".",os.O_RDONLY|os.O_DIRECTORY,dir_fd=child)
                        try:clean(d)
                        finally:os.close(d)
                        os.rmdir(e.name,dir_fd=fd)
                    elif stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_uid==0:os.unlink(e.name,dir_fd=fd)
                    else:raise RuntimeError("unknown staging entry")
                finally:os.close(child)
    try:clean(rootfd)
    finally:os.close(rootfd)
    p.rmdir();sync_dir(p.parent)

def recover(config,directory):
    p=directory/".pending"
    if not p.exists():return
    secure_dir(p)
    intent=read_json(p/"intent.json")
    if intent.get("format")!=FORMAT:raise RuntimeError("unknown backup intent")
    uid=UUID(intent["id"])
    pg(config,"dropdb","-U","postgres","--if-exists","polygraph_verify_"+uid.hex)
    # Strict staging layout: no unexpected top-level data.
    if any(x.name not in {"intent.json","database.dump","content.json","bundle.tar","bundle.gpg","verify","manifest.json","publish"} for x in p.iterdir()):raise RuntimeError("unknown backup staging")
    remove_tree(p)

def recover_retirement(directory):
    tomb=directory/".deleting"
    if not tomb.exists():return
    secure_dir(tomb)
    names={x.name for x in tomb.iterdir()}
    if not names<={"manifest.json","bundle.gpg"}:raise RuntimeError("unknown retirement content")
    if "bundle.gpg" in names:
        m=read_json(tomb/"manifest.json")
        if m["format"]!=FORMAT or checksum(tomb/"bundle.gpg")!=m["sha256"]:raise RuntimeError("retirement integrity")
        (tomb/"bundle.gpg").unlink()
    if "manifest.json" in names:(tomb/"manifest.json").unlink()
    tomb.rmdir();sync_dir(directory)

def retire(directory,keep):
    recover_retirement(directory)
    copies=inventory(directory)
    # A damaged/unverified copy cannot justify deletion of a good one.
    good=[m for m in copies if m.get("verified") and checksum(directory/m["id"]/"bundle.gpg")==m["sha256"]]
    if not good:return
    protected={m["id"] for m in good[:keep]}
    for m in copies:
        if m["id"] in protected or not m.get("verified"):continue
        p=directory/m["id"]
        if checksum(p/"bundle.gpg")!=m["sha256"]:continue
        # Both known files checked by inventory. Atomic retirement then
        # unlink under exclusive root lock, so no download can be active.
        tomb=directory/".deleting"
        if tomb.exists():raise RuntimeError("backup delete recovery required")
        p.rename(tomb);sync_dir(directory)
        (tomb/"bundle.gpg").unlink();(tomb/"manifest.json").unlink();tomb.rmdir();sync_dir(directory)

def run(config,action,uid=None,keep=3,kind="scheduled",operation_id=None,updater=False):
    c=read_config(config);root=c["STORAGE_ROOT"];pol=read_policy(c)[1]
    if (Path(c["CONFIG_ROOT"])/"update-in-progress").exists() and not updater:raise RuntimeError("update maintenance active")
    with Paths(root,identity=c["STORAGE_ID"],require_mount=c["REQUIRE_MOUNT"]=="1").open(exclusive=True,blocking=False) as fd:
        validate_tree(fd,root)
        directory=folder(c,kind);secure_dir(directory,0o755);os.chmod(directory,0o755)
        recover(config,directory)
        recover_retirement(directory)
        copies=inventory(directory)
        if action=="create" and operation_id:
            existing=next((m for m in copies if m["id"]==backup_id(operation_id)),None)
            if existing:
                if checksum(directory/existing["id"]/"bundle.gpg")!=existing["sha256"]:raise RuntimeError("published backup damaged")
                return existing
        size=dbsize(config)
        if not 0<size<=MAX_DUMP:raise RuntimeError("database backup size bound")
        if action=="create":
            if kind=="scheduled":
                retire(directory,keep);copies=inventory(directory)
            if kind=="pre_update" and len(copies)>=2:raise RuntimeError("protected pre-update pool full")
            if len(copies)>=4 or sum(m["bytes"] for m in copies)+MAX_BUNDLE>MAX_POOL:raise RuntimeError("backup pool full")
        elif action=="verify":
            uid=backup_id(uid);m=next((x for x in copies if x["id"]==uid),None)
            if not m or checksum(directory/uid/"bundle.gpg")!=m["sha256"]:raise RuntimeError("backup checksum mismatch")
            size=max(size,m["database_bytes"])
        else:raise ValueError("backup action")
        # Simultaneous dump, tar, ciphertext, decrypted tar and extracted
        # files plus isolated PG heap/index/WAL and filesystem metadata.
        check([(root,PG_OPERATIONAL_HEADROOM+5*MAX_BUNDLE+3*size+128*MIB,8192)],pol)
        def guard(n):check([(root,PG_OPERATIONAL_HEADROOM+n+3*size+128*MIB,4096)],pol)
        check([(c["CONFIG_ROOT"],MIB,4)],pol)
        # Never silently generate a different key while encrypted copies exist.
        any_existing=bool(copies or inventory(folder(c,"pre_update" if kind=="scheduled" else "scheduled")))
        key=key_file(c,create=action=="create" and not any_existing)
        identity=UUID(str(operation_id)) if operation_id else uuid4();pending=directory/".pending";pending.mkdir(mode=0o700)
        write_json(pending/"intent.json",{"format":FORMAT,"id":str(identity)})
        started=time.monotonic();target="polygraph_verify_"+identity.hex
        try:
            if action=="create":
                expected=digest_tables(config,"polygraph")
                args=["docker","compose","--env-file",config,"exec","-T","postgres","pg_dump","-U","postgres","-d","polygraph","-Fc","--no-owner","--no-acl"]
                args+=["--exclude-table-data=public."+name for name in EXCLUDED]
                write_stream(subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL),pending/"database.dump",MAX_DUMP,guard)
                if digest_tables(config,"polygraph")!=expected:raise RuntimeError("source changed during backup")
                meta={"format":FORMAT,"release":c["RELEASE_ID"],"storage_id":c["STORAGE_ID"],"database_bytes":size,"tables":expected}
                write_json(pending/"content.json",meta)
                pack(c,pending,key,guard)
                bundle=pending/"bundle.gpg"
            else:bundle=directory/uid/"bundle.gpg"
            work=pending/"verify";work.mkdir(mode=0o700)
            meta=unpack(bundle,key,work,guard)
            if meta["format"]!=FORMAT:raise RuntimeError("backup format")
            restore_db(config,work/"database.dump",target,meta["tables"])
            pg(config,"dropdb","-U","postgres","--if-exists",target)
            elapsed=round(time.monotonic()-started,3)
            if action=="verify":return {"id":uid,"verified":True,"seconds":elapsed}
            result={"format":FORMAT,"id":str(identity),"created_at":time.time(),"bytes":bundle.stat().st_size,"sha256":checksum(bundle),"verified":True,"verification_seconds":elapsed,"database_bytes":size,"release":c["RELEASE_ID"],"kind":kind}
            # Publication is a fresh directory, contains ciphertext and public
            # metadata only. Never expose pending plaintext to the API.
            remove_tree(work)
            for name in ("database.dump","content.json"):(pending/name).unlink()
            publication=pending/"publish";publication.mkdir(mode=0o755);os.chmod(publication,0o755)
            bundle.rename(publication/"bundle.gpg")
            write_json(publication/"manifest.json",result)
            os.chmod(publication/"bundle.gpg",0o444);os.chmod(publication/"manifest.json",0o444)
            sync_dir(publication);publication.rename(directory/str(identity));sync_dir(directory)
            if kind=="scheduled":retire(directory,keep)
            elif updater:retire(directory,1)
            return result
        finally:
            if pending.exists():recover(config,directory)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True);parser.add_argument("action",choices=("create","verify"))
    parser.add_argument("--id");parser.add_argument("--keep",type=int,choices=(1,2,3),default=3)
    parser.add_argument("--kind",choices=("scheduled","pre_update"),default="scheduled")
    a=parser.parse_args()
    if os.geteuid()!=0:raise RuntimeError("root required")
    print(json.dumps(run(a.config,a.action,a.id,a.keep,a.kind)))
if __name__=="__main__":main()
