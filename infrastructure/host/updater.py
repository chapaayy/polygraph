"""Independent, durable, pinned updater. No destructive rollback after opening.

Database migrations run on a clone; original DB remains untouched until
candidate health passes. Before opening, recovery renames the original back.
After opening, recovery is forward-only. No Docker global operations.
"""
import argparse,fcntl,json,os,re,stat,subprocess,sys,time
from pathlib import Path
from uuid import UUID,uuid4
from contextlib import contextmanager
from backend.app.storage.catalog import CATEGORIES,MIB,PG_OPERATIONAL_HEADROOM
from backend.app.storage.backup_contract import MAX_BUNDLE,MAX_DUMP
from backend.app.storage.host import _open_root,_mount_id,filesystem
from backend.app.storage.paths import Paths
from infrastructure.host.settings import read_config
from infrastructure.host.storage_policy import read as read_policy
from infrastructure.host.preflight import check,validate_tree,docker_root
from infrastructure.host.backup import sync_dir,write_json
from infrastructure.host.backup_service import replace
from infrastructure.host.full_backup import run as backup_run,read_json,remove_tree,secure_dir
from infrastructure.host.release_source import available,sha,prepare,verify_release,command,REPO,MAX_GIT,MAX_SOURCE,GitHubNetworkError
OUT=Path("/run/polygraph-host")
NAME="updater-state.json"
LOCK=Path("/run/polygraph-updater")
SERVICES=("postgres","api","worker","caddy")
UNITS=("polygraph-storage-guard.service","polygraph-storage-guard.timer","polygraph-storage-watch.service","polygraph-backup.service","polygraph-backup.timer","polygraph-updater.service","polygraph-updater.timer")
TERMINAL={"idle","checked","success","rolled_back","failed","forward_required","recovery_required"}

def run_cmd(args,**kw):
    return subprocess.run(args,check=True,timeout=kw.pop("timeout",240),**kw)

@contextmanager
def lock():
    secure_dir(LOCK);fd=_open_root(str(LOCK))
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);yield
    finally:os.close(fd)

