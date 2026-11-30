"""Trusted main-only GitHub source, pinned object identity and bounded extraction."""
import errno,hashlib,json,os,re,socket,ssl,stat,subprocess,tarfile,time,urllib.request,urllib.error
from pathlib import Path
from backend.app.storage.catalog import MIB
from backend.app.storage.host import measure_tree
from infrastructure.host.backup import sync_dir,write_json
REPO="https://github.com/chapaayy/polygraph.git"
API="https://api.github.com/repos/chapaayy/polygraph"
MAX_SOURCE=64*MIB
MAX_GIT=128*MIB
MAX_FILES=6000

def sha(value):
    if not isinstance(value,str) or not re.fullmatch("[a-f0-9]{40}",value):raise ValueError("release SHA")
    return value

class GitHubNetworkError(RuntimeError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)

def github_error(reason):
    if isinstance(reason,ssl.SSLCertVerificationError):return "github_tls_certificate",False
    if isinstance(reason,ssl.SSLError):return "github_tls",False
    if isinstance(reason,socket.gaierror):return "github_dns",reason.errno==socket.EAI_AGAIN
    if isinstance(reason,TimeoutError):return "github_timeout",True
    if isinstance(reason,OSError) and reason.errno in (errno.ECONNRESET,errno.ECONNREFUSED,errno.EHOSTUNREACH,errno.ENETUNREACH,errno.EPIPE):
        return "github_connection",True
    return "github_network",False

def github(path):
    req=urllib.request.Request(API+path,headers={"Accept":"application/vnd.github+json","User-Agent":"polygraph-host-updater"})
    deadline=time.monotonic()+20
    for attempt in range(3):
        try:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise GitHubNetworkError("github_timeout")
            with urllib.request.urlopen(req,timeout=remaining) as r:
                if not r.url.startswith(API+"/"):raise RuntimeError("unexpected GitHub response")
                raw=r.read(2*MIB+1)
            if len(raw)>2*MIB:raise RuntimeError("release metadata bound")
            return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code not in (429,502,503,504):raise
            code,retry="github_http_"+str(exc.code),True
            exc.close()
        except urllib.error.URLError as exc:
            code,retry=github_error(exc.reason)
        except (TimeoutError,ConnectionError,ssl.SSLError) as exc:
            code,retry=github_error(exc)
        delay=.5*(attempt+1)
        if not retry or attempt==2 or time.monotonic()+delay>=deadline:
            raise GitHubNetworkError(code) from None
        time.sleep(delay)


def release_commit(release):
    # Publication is the explicit production-acceptance boundary. Require an
    # exact commit in the release metadata and independently resolve its tag.
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise RuntimeError("release is not approved for production")
    target=sha(release.get("target_commitish"))
    tag=release.get("tag_name")
    published=release.get("published_at")
    if not isinstance(tag,str) or not re.fullmatch(r"v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})",tag):
        raise RuntimeError("invalid production release tag")
    if not isinstance(published,str) or not 1<=len(published)<=64:
        raise RuntimeError("release publication timestamp missing")
    ref=github("/git/ref/tags/"+tag)
    if ref.get("ref")!="refs/tags/"+tag:
        raise RuntimeError("release tag identity mismatch")
    obj=ref["object"]
    # Support lightweight and annotated tags without unbounded dereferencing.
    for _ in range(4):
        if obj.get("type")!="tag":
            break
        obj=github("/git/tags/"+sha(obj.get("sha")))["object"]
    if obj.get("type")!="commit" or sha(obj.get("sha"))!=target:
        raise RuntimeError("release tag does not match approved commit")
    return target


def require_fast_ci(target):
    result=github("/actions/workflows/ci.yml/runs?head_sha="+target+"&status=success&per_page=5")
    if not any(run.get("head_sha")==target and run.get("head_branch")=="main"
               and run.get("status")=="completed" and run.get("conclusion")=="success"
               for run in result.get("workflow_runs",[])):
        raise RuntimeError("approved commit has no successful Fast CI on main")


def require_production_acceptance(target):
    # A release alone is not proof of acceptance. This workflow checks all
    # mandatory same-SHA jobs and the combined final acceptance before publish.
    result=github("/actions/workflows/production-release.yml/runs?head_sha="+target+"&branch=main&per_page=10")
    runs=result.get("workflow_runs",[])
    if not runs or not any(run.get("head_sha")==target and run.get("head_branch")=="main"
                           and run.get("event")=="workflow_dispatch"
                           and run.get("status")=="completed" and run.get("conclusion")=="success"
                           for run in runs):
        raise RuntimeError("release lacks successful production acceptance")

def available(current):
    current=sha(current)
    try:
        release=github("/releases/latest")
    except urllib.error.HTTPError as exc:
        if exc.code!=404:
            raise
        # No production publication: never substitute the development HEAD.
        return {"sha":current,"checked_at":time.time(),"published_at":None,
                "update":False,"reason":"no_release"}
    target=release_commit(release)
    main=sha(github("/commits/main")["sha"])
    if target!=main:
        compare=github("/compare/"+target+"..."+main)
        if compare.get("status")!="ahead" or compare.get("merge_base_commit",{}).get("sha")!=target:
            raise RuntimeError("approved release is not on main")
    require_fast_ci(target)
    require_production_acceptance(target)
    result={"sha":target,"checked_at":time.time(),"published_at":release["published_at"],
            "update":target!=current}
    if target!=current:
        compare=github("/compare/"+current+"..."+target)
        ancestor=compare.get("merge_base_commit",{}).get("sha")
        if compare.get("status")=="behind" and ancestor==target:
            return {**result,"sha":current,"update":False,"reason":"installed_ahead"}
        if compare.get("status")!="ahead" or ancestor!=current:
            raise RuntimeError("approved release is not a descendant of installed release")
    return result

