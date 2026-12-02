"""Durable FIFO import jobs; originals live only in StorageManager uploads.

Lock order: processing session lock -> per-job session lock -> storage
root/category -> storage advisory transaction. Upload/cancel use job lock only.
A receipt is authoritative after commit even if the worker dies before cleanup.
"""
from contextlib import contextmanager
from datetime import datetime, date
import hashlib
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from .codec import canonical,text
from .snapshots import uuid,checksum
from .sync import SyncStore,ImportConflict,StalePreview
from .xlsx import parse,InvalidWorkbook,MAX_FILE
from .write import admitted
from ..storage.manager import Object,InsufficientStorage
from ..storage.paths import UnsafeStorage

ACTIVE=("uploading","queued","preview","confirmed","applying")
TERMINAL=("applied","noop","failed","cancelled","expired")
PROCESS_LOCK=732148211
MAX_ACTIVE=8
MAX_CHOICES=256*1024

class Busy(RuntimeError): pass
class JobError(ValueError): pass

def job_key(oid):
    return int.from_bytes(hashlib.sha256(uuid(oid).bytes).digest()[:8],"big",signed=True)

class Jobs:
    def __init__(self,manager):
        self.manager=manager
        self.sync=SyncStore(manager)

    def connect(self):
        return psycopg.connect(self.manager.dsn,connect_timeout=5,row_factory=dict_row,
               options="-c statement_timeout=15000 -c lock_timeout=10000")

    @contextmanager
    def lock(self,key):
        conn=self.connect()
        try:
            conn.autocommit=True
            if not conn.execute("SELECT pg_try_advisory_lock(%s) AS locked",(key,)).fetchone()["locked"]:
                raise Busy("import_busy")
            yield
        finally:
            conn.close()

    def get(self,oid):
        with self.connect() as conn:
            row=conn.execute("""SELECT j.*,j.expires_at<=now() AS expired,
                r.snapshot_id,r.projection_id,r.revision,r.outcome
                FROM import_jobs j LEFT JOIN import_receipts r ON r.attempt_id=j.id WHERE j.id=%s""",(uuid(oid),)).fetchone()
            if row is None:
                row=conn.execute("""SELECT h.id,h.source_id,h.scope_id,h.actor,h.filename,h.order_name,h.source_at,
                    h.created_at,h.updated_at,h.summary,'unknown' AS coverage,NULL AS source_version,
                    CASE WHEN h.state='pending' THEN 'expired' ELSE h.state END AS state,
                    CASE WHEN h.state='pending' THEN 'restore_interrupted' ELSE h.error_code END AS error_code,
                    false AS cleanup_pending,NULL AS object_id,false AS expired,
                    r.snapshot_id,r.projection_id,r.revision,r.outcome
                    FROM narjad_history h LEFT JOIN import_receipts r ON r.attempt_id=h.id WHERE h.id=%s""",(uuid(oid),)).fetchone()
        if row is None: raise KeyError("import_not_found")
        return row

    def list(self,limit=50,offset=0):
        with self.connect() as conn:
            return conn.execute("""SELECT * FROM (
                SELECT j.id,j.filename,j.source_id,j.scope_id,j.source_at,j.source_version,j.coverage,
                    j.order_name,j.actor,j.state,j.error_code,j.cleanup_pending,j.created_at,j.updated_at,j.file_digest,j.summary,
                    r.snapshot_id,r.revision,r.outcome
                FROM import_jobs j LEFT JOIN import_receipts r ON r.attempt_id=j.id
                UNION ALL
                SELECT h.id,h.filename,h.source_id,h.scope_id,h.source_at,NULL,'unknown',
                    h.order_name,h.actor,CASE WHEN h.state='pending' THEN 'expired' ELSE h.state END,
                    CASE WHEN h.state='pending' THEN 'restore_interrupted' ELSE h.error_code END,
                    false,h.created_at,h.updated_at,NULL,h.summary,r.snapshot_id,r.revision,r.outcome
                FROM narjad_history h LEFT JOIN import_receipts r ON r.attempt_id=h.id
                WHERE NOT EXISTS(SELECT 1 FROM import_jobs j WHERE j.id=h.id)
                ) AS history ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s""",(limit,offset)).fetchall()

    @staticmethod
    def meta(row):
        return dict(
            source=row["source_id"],scope=row["scope_id"],source_at=row["source_at"],
            source_version=row["source_version"],coverage=row["coverage"],filename=row["filename"],actor=row["actor"])

    @contextmanager
    def upload(self,*,source,scope,actor,filename,source_at,coverage,maximum,source_version=None,order_name=None):
        if order_name is None:
            source,scope=uuid(source),uuid(scope)
        else:
            text(order_name,200,empty=False)
            if source is not None or scope is not None or coverage!='unknown' or source_version is not None:
                raise JobError('invalid_import_parameters')
        text(actor,200,empty=False);text(filename,255,empty=False)
        if "/" in filename or "\\" in filename: raise JobError("invalid_filename")
        if not isinstance(source_at,datetime) or source_at.utcoffset() is None: raise JobError("source_time_required")
        if coverage not in ("complete","partial","unknown"): raise JobError("invalid_coverage")
        if source_version is not None: text(source_version,200,empty=False)
        if type(maximum) is not int or not 1<=maximum<=MAX_FILE: raise JobError("upload_size")
        oid=uuid4()
        with self.lock(job_key(oid)):
            with admitted(self.manager,2048,1) as (conn,check):
                n=conn.execute("SELECT count(*) n FROM import_jobs WHERE state=ANY(%s)",(list(ACTIVE),)).fetchone()["n"]
                if n>=MAX_ACTIVE: raise Busy("queue_full")
                recent=conn.execute("SELECT count(*) n FROM import_jobs WHERE created_at>=now()-interval '1 minute'").fetchone()["n"]
                if recent>=30: raise Busy("import_rate_limit")
                if order_name is not None:
                    # Same admitted write transaction serializes first-use source creation.
                    # Never create a parallel identity namespace if one already exists.
                    scopes=conn.execute("""SELECT sc.source_id,sc.id AS scope_id,
                        EXISTS(SELECT 1 FROM scope_current c WHERE c.scope_id=sc.id) AS used
                        FROM source_scopes sc ORDER BY sc.id LIMIT 501""").fetchall()
                    if len(scopes)>500: raise JobError("ambiguous_import_source")
                    used=[s for s in scopes if s["used"]]
                    candidates=used or scopes
                    if len(candidates)>1: raise JobError("ambiguous_import_source")
                    if candidates:
                        source,scope=candidates[0]["source_id"],candidates[0]["scope_id"]
                    else:
                        source,scope=uuid4(),uuid4()
                        conn.execute("INSERT INTO sources(id,name) VALUES(%s,'1С')",(source,))
                        conn.execute("INSERT INTO source_scopes(id,source_id,scope_key) VALUES(%s,%s,'Основная выгрузка')",(scope,source))
                conn.execute("""INSERT INTO import_jobs(id,source_id,scope_id,actor,filename,source_at,source_version,coverage,state,order_name)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'uploading',%s)""",
                   (oid,source,scope,actor,filename,source_at,source_version,coverage,order_name))
                if order_name is not None:
                    conn.execute("""INSERT INTO narjad_history(id,source_id,scope_id,actor,filename,order_name,source_at,created_at,state)
                        SELECT id,source_id,scope_id,actor,filename,order_name,source_at,created_at,'pending'
                        FROM import_jobs WHERE id=%s""",(oid,))
            try:
                with self.manager.open_temp("uploads",oid,maximum) as writer:
                    yield oid,writer
                with self.manager.transaction() as conn:
                    conn.execute("""UPDATE import_jobs SET object_id=%s,state='queued',updated_at=now(),
                       expires_at=now()+interval '1 hour' WHERE id=%s AND state='uploading'""",(writer.object.id,oid))
            except BaseException:
                # The durable upload intent survives a dead process/DB outage.
                try:
                    self.terminal(oid,"failed","upload_aborted")
                except Exception: pass
                raise

    def terminal(self,oid,state,code=None):
        if state not in TERMINAL: raise ValueError("terminal state required")
        # Small recovery metadata writes must be possible even when guard is
        # refusing large writes; no payload is added and the space is freed.
        with self.manager.transaction() as conn:
            receipt=conn.execute("SELECT outcome FROM import_receipts WHERE attempt_id=%s",(oid,)).fetchone()
            if receipt: state,code=receipt["outcome"],None
            conn.execute("DELETE FROM import_confirmations WHERE job_id=%s",(oid,))
            conn.execute("""UPDATE import_jobs SET state=%s,error_code=%s,cleanup_pending=true,
                         updated_at=now() WHERE id=%s""",(state,code,oid))
            # The history row was reserved on upload; this is only a bounded
            # terminal status update. Success is already recorded atomically by apply.
            conn.execute("""UPDATE narjad_history SET state=%s,error_code=%s,updated_at=now()
                         WHERE id=%s AND state='pending'""",(state,code,oid))
        self.cleanup(oid)

    def cleanup(self,oid):
        # task_id finds the object even if the process died before storing object_id.
        with self.connect() as conn:
            rows=conn.execute("SELECT id,category FROM storage_objects WHERE task_id=%s AND category='uploads'",(oid,)).fetchall()
        pending=False
        for row in rows:
            try: self.manager.delete(Object(row["id"],row["category"]))
            except (OSError,UnsafeStorage,psycopg.Error): pending=True
        with self.manager.transaction() as conn:
            if not pending:
                pending=conn.execute("SELECT 1 FROM storage_objects WHERE task_id=%s AND category='uploads'",(oid,)).fetchone() is not None
            conn.execute("""UPDATE import_jobs SET cleanup_pending=%s,updated_at=now(),object_id=CASE WHEN %s THEN object_id ELSE NULL END
                            WHERE id=%s AND state=ANY(%s)""",(pending,pending,oid,list(TERMINAL)))

    def read(self,row):
        if row["object_id"] is None: raise KeyError("upload_missing")
        with self.manager.lease(Object(row["object_id"],"uploads")) as stream:
            parsed=parse(stream)
        if row["file_digest"] and parsed.file_digest!=row["file_digest"]:
            raise JobError("upload_changed")
        return parsed

    def preview(self,oid):
        oid=uuid(oid)
        with self.lock(PROCESS_LOCK),self.lock(job_key(oid)):
            row=self.get(oid)
            if row["state"]!="preview" or row["expired"]: raise JobError("preview_unavailable")
            parsed=self.read(row)
            result=self.sync.preview(parsed,**self.meta(row))
            # Preview expires on a fixed deadline (not endless refreshes).
            return result

    def confirm(self,oid,token,allow_shrink,choices):
        oid=uuid(oid);checksum(token)
        if type(allow_shrink) is not bool or type(choices) is not dict or len(choices)>10000: raise JobError("invalid_confirmation")
        for key,value in choices.items():
            text(key,300,empty=False)
            if value!="skip": date.fromisoformat(text(value,10,empty=False))
        size=len(canonical(choices))
        if size>MAX_CHOICES: raise JobError("confirmation_limit")
        with self.lock(job_key(oid)):
            row=self.get(oid)
            if row["state"] in ("confirmed","applying","applied","noop"):
                return row
            if row["state"]!="preview" or row["expired"]: raise JobError("preview_unavailable")
            with admitted(self.manager,size+2048,2) as (conn,check):
                conn.execute("INSERT INTO import_confirmations(job_id,token,allow_shrink,choices) VALUES(%s,%s,%s,%s)",
                            (oid,token,allow_shrink,Jsonb(choices)))
                conn.execute("UPDATE import_jobs SET state='confirmed',error_code=NULL,updated_at=now() WHERE id=%s",(oid,))
            return self.get(oid)

    def cancel(self,oid):
        oid=uuid(oid)
        with self.lock(job_key(oid)):
            row=self.get(oid)
            if row["outcome"]:
                self.terminal(oid,row["outcome"])
            elif row["state"] in ACTIVE:
                self.terminal(oid,"cancelled")
            elif row["cleanup_pending"]:
                self.cleanup(oid)
            return self.get(oid)

    def _process(self,oid):
        with self.lock(job_key(oid)):
            row=self.get(oid)
            if row["outcome"]:
                self.terminal(oid,row["outcome"]);return
            if row["state"] in TERMINAL:
                if row["cleanup_pending"]: self.cleanup(oid)
                return
            if row["state"]=="uploading":
                # Acquiring this lock proves the uploader has gone away.
                self.terminal(oid,"failed","upload_abandoned");return
            if row["expired"]:
                self.terminal(oid,"expired","preview_expired");return
            if row["state"]=="preview": return
            if row["attempts"]>=3:
                self.terminal(oid,"failed","retry_limit");return
            try:
                with admitted(self.manager,2048,1) as (conn,check):
                    conn.execute("UPDATE import_jobs SET attempts=attempts+1,state=%s,updated_at=now() WHERE id=%s",
                                 ("queued" if row["state"]=="queued" else "applying",oid))
                parsed=self.read(row)
                if row["state"]=="queued":
                    # Validate actual content and mapping before announcing preview.
                    auto=row["order_name"] is not None
                    view=self.sync.preview(parsed,**self.meta(row),auto=auto)
                    summary={k:view[k] for k in ("rows","orders","products","observations","potential_duplicate_rows","counts","status","order_counts")}
                    if auto:
                        # Keep durable summary before committing. A receipt remains
                        # authoritative after a crash between apply and cleanup.
                        with admitted(self.manager,4096,1) as (conn,check):
                            conn.execute("""UPDATE import_jobs SET file_digest=%s,summary=%s,
                                updated_at=now() WHERE id=%s""",(parsed.file_digest,Jsonb(summary),oid))
                        if view["errors"]: raise ImportConflict("critical_mapping_conflict")
                        if view["status"] not in ("apply","noop"): raise ImportConflict(view["status"])
                        result=self.sync.apply(parsed,**self.meta(row),attempt=oid,token=view["token"],auto=True)
                        self.terminal(oid,result["outcome"])
                    else:
                        with admitted(self.manager,4096,1) as (conn,check):
                            conn.execute("""UPDATE import_jobs SET state='preview',file_digest=%s,summary=%s,attempts=0,
                                updated_at=now(),expires_at=now()+interval '1 hour' WHERE id=%s""",(parsed.file_digest,Jsonb(summary),oid))
                    return
                with self.connect() as conn:
                    confirmation=conn.execute("SELECT * FROM import_confirmations WHERE job_id=%s",(oid,)).fetchone()
                if not confirmation:
                    self.terminal(oid,"failed","confirmation_missing");return
                result=self.sync.apply(parsed,**self.meta(row),attempt=oid,token=confirmation["token"],
                        allow_shrink=confirmation["allow_shrink"],plan_choices=confirmation["choices"])
                self.terminal(oid,result["outcome"])
            except StalePreview:
                # Re-evaluate automatic imports with the same bounded retry limit.
                # Legacy manually confirmed jobs still require a fresh confirmation.
                if row["order_name"] is not None:
                    return
                with self.manager.transaction() as conn:
                    conn.execute("DELETE FROM import_confirmations WHERE job_id=%s",(oid,))
                    conn.execute("""UPDATE import_jobs SET state='preview',attempts=0,error_code='preview_changed',
                            updated_at=now() WHERE id=%s""",(oid,))
            except InvalidWorkbook as exc: self.terminal(oid,"failed",str(exc))
            except (InsufficientStorage,psycopg.errors.DiskFull): self.terminal(oid,"failed","insufficient_storage")
            except (ImportConflict,JobError,ValueError,KeyError,UnsafeStorage,OSError,TimeoutError) as exc:
                code=str(exc) if isinstance(exc,(ImportConflict,JobError)) else type(exc).__name__
                self.terminal(oid,"failed",code[:100])
            # DB failures deliberately leave the durable state/receipt for recovery.

    def tick(self):
        # Single processor across workers and API previews. Never wait holding
        # a storage transaction; queued/confirmed jobs are FIFO.
        try:
            with self.lock(PROCESS_LOCK):
                with self.connect() as conn:
                    rows=conn.execute("""SELECT id FROM import_jobs WHERE state IN ('uploading','queued','confirmed','applying')
                         OR (state='preview' AND expires_at<=now())
                         OR (state=ANY(%s) AND cleanup_pending AND updated_at<=now()-interval '10 seconds')
                         ORDER BY created_at,id LIMIT 16""",(list(TERMINAL),)).fetchall()
                for row in rows:
                    try:
                        self._process(row["id"])
                        return True
                    except Busy: continue
        except Busy: pass
        return False
