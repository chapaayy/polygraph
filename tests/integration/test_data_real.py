"""Real PostgreSQL 16 acceptance of the stage-2 data layer."""
import os
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from datetime import datetime,date,time,timezone
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import psycopg
from psycopg.rows import dict_row
from openpyxl import load_workbook
from backend.app.data.snapshots import SnapshotStore
from backend.app.data.projection import ProjectionStore
from backend.app.data.local import LocalStore,RevisionConflict
from backend.app.storage.manager import StorageManager,InsufficientStorage
from backend.app.storage.paths import Paths
from backend.app.data.write import budget,admitted
from backend.app.data.codec import canonical
from fixtures.generate_example import generate

DSN=os.environ["POLYGRAPH_DATA_TEST_DSN"]
MIB=1024**2
RULE={"name":"provisional","normalization_version":"1","matching_version":"1","status_version":"unknown"}

def typed(v):
    if v is None: return {"kind":"blank"}
    if isinstance(v,datetime): return {"kind":"datetime","value":v.isoformat()}
    if isinstance(v,date): return {"kind":"date","value":v.isoformat()}
    if isinstance(v,time): return {"kind":"time","value":v.isoformat()}
    if isinstance(v,bool): return {"kind":"boolean","value":v}
    if isinstance(v,(int,float)): return {"kind":"number","value":repr(v)}
    return {"kind":"text","value":v}

def fixture():
    # Test-only adapter; production parser/raw numeric XML lexemes are stage 3.
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/"synthetic.xlsx"
        generate(path)
        wb=load_workbook(path,read_only=True)
        try:
            rows=list(wb.active.values)
            header=rows.pop(0)
            schema={"format":"xlsx-values-v1","date_system":"1900","sheets":[
                {"name":wb.active.title,"header_row":1,"columns":[{"index":i,"header":typed(x)} for i,x in enumerate(header,1)]}]}
            return schema,[(1,i,[typed(x) for x in row]) for i,row in enumerate(rows,2)]
        finally: wb.close()

