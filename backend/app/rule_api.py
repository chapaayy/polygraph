"""Admin-only rule settings, preview and atomic switch."""
from uuid import UUID
from typing import Any
from fastapi import APIRouter,HTTPException,Request
from pydantic import BaseModel,Field
from .data.rule_replay import RuleReplay,ReplayLimit
from .data.rule_settings import save
from .data.export import EXPORT_LOCK
from .production_api import errors

class ReplayBody(BaseModel):
    scope:UUID
    adapter:str=Field(max_length=100)
    settings_id:UUID|None=None
class ApplyBody(ReplayBody):
    token:str=Field(min_length=64,max_length=64)
class SaveBody(BaseModel):
    scope:UUID
    name:str=Field(min_length=1,max_length=100)
    config:dict[str,Any]

def router(admin,same_origin,storage):
    api=APIRouter(prefix="/api/rules")
    @api.get("")
    def inventory(scope:UUID,request:Request):
        admin(request)
        with errors():return RuleReplay(storage()).inventory(scope)
    @api.post("/versions",status_code=201)
    def create(body:SaveBody,request:Request):
        user=admin(request);same_origin(request)
        with errors():return save(storage(),body.scope,body.name,body.config,user["actor"])
    @api.post("/preview")
    def preview(body:ReplayBody,request:Request):
        admin(request);same_origin(request)
        if not EXPORT_LOCK.acquire(blocking=False):raise HTTPException(409,"report_or_replay_busy")
        try:
            with errors():
                try:return RuleReplay(storage()).preview(body.scope,body.adapter,body.settings_id)
                except ReplayLimit as exc:raise HTTPException(413,str(exc)) from None
        finally:EXPORT_LOCK.release()
    @api.post("/apply")
    def apply(body:ApplyBody,request:Request):
        user=admin(request);same_origin(request)
        if not EXPORT_LOCK.acquire(blocking=False):raise HTTPException(409,"report_or_replay_busy")
        try:
            with errors():
                try:return RuleReplay(storage()).apply(body.scope,body.adapter,body.settings_id,body.token,user["actor"])
                except ReplayLimit as exc:raise HTTPException(413,str(exc)) from None
        finally:EXPORT_LOCK.release()
    return api
