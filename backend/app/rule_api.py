"""Admin read-only rule inventory and dry run; no activation endpoint yet."""
from uuid import UUID
from fastapi import APIRouter,HTTPException,Request
from pydantic import BaseModel,Field
from .data.rule_replay import RuleReplay,ReplayLimit
from .data.export import EXPORT_LOCK
from .production_api import errors

class ReplayBody(BaseModel):
    scope:UUID
    adapter:str=Field(max_length=100)

def router(admin,same_origin,storage):
    api=APIRouter(prefix="/api/rules")
    @api.get("")
    def inventory(scope:UUID,request:Request):
        admin(request)
        with errors():return RuleReplay(storage()).inventory(scope)
    @api.post("/preview")
    def preview(body:ReplayBody,request:Request):
        admin(request);same_origin(request)
        if not EXPORT_LOCK.acquire(blocking=False):raise HTTPException(409,"report_or_replay_busy")
        try:
            with errors():
                try:return RuleReplay(storage()).preview(body.scope,body.adapter)
                except ReplayLimit as exc:raise HTTPException(413,str(exc)) from None
        finally:EXPORT_LOCK.release()
    return api