def command(args,cwd,guard=None,seconds=300):
    proc=subprocess.Popen(args,cwd=cwd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True,
        env={**os.environ,"GIT_TERMINAL_PROMPT":"0","GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","PYTHONDONTWRITEBYTECODE":"1"})
    deadline=time.monotonic()+seconds
    try:
        while proc.poll() is None:
            if time.monotonic()>deadline:raise TimeoutError("release command deadline")
            if guard:guard()
            time.sleep(.5)
        if proc.returncode:raise RuntimeError("release command failed")
    finally:
        if proc.poll() is None:
            import signal
            os.killpg(proc.pid,signal.SIGKILL);proc.wait()

def valid_member(name):
    parts=name.rstrip("/").split("/")
    return len(parts)<=16 and len(name)<=1024 and all(re.fullmatch(r"[A-Za-z0-9_. @+,-]{1,255}",p) and p not in (".","..") for p in parts)

def filehash(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        while b:=f.read(MIB):h.update(b)
    return h.hexdigest()

def extract(repo,target,stage,guard):
    proc=subprocess.Popen(["git","-C",str(repo),"archive","--format=tar",target],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    entries={};total=0
    try:
        with tarfile.open(fileobj=proc.stdout,mode="r|") as archive:
            for m in archive:
                if not valid_member(m.name) or m.name==".polygraph-release.json" or m.name in entries or len(entries)>=MAX_FILES:raise RuntimeError("invalid release member")
                p=stage/m.name
                if m.isdir():
                    p.mkdir(parents=True,exist_ok=True,mode=0o755)
                    entries[m.name]={"directory":True}
                    continue
                if not m.isfile() or not 0<=m.size<=MAX_SOURCE or total+m.size>MAX_SOURCE:raise RuntimeError("release extraction bound")
                total+=m.size;guard()
                p.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
                with p.open("xb") as f,archive.extractfile(m) as s:
                    os.fchmod(f.fileno(),0o755 if m.mode&0o111 else 0o644)
                    while b:=s.read(MIB):f.write(b)
                    f.flush();os.fsync(f.fileno())
                entries[m.name]={"bytes":m.size,"sha256":filehash(p)}
        if proc.wait(timeout=30):raise RuntimeError("git archive failed")
    finally:
        if proc.poll() is None:proc.kill();proc.wait()
        proc.stdout.close()
    if not {"compose.yaml","scripts/install.sh","backend/app/main.py","infrastructure/host/updater.py"}<=set(entries):raise RuntimeError("incomplete release")
    for p in stage.rglob("*"):
        if p.is_dir():entries.setdefault(p.relative_to(stage).as_posix(),{"directory":True})
    write_json(stage/".polygraph-release.json",{"sha":target,"files":entries,"bytes":total})
    sync_dir(stage)

def verify_release(path,target):
    m=path/".polygraph-release.json"
    if m.is_symlink() or not m.is_file() or m.stat().st_size>2*MIB:raise RuntimeError("release manifest unavailable")
    value=json.loads(m.read_text())
    if value["sha"]!=sha(target) or len(value["files"])>MAX_FILES*2:raise RuntimeError("release identity")
    actual=set()
    for p in path.rglob("*"):
        name=p.relative_to(path).as_posix()
        if name==m.name:continue
        actual.add(name);meta=value["files"].get(name)
        s=p.lstat()
        if not meta or p.is_symlink() or s.st_uid!=0:raise RuntimeError("unknown release content")
        if meta.get("directory"):
            if not stat.S_ISDIR(s.st_mode):raise RuntimeError("release directory")
        elif not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_size!=meta["bytes"] or filehash(p)!=meta["sha256"]:raise RuntimeError("release checksum")
    if actual!=set(value["files"]):raise RuntimeError("missing release content")
    return value

def prepare(c,target,work,guard,remote=REPO):
    # Only the internal integration harness may use a local source; UI/CLI
    # never accept a repository URL.
    target=sha(target);base=Path(c["CONFIG_ROOT"]).parent;release=base/"releases"/target
    if release.exists():
        verify_release(release,target);return release
    git=work/"git";git.mkdir(mode=0o700)
    def bounded():
        guard()
        if measure_tree(str(git),max_entries=10000).allocated>MAX_GIT:raise RuntimeError("git staging bound")
    command(["git","init","--bare","--quiet",str(git)],work,bounded,30)
    command(["git","-C",str(git),"fetch","--depth=1","--no-tags","--no-recurse-submodules",remote,target],work,bounded,180)
    got=subprocess.check_output(["git","-C",str(git),"rev-parse","FETCH_HEAD"],text=True,timeout=15).strip()
    if got!=target:raise RuntimeError("git pin mismatch")
    command(["git","-C",str(git),"fsck","--strict","--no-reflogs",target],work,bounded,60)
    stage=base/"releases"/("."+target+".update")
    if stage.exists():raise RuntimeError("interrupted release staging requires recovery")
    stage.mkdir(mode=0o700)
    extract(git,target,stage,guard)
    verify_release(stage,target)
    stage.rename(release);sync_dir(release.parent)
    return release
