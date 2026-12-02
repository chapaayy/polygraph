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
    assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0017_import_order_name"
    assert c.execute("SELECT count(*) FROM source_snapshots").fetchone()[0]==0
print("DATA_EMPTY_MIGRATION_OK")
reset()
migrate("0001_storage")
oid=uuid4()
with psycopg.connect(dsn) as c:
    c.execute("""INSERT INTO storage_objects(id,category,task_id,device,max_logical,remaining_bytes,remaining_inodes,state,lease_id,expires_at)
        VALUES(%s,'uploads',%s,1,4096,4096,1,'reserved',%s,now()+interval '1 hour')""",(oid,uuid4(),uuid4()))
migrate("0002_data")
with psycopg.connect(dsn) as c:
    assert c.execute("SELECT max_logical FROM storage_objects WHERE id=%s",(oid,)).fetchone()[0]==4096
    c.execute("DELETE FROM storage_objects WHERE id=%s",(oid,))
    assert c.execute("SELECT count(*) FROM source_snapshots").fetchone()[0]==0
print("DATA_POPULATED_MIGRATION_OK")
# Apply 0003 to actual already populated 0002 business data, not an empty schema.
from tempfile import TemporaryDirectory
from backend.app.storage.manager import StorageManager
from backend.app.storage.paths import Paths
from backend.app.data.snapshots import SnapshotStore
from backend.app.data.projection import ProjectionStore
from backend.app.data.local import LocalStore
with TemporaryDirectory() as root:
    identity=str(uuid4())
    Path(root,".polygraph-storage").write_text(identity)
    manager=StorageManager(dsn,Paths(root,identity=identity),reserve_bytes=1024**2,reserve_inodes=10)
    store=SnapshotStore(manager)
    source,scope=store.create_source("migration fixture","default")
    schema={"format":"xlsx-values-v1","date_system":"1900","sheets":[{"name":"Sheet","header_row":1,
              "columns":[{"index":1,"header":{"kind":"text","value":"Product"}}]}]}
    rows=[(1,2,[{"kind":"text","value":"000123"}])]
    snapshot=store.accept(source=source,scope=scope,attempt=uuid4(),filename="fixture.xlsx",file_digest="a"*64,
                          actor="test",coverage="unknown",parser_version="test1",mapping_version="test1",schema=schema,rows=rows)
    projection=ProjectionStore(manager).build(snapshot,rule={"name":"test","normalization_version":"1",
        "matching_version":"1","status_version":"unknown"},mappings=[{"sheet_no":1,"row_no":2,"order_key":"test-order","product_key":"000123"}])
    with psycopg.connect(dsn) as c:
        product=c.execute("SELECT product_id FROM operation_observations WHERE projection_id=%s",(projection,)).fetchone()[0]
    local=LocalStore(manager)
    local.set_state(product,expected_revision=0,actor="employee",plan_kind="note",plan_note="дек")
    local.comment(product,"employee","preserve")
    before=store.reconstruct(snapshot)
    migrate("head")
    assert store.reconstruct(snapshot)==before
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0]=="0017_import_order_name"
        assert c.execute("SELECT plan_note,revision,agreed_date,actual_date FROM product_local_state WHERE product_id=%s",(product,)).fetchone()==("дек",1,None,None)
        assert c.execute("SELECT body FROM product_comments WHERE product_id=%s",(product,)).fetchone()[0]=="preserve"
    assert local.set_state(product,expected_revision=1,actor="employee",plan_kind="cleared")==2
print("DATA_BUSINESS_POPULATED_MIGRATION_OK")
