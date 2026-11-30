"""Accepted raw logical snapshots. No file IO, status policy or source guessing."""
from datetime import datetime
import json
from uuid import UUID,uuid4
from psycopg.types.json import Jsonb
from .codec import prepare,canonical,digest,text
from .write import admitted

def uuid(value):
    return UUID(str(value))

def checksum(value):
    if type(value) is not str or len(value)!=64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("sha256 required")
    return value

class SnapshotStore:
    def __init__(self,manager):
        self.manager=manager

    def create_source(self,name,scope_key):
        text(name,200,empty=False);text(scope_key,200,empty=False)
        source,scope=uuid4(),uuid4()
        with admitted(self.manager,1024,2) as (conn,check):
            conn.execute("INSERT INTO sources(id,name) VALUES(%s,%s)",(source,name))
            conn.execute("INSERT INTO source_scopes(id,source_id,scope_key) VALUES(%s,%s,%s)",(scope,source,scope_key))
        return source,scope

    def create_scope(self,source,scope_key):
        source=uuid(source)
        text(scope_key,200,empty=False)
        with admitted(self.manager,1024,1) as (conn,check):
            found=conn.execute("SELECT id FROM source_scopes WHERE source_id=%s AND scope_key=%s",(source,scope_key)).fetchone()
            if found: return found["id"]
            scope=uuid4()
            conn.execute("INSERT INTO source_scopes(id,source_id,scope_key) VALUES(%s,%s,%s)",(scope,source,scope_key))
        return scope

    def accept(self,*,source,scope,attempt,filename,file_digest,actor,coverage,parser_version,mapping_version,
               schema,rows,source_version=None,source_at=None):
        source,scope,attempt=map(uuid,(source,scope,attempt))
        text(filename,255,empty=False)
        if "/" in filename or "\\" in filename: raise ValueError("filename, not path")
        checksum(file_digest)
        text(actor,200,empty=False);text(parser_version,100,empty=False);text(mapping_version,100,empty=False)
        if coverage not in ("complete","partial","unknown"): raise ValueError("coverage")
        if source_version is not None: text(source_version,200)
        if source_at is not None and (not isinstance(source_at,datetime) or source_at.utcoffset() is None):
            raise ValueError("aware source timestamp required")
        prepared=prepare(schema,rows)
        with admitted(self.manager,prepared.payload_bytes,len(prepared.rows)) as (conn,check):
            return self._accept_prepared(conn,check,source=source,scope=scope,attempt=attempt,filename=filename,
                file_digest=file_digest,actor=actor,coverage=coverage,parser_version=parser_version,
                mapping_version=mapping_version,prepared=prepared,source_version=source_version,source_at=source_at)

    def _accept_prepared(self,conn,check,*,source,scope,attempt,filename,file_digest,actor,coverage,
                         parser_version,mapping_version,prepared,source_version,source_at):
        """Internal transactional primitive; caller validates metadata and admission."""
        if not conn.execute("SELECT 1 FROM source_scopes WHERE id=%s AND source_id=%s",(scope,source)).fetchone():
            raise ValueError("source scope mismatch")
        schema_id=self._schema(conn,source,prepared.layout_bytes)
        member=[]
        for i,(sheet,row,raw) in enumerate(prepared.rows):
            version=self._row(conn,schema_id,sheet,raw)
            member.append((sheet,row,version))
            if i%64==0: check()
        composition=self._composition(conn,schema_id,member)
        old=conn.execute("""SELECT i.*,s.id AS snapshot_id,s.composition_id FROM imports i
            JOIN source_snapshots s ON s.import_id=i.id WHERE i.id=%s""",(attempt,)).fetchone()
        expected=(source,scope,filename,file_digest,actor,coverage,parser_version,mapping_version,source_version,source_at,composition)
        if old:
            keys=("source_id","scope_id","filename","file_digest","actor","coverage","parser_version",
                  "mapping_version","source_version","source_at","composition_id")
            if tuple(old[k] for k in keys)!=expected: raise ValueError("attempt identity conflict")
            return old["snapshot_id"]
        conn.execute("""INSERT INTO imports(id,source_id,scope_id,filename,file_digest,actor,coverage,parser_version,
            mapping_version,source_version,source_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",(attempt,*expected[:-1]))
        snap=uuid4()
        conn.execute("INSERT INTO source_snapshots(id,import_id,source_id,scope_id,schema_id,composition_id) VALUES(%s,%s,%s,%s,%s,%s)",
                     (snap,attempt,source,scope,schema_id,composition))
        return snap

    def _schema(self,conn,source,raw):
        h=digest(raw);value=json.loads(raw)
        for candidate in conn.execute("SELECT id,layout FROM source_schemas WHERE source_id=%s AND digest=%s",(source,h)):
            if canonical(candidate["layout"])==raw: return candidate["id"]
        oid=uuid4()
        conn.execute("INSERT INTO source_schemas(id,source_id,digest,layout) VALUES(%s,%s,%s,%s)",(oid,source,h,Jsonb(value)))
        return oid

    def _row(self,conn,schema,sheet,raw):
        h=digest(raw);value=json.loads(raw)
        for candidate in conn.execute("SELECT id,cells FROM source_row_versions WHERE schema_id=%s AND sheet_no=%s AND digest=%s",(schema,sheet,h)):
            if canonical(candidate["cells"])==raw: return candidate["id"]
        oid=uuid4()
        conn.execute("INSERT INTO source_row_versions(id,schema_id,sheet_no,digest,cells) VALUES(%s,%s,%s,%s,%s)",(oid,schema,sheet,h,Jsonb(value)))
        return oid

    def _composition(self,conn,schema,members):
        sequence=[(s,r,str(v)) for s,r,v in members]
        ordered=digest(canonical(sequence))
        # Multiset hash (including multiplicity), independent of original row order.
        content=digest(canonical(sorted((s,str(v)) for s,r,v in members)))
        candidates=conn.execute("SELECT id FROM snapshot_compositions WHERE schema_id=%s AND order_digest=%s AND row_count=%s AND sealed",
                                (schema,ordered,len(members))).fetchall()
        for candidate in candidates:
            existing=conn.execute("SELECT sheet_no,row_no,row_version_id FROM snapshot_membership WHERE composition_id=%s ORDER BY sheet_no,row_no",
                                  (candidate["id"],)).fetchall()
            if [(x["sheet_no"],x["row_no"],x["row_version_id"]) for x in existing]==members:
                return candidate["id"]
        oid=uuid4()
        conn.execute("INSERT INTO snapshot_compositions(id,schema_id,order_digest,content_digest,row_count) VALUES(%s,%s,%s,%s,%s)",
                     (oid,schema,ordered,content,len(members)))
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO snapshot_membership(composition_id,schema_id,sheet_no,row_no,row_version_id) VALUES(%s,%s,%s,%s,%s)",
                            [(oid,schema,s,r,v) for s,r,v in members])
        conn.execute("UPDATE snapshot_compositions SET sealed=true WHERE id=%s",(oid,))
        return oid

    def reconstruct(self,snapshot):
        # Bounded by accepted snapshot limits; no XLSX generation here.
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(self.manager.dsn,connect_timeout=5,row_factory=dict_row,
                             options="-c statement_timeout=15000 -c default_transaction_read_only=on") as conn:
            header=conn.execute("""SELECT s.*,c.order_digest,c.content_digest,c.row_count,ss.layout,i.accepted_at,i.coverage,
                       i.source_version,i.source_at,i.parser_version,i.mapping_version,i.filename,i.file_digest,i.actor
                       FROM source_snapshots s JOIN source_schemas ss ON ss.id=s.schema_id
                       JOIN snapshot_compositions c ON c.id=s.composition_id JOIN imports i ON i.id=s.import_id
                       WHERE s.id=%s""",(uuid(snapshot),)).fetchone()
            if not header: raise KeyError("snapshot not found")
            rows=conn.execute("""SELECT m.sheet_no,m.row_no,m.row_version_id,v.cells FROM snapshot_membership m
                     JOIN source_row_versions v ON v.id=m.row_version_id WHERE m.composition_id=%s
                     ORDER BY m.sheet_no,m.row_no""",(header["composition_id"],)).fetchall()
            if len(rows)!=header["row_count"]: raise RuntimeError("snapshot integrity error")
            return header,rows