class Updater:
    def __init__(self,config):
        self.config=str(Path(config));self.c=read_config(config)
        self.root=Path(self.c["STORAGE_ROOT"]);self.base=Path(self.c["CONFIG_ROOT"]).parent
        self.config_dir=Path(self.c["CONFIG_ROOT"]);self.releases=self.base/"releases"
        self.path=self.root/CATEGORIES["system"].path/NAME
        self.marker=self.config_dir/"update-in-progress"
        self.runtime=OUT/"maintenance.json"
        self.paths=Paths(str(self.root),identity=self.c["STORAGE_ID"],require_mount=self.c["REQUIRE_MOUNT"]=="1")
        with self.paths.open(blocking=False):
            try:self.state=read_json(self.path)
            except FileNotFoundError:self.state={"phase":"idle","history":[],"available":None,"request_id":None,"current":self.c["RELEASE_ID"],"previous":None}
        if self.state.get("storage_id",self.c["STORAGE_ID"])!=self.c["STORAGE_ID"]:raise RuntimeError("update journal identity")
        # Idle ticks publish directly to /run without a persistent write.
        # Every snapshot must carry the same validated storage identity.
        self.state["storage_id"]=self.c["STORAGE_ID"]

    def persist(self):
        self.state["storage_id"]=self.c["STORAGE_ID"];self.state["updated_at"]=time.time()
        with self.paths.open(blocking=False) as rootfd:
            fd=_open_root(str(self.path.parent))
            try:
                if _mount_id(fd)!=_mount_id(rootfd):raise RuntimeError("system mount")
            finally:os.close(fd)
            fs=filesystem(str(self.path.parent))
            if fs.available<16*MIB or fs.inode_available<32:raise RuntimeError("update journal headroom")
            replace(self.path,self.state,0o600)
        replace(OUT/NAME,self.state,0o644)

    def phase(self,value,**fields):
        self.state.update(phase=value,**fields);self.persist()

    def finish(self,value,error=None):
        self.state.update(phase=value,error=error,finished_at=time.time())
        receipt={k:self.state.get(k) for k in ("operation_id","request_id","old","target","phase","error","finished_at","backup","writes_opened")}
        self.state["history"]=(self.state.get("history",[])+[receipt])[-16:]
        self.persist()

    def check_release(self,request=None):
        if self.marker.exists():raise RuntimeError("update recovery required")
        self.state.update(request_id=request,error=None,operation_id=str(uuid4()),old=None,target=None,writes_opened=False,downtime_started=False,backup=None,available=None)
        self.phase("checking")
        try:
            self.state["available"]=available(read_config(self.config)["RELEASE_ID"])
            self.state["current"]=read_config(self.config)["RELEASE_ID"]
            self.finish("checked")
        except GitHubNetworkError as exc:self.finish("failed",exc.code)
        except Exception as exc:self.finish("failed",type(exc).__name__)

    def dc(self,release,*args,config=None,**kw):
        base=["docker","compose","--env-file",config or self.config,"--env-file",str(self.config_dir/"storage-policy.env"),"-f",str(release/"compose.yaml")]
        return run_cmd(base+list(args),**kw)

    def sql(self,release,statement,db="postgres"):
        return self.dc(release,"exec","-T","postgres","psql","-XAt","-U","postgres","-d",db,"-v","ON_ERROR_STOP=1","-c",statement,capture_output=True,text=True).stdout.strip()

    def db_names(self,release):
        return set(self.sql(release,"SELECT datname FROM pg_database").splitlines())

    def system(self,*args,seconds=300):
        run_cmd(["systemctl",*args],timeout=seconds,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

    def cfg_text(self,target):
        values=read_config(self.config);values["RELEASE_ID"]=sha(target)
        return "\n".join(f"{k}={v}" for k,v in values.items())+"\n"

    def switch(self,target):
        target=sha(target);release=self.releases/target
        if not release.is_dir() or release.is_symlink():raise RuntimeError("release directory missing")
        tmp=self.config_dir/"deployment.env.update"
        if tmp.exists():
            s=tmp.lstat()
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0 or s.st_size>2048:raise RuntimeError("unknown deployment staging")
            read_config(tmp);tmp.unlink()
        fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"w") as f:f.write(self.cfg_text(target));f.flush();os.fsync(f.fileno())
        os.replace(tmp,self.config);sync_dir(self.config_dir)
        link=self.base/"current";staged=self.base/"current.update"
        if staged.is_symlink():
            if os.readlink(staged) not in [str(self.releases/x) for x in (self.state["old"],self.state["target"])]:raise RuntimeError("unknown release symlink")
            staged.unlink()
        if staged.exists() or not link.is_symlink() or os.readlink(link) not in [str(self.releases/x) for x in (self.state["old"],self.state["target"])]:raise RuntimeError("unexpected current link")
        staged.symlink_to(release);os.replace(staged,link);sync_dir(self.base)
        self.c=read_config(self.config)

    def barrier(self):
        if not self.marker.exists():
            write_json(self.marker,{"id":self.state["operation_id"],"old":self.state["old"],"target":self.state["target"]})
        else:
            m=read_json(self.marker)
            if m["id"]!=self.state["operation_id"]:raise RuntimeError("foreign update intent")
        replace(self.runtime,{"storage_id":self.c["STORAGE_ID"],"id":self.state["operation_id"]},0o644)

    def clear_barrier(self):
        if self.marker.exists():
            if read_json(self.marker)["id"]!=self.state["operation_id"]:raise RuntimeError("foreign update intent")
            self.marker.unlink();sync_dir(self.config_dir)
        if self.runtime.exists():
            m=read_json(self.runtime)
            if m["id"]!=self.state["operation_id"]:raise RuntimeError("foreign maintenance marker")
            self.runtime.unlink();sync_dir(OUT)

    def drain(self):
        deadline=time.monotonic()+120
        while True:
            try:
                with self.paths.open(exclusive=True,blocking=False) as fd:
                    validate_tree(fd,str(self.root))
                    return
            except BlockingIOError:
                if time.monotonic()>=deadline:raise TimeoutError("active storage lease did not drain")
                time.sleep(1)

    def preflight(self,db_bytes,build):
        if not 0<db_bytes<=MAX_DUMP:raise RuntimeError("database update bound")
        p=read_policy(self.c)[1]
        targets=[(str(self.root),PG_OPERATIONAL_HEADROOM+5*MAX_BUNDLE+5*db_bytes+128*MIB+(MAX_GIT if build else 0),8192),
                 (str(self.base),MAX_SOURCE+128*MIB if build else 128*MIB,4096),
                 ("/",128*MIB,2048),(docker_root(),4*1024*MIB if build else 128*MIB,50000)]
        if os.path.isdir("/var/lib/containerd"):targets.append(("/var/lib/containerd",2*1024*MIB if build else 128*MIB,50000))
        with self.paths.open(exclusive=True,blocking=False) as fd:
            validate_tree(fd,str(self.root));check(targets,p)

    def during_build(self):
        # Before and throughout source/image writes. No source download may
        # bypass real capacity on any relevant filesystem.
        targets=[(str(self.root),PG_OPERATIONAL_HEADROOM+MAX_BUNDLE,4096),(str(self.base),128*MIB,2048),("/",128*MIB,2048),(docker_root(),128*MIB,4096)]
        if os.path.isdir("/var/lib/containerd"):targets.append(("/var/lib/containerd",128*MIB,4096))
        check(targets,read_policy(self.c)[1])

    def compatible(self,old,new,candidate_config):
        for name in UNITS:
            a=old/"infrastructure/systemd"/name;b=new/"infrastructure/systemd"/name
            if a.read_bytes()!=b.read_bytes():raise RuntimeError("host unit change requires reviewed installer migration")
        if (old/"infrastructure/postgres/init-app.sh").read_bytes()!=(new/"infrastructure/postgres/init-app.sh").read_bytes():raise RuntimeError("database init contract changed")
        a=json.loads(self.dc(old,"config","--format","json",capture_output=True,text=True).stdout)
        b=json.loads(self.dc(new,"config","--format","json",config=str(candidate_config),capture_output=True,text=True).stdout)
        if a["name"]!="polygraph" or b["name"]!="polygraph" or set(a["services"])!=set(b["services"]) or set(b["services"])!={"api","worker","migrate","postgres","caddy"}:raise RuntimeError("Compose project contract changed")
        def normal(value,release):
            return json.loads(json.dumps(value).replace(str(release),"<release>"))
        if normal(a["services"]["postgres"],old)!=normal(b["services"]["postgres"],new):raise RuntimeError("PostgreSQL infrastructure change requires review")
        for service in b["services"]:
            for key in ("volumes","ports","networks","secrets","privileged","cap_add","devices","network_mode"):
                if normal(a["services"][service].get(key),old)!=normal(b["services"][service].get(key),new):raise RuntimeError("Compose resource contract changed")

    def health(self,release):
        self.dc(release,"up","-d","--no-build","--wait","--wait-timeout","180",timeout=240)
        for service in SERVICES:
            cid=self.dc(release,"ps","-q",service,capture_output=True,text=True).stdout.strip()
            if not cid:raise RuntimeError("missing service")
            state=run_cmd(["docker","inspect","-f","{{.State.Health.Status}}",cid],capture_output=True,text=True).stdout.strip()
            if state!="healthy":raise RuntimeError("unhealthy service")
        cid=self.dc(release,"ps","-aq","migrate",capture_output=True,text=True).stdout.strip()
        if not cid or run_cmd(["docker","inspect","-f","{{.State.ExitCode}}",cid],capture_output=True,text=True).stdout.strip()!="0":raise RuntimeError("migration failure")
        host=self.c["DOMAIN"];url="https://"+host+"/api/ready"
        curl=["curl","--fail","--silent","--show-error","--max-time","20","--resolve",host+":443:127.0.0.1"]
        if host=="localhost":curl+=["--cacert",str(self.root/CATEGORIES["caddy"].path/"data/caddy/pki/authorities/local/root.crt")]
        body=run_cmd(curl+[url],capture_output=True,text=True).stdout
        if json.loads(body)["status"]!="ready":raise RuntimeError("HTTPS readiness failed")
        self.dc(release,"exec","-T","api","python","-c",
            "import psycopg;from backend.app.config import dsn; c=psycopg.connect(dsn());c.execute('CREATE TEMP TABLE polygraph_update_probe(v integer)');c.execute('INSERT INTO polygraph_update_probe VALUES(42)');assert c.execute('SELECT v FROM polygraph_update_probe').fetchone()[0]==42;c.rollback();c.close()",
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

    def stop_background(self):
        self.system("stop","polygraph-backup.timer")
        # Never kill a running backup. Its operation must complete first.
        deadline=time.monotonic()+180
        while subprocess.run(["systemctl","is-active","--quiet","polygraph-backup.service"]).returncode==0:
            if time.monotonic()>deadline:raise TimeoutError("backup still active")
            time.sleep(2)

    def start_guard(self):
        self.system("start","polygraph-storage-guard.timer")
        self.system("start","polygraph-storage-guard.service",seconds=90)

    def stop_application(self,release):
        self.system("stop","polygraph.service")
        self.dc(release,"stop","api","worker","caddy","migrate",timeout=120)
        self.dc(release,"up","-d","--no-build","--wait","--wait-timeout","120","postgres",timeout=180)

    def names(self):
        uid=UUID(self.state["operation_id"]).hex
        return "polygraph_candidate_"+uid,"polygraph_rollback_"+uid

    def workdir(self):
        return self.root/CATEGORIES["updater"].path/str(UUID(self.state["operation_id"]))

    def cleanup_work(self):
        p=self.workdir()
        if not p.exists():return
        intent=read_json(p/"intent.json")
        if intent["id"]!=self.state["operation_id"] or intent["target"]!=self.state["target"]:raise RuntimeError("unknown update staging")
        if any(x.name not in ("intent.json","git","candidate.env") for x in p.iterdir()):raise RuntimeError("unknown update work content")
        remove_tree(p)

    def cleanup_releases(self):
        protected={self.state.get("current"),self.state.get("previous"),self.state.get("old"),self.state.get("target")}
        # Never remove an image used by any container, including foreign.
        used=set(run_cmd(["docker","ps","-a","--format","{{.Image}}"],capture_output=True,text=True).stdout.splitlines())
        for p in self.releases.iterdir():
            if p.name in protected or not re.fullmatch("[a-f0-9]{40}",p.name):continue
            if not (p/".polygraph-release.json").is_file():continue
            verify_release(p,p.name)
            images=["polygraph-api:"+p.name,"polygraph-caddy:"+p.name]
            if any(x in used for x in images):continue
            for image in images:
                exists=subprocess.run(["docker","image","inspect",image],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
                if exists:run_cmd(["docker","image","rm",image],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)
            remove_tree(p)

    def open_new(self,new):
        # Persist the irreversible boundary BEFORE allowing ANY new write.
        self.phase("opening",writes_opened=True,current=self.state["target"],previous=self.state["old"])
        # Keep runtime maintenance barrier until systemd has accepted startup.
        if self.marker.exists():
            if read_json(self.marker)["id"]!=self.state["operation_id"]:raise RuntimeError("update intent mismatch")
            self.marker.unlink();sync_dir(self.config_dir)
        self.system("start","polygraph.service",seconds=300)
        self.clear_barrier()
        self.system("start","polygraph-backup.timer")
        # Old DB is now an obsolete verified snapshot, never a rollback target
        # for new writes. Its encrypted pre-update copy remains protected.
        candidate,rollback=self.names()
        if rollback in self.db_names(new):self.sql(new,"DROP DATABASE "+rollback)
        self.phase("opening",cleanup="pending")
        try:
            self.cleanup_work();self.cleanup_releases()
            self.state["cleanup"]="complete"
        except Exception:self.state["cleanup"]="manual_review"
        self.finish("success")

    def rollback(self):
        old=self.releases/sha(self.state["old"]);new=self.releases/sha(self.state["target"])
        if self.state.get("writes_opened"):raise RuntimeError("rollback forbidden after opening")
        self.barrier()
        self.stop_background()
        self.system("stop","polygraph-storage-guard.timer","polygraph-storage-guard.service")
        # Compose contract ensures identical PG infrastructure; choose old
        # files explicitly even if config/current was switched mid-crash.
        self.stop_application(old)
        candidate,rollback=self.names();names=self.db_names(old)
        if rollback in names:
            if "polygraph" in names:
                if candidate in names:raise RuntimeError("ambiguous database recovery state")
                self.sql(old,"ALTER DATABASE polygraph RENAME TO "+candidate)
            self.sql(old,"ALTER DATABASE "+rollback+" RENAME TO polygraph")
        elif "polygraph" not in names:raise RuntimeError("original database unavailable")
        if candidate in self.db_names(old):self.sql(old,"DROP DATABASE "+candidate)
        self.switch(self.state["old"])
        self.start_guard();self.health(old)
        self.clear_barrier()
        self.system("start","polygraph.service",seconds=300)
        self.system("start","polygraph-backup.timer")
        self.state["current"]=self.state["old"]
        try:self.cleanup_work()
        except Exception:self.state["cleanup"]="manual_review"
        self.finish("rolled_back",self.state.get("error"))

    def recover(self):
        if self.state.get("phase") in TERMINAL-{"forward_required","recovery_required"} and not self.marker.exists() and not self.runtime.exists():return
        if not self.state.get("old") or not self.state.get("target"):
            self.finish("failed","interrupted_check");return
        if self.state.get("writes_opened"):
            try:
                # Forward-only recovery, never rename/drop live DB.
                new=self.releases/sha(self.state["target"])
                self.switch(self.state["target"]);self.start_guard();self.health(new);self.open_new(new)
            except Exception as exc:self.finish("forward_required",type(exc).__name__)
        elif not self.state.get("downtime_started"):
            # Refusal while site is live must not stop or recreate it.
            self.clear_barrier();self.system("start","polygraph-backup.timer")
            try:self.cleanup_work()
            except Exception:self.state["cleanup"]="manual_review"
            self.finish("failed","interrupted_preparation")
        elif self.marker.exists() or self.state["phase"] in ("closing","backup","cloning","migrating","swapping","starting","validated","recovery_required"):
            try:self.rollback()
            except Exception as exc:self.finish("recovery_required",type(exc).__name__)
        else:
            try:self.cleanup_work()
            except Exception:self.state["cleanup"]="manual_review"
            self.finish("failed","interrupted_preparation")

    def apply(self,target,request=None,*,remote=REPO,verified_offer=None):
        target=sha(target);oldsha=read_config(self.config)["RELEASE_ID"]
        if target==oldsha:raise ValueError("already installed")
        if self.marker.exists() or self.state.get("phase") not in TERMINAL:raise RuntimeError("update recovery required")
        if self.state.get("phase") in ("forward_required","recovery_required"):raise RuntimeError("update recovery required")
        offer=verified_offer if verified_offer is not None else available(oldsha)
        if offer["sha"]!=target or not offer["update"]:raise RuntimeError("offered version changed")
        old=self.releases/oldsha
        if not (self.base/"current").is_symlink() or os.readlink(self.base/"current")!=str(old):raise RuntimeError("installed release identity")
        # Bound retained directories. Unknown releases are never pruned.
        if len(list(self.releases.iterdir()))>=5:raise RuntimeError("release retention requires review")
        self.state.update(operation_id=str(uuid4()),request_id=request,old=oldsha,target=target,available=offer,
            error=None,backup=None,writes_opened=False,downtime_started=False,started_at=time.time(),current=oldsha)
        self.phase("preparing")
        try:
            size=int(self.sql(old,"SELECT pg_database_size('polygraph')"))
            self.preflight(size,True)
            work=self.workdir();work.mkdir(mode=0o700)
            write_json(work/"intent.json",{"id":self.state["operation_id"],"target":target})
            new=prepare(self.c,target,work,self.during_build,remote=remote)
            cfg=work/"candidate.env"
            fd=os.open(cfg,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,"w") as f:f.write(self.cfg_text(target));f.flush();os.fsync(f.fileno())
            self.compatible(old,new,cfg)
            self.phase("building")
            command(["docker","compose","--env-file",str(cfg),"--env-file",str(self.config_dir/"storage-policy.env"),"-f",str(new/"compose.yaml"),"build"],new,self.during_build,900)
            verify_release(new,target)
            self.preflight(size,False)
            self.phase("closing")
            self.stop_background();self.barrier();self.drain()
            # Fresh capacity check before stopping the production service.
            size=int(self.sql(old,"SELECT pg_database_size('polygraph')"));self.preflight(size,False)
            self.phase("closing",downtime_started=True)
            self.stop_application(old)
            self.phase("backup")
            # Full pre-update backup from frozen business state, protected and
            # independently verified. Backup helper uses current release cwd.
            prev=os.getcwd();os.chdir(old)
            try:b=backup_run(self.config,"create",kind="pre_update",operation_id=self.state["operation_id"],updater=True)
            finally:os.chdir(prev)
            self.state["backup"]=b["id"]
            self.phase("cloning")
            self.system("stop","polygraph-storage-guard.timer","polygraph-storage-guard.service")
            self.preflight(size,False)
            candidate,rollback=self.names()
            if {candidate,rollback}&self.db_names(old):raise RuntimeError("unexpected update database")
            self.sql(old,"CREATE DATABASE "+candidate+" TEMPLATE polygraph OWNER polygraph STRATEGY FILE_COPY")
            self.phase("migrating")
            self.dc(new,"run","--rm","--no-deps","-e","PGDATABASE="+candidate,"migrate",config=str(cfg),timeout=300,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if not self.sql(old,"SELECT version_num FROM alembic_version",candidate):raise RuntimeError("candidate migration version missing")
            self.phase("swapping")
            self.sql(old,"ALTER DATABASE polygraph RENAME TO "+rollback)
            self.sql(old,"ALTER DATABASE "+candidate+" RENAME TO polygraph")
            self.switch(target)
            self.phase("starting")
            self.start_guard();self.health(new)
            self.phase("validated")
            self.open_new(new)
        except Exception as exc:
            self.state["error"]=type(exc).__name__
            self.persist()
            if self.state.get("writes_opened"):self.finish("forward_required",type(exc).__name__)
            elif self.marker.exists() and self.state.get("downtime_started"):
                try:self.rollback()
                except Exception as rec:self.finish("recovery_required",type(rec).__name__)
            else:
                try:self.clear_barrier();self.system("start","polygraph-backup.timer");self.cleanup_work()
                except Exception:self.state["cleanup"]="manual_review"
                self.finish("failed",type(exc).__name__)
            raise

    def tick(self):
        if self.marker.exists() or self.state.get("phase") not in TERMINAL:
            if self.state.get("phase") not in ("forward_required","recovery_required"):self.recover()
            else:replace(OUT/NAME,self.state,0o644)
            return
        if self.state.get("phase") in ("forward_required","recovery_required"):
            replace(OUT/NAME,self.state,0o644);return
        current=self.releases/read_config(self.config)["RELEASE_ID"]
        try:
            raw=self.sql(current,"SELECT row_to_json(c) FROM update_control c WHERE singleton","polygraph")
            r=json.loads(raw)
        except Exception:
            replace(OUT/NAME,{**self.state,"availability":"unavailable"},0o644);return
        uid=r.get("request_id")
        if not uid or uid==self.state.get("request_id"):
            replace(OUT/NAME,self.state,0o644);return
        uid=str(UUID(uid))
        if r["action"]=="check":self.check_release(uid)
        elif r["action"]=="apply":
            try:self.apply(r["release"],uid)
            except Exception as exc:
                if self.state.get("request_id")!=uid:
                    self.state["request_id"]=uid;self.finish("failed",type(exc).__name__)
        else:raise RuntimeError("invalid update action")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True);parser.add_argument("action",choices=("tick","check","apply","status","recover"))
    parser.add_argument("--sha");a=parser.parse_args()
    if os.geteuid()!=0:raise RuntimeError("root required")
    with lock():
        u=Updater(a.config)
        if a.action=="tick":u.tick()
        elif a.action=="check":u.check_release()
        elif a.action=="apply":u.apply(a.sha)
        elif a.action=="recover":u.recover()
        else:print(json.dumps(u.state));return
        print(json.dumps({k:u.state.get(k) for k in ("phase","current","target","error")}))
if __name__=="__main__":
    try:main()
    except BlockingIOError:pass
