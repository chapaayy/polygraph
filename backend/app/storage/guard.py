"""Read host decision; fail closed for writes if stale, missing or unsafe."""
import json
from pathlib import Path
import time

PATH=Path("/run/polygraph-host/guard.json")

def snapshot(identity):
    try:
        with PATH.open("rb") as f: data=f.read(65537)
        if len(data)>65536: raise ValueError("oversized host snapshot")
        value=json.loads(data)
        age=time.monotonic()-value["measured_monotonic"]
        if value["storage_id"]!=identity or value["boot_id"]!=Path("/proc/sys/kernel/random/boot_id").read_text().strip() or age<0:
            raise ValueError("stale host snapshot")
        if age>150:return {**value,"status":"stale","allowed":False}
        return {"status":"measured",**value}
    except Exception:
        return {"status":"unavailable","allowed":False}

def require_safe(identity):
    from .manager import InsufficientStorage
    if snapshot(identity).get("allowed") is not True:
        raise InsufficientStorage("host resource guard unavailable or unsafe")
