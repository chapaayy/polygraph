"""Host-only strict config parsing; no secret values in env files."""
import os
from pathlib import Path
import re
from uuid import UUID

def canonical(value):
    if not re.fullmatch(r"/[A-Za-z0-9._/-]+",value) or os.path.normpath(value)!=value or value=="/":
        raise ValueError("invalid canonical path")
    return value

def domain(value):
    if value=="localhost": return value  # local integration only
    if len(value)>253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",value):
        raise ValueError("invalid domain")
    return value

def read_config(path):
    keys={"DOMAIN","STORAGE_ROOT","CONFIG_ROOT","STORAGE_ID","RELEASE_ID","REQUIRE_MOUNT"}
    result={}
    for line in Path(path).read_text().splitlines():
        if not line: continue
        key,sep,value=line.partition("=")
        if not sep or key not in keys or key in result: raise ValueError("invalid config")
        result[key]=value
    if set(result)!=keys: raise ValueError("missing config")
    domain(result["DOMAIN"])
    canonical(result["STORAGE_ROOT"]);canonical(result["CONFIG_ROOT"])
    UUID(result["STORAGE_ID"])
    if result["REQUIRE_MOUNT"] not in ("0","1") or not re.fullmatch(r"[a-f0-9]{40}",result["RELEASE_ID"]):
        raise ValueError("invalid deployment configuration")
    return result