class RealData(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.identity=str(uuid4())
        Path(self.tmp.name,".polygraph-storage").write_text(self.identity)
        self.manager=StorageManager(DSN,Paths(self.tmp.name,identity=self.identity),reserve_bytes=MIB,reserve_inodes=10)
        self.store=SnapshotStore(self.manager)
        self.source,self.scope=self.store.create_source("synthetic "+self.identity,"default")
        self.schema,self.rows=fixture()

    def accept(self,rows=None,**overrides):
        args=dict(source=self.source,scope=self.scope,attempt=uuid4(),filename="synthetic.xlsx",
                  file_digest="a"*64,actor="test",coverage="unknown",parser_version="test1",
                  mapping_version="test1",schema=self.schema,rows=self.rows if rows is None else rows)
        args.update(overrides)
        return self.store.accept(**args)

    def query(self,sql,params=()):
        with psycopg.connect(DSN,row_factory=dict_row) as c:
            return c.execute(sql,params).fetchall()

    def test_snapshot_roundtrip_dedup_and_order(self):
        # Include identical rows at distinct coordinates, an unknown column,
        # explicit missing/blank, exact numeric lexeme and formula cache.
        self.schema["sheets"][0]["columns"].append({"index":19,"header":{"kind":"text","value":"Future field"}})
        rows=[(s,r,v+[{"kind":"missing"}]) for s,r,v in self.rows]
        rows[0][2][0]={"kind":"number","value":"1.1200000000000001"}
        rows[0][2][-1]={"kind":"formula","expression":"=1+1","cached":{"kind":"number","value":"2"}}
        rows.append((1,40,rows[0][2]))
        a=self.accept(rows)
        h,actual=self.store.reconstruct(a)
        self.assertEqual(h["layout"],self.schema)
        self.assertEqual([(x["sheet_no"],x["row_no"],x["cells"]) for x in actual],rows)
        self.assertEqual(actual[0]["row_version_id"],actual[-1]["row_version_id"])
        self.assertEqual(actual[0]["cells"][1]["value"],"000900001")
        b=self.accept(rows,source_version="newer",file_digest="b"*64)
        h2,_=self.store.reconstruct(b)
        self.assertNotEqual(a,b);self.assertEqual(h["composition_id"],h2["composition_id"])
        rev=[(s,r,v) for (s,r,_),(_,_,v) in zip(rows,reversed(rows))]
        c=self.accept(rev)
        h3,actual3=self.store.reconstruct(c)
        self.assertEqual(h["content_digest"],h3["content_digest"])
        self.assertNotEqual(h["order_digest"],h3["order_digest"])
        self.assertEqual([x["cells"] for x in actual3],[v for _,_,v in rev])
        self.assertEqual(self.query("SELECT count(*) n FROM source_row_versions WHERE schema_id=%s",(h["schema_id"],))[0]["n"],33)
        attempt=uuid4()
        d=self.accept(rows,attempt=attempt)
        self.assertEqual(d,self.accept(rows,attempt=attempt))
        with self.assertRaises(ValueError): self.accept(rev,attempt=attempt)

    def test_hash_collision_checks_actual_equality(self):
        # Deliberately force the rare collision branch; all inserts/reads use real PG.
        rows=self.rows[:2]
        with patch("backend.app.data.snapshots.digest",return_value="f"*64):
            a=self.accept(rows)
            b=self.accept([(1,2,rows[1][2]),(1,3,rows[0][2])])
            h,ar=self.store.reconstruct(a);h2,br=self.store.reconstruct(b)
            self.assertNotEqual(h["composition_id"],h2["composition_id"])
            self.assertNotEqual(ar[0]["row_version_id"],ar[1]["row_version_id"])
            self.assertEqual(ar[0]["row_version_id"],br[1]["row_version_id"])
            self.assertEqual(ar[0]["cells"],rows[0][2])
            self.assertEqual(br[0]["cells"],rows[1][2])

    def test_immutable_database_guards(self):
        a=self.accept()
        h,rows=self.store.reconstruct(a)
        for sql,params in [
            ("UPDATE source_row_versions SET cells='[]' WHERE id=%s",(rows[0]["row_version_id"],)),
            ("DELETE FROM source_snapshots WHERE id=%s",(a,)),
            ("UPDATE source_schemas SET layout='{}' WHERE id=%s",(h["schema_id"],)),
            ("DELETE FROM snapshot_membership WHERE composition_id=%s",(h["composition_id"],)),
            ("INSERT INTO snapshot_membership(composition_id,schema_id,sheet_no,row_no,row_version_id) VALUES(%s,%s,1,100,%s)",(h["composition_id"],h["schema_id"],rows[0]["row_version_id"])),
            ("TRUNCATE source_row_versions CASCADE",()),
        ]:
            with self.subTest(sql=sql),self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
                self.query(sql,params)
        self.assertEqual(self.store.reconstruct(a)[1],rows)

    def test_projection_and_local_replay(self):
        a=self.accept()
        maps=[{"sheet_no":s,"row_no":r,"order_key":v[17]["value"],"product_key":v[1]["value"],
               "operation_label":v[13]["value"],"source_status":v[14]["value"],"next_operation":v[15]["value"]} for s,r,v in self.rows]
        ps=ProjectionStore(self.manager)
        p=ps.build(a,rule=RULE,mappings=maps)
        q=self.query("""SELECT o.id order_id,p.id product_id,p.external_key,ob.operation_id,ob.operation_label
            FROM operation_observations ob JOIN products p ON p.id=ob.product_id JOIN orders o ON o.id=p.order_id
            WHERE ob.projection_id=%s ORDER BY ob.row_no""",(p,))
        self.assertEqual((len({x["order_id"] for x in q}),len({x["product_id"] for x in q}),len(q)),(21,32,33))
        self.assertEqual(q[-1]["product_id"],q[-2]["product_id"])
        self.assertNotEqual(q[-1]["operation_label"],q[-2]["operation_label"])
        self.assertTrue(all(x["operation_id"] is None for x in q))
        product=q[-1]["product_id"]
        local=LocalStore(self.manager)
        self.assertEqual(local.set_state(product,expected_revision=0,actor="employee",plan_kind="date",plan_date=date(2026,12,4),priority=3),1)
        local.comment(product,"employee","keep this")
        self.assertEqual(local.set_state(product,expected_revision=1,actor="employee",plan_kind="cleared",priority=3),2)
        with self.assertRaises(RevisionConflict): local.set_state(product,expected_revision=1,actor="other",plan_kind="unset")
        second=ps.build(a,rule={**RULE,"matching_version":"2"},mappings=maps)
        self.assertNotEqual(p,second)
        self.assertEqual(self.query("SELECT product_id FROM operation_observations WHERE projection_id=%s ORDER BY row_no",(second,))[-1]["product_id"],product)
        self.assertEqual(self.query("SELECT plan_kind,revision,priority FROM product_local_state WHERE product_id=%s",(product,))[0],
                         {"plan_kind":"cleared","revision":2,"priority":3})
        self.assertEqual(self.query("SELECT count(*) n FROM product_local_history WHERE product_id=%s",(product,))[0]["n"],2)
        self.assertEqual(self.query("SELECT body FROM product_comments WHERE product_id=%s",(product,))[0]["body"],"keep this")
        with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
            self.query("UPDATE operation_observations SET operation_label='changed' WHERE projection_id=%s",(p,))
        self.assertEqual(self.store.reconstruct(a)[0]["row_count"],33)

    def test_real_growth_and_admission(self):
        def metrics():
            return self.query("""SELECT pg_database_size(current_database()) AS db,
                (SELECT sum(pg_indexes_size(relid)) FROM pg_stat_user_tables) AS indexes,
                pg_current_wal_insert_lsn()::text AS lsn""")[0]
        before=metrics()
        # Small payload with distinct values that cause actual relation/index growth.
        rows=[(1,i+2,[{"kind":"text","value":f"test-{i:04d}-"+("x"*1024)}]+self.rows[i%33][2][1:]) for i in range(160)]
        a=self.accept(rows)
        after=metrics()
        wal=self.query("SELECT pg_wal_lsn_diff(%s::pg_lsn,%s::pg_lsn) AS n",(after["lsn"],before["lsn"]))[0]["n"]
        actual=after["db"]-before["db"]
        self.assertGreater(actual,0)
        self.assertGreaterEqual(after["indexes"],before["indexes"])
        self.assertGreater(wal,0)
        bound=budget(len(canonical(rows)),len(rows))
        self.assertLess(actual+wal,bound)
        print(f"DATA_GROWTH db_delta={actual} index_delta={after['indexes']-before['indexes']} wal_delta={wal} peak_budget={bound}")
        v=os.statvfs(self.tmp.name)
        denied=SnapshotStore(StorageManager(DSN,Paths(self.tmp.name,identity=self.identity),
                                            reserve_bytes=v.f_bavail*v.f_frsize,reserve_inodes=10))
        with self.assertRaises(InsufficientStorage): denied.create_source("denied","default")
        self.assertEqual(self.store.reconstruct(a)[0]["row_count"],160)

    def test_multi_sheet_all_types_and_scope(self):
        def columns(n):
            return [{"index":i+1,"header":{"kind":"text","value":f"future{i}"}} for i in range(n)]
        values=[{"kind":"missing"},{"kind":"blank"},{"kind":"text","value":""},
                {"kind":"text","value":"000001 "},{"kind":"number","value":"10.119999999999999"},
                {"kind":"boolean","value":False},{"kind":"error","value":"#N/A"},
                {"kind":"date","value":"2026-12-14","excel_serial":"46370","number_format":"dd.mm.yyyy"},
                {"kind":"datetime","value":"2026-12-14T09:30:00","excel_serial":"46370.3958333333"},
                {"kind":"time","value":"00:00:00","excel_serial":"0"},
                {"kind":"duration","value":"1.5","number_format":"[h]:mm"},
                {"kind":"formula","expression":"=SUM(A1:A2)","cached":None},
                {"kind":"text","value":"дек"}]
        self.schema={"format":"xlsx-values-v1","date_system":"1900","sheets":[
            {"name":"First","header_row":2,"columns":columns(len(values))},
            {"name":"Second","header_row":1,"columns":columns(2)}]}
        rows=[(1,1,[{"kind":"missing"}]*len(values)),(1,3,values),
              (1,5,[{"kind":"blank"}]*len(values)),(2,7,[{"kind":"text","value":"000002"},{"kind":"number","value":"+0.00"}])]
        a=self.accept(rows)
        other=self.store.create_scope(self.source,"other")
        self.assertEqual(other,self.store.create_scope(self.source,"other"))
        b=self.accept(rows,scope=other)
        h,ar=self.store.reconstruct(a);h2,br=self.store.reconstruct(b)
        self.assertNotEqual(h["scope_id"],h2["scope_id"])
        self.assertEqual(h["composition_id"],h2["composition_id"])
        self.assertEqual([(x["sheet_no"],x["row_no"],x["cells"]) for x in ar],rows)
        self.assertEqual(ar,br)
        foreign_source,foreign_scope=self.store.create_source("different","default")
        with self.assertRaises(ValueError): self.accept(rows,scope=foreign_scope)
        # No binary/large-object column anywhere in the business schema.
        self.assertEqual(self.query("""SELECT column_name FROM information_schema.columns
            WHERE table_schema='public' AND data_type='bytea'"""),[])
        # pg_largeobject_metadata is readable in this dedicated test DB via admin connection.
        with psycopg.connect(os.environ["POLYGRAPH_DATA_ADMIN_DSN"].rsplit("/",1)[0]+"/polygraph") as admin:
            self.assertEqual(admin.execute("SELECT count(*) FROM pg_largeobject_metadata").fetchone()[0],0)
        # A caller cannot publish a fabricated already sealed empty composition.
        with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
            self.query("""INSERT INTO snapshot_compositions(id,schema_id,order_digest,content_digest,row_count,sealed)
                       VALUES(%s,%s,%s,%s,100,true)""",(uuid4(),h["schema_id"],"a"*64,"a"*64))

    def test_explicit_operation_identity_and_local_audit(self):
        a=self.accept()
        maps=[{"sheet_no":s,"row_no":r,"order_key":v[17]["value"],"product_key":v[1]["value"],
               "operation_label":"same label","operation_key":f"external-{r}"} for s,r,v in self.rows[-2:]]
        p=ProjectionStore(self.manager).build(a,rule=RULE,mappings=maps)
        q=self.query("SELECT product_id,operation_id FROM operation_observations WHERE projection_id=%s ORDER BY row_no",(p,))
        self.assertEqual(q[0]["product_id"],q[1]["product_id"])
        self.assertNotEqual(q[0]["operation_id"],q[1]["operation_id"])
        pid=q[0]["product_id"]
        local=LocalStore(self.manager)
        local.set_state(pid,expected_revision=0,actor="employee",plan_kind="note",plan_note="дек")
        # A direct SQL update without its matching audit must fail at COMMIT.
        with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
            with admitted(self.manager,1024,1) as (conn,check):
                conn.execute("UPDATE product_local_state SET revision=revision+1,plan_note='lost' WHERE product_id=%s",(pid,))
        self.assertTrue(conn.closed)
        with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
            with psycopg.connect(DSN) as conn:
                conn.execute("DELETE FROM product_local_state WHERE product_id=%s",(pid,))
        self.assertEqual(self.query("SELECT revision,plan_note FROM product_local_state WHERE product_id=%s",(pid,))[0],
                         {"revision":1,"plan_note":"дек"})
        # Bad mapping transaction must leave no partial projection.
        with self.assertRaises(ValueError):
            ProjectionStore(self.manager).build(a,rule=RULE,mappings=maps+[dict(maps[0],row_no=999)])
        self.assertEqual(self.query("SELECT count(*) n FROM projection_versions WHERE snapshot_id=%s",(a,))[0]["n"],1)

    def test_concurrent_dedup_real_transactions(self):
        barrier=Barrier(2)
        rows=self.rows[:4]
        def accept():
            barrier.wait(timeout=10)
            return self.accept(rows)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1=pool.submit(accept);f2=pool.submit(accept)
            a,b=f1.result(timeout=30),f2.result(timeout=30)
        h,ar=self.store.reconstruct(a);h2,br=self.store.reconstruct(b)
        self.assertNotEqual(a,b)
        self.assertEqual(h["composition_id"],h2["composition_id"])
        self.assertEqual(ar,br)
        self.assertEqual(self.query("SELECT count(*) n FROM source_row_versions WHERE schema_id=%s",(h["schema_id"],))[0]["n"],4)


class RealSync(unittest.TestCase):
    def setUp(self):
        import io
        from backend.app.data.sync import SyncStore
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        identity=str(uuid4())
        Path(self.tmp.name,".polygraph-storage").write_text(identity)
        self.manager=StorageManager(DSN,Paths(self.tmp.name,identity=identity),reserve_bytes=MIB,reserve_inodes=10)
        self.source,self.scope=SnapshotStore(self.manager).create_source("sync "+identity,"default")
        self.sync=SyncStore(self.manager)
        f=io.BytesIO()
        generate(f)
        w=load_workbook(io.BytesIO(f.getvalue()),read_only=True)
        try:
            values=list(w.active.values)
            self.headers=values[0]
            self.values=values[1:]
        finally: w.close()
        self.initial_at=datetime(2026,11,30,8,tzinfo=timezone.utc)

    def parsed(self,values=None,title="fixture"):
        import io
        from openpyxl import Workbook
        from backend.app.data.xlsx import parse
        w=Workbook()
        w.properties.title=title
        w.active.title="Synthetic"
        w.active.append(self.headers)
        for v in self.values if values is None else values: w.active.append(v)
        stream=io.BytesIO();w.save(stream);stream.seek(0)
        return parse(stream)

    def meta(self,day=0,coverage="complete"):
        from datetime import timedelta
        return dict(source=self.source,scope=self.scope,source_at=self.initial_at+timedelta(days=day),
                    coverage=coverage,filename="synthetic.xlsx",actor="employee")

    def query(self,sql,params=()):
        with psycopg.connect(DSN,row_factory=dict_row) as c:
            return c.execute(sql,params).fetchall()

    def preview(self,parsed,meta=None):
        return self.sync.preview(parsed,**(meta or self.meta()))

    def apply(self,parsed,view,meta=None,**overrides):
        choices={k:v["proposal"]["candidates"][0] for k,v in view["plans"].items()
                 if v["initial"] and v["proposal"]["kind"]=="proposal"}
        args=dict(attempt=uuid4(),token=view["token"],plan_choices=choices)
        args.update(overrides)
        return self.sync.apply(parsed,**(meta or self.meta()),**args)

    def first(self):
        parsed=self.parsed()
        view=self.preview(parsed)
        self.assertEqual(view["errors"],[])
        self.assertEqual((view["orders"],view["products"],view["observations"]),(21,32,33))
        self.assertEqual(view["counts"]["new"],32)
        result=self.apply(parsed,view)
        self.assertEqual(result["revision"],1)
        return parsed,result

    def event_count(self):
        return self.query("""SELECT count(*) n FROM change_events e JOIN projection_versions p
          ON p.id=e.projection_id WHERE p.scope_id=%s""",(self.scope,))[0]["n"]

    def current_product(self,key):
        return self.query("""SELECT st.*,p.external_key FROM scope_product_state st
             JOIN products p ON p.id=st.product_id WHERE st.scope_id=%s AND p.external_key=%s""",(self.scope,key))[0]

    def test_real_xlsx_same_version_and_newer_reorder(self):
        parsed,result=self.first()
        self.assertEqual(self.event_count(),32)
        variant=self.parsed(list(reversed(self.values)),title="different bytes")
        self.assertNotEqual(parsed.file_digest,variant.file_digest)
        view=self.preview(variant)
        self.assertEqual(view["status"],"noop")
        self.assertEqual(view["counts"]["unchanged"],32)
        same=self.apply(variant,view)
        self.assertEqual(same["outcome"],"noop")
        self.assertEqual(same["snapshot_id"],result["snapshot_id"])
        self.assertEqual(self.event_count(),32)
        view=self.preview(variant,self.meta(1))
        self.assertEqual(view["counts"]["unchanged"],32)
        newer=self.apply(variant,view,self.meta(1))
        self.assertEqual(newer["revision"],2)
        self.assertNotEqual(newer["snapshot_id"],result["snapshot_id"])
        self.assertEqual(self.event_count(),32)
        store=SnapshotStore(self.manager)
        h,rows=store.reconstruct(newer["snapshot_id"])
        self.assertEqual(rows[0]["cells"][1]["value"],"000900032")
        old,old_rows=store.reconstruct(result["snapshot_id"])
        self.assertEqual(old_rows[0]["cells"][1]["value"],"000900001")
        self.assertEqual(old["content_digest"],h["content_digest"])

    def test_partial_missing_return_and_preserve_local(self):
        self.first()
        key="000900001";p=self.current_product(key);pid=p["product_id"]
        local=LocalStore(self.manager)
        state=self.query("SELECT revision FROM product_local_state WHERE product_id=%s",(pid,))[0]
        self.assertEqual(local.set_state(pid,expected_revision=state["revision"],actor="employee",plan_kind="cleared",priority=5),2)
        local.comment(pid,"employee","keep")
        partial=self.parsed(self.values[1:2])
        meta=self.meta(1,"partial");view=self.preview(partial,meta)
        self.assertEqual(view["counts"]["missing"],0)
        self.apply(partial,view,meta)
        self.assertEqual(self.current_product(key)["presence"],"present")
        complete=self.parsed(self.values[1:])
        meta=self.meta(2);view=self.preview(complete,meta)
        self.assertEqual(view["counts"]["missing"],1)
        self.apply(complete,view,meta)
        self.assertEqual(self.current_product(key)["presence"],"absent")
        changed=[list(v) for v in self.values]
        changed[0][0]=date(2026,12,30);changed[0][6]=999
        returned=self.parsed(changed)
        meta=self.meta(3);view=self.preview(returned,meta)
        self.assertEqual(view["counts"]["returned"],1)
        self.assertIn("Тираж",view["changes"][key])
        result=self.apply(returned,view,meta)
        self.assertEqual(self.current_product(key)["product_id"],pid)
        self.assertEqual(self.current_product(key)["presence"],"present")
        self.assertEqual(self.query("SELECT plan_kind,priority,revision FROM product_local_state WHERE product_id=%s",(pid,))[0],
                         {"plan_kind":"cleared","priority":5,"revision":2})
        self.assertEqual(self.query("SELECT body FROM product_comments WHERE product_id=%s",(pid,))[0]["body"],"keep")
        kinds={r["kind"] for r in self.query("SELECT kind FROM change_events WHERE projection_id=%s",(result["projection_id"],))}
        self.assertEqual(kinds,{"returned","observations_changed"})

    def test_conflicts_stale_empty_and_retry(self):
        from backend.app.data.sync import ImportConflict,StalePreview
        parsed,result=self.first()
        changed=[list(v) for v in self.values];changed[0][6]=888
        different=self.parsed(changed)
        view=self.preview(different)
        self.assertEqual(view["status"],"version_conflict")
        with self.assertRaises(ImportConflict): self.apply(different,view)
        older=self.meta(-1);view=self.preview(parsed,older)
        self.assertEqual(view["status"],"older")
        with self.assertRaises(ImportConflict): self.apply(parsed,view,older)
        empty=self.parsed([])
        later=self.meta(1);view=self.preview(empty,later)
        self.assertTrue(view["requires_shrink_confirmation"])
        self.assertEqual(view["counts"]["missing"],32)
        with self.assertRaises(ImportConflict): self.apply(empty,view,later)
        stale=self.preview(different,later)
        attempt=uuid4()
        applied=self.apply(empty,view,later,allow_shrink=True,attempt=attempt)
        self.assertEqual(applied,self.apply(empty,view,later,allow_shrink=True,attempt=attempt))
        with self.assertRaises(StalePreview): self.apply(different,stale,later)
        self.assertEqual(self.event_count(),64)
        self.assertEqual(self.query("SELECT count(*) n FROM source_snapshots WHERE scope_id=%s",(self.scope,))[0]["n"],2)

    def test_two_confirmations_only_one_applies(self):
        from backend.app.data.sync import StalePreview
        parsed=self.parsed();view=self.preview(parsed)
        barrier=Barrier(2)
        def run():
            barrier.wait(timeout=10)
            try: return self.apply(parsed,view)["outcome"]
            except StalePreview: return "stale"
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(run);b=pool.submit(run)
            self.assertCountEqual([a.result(timeout=30),b.result(timeout=30)],["applied","stale"])
        self.assertEqual(self.event_count(),32)
        self.assertEqual(self.query("SELECT count(*) n FROM source_snapshots WHERE scope_id=%s",(self.scope,))[0]["n"],1)

    def test_identity_conflict_and_local_revision_stale(self):
        from backend.app.data.sync import ImportConflict,StalePreview
        parsed,_=self.first();later=self.meta(1)
        changed=[list(v) for v in self.values];changed[0][17]="NEW-ORDER"
        different=self.parsed(changed);view=self.preview(different,later)
        self.assertTrue(any(x["code"]=="existing_product_order_conflict" for x in view["errors"]))
        with self.assertRaises(ImportConflict): self.apply(different,view,later)
        view=self.preview(parsed,later)
        pid=self.current_product("000900001")["product_id"]
        LocalStore(self.manager).set_state(pid,expected_revision=1,actor="employee",plan_kind="cleared")
        with self.assertRaises(StalePreview): self.apply(parsed,view,later)
        self.assertEqual(self.query("SELECT revision FROM scope_current WHERE scope_id=%s",(self.scope,))[0]["revision"],1)

    def test_new_overlap_operation_deadline_changes(self):
        self.first()
        changed=[list(v) for v in self.values]
        changed[0][10]=date(2026,12,8)
        changed[0][13]="Новая операция"
        new=list(changed[0]);new[1]="000999999";new[17]="TEST-NEW";new[0]=None
        changed.append(new)
        p=self.parsed(changed)
        view=self.preview(p,self.meta(1))
        self.assertEqual(view["counts"]["new"],1)
        self.assertEqual(view["counts"]["changed"],1)
        k="000900001"
        self.assertIn("Дата исполнения",view["changes"][k])
        self.assertIn("Операция",view["changes"][k])
        self.assertEqual(view["details"][k]["Операция"]["after"][0]["value"],"Новая операция")
        r=self.apply(p,view,self.meta(1))
        self.assertEqual(r["revision"],2)
        self.assertEqual(self.current_product("000999999")["presence"],"present")
        self.assertEqual(self.event_count(),34)


    def test_production_query_and_atomic_planning(self):
        from backend.app.data.production import ProductionStore,COLUMNS
        from backend.app.data.planning import set_plans,preferences
        from backend.app.data.local import RevisionConflict
        from datetime import date
        self.first()
        store=ProductionStore(self.manager)
        cards=store.query(self.scope,cards=True,limit=50,reference_date=date(2026,12,2))
        self.assertEqual(cards["total"],21)
        self.assertEqual(sum(c["products"] for c in cards["orders"]),32)
        first=store.query(self.scope,cards=True,limit=1,reference_date=date(2026,12,2))
        self.assertEqual(first["orders"],cards["orders"][:1])
        states=store.query(self.scope,cards=True,card_state="overdue",reference_date=date(2026,12,2))
        self.assertTrue(all(c["state"]=="overdue" for c in states["orders"]))
        filtered=store.query(self.scope,card_state="overdue",limit=50,reference_date=date(2026,12,2))
        self.assertEqual({r["order_key"] for r in filtered["rows"]},{c["order_key"] for c in states["orders"]})
        q=store.query(self.scope,sort="number",limit=10)
        self.assertEqual(q["total"],32)
        self.assertEqual(len(q["rows"]),10)
        self.assertEqual(q["rows"][0]["number"],"000900001")
        self.assertEqual(q["rows"][0]["fields"]["quantity"],["100"])
        self.assertEqual(len(q["columns"]),len(COLUMNS))
        second=store.query(self.scope,sort="number",limit=10,offset=10)
        self.assertEqual(second["rows"][0]["number"],"000900011")
        tail=store.query(self.scope,search="000900032")
        self.assertEqual(tail["total"],1)
        p=tail["rows"][0]
        self.assertEqual(p["operation_count"],2)
        self.assertEqual(p["fields"]["quantity"],["131"])
        self.assertEqual(len(p["fields"]["operation"]),2)
        detail=store.observations(self.scope,p["product_id"])
        self.assertEqual(detail["total"],2)
        self.assertEqual(len(detail["observations"]),2)
        self.assertEqual(store.query(self.scope,search="000900032",operation=p["fields"]["operation"][1])["total"],1)
        self.assertEqual(store.query(self.scope,search="000900032",manager="нет такого")["total"],0)
        self.assertEqual(store.query(self.scope,search="%")["total"],0)
        sorted_q=store.query(self.scope,sort="quantity",direction="desc",limit=1)
        self.assertEqual(sorted_q["rows"][0]["number"],"000900032")
        grouped=store.query(self.scope,group="manager",limit=5)
        self.assertTrue(all(x["group_key"] for x in grouped["rows"]))
        a,b=q["rows"][:2]
        items=[{"product_id":str(x["product_id"]),"revision":x["local_revision"]} for x in (a,b)]
        today=datetime.now(__import__("zoneinfo").ZoneInfo("Europe/Samara")).date()
        LocalStore(self.manager).set_state(a["product_id"],expected_revision=a["local_revision"],actor="test",plan_kind="date",
                        plan_date=today,priority=7,manual_status="manual",assignment="employee")
        with self.assertRaises(RevisionConflict):set_plans(self.manager,items,actor="test",kind="cleared")
        self.assertEqual(store.query(self.scope,search=b["number"])["rows"][0]["local_revision"],b["local_revision"])
        items[0]["revision"]+=1
        set_plans(self.manager,items,actor="test",kind="date",plan_date=today)
        updated=store.query(self.scope,search=a["number"],plan="today")["rows"][0]
        self.assertEqual(updated["priority"],7)
        self.assertEqual(updated["manual_status"],"manual")
        self.assertEqual(updated["assignment"],"employee")
        self.assertEqual(updated["fields"]["deadline"],["2026-12-01T00:00:00"])
        # Raw Excel datetime is retained, independently of manual date.
        self.assertEqual(updated["plan_date"],today)
        self.assertTrue(store.history(self.scope,a["product_id"])["local"])
        # Independent dates share revision CAS and immutable history.
        entry={"product_id":str(a["product_id"]),"revision":updated["local_revision"]}
        agreed=date(2026,12,20)
        set_plans(self.manager,[entry],actor="test",kind="date",plan_date=agreed,stage="agreed")
        after=store.query(self.scope,search=a["number"])["rows"][0]
        self.assertEqual(after["plan_date"],today)
        self.assertEqual(after["agreed_date"],agreed)
        self.assertIsNone(after["actual_date"])
        with self.assertRaises(RevisionConflict):set_plans(self.manager,[entry],actor="test",kind="cleared",stage="agreed")
        set_plans(self.manager,[dict(entry,revision=after["local_revision"])],actor="test",kind="date",plan_date=agreed,stage="actual")
        after=store.query(self.scope,search=a["number"])["rows"][0]
        self.assertEqual(after["completion"],"completed")
        self.assertEqual(after["agreed_date"],agreed)
        self.assertEqual(after["actual_date"],agreed)
        self.assertEqual(store.history(self.scope,a["product_id"])["local"][0]["state"]["actual_date"],agreed.isoformat())
        from backend.app.data.sections import inventory,save
        config=inventory(self.manager)
        custom=[{"id":"test-section","name":"Участок","color":"#123456","operations":[p["fields"]["operation"][0]]}]
        try:
            updated_sections=save(self.manager,custom,config["revision"],"test")
            filtered=store.query(self.scope,search=p["number"],section="test-section")
            self.assertEqual(filtered["total"],1)
            self.assertEqual(filtered["rows"][0]["operation_count"],1)
            self.assertEqual(store.observations(self.scope,p["product_id"],section="test-section")["total"],1)
            self.assertEqual(store.observations(self.scope,p["product_id"])["total"],2)
            with self.assertRaises(RevisionConflict):save(self.manager,[],config["revision"],"test")
        finally:
            saved_config=inventory(self.manager)
            save(self.manager,config["sections"],saved_config["revision"],"test")
        settings={"columns":[{"key":"number","width":150,"visible":True},{"key":"plan","width":100,"visible":False}],
                  "sort":"number","direction":"desc","group":"order","scope":str(self.scope)}
        saved=preferences(self.manager,"test-"+str(self.scope),settings,0)
        self.assertEqual(saved,preferences(self.manager,"test-"+str(self.scope)))
        with self.assertRaises(RevisionConflict):preferences(self.manager,"test-"+str(self.scope),settings,0)


    def test_export_three_units_union_token_and_presets(self):
        import io
        from backend.app.data.export import ExportStore,original,ExportLimit
        from backend.app.data.xlsx_export import render
        from backend.app.data.export_presets import save_preset,list_presets,delete_preset
        from backend.app.data.production import ProductionStore
        self.first()
        store=ExportStore(self.manager)
        config=original()
        config["categories"]=["new","unknown","present"]
        all_obs=store.collect(self.scope,config)
        self.assertEqual(all_obs["total"],33)
        self.assertEqual(len(set(x["id"] for x in all_obs["rows"])),33)
        book=load_workbook(io.BytesIO(render(all_obs)))
        try:
            self.assertEqual(book.active.max_row,34)
            self.assertEqual(book.active.max_column,18)
            self.assertEqual(book.active["B2"].data_type,"s")
            values=list(book.active.values)
            self.assertEqual(sum(r[1]=="000900032" for r in values[1:]),2)
            self.assertEqual(len({r[13] for r in values[1:] if r[1]=="000900032"}),2)
            self.assertTrue(all(r[6]==131 for r in values[1:] if r[1]=="000900032"))
            self.assertEqual(book.active.freeze_panes,"A2")
        finally:book.close()
        config["unit"]="product"
        config["current_view"]=True
        config["filters"]={"presence":"present","sort":"number","direction":"asc"}
        report=store.collect(self.scope,config)
        view=ProductionStore(self.manager).query(self.scope,sort="number",limit=50)
        self.assertEqual(report["product_ids"],[str(r["product_id"]) for r in view["rows"]])
        self.assertEqual(report["total"],32)
        last=next(r for r in report["rows"] if r["cells"]["number"]["value"]=="000900032")
        self.assertEqual(last["cells"]["quantity"]["value"],"131")
        self.assertIn(" | ",last["cells"]["operation"]["value"])
        self.assertEqual(store.preview(self.scope,config)["token"],report["token"])
        config["unit"]="order"
        self.assertEqual(store.collect(self.scope,config)["total"],21)
        config["unit"]="product";config["selected"]=[last["id"]]
        self.assertEqual(store.collect(self.scope,config)["total"],1)
        config["selected"]=None
        config["categories"]=["incomplete","completed"]
        self.assertEqual(store.collect(self.scope,config)["total"],0)
        config["categories"]=["new"]
        before=store.collect(self.scope,config)
        p=self.current_product("000900001")
        LocalStore(self.manager).set_state(p["product_id"],expected_revision=1,actor="employee",plan_kind="note",plan_note="=1+1")
        after=store.collect(self.scope,config)
        self.assertNotEqual(before["token"],after["token"])
        wb=load_workbook(io.BytesIO(render(after)))
        try:
            self.assertEqual(wb.active["A2"].value,"=1+1")
            self.assertEqual(wb.active["A2"].data_type,"s")
        finally:wb.close()
        config["columns"]=[{"key":"number","label":"Номер заказа","width":31,"format":"text"},{"key":"plan","label":"Сдача","width":15,"format":"auto"}]
        config["sorts"]=[{"key":"number","direction":"desc"}]
        config["groups"]=["manager"]
        saved=save_preset(self.manager,self.scope,"employee",False,name="Личный",shared=False,config=config)
        self.assertTrue(any(x["id"]==saved["id"] for x in list_presets(self.manager,self.scope,"employee")))
        self.assertFalse(any(x["id"]==saved["id"] for x in list_presets(self.manager,self.scope,"other")))
        with self.assertRaises(PermissionError):save_preset(self.manager,self.scope,"other",False,name="Общий",shared=True,config=config)
        shared=save_preset(self.manager,self.scope,"admin",True,name="Общий",shared=True,config=config)
        self.assertTrue(any(x["id"]==shared["id"] for x in list_presets(self.manager,self.scope,"other")))
        with self.assertRaises(PermissionError):delete_preset(self.manager,self.scope,"other",False,shared["id"],1)
        delete_preset(self.manager,self.scope,"employee",False,saved["id"],1)
        self.assertFalse(any(x["id"]==saved["id"] for x in list_presets(self.manager,self.scope,"employee")))
        self.assertEqual(self.query("SELECT count(*) n FROM storage_objects")[0]["n"],0)


    def test_rule_replay_readonly_includes_partial_and_conflicts(self):
        from backend.app.data.rule_replay import RuleReplay,ADAPTER,compare_mappings
        self.first()
        p=self.current_product("000900001")
        LocalStore(self.manager).set_state(p["product_id"],expected_revision=1,actor="employee",plan_kind="note",plan_note="keep")
        LocalStore(self.manager).comment(p["product_id"],"employee","keep comment")
        partial=self.parsed(self.values[1:2])
        meta=self.meta(1,"partial");view=self.preview(partial,meta)
        self.apply(partial,view,meta)
        replay=RuleReplay(self.manager)
        before=self.query("SELECT count(*) n FROM projection_versions")[0]["n"]
        a=replay.preview(self.scope,ADAPTER)
        self.assertEqual(len(a["projections"]),2)
        self.assertFalse(a["blocked"])
        self.assertEqual(a["counts"]["unchanged"],34)
        self.assertEqual(a["local_positions"],32)
        self.assertEqual(replay.preview(self.scope,ADAPTER)["token"],a["token"])
        self.assertEqual(self.query("SELECT count(*) n FROM projection_versions")[0]["n"],before)
        self.assertEqual(self.query("SELECT plan_note FROM product_local_state WHERE product_id=%s",(p["product_id"],))[0]["plan_note"],"keep")
        self.assertEqual(self.query("SELECT body FROM product_comments WHERE product_id=%s",(p["product_id"],))[0]["body"],"keep comment")
        LocalStore(self.manager).set_state(p["product_id"],expected_revision=2,actor="employee",plan_kind="cleared")
        self.assertNotEqual(replay.preview(self.scope,ADAPTER)["token"],a["token"])
        self.assertEqual(self.query("SELECT count(*) n FROM projection_versions")[0]["n"],before)
        with self.assertRaises(ValueError):replay.preview(self.scope,"arbitrary")
        def row(n,key):return {"sheet_no":1,"row_no":n,"order_key":"o","product_key":key}
        c,_=compare_mappings([row(1,"A"),row(2,"A"),row(3,"B")],[row(1,"C"),row(2,"D"),row(3,"C")])
        self.assertEqual((c["merge"],c["split"],c["identity_changed"]),(1,1,3))

    def test_export_tcp_disconnect_releases_real_stream(self):
        import json,random,socket,threading,time
        from fastapi import FastAPI,HTTPException
        import uvicorn
        from backend.app.export_api import router
        from backend.app.data.export import ExportStore,original,EXPORT_LOCK
        from backend.app.auth import issue_token,valid_token
        from urllib.request import Request,urlopen
        from urllib.error import HTTPError
        rng=random.Random(44)
        alphabet="0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        values=[list(v) for v in self.values]
        for v in values:v[4]="".join(rng.choices(alphabet,k=28000))
        parsed=self.parsed(values)
        view=self.preview(parsed)
        self.assertEqual(view["errors"],[])
        self.apply(parsed,view)
        config=original()
        store=ExportStore(self.manager)
        token=store.preview(self.scope,config)["token"]
        app=FastAPI()
        key="integration-only-key"
        cookie="__Host-polygraph="+issue_token(key)
        def auth(req):
            if not valid_token(key,req.cookies.get("__Host-polygraph")):raise HTTPException(401)
            return {"actor":"admin","role":"admin"}
        def origin(req):
            if req.headers.get("origin")!="https://localhost":raise HTTPException(403)
        app.include_router(router(auth,origin,lambda:self.manager))
        sock=socket.socket();sock.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,4096);sock.bind(("127.0.0.1",0));sock.listen(16)
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(app,log_level="critical",access_log=False,lifespan="off"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True);thread.start()
        try:
            for _ in range(100):
                if server.started:break
                time.sleep(.02)
            self.assertTrue(server.started)
            body=json.dumps({"scope":str(self.scope),"config":config,"token":token}).encode()
            head=(f"POST /api/exports/download HTTP/1.1\r\nHost: localhost\r\nOrigin: https://localhost\r\n"
                  f"Cookie: {cookie}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
            client=socket.socket();client.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096);client.settimeout(30)
            try:
                client.connect(("127.0.0.1",port));client.sendall(head+body)
                received=b""
                while b"\r\n\r\n" not in received:received+=client.recv(1024)
                self.assertIn(b"200 OK",received)
                self.assertTrue(EXPORT_LOCK.locked(),"actual stream not blocked by slow client")
                req=Request(f"http://127.0.0.1:{port}/api/exports/preview",data=body,headers={"Origin":"https://localhost","Cookie":cookie,"Content-Type":"application/json"})
                with self.assertRaises(HTTPError) as busy:urlopen(req,timeout=10)
                self.assertEqual(busy.exception.code,409)
            finally:client.close()
            for _ in range(100):
                if not EXPORT_LOCK.locked():break
                time.sleep(.05)
            self.assertFalse(EXPORT_LOCK.locked())
            with urlopen(req,timeout=30) as resp:self.assertEqual(json.load(resp)["total"],33)
            self.assertEqual(self.query("SELECT count(*) n FROM storage_objects")[0]["n"],0)
            self.assertEqual(len(list(Path(self.tmp.name).iterdir())),1) # identity marker only
            print("EXPORT_TCP_DISCONNECT_CONCURRENCY_OK")
        finally:
            server.should_exit=True;thread.join(10)
            self.assertFalse(thread.is_alive())


    def test_export_context_aggregation_custom_columns_and_sort(self):
        import io
        from backend.app.data.export import ExportStore,original
        from backend.app.data.xlsx_export import render
        self.first()
        store=ExportStore(self.manager)
        config=original()
        config["unit"]="product"
        config["filters"]={"search":"000900032","presence":"all"}
        config["columns"]=[
            {"key":"number","label":"Номер заказа","width":31,"format":"text"},
            {"key":"quantity","label":"Тираж","width":19,"format":"number"},
            {"key":"operation","label":"Операции","width":48,"format":"auto"},
            {"key":"observation_count","label":"Наблюдений","width":15,"format":"auto"},
            {"key":"deadline","label":"Срок 1С","width":18,"format":"date"}]
        report=store.collect(self.scope,config)
        self.assertEqual(report["total"],1)
        cells=report["rows"][0]["cells"]
        self.assertEqual(cells["observation_count"]["value"],"2")
        self.assertEqual(cells["quantity"]["value"],"131")
        self.assertIn("Synthetic:",cells["operation"]["value"])
        wb=load_workbook(io.BytesIO(render(report)))
        try:
            ws=wb.active
            self.assertEqual(tuple(c.value for c in ws[1]),("Номер заказа","Тираж","Операции","Наблюдений","Срок 1С"))
            self.assertEqual(ws.column_dimensions["A"].width,31)
            self.assertEqual(ws["A2"].value,"000900032")
            self.assertEqual(ws["B2"].value,131)
            self.assertEqual(ws["B2"].number_format,"0.###############")
            self.assertEqual(ws["D2"].value,2)
            self.assertEqual(ws["E2"].value,date(2026,12,1) if type(ws["E2"].value) is date else datetime(2026,12,1))
        finally:wb.close()
        config["unit"]="order";config["filters"]={"presence":"all"}
        config["columns"].append({"key":"product_count","label":"Позиций","width":12,"format":"auto"})
        config["sorts"]=[{"key":"product_count","direction":"desc"},{"key":"number","direction":"asc"}]
        config["groups"]=["manager","client"]
        report=store.collect(self.scope,config)
        self.assertEqual(report["total"],21)
        multi=next(r for r in report["rows"] if r["cells"]["product_count"]["value"]=="2")
        self.assertIn("000900",multi["cells"]["quantity"]["value"])
        self.assertIn(" | ",multi["cells"]["quantity"]["value"])
        self.assertEqual(sum(int(r["cells"]["product_count"]["value"]) for r in report["rows"]),32)
        self.assertEqual(sum(int(r["cells"]["observation_count"]["value"]) for r in report["rows"]),33)


    def test_export_unknown_named_and_nonempty_unnamed_columns(self):
        import io
        from backend.app.data.export import ExportStore,original,unknown_key
        from backend.app.data.xlsx_export import render
        self.headers=tuple(self.headers)+("Дополнительное поле",None,None)
        self.values=[tuple(v)+("0000123", "без заголовка",None) if i==0 else tuple(v)+(None,None,None)
                     for i,v in enumerate(self.values)]
        self.first()
        store=ExportStore(self.manager)
        fields=store.columns(self.scope)
        named=unknown_key(19,"Дополнительное поле")
        unnamed=unknown_key(20,"")
        self.assertIn(named,fields)
        self.assertIn(unnamed,fields)
        self.assertNotIn(unknown_key(21,""),fields)
        config=original()
        config["filters"]={"search":"000900001","presence":"all"}
        config["columns"]=[{"key":k,"label":fields[k],"width":25,"format":"auto"} for k in (named,unnamed)]
        report=store.collect(self.scope,config)
        self.assertEqual(report["total"],1)
        wb=load_workbook(io.BytesIO(render(report)))
        try:self.assertEqual((wb.active["A2"].value,wb.active["B2"].value),("0000123","без заголовка"))
        finally:wb.close()


    def test_rule_settings_apply_revert_import_and_stale(self):
        from backend.app.data.rule_settings import save,DEFAULT
        from backend.app.data.rule_replay import RuleReplay,ADAPTER
        from backend.app.data.production import ProductionStore
        from backend.app.data.export import ExportStore,original
        self.first()
        p=self.current_product("000900001")
        pid=p["product_id"]
        local=LocalStore(self.manager)
        local.set_state(pid,expected_revision=1,actor="employee",plan_kind="note",plan_note="keep",manual_status="confirmed synthetic")
        local.comment(pid,"employee","keep before")
        meta=self.meta(1,"partial");parsed=self.parsed(self.values[1:2])
        self.apply(parsed,self.preview(parsed,meta),meta)
        scope_before=self.query("SELECT * FROM scope_current WHERE scope_id=%s",(self.scope,))[0]
        raw_before=self.query("SELECT id,composition_id FROM source_snapshots ORDER BY id")
        events=self.event_count()
        versions=save(self.manager,self.scope,"test policy",{**DEFAULT,"new_days":3,"completed_statuses":["confirmed synthetic"]},"admin")
        uid=versions["id"]
        self.assertEqual(save(self.manager,self.scope,"duplicate",{**DEFAULT,"new_days":3,"completed_statuses":["confirmed synthetic"]},"admin")["id"],uid)
        replay=RuleReplay(self.manager)
        first=replay.preview(self.scope,ADAPTER,uid)
        self.assertFalse(first["blocked"])
        self.assertEqual(first["status_changes"],{"unknown → completed":1})
        self.assertEqual(first["newness"],{"before":0,"after":32,"added":32,"removed":0})
        local.set_state(pid,expected_revision=2,actor="employee",plan_kind="cleared",manual_status="confirmed synthetic")
        with self.assertRaises(RevisionConflict):replay.apply(self.scope,ADAPTER,uid,first["token"],"admin")
        preview=replay.preview(self.scope,ADAPTER,uid)
        low=StorageManager(DSN,self.manager.paths,reserve_bytes=10**16,reserve_inodes=10)
        with self.assertRaises(InsufficientStorage):RuleReplay(low).apply(self.scope,ADAPTER,uid,preview["token"],"admin")
        self.assertEqual(replay.inventory(self.scope)["current"]["revision"],2)
        self.assertEqual(replay.apply(self.scope,ADAPTER,uid,preview["token"],"admin")["revision"],3)
        self.assertEqual(self.event_count(),events)
        self.assertEqual(self.query("SELECT id,composition_id FROM source_snapshots ORDER BY id"),raw_before)
        after=self.query("SELECT * FROM scope_current WHERE scope_id=%s",(self.scope,))[0]
        self.assertEqual(after["snapshot_id"],scope_before["snapshot_id"])
        self.assertEqual(after["source_at"],scope_before["source_at"])
        self.assertNotEqual(after["projection_id"],scope_before["projection_id"])
        q=ProductionStore(self.manager).query(self.scope,categories=["completed"],presence="all")
        self.assertEqual([x["product_id"] for x in q["rows"]],[pid])
        config=original();config["unit"]="product";config["categories"]=["completed"]
        self.assertEqual(ExportStore(self.manager).collect(self.scope,config)["product_ids"],[str(pid)])
        self.assertEqual(ProductionStore(self.manager).query(self.scope,categories=["new"],presence="all")["total"],32)
        # Import preview from before activation must not be accepted.
        meta2=self.meta(2,"partial");parsed2=self.parsed(self.values[2:3])
        pending=self.preview(parsed2,meta2)
        back=replay.preview(self.scope,ADAPTER,None)
        self.assertEqual(back["status_changes"],{"completed → unknown":1})
        local.comment(pid,"employee","keep after")
        # A local state revision invalidates even a rollback preview.
        local.set_state(pid,expected_revision=3,actor="employee",plan_kind="note",plan_note="after",manual_status="confirmed synthetic")
        with self.assertRaises(RevisionConflict):replay.apply(self.scope,ADAPTER,None,back["token"],"admin")
        back=replay.preview(self.scope,ADAPTER,None)
        replay.apply(self.scope,ADAPTER,None,back["token"],"admin")
        from backend.app.data.sync import StalePreview
        with self.assertRaises(StalePreview):self.apply(parsed2,pending,meta2)
        self.assertEqual(self.query("SELECT plan_note FROM product_local_state WHERE product_id=%s",(pid,))[0]["plan_note"],"after")
        self.assertEqual({r["body"] for r in self.query("SELECT body FROM product_comments WHERE product_id=%s",(pid,))},{"keep before","keep after"})
        count=self.query("SELECT count(*) n FROM projection_versions WHERE scope_id=%s",(self.scope,))[0]["n"]
        replay.apply(self.scope,ADAPTER,uid,replay.preview(self.scope,ADAPTER,uid)["token"],"admin")
        self.assertEqual(self.query("SELECT count(*) n FROM projection_versions WHERE scope_id=%s",(self.scope,))[0]["n"],count)
        self.apply(parsed2,self.preview(parsed2,meta2),meta2)
        info=replay.inventory(self.scope)
        self.assertEqual(info["current"]["status_version"],"settings-"+str(uid))
        self.assertEqual(len(info["history"]),3)
        latest=info["current"]["snapshot_id"]
        replay.apply(self.scope,ADAPTER,None,replay.preview(self.scope,ADAPTER,None)["token"],"admin")
        self.assertEqual(replay.inventory(self.scope)["current"]["snapshot_id"],latest)
        self.assertEqual(self.query("SELECT plan_note FROM product_local_state WHERE product_id=%s",(pid,))[0]["plan_note"],"after")
        with self.assertRaises(ValueError):save(self.manager,self.scope,"invalid",{**DEFAULT,"completed_statuses":["x"],"incomplete_statuses":["x"]},"admin")
        print("RULES_ATOMIC_REPLAY_REVERT_LOCAL_AND_IMPORT_OK")


    def test_storage_admin_manual_cleanup_and_live_registry(self):
        from backend.app.storage.admin import cleanup_preview,cleanup_apply,registry
        from backend.app.storage.catalog import CATEGORIES,MANAGED
        for key in MANAGED:(Path(self.tmp.name)/CATEGORIES[key].path).mkdir(parents=True,mode=0o700)
        m=self.manager
        with m.open_temp("uploads",uuid4(),65536) as w:
            w.write(b"hello")
            obj=w.object
            live=registry(m)
            self.assertGreater(live["reserved_bytes"],0)
            self.assertEqual(cleanup_preview(m,"uploads")["status"],"busy")
        unknown=Path(self.tmp.name)/CATEGORIES["uploads"].path/"unknown"
        unknown.write_bytes(b"keep")
        with m.transaction() as conn:conn.execute("UPDATE storage_objects SET expires_at=now()-interval '1 second' WHERE id=%s",(obj.id,))
        preview=cleanup_preview(m,"uploads")
        self.assertEqual(preview["count"],1)
        with m.lease(obj) as f:
            self.assertEqual(cleanup_preview(m,"uploads")["status"],"busy")
            with self.assertRaises(RevisionConflict):cleanup_apply(m,"uploads",preview["token"],"admin")
            self.assertEqual(f.read(),b"hello")
        with self.assertRaises(RevisionConflict):cleanup_apply(m,"uploads",preview["token"],"admin")
        with m.transaction() as conn:conn.execute("UPDATE storage_objects SET expires_at=now()-interval '1 second' WHERE id=%s",(obj.id,))
        preview=cleanup_preview(m,"uploads")
        result=cleanup_apply(m,"uploads",preview["token"],"admin")
        self.assertEqual(result["deleted"],1)
        self.assertEqual(result["audit"],"recorded")
        self.assertEqual(unknown.read_bytes(),b"keep")
        self.assertEqual(registry(m)["reserved_bytes"],0)
        recon=m.reconcile()["uploads"]
        self.assertEqual(recon["unknown"],1)
        self.assertEqual(recon["unexplained"],unknown.stat().st_blocks*512)
        with self.assertRaises(ValueError):cleanup_preview(m,"postgres")
        print("STORAGE_ADMIN_LIVE_LEASE_STALE_CLEANUP_OK")
