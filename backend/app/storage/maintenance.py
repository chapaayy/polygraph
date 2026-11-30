"""Host-issued maintenance barrier. Never trust a client-supplied flag."""
import json
from pathlib import Path
from .manager import InsufficientStorage
PATH=Path("/run/polygraph-host/maintenance.json")
def active(identity):
    try:
        with PATH.open("rb") as f:raw=f.read(4097)
    except FileNotFoundError:return False
    try:
        if len(raw)>4096:raise ValueError("maintenance bound")
        return json.loads(raw)["storage_id"]==identity
    except Exception:return True
def require_writable(identity):
    if active(identity):raise InsufficientStorage("maintenance in progress")
