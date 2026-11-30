"""Offline root-only bootstrap password reset; never print credentials."""
import argparse
import getpass
import os
from pathlib import Path
import secrets
import stat
import subprocess
from backend.app.auth import password_hash
from infrastructure.host.settings import read_config

def replace_secret(directory,name,value):
    target=directory/name
    s=target.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_uid!=0:
        raise RuntimeError("unsafe secret file")
    temporary=directory/("."+name+".reset")
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
    try:
        with os.fdopen(fd,"w") as f:
            os.fchmod(f.fileno(),0o444)
            f.write(value+"\n");f.flush();os.fsync(f.fileno())
        os.replace(temporary,target)
        fd=os.open(directory,os.O_DIRECTORY|os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        if temporary.exists(): temporary.unlink()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",required=True)
    args=parser.parse_args()
    if os.geteuid()!=0: raise RuntimeError("root required")
    c=read_config(args.config)
    directory=Path(c["CONFIG_ROOT"])/"secrets"
    if directory.is_symlink() or directory.stat().st_uid!=0 or directory.stat().st_mode&0o077:
        raise RuntimeError("unsafe secret directory")
    result=subprocess.run(["systemctl","is-active","--quiet","polygraph.service"])
    if result.returncode==0: raise RuntimeError("stop polygraph.service first")
    # Stopped service alone is insufficient if someone ran Compose manually.
    out=subprocess.run(["docker","ps","-q","--filter","label=com.docker.compose.project=polygraph"],capture_output=True,text=True,check=True)
    if out.stdout.strip(): raise RuntimeError("project containers still running")
    password=getpass.getpass("New administrator password: ")
    if len(password)<16 or password!=getpass.getpass("Repeat password: "):
        raise RuntimeError("password mismatch or shorter than 16 characters")
    replace_secret(directory,"admin_hash",password_hash(password))
    replace_secret(directory,"session_key",secrets.token_hex(32))
    # Existing stopped containers bind the old inode. Recreate on the next start.
    subprocess.run(["docker","compose","--env-file",args.config,"rm","-f","api","worker","migrate"],check=True)
    p=Path("/run/polygraph-bootstrap/initial-admin-password")
    if p.exists() and not p.is_symlink(): p.unlink()
    print("Administrator credentials reset; start polygraph.service")
if __name__=="__main__": main()
