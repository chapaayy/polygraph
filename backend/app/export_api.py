"""Export HTTP routes, one bounded RAM operation through final ASGI send."""
from contextlib import contextmanager
from uuid import UUID
from typing import Any
from fastapi import APIRouter,HTTPException,Request,Response,Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel,Field
import anyio
import psycopg
from .data.export import ExportStore,EXPORT_LOCK,ExportLimit
from .data.xlsx_export import render
from .data.export_presets import list_presets,save_preset,delete_preset
from .data.policy import CATEGORIES,VERSION
from .data.local import RevisionConflict
from .storage.manager import InsufficientStorage
from .storage.paths import UnsafeStorage

class ExportBody(BaseModel):
    scope:UUID
    config:dict[str,Any]
    token:str|None=Field(default=None,min_length=64,max_length=64)
class PresetBody(BaseModel):
    scope:UUID
    name:str=Field(min_length=1,max_length=200)
    shared:bool=False
    config:dict[str,Any]
    id:UUID|None=None
    revision:int=Field(default=0,ge=0)

@contextmanager
def errors():
    try:yield
    except HTTPException:raise
    except RevisionConflict as e:raise HTTPException(409,str(e)) from None
    except PermissionError:raise HTTPException(403,"preset_permission") from None
    except ExportLimit as e:raise HTTPException(413,str(e)) from None
    except InsufficientStorage:raise HTTPException(507,"insufficient_storage") from None
    except psycopg.errors.UniqueViolation:raise HTTPException(409,"preset_name_exists") from None
    except KeyError:raise HTTPException(404,"not_found") from None
    except (ValueError,TypeError):raise HTTPException(422,"invalid_export_configuration") from None
    except (psycopg.Error,UnsafeStorage,OSError):raise HTTPException(503,"export_unavailable") from None

class Download(Response):
    def __init__(self,store,body):
        super().__init__(content=b"")
        self.store,self.payload=store,body

    def build(self):
        with errors():
            report=self.store.collect(self.payload.scope,self.payload.config)
            if report["token"]!=self.payload.token:raise RevisionConflict("export_preview_changed")
            return render(report)

    async def __call__(self,scope,receive,send):
        if not EXPORT_LOCK.acquire(blocking=False):
            await JSONResponse({"detail":"export_busy"},status_code=409)(scope,receive,send)
            return
        try:
            try: content=await anyio.to_thread.run_sync(self.build)
            except HTTPException as e:
                await JSONResponse({"detail":e.detail},status_code=e.status_code)(scope,receive,send);return
            # Stream bounded chunks and observe disconnect; no file / DB
            # transaction survives collection, no task persists on disconnect.
            from starlette.responses import StreamingResponse
            async def chunks():
                for offset in range(0,len(content),65536):
                    yield content[offset:offset+65536]
            with anyio.move_on_after(60):
                await StreamingResponse(chunks(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition":'attachment; filename="production.xlsx"',
                             "Content-Length":str(len(content)),"Cache-Control":"no-store"})(scope,receive,send)
        finally:EXPORT_LOCK.release()

def router(can_export,same_origin,storage):
    api=APIRouter(prefix="/api/exports")
    @api.get("/options")
    def options(scope:UUID,request:Request):
        user=can_export(request)
        with errors():return {"columns":ExportStore(storage()).columns(scope),"categories":CATEGORIES,"policy":VERSION,
                              "presets":list_presets(storage(),scope,user["actor"])}

    @api.post("/preview")
    def preview(body:ExportBody,request:Request):
        can_export(request);same_origin(request)
        if not EXPORT_LOCK.acquire(blocking=False):raise HTTPException(409,"export_busy")
        try:
            with errors():return ExportStore(storage()).preview(body.scope,body.config)
        finally:EXPORT_LOCK.release()

    @api.post("/download")
    def download(body:ExportBody,request:Request):
        can_export(request);same_origin(request)
        if body.token is None:raise HTTPException(422,"preview_required")
        return Download(ExportStore(storage()),body)

    @api.post("/presets")
    def save(body:PresetBody,request:Request):
        user=can_export(request);same_origin(request)
        with errors():return save_preset(storage(),body.scope,user["actor"],user["role"]=="admin",name=body.name,
                            shared=body.shared,config=body.config,uid=body.id,revision=body.revision)
    @api.delete("/presets/{uid}")
    def delete(uid:UUID,scope:UUID,revision:int,request:Request):
        user=can_export(request);same_origin(request)
        with errors():return delete_preset(storage(),scope,user["actor"],user["role"]=="admin",uid,revision)
    return api
