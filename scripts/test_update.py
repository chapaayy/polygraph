"""Explicit root-only test upgrade. No web offer, no stable publication.

Executed in memory by the pinned bootstrap command; imports the installed
updater from the root-owned current release, never candidate Python code.
The redesign test candidate must satisfy the exact same eight workflow gates;
Import runtime now includes the real cards/plan/reimport/export smoke flow.
"""
import argparse,json,os,sys,time
from pathlib import Path

REQUIRED=("ci.yml","frontend.yml","data-integration.yml","import-runtime.yml",
          "production-browser.yml","export-runtime.yml","storage-admin-runtime.yml","updater-runtime.yml")

def test_offer(current,target,github,validate_sha):
    current=validate_sha(current);target=validate_sha(target)
    if current==target:raise RuntimeError("already installed")
    main=validate_sha(github("/commits/main")["sha"])
    for ancestor,descendant in ((target,main),(current,target)):
        if ancestor==descendant:continue
        comparison=github("/compare/"+ancestor+"..."+descendant)
        if comparison.get("status")!="ahead" or comparison.get("merge_base_commit",{}).get("sha")!=ancestor:
            raise RuntimeError("target must be on main and descend from installed release")
    for workflow in REQUIRED:
        path="/actions/workflows/"+workflow+"/runs?head_sha="+target+"&branch=main&per_page=20"
        runs=github(path).get("workflow_runs",[])
        # Latest matching attempt only; never fall back to an older passing run.
        matching=[r for r in runs if r.get("head_sha")==target and r.get("head_branch")=="main"
                  and r.get("event") in ("push","workflow_dispatch")]
        if not matching or matching[0].get("status")!="completed" or matching[0].get("conclusion")!="success":
            raise RuntimeError("test update refused: "+workflow+" has no current successful run")
    return {"sha":target,"checked_at":time.time(),"published_at":None,"update":True,"channel":"test"}

def main():
    parser=argparse.ArgumentParser(description="Explicit non-stable Polygraph test update")
    parser.add_argument("--sha",required=True)
    parser.add_argument("--config",default="/opt/print/config/deployment.env")
    args=parser.parse_args()
    if os.geteuid()!=0:raise RuntimeError("root required")
    # Standard installed path; root-owned directories, no arbitrary Python path.
    config=Path(args.config)
    if config!=Path("/opt/print/config/deployment.env"):raise RuntimeError("standard deployment required")
    current=Path("/opt/print/current")
    release=current.resolve(strict=True)
    if release.parent!=Path("/opt/print/releases") or not current.is_symlink() or current.lstat().st_uid!=0 or config.is_symlink():raise RuntimeError("installed release identity")
    for path in (Path("/opt/print"),release.parent,release,config.parent,config):
        st=path.stat()
        if st.st_uid!=0 or st.st_mode&0o022:raise RuntimeError("unsafe installed path")
    os.chdir(release);sys.path.insert(0,str(release))
    from infrastructure.host.release_source import github,sha
    from infrastructure.host.settings import read_config
    from infrastructure.host.updater import Updater,lock,TERMINAL
    old=read_config(str(config))["RELEASE_ID"]
    if release.name!=old:raise RuntimeError("installed release identity")
    target=sha(args.sha)
    print("ТЕСТОВОЕ обновление, не стабильный релиз:",old,"->",target,flush=True)
    # Confirmation comes from the actual controlling terminal, not piped code.
    with open("/dev/tty","w",encoding="utf-8") as prompt:
        prompt.write("Введите TEST "+target+" для подтверждения: ");prompt.flush()
    with open("/dev/tty","r",encoding="utf-8") as tty:
        if tty.readline().strip()!="TEST "+target:raise SystemExit("Отменено; изменений нет.")
    with lock():
        u=Updater(str(config))
        if u.c["RELEASE_ID"]!=old or current.resolve()!=release:raise RuntimeError("installed version changed")
        if u.marker.exists() or u.runtime.exists() or u.state.get("phase") not in TERMINAL-{"forward_required","recovery_required"}:
            raise RuntimeError("update recovery required")
        mailbox=json.loads(u.sql(release,"SELECT row_to_json(c) FROM update_control c WHERE singleton","polygraph"))
        request=mailbox.get("request_id")
        if request and request!=u.state.get("request_id"):raise RuntimeError("pending web update request")
        offer=test_offer(old,target,github,sha)
        if json.loads(u.sql(release,"SELECT row_to_json(c) FROM update_control c WHERE singleton","polygraph")).get("request_id")!=request:
            raise RuntimeError("web update request changed")
        print("Проверки GitHub Actions подтверждены. Запускается штатная транзакция updater.",flush=True)
        u.apply(target,request,verified_offer=offer)
        if u.state.get("phase")!="success":raise RuntimeError("test update not successful")
        print("Тестовая версия установлена:",target,flush=True)

if __name__=="__main__":main()
