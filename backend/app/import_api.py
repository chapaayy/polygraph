"""Authenticated raw-body import endpoints; no multipart spool or file paths."""
from contextlib import contextmanager,asynccontextmanager
from datetime import datetime,date
from zoneinfo import ZoneInfo
import errno
from uuid import UUID
import anyio
from fastapi import APIRouter,HTTPException,Request,Query
from pydantic import BaseModel,Field
import psycopg
from .data.jobs import Jobs,Busy,JobError
from .data.snapshots import SnapshotStore
from .data.sync import ImportConflict
from .data.xlsx import MAX_FILE,InvalidWorkbook
from .storage.manager import CHUNK,InsufficientStorage
from .storage.paths import UnsafeStorage

class SourceBody(BaseModel):
    name:str=Field(min_length=1,max_length=200)
    scope_key:str=Field(min_length=1,max_length=200)

class Confirmation(BaseModel):
    token:str=Field(min_length=64,max_length=64)
    allow_shrink:bool=False
    choices:dict[str,str]=Field(default_factory=dict,max_length=10000)

@contextmanager
def errors():
    try: yield
    except HTTPException: raise
    except Busy as exc: raise HTTPException(409,str(exc)) from None
    except (JobError,ImportConflict,InvalidWorkbook) as exc: raise HTTPException(409,str(exc)) from None
    except InsufficientStorage: raise HTTPException(507,"insufficient_storage") from None
    except KeyError: raise HTTPException(404,"import_or_upload_not_found") from None
    except (ValueError,TypeError): raise HTTPException(422,"invalid_import_parameters") from None
    except (psycopg.Error,UnsafeStorage): raise HTTPException(503,"import_unavailable") from None
    except TimeoutError: raise HTTPException(408,"upload_timeout") from None
    except OSError as exc: raise HTTPException(507 if exc.errno in (errno.ENOSPC,errno.EDQUOT) else 503,"storage_write_failed") from None

@asynccontextmanager
async def thread_context(cm):
    # Always unwind the file lease and PG session on disconnect/cancellation.
    with anyio.CancelScope(shield=True):
        value=await anyio.to_thread.run_sync(cm.__enter__)
    try:
        yield value
    except BaseException as exc:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(cm.__exit__,type(exc),exc,exc.__traceback__)
        raise
    else:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(cm.__exit__,None,None,None)

def public(row):
    return {k:v for k,v in row.items() if k not in ("object_id","expired")}

def router(admin,same_origin,storage):
    api=APIRouter(prefix="/api/imports")
    def auth(request,write=False):
        user=admin(request)
        if write: same_origin(request)
        return user

    def owned(jobs,oid,user):
        row=jobs.get(oid)
        if user['role']!='admin' and row['actor']!=user['actor']:
            raise HTTPException(403,'Permission denied')
        return row

    @api.get("/sources")
    def sources(request:Request):
        auth(request)
        with errors(),Jobs(storage()).connect() as conn:
            return conn.execute("""SELECT s.id AS source_id,s.name,sc.id AS scope_id,sc.scope_key,
                c.source_at,c.revision FROM sources s JOIN source_scopes sc ON sc.source_id=s.id
                LEFT JOIN scope_current c ON c.scope_id=sc.id ORDER BY s.name,sc.scope_key LIMIT 500""").fetchall()

    @api.post("/sources",status_code=201)
    def create_source(body:SourceBody,request:Request):
        user=auth(request,True)
        if user["role"]!="admin":raise HTTPException(403,"Permission denied")
        with errors():
            source,scope=SnapshotStore(storage()).create_source(body.name,body.scope_key)
            return {"source_id":source,"scope_id":scope}

    @api.get("")
    def history(request:Request,limit:int=Query(50,ge=1,le=100),offset:int=Query(0,ge=0,le=100000)):
        auth(request)
        with errors(): return Jobs(storage()).list(limit,offset)

    @api.post("/upload",status_code=202)
    async def upload(request:Request,filename:str=Query(min_length=1,max_length=255),
                     source:UUID|None=None,scope:UUID|None=None,source_at:datetime|None=None,
                     coverage:str=Query("unknown"),source_version:str|None=Query(None,max_length=200),
                     order_name:str|None=Query(None,min_length=1,max_length=200),order_date:date|None=None):
        user=auth(request,True)
        if order_name is not None or order_date is not None:
            if not order_name or not order_name.strip() or order_date is None or source is not None or scope is not None or source_at is not None or source_version is not None or coverage!="unknown":
                raise HTTPException(422,"invalid_import_parameters")
            order_name=order_name.strip()
            # Date of the narjad is retained in Samara local time; within one
            # date a fresh submission has a later source timestamp.
            now=datetime.now(ZoneInfo("Europe/Samara"))
            source_at=datetime.combine(order_date,now.timetz())
        elif source is None or scope is None or source_at is None:
            raise HTTPException(422,"invalid_import_parameters")
        if request.headers.get("content-encoding","identity")!="identity":
            raise HTTPException(415,"unsupported_content_encoding")
        if request.headers.get("content-type","").split(";")[0] not in (
                "application/octet-stream","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"):
            raise HTTPException(415,"xlsx_raw_body_required")
        try: maximum=int(request.headers.get("content-length",""))
        except ValueError: raise HTTPException(411,"content_length_required") from None
        if not 1<=maximum<=MAX_FILE: raise HTTPException(413,"upload_size")
        jobs=Jobs(storage())
        total=0
        with errors():
            async with thread_context(jobs.upload(source=source,scope=scope,actor=user["actor"],filename=filename,
                         source_at=source_at,coverage=coverage,source_version=source_version,maximum=maximum,order_name=order_name)) as (oid,writer):
                with anyio.fail_after(120):
                    async for part in request.stream():
                        total+=len(part)
                        if total>maximum: raise HTTPException(413,"upload_size")
                        for i in range(0,len(part),CHUNK):
                            await anyio.to_thread.run_sync(writer.write,part[i:i+CHUNK])
                    if total!=maximum: raise HTTPException(400,"incomplete_upload")
            return public(await anyio.to_thread.run_sync(jobs.get,oid))

    @api.get("/{oid}")
    def get(oid:UUID,request:Request):
        user=auth(request)
        with errors(): return public(owned(Jobs(storage()),oid,user))

    @api.get("/{oid}/preview")
    def preview(oid:UUID,request:Request):
        user=auth(request)
        with errors():
            jobs=Jobs(storage());owned(jobs,oid,user)
            return jobs.preview(oid)

    @api.post("/{oid}/confirm",status_code=202)
    def confirm(oid:UUID,body:Confirmation,request:Request):
        user=auth(request,True)
        with errors():
            jobs=Jobs(storage());owned(jobs,oid,user)
            return public(jobs.confirm(oid,body.token,body.allow_shrink,body.choices))

    @api.post("/{oid}/cancel")
    def cancel(oid:UUID,request:Request):
        user=auth(request,True)
        with errors():
            jobs=Jobs(storage());owned(jobs,oid,user)
            return public(jobs.cancel(oid))

    return api
