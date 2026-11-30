"""Runtime configuration. Secrets are files, never command-line passwords."""
import os
from pathlib import Path
from .storage.paths import Paths
from .storage.manager import StorageManager
from .storage.guard import require_safe,snapshot
from .storage.maintenance import require_writable
from .storage.policy import validate,DEFAULT
from .storage.catalog import PG_OPERATIONAL_HEADROOM

def secret(name):
    value=Path(os.environ[name]).read_text().strip()
    if not value or len(value)>512:
        raise RuntimeError("invalid secret file")
    return value

def dsn():
    from psycopg.conninfo import make_conninfo
    return make_conninfo(host=os.environ.get("PGHOST","postgres"),
                         dbname=os.environ.get("PGDATABASE","polygraph"),user="polygraph",
                         password=secret("DB_PASSWORD_FILE"),connect_timeout=5)

def storage():
    return StorageManager(dsn(), Paths(os.environ["STORAGE_ROOT"],
                            identity=os.environ["STORAGE_ID"],
                            require_mount=True,category_binds=True),
                            admission_gate=lambda: (require_writable(os.environ['STORAGE_ID']),require_safe(os.environ['STORAGE_ID'])),
                            infrastructure_bytes=PG_OPERATIONAL_HEADROOM,
                            policy_provider=lambda:validate(snapshot(os.environ['STORAGE_ID']).get('policy',DEFAULT)))
