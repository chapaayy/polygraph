"""Narrow admin storage API; no shell, paths, or direct Docker access."""
from uuid import UUID
from typing import Any
from fastapi import APIRouter,Request,HTTPException
from pydantic import BaseModel,Field
from .production_api import errors
from .storage.admin import live,request_refresh,request_policy,cleanup_preview,cleanup_apply
class Policy(BaseModel):
    expected:UUID
    config:dict[str,Any]
    replace_pending:UUID|None=None
class Cleanup(BaseModel):
    category:str=Field(max_length=32)
    token:str=Field(min_length=64,max_length=64)
def router(admin,same_origin,storage):
    api=APIRouter(prefix="/api/storage")
    @api.get("/live")
    def status(request:Request):
        admin(request)
        return live(storage())
    @api.get("/reconcile")
    def reconcile(request:Request):
        admin(request)
        with errors():return storage().reconcile()
    @api.post("/refresh",status_code=202)
    def refresh(request:Request):
        admin(request);same_origin(request)
        with errors():return request_refresh(storage())
    @api.post("/policy",status_code=202)
    def policy(body:Policy,request:Request):
        user=admin(request);same_origin(request)
        with errors():return request_policy(storage(),body.config,user["actor"],body.expected,body.replace_pending)
    @api.get("/cleanup")
    def preview(category:str,request:Request):
        admin(request)
        with errors():return cleanup_preview(storage(),category)
    @api.post("/cleanup")
    def cleanup(body:Cleanup,request:Request):
        user=admin(request);same_origin(request)
        with errors():return cleanup_apply(storage(),body.category,body.token,user["actor"])
    return api
