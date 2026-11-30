"""Disposable CI DB: real empty install and upgrade from populated stage 1."""
import os
from pathlib import Path
import subprocess
import sys
import psycopg
from uuid import uuid4

admin=os.environ["POLYGRAPH_DATA_ADMIN_DSN"]
dsn=os.environ["POLYGRAPH_DATA_TEST_DSN"]
if "127.0.0.1" not in admin or os.environ.get("POLYGRAPH_DATA_DISPOSABLE")!="1":
    raise RuntimeError("only disposable CI database")
def migrate(target):
    subprocess.run([sys.executable,"-m","alembic","-c","backend/alembic.ini","upgrade",target],check=True)
def reset():
    with psycopg.connect(admin,autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS polygraph WITH (FORCE)")
        c.execute("CREATE DATABASE polygraph OWNER polygraph")
with psycopg.connect(admin,autocommit=True) as c:
    c.execute("CREATE ROLE polygraph LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD 'integration-only-app'")
reset()
migrate("head")
with psycopg.connect(dsn) as c:
    assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0003_data_integrity"
    assert c.execute("SELECT count(*) FROM source_snapshots").fetchone()[0]==0
print("DATA_EMPTY_MIGRATION_OK")
reset()
migrate("0001_storage")
oid=uuid4()
with psycopg.connect(dsn) as c:
    c.execute("""INSERT INTO storage_objects(id,category,task_id,device,max_logical,remaining_bytes,remaining_inodes,state,lease_id,expires_at)
        VALUES(%s,'uploads',%s,1,4096,4096,1,'reserved',%s,now()+interval '1 hour')""",(oid,uuid4(),uuid4()))
migrate("head")
with psycopg.connect(dsn) as c:
    assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0003_data_integrity"
    assert c.execute("SELECT max_logical FROM storage_objects WHERE id=%s",(oid,)).fetchone()[0]==4096
    c.execute("DELETE FROM storage_objects WHERE id=%s",(oid,))
    assert c.execute("SELECT count(*) FROM source_snapshots").fetchone()[0]==0
print("DATA_POPULATED_MIGRATION_OK")
