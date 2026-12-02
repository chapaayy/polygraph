"""Shared production query, planning, history, settings and account endpoints."""
from contextlib import contextmanager
from datetime import date
from uuid import UUID
from typing import Any
from fastapi import APIRouter,HTTPException,Request,Query
from pydantic import BaseModel,Field
import psycopg
from .data.production import ProductionStore
from .data.planning import set_plans,preferences
from .data.sections import inventory as section_inventory,save as save_sections
from .data.local import LocalStore,RevisionConflict
from .data.accounts import Accounts
from .storage.manager import InsufficientStorage
from .storage.paths import UnsafeStorage

class PlanItem(BaseModel):
    product_id:UUID
    revision:int=Field(ge=0)
class Plans(BaseModel):
    items:list[PlanItem]=Field(min_length=1,max_length=100)
    kind:str
    stage:str='preliminary'
    plan_date:date|None=None
    note:str|None=Field(default=None,max_length=2000)
class Sections(BaseModel):
    revision:int=Field(ge=0)
    sections:list[dict[str,Any]]=Field(max_length=24)
class Comment(BaseModel):
    body:str=Field(min_length=1,max_length=4000)
class Preferences(BaseModel):
    revision:int=Field(ge=0)
    settings:dict[str,Any]
class NewAccount(BaseModel):
    username:str=Field(min_length=3,max_length=64)
    display_name:str=Field(min_length=1,max_length=200)
    role:str
    password:str=Field(min_length=16,max_length=256)
class UpdateAccount(BaseModel):
    revision:int=Field(ge=1)
    display_name:str=Field(min_length=1,max_length=200)
    role:str
    enabled:bool
    password:str|None=Field(default=None,min_length=16,max_length=256)

@contextmanager
def errors():
    try:yield
    except HTTPException:raise
    except RevisionConflict as exc:raise HTTPException(409,str(exc)) from None
    except InsufficientStorage:raise HTTPException(507,"insufficient_storage") from None
    except psycopg.errors.UniqueViolation:raise HTTPException(409,"identity_exists") from None
    except KeyError:raise HTTPException(404,"not_found") from None
    except (ValueError,TypeError):raise HTTPException(422,"invalid_parameters") from None
    except (psycopg.Error,UnsafeStorage,OSError):raise HTTPException(503,"production_unavailable") from None

def router(can_read,can_plan,admin,same_origin,storage):
    api=APIRouter(prefix="/api")
    @api.get("/production/scopes")
    def scopes(request:Request):
        can_read(request)
        with errors():return ProductionStore(storage()).scopes()

    @api.get("/production/sections")
    def sections(request:Request):
        can_read(request)
        with errors():return section_inventory(storage())

    @api.get("/settings/sections")
    def section_settings(request:Request):
        admin(request)
        with errors():return section_inventory(storage(),True)

    @api.put("/settings/sections")
    def update_sections(body:Sections,request:Request):
        user=admin(request);same_origin(request)
        with errors():return save_sections(storage(),body.sections,body.revision,user["actor"])

    @api.get("/production")
    def production(request:Request,scope:UUID,search:str=Query("",max_length=200),presence:str="present",
                   plan:str="all",deadline:str="all",category:str="all",manager:str=Query("",max_length=200),client:str=Query("",max_length=200),
                   operation:str=Query("",max_length=200),status:str=Query("",max_length=200),section:str=Query("",max_length=64),order:str=Query("",max_length=300),sort:str="plan",
                   direction:str="asc",group:str="none",card_state:str="all",card_due:str="all",limit:int=Query(30,ge=1,le=50),offset:int=Query(0,ge=0,le=100000)):
        can_read(request)
        with errors():return ProductionStore(storage()).query(scope,search=search,presence=presence,plan=plan,
                    deadline=deadline,category=category,manager=manager,client=client,operation=operation,status=status,
                    sort=sort,direction=direction,group=group,limit=limit,offset=offset,section=section,order=order,card_state=card_state,card_due=card_due)

    @api.get("/production/orders")
    def orders(request:Request,scope:UUID,search:str=Query("",max_length=200),
               category:str="all",plan:str="all",deadline:str="all",section:str=Query("",max_length=64),card_state:str="all",card_due:str="all",
               limit:int=Query(30,ge=1,le=50),offset:int=Query(0,ge=0,le=100000)):
        can_read(request)
        with errors():return ProductionStore(storage()).query(scope,search=search,category=category,
                    plan=plan,deadline=deadline,section=section,limit=limit,offset=offset,cards=True,card_state=card_state,card_due=card_due)

    @api.get("/production/{product}/observations")
    def observations(product:UUID,scope:UUID,request:Request,projection:UUID|None=None,
                     offset:int=Query(0,ge=0,le=10000),limit:int=Query(5,ge=1,le=10),section:str=Query('',max_length=64)):
        can_read(request)
        with errors():return ProductionStore(storage()).observations(scope,product,projection,offset,limit,section=section)

    @api.get("/production/{product}/history")
    def history(product:UUID,scope:UUID,request:Request,offset:int=Query(0,ge=0,le=100000),limit:int=Query(20,ge=1,le=50)):
        can_read(request)
        with errors():return ProductionStore(storage()).history(scope,product,offset,limit)

    @api.post("/production/plans")
    def plans(body:Plans,request:Request):
        user=can_plan(request);same_origin(request)
        with errors():return set_plans(storage(),[x.model_dump() for x in body.items],actor=user["actor"],
                                      kind=body.kind,plan_date=body.plan_date,note=body.note,stage=body.stage)

    @api.post("/production/{product}/comments",status_code=201)
    def comment(product:UUID,body:Comment,request:Request):
        user=can_plan(request);same_origin(request)
        with errors():return {"id":LocalStore(storage()).comment(product,user["actor"],body.body)}

    @api.get("/preferences")
    def get_preferences(request:Request):
        user=can_read(request)
        with errors():return preferences(storage(),user["actor"])

    @api.put("/preferences")
    def put_preferences(body:Preferences,request:Request):
        user=can_read(request);same_origin(request)
        with errors():return preferences(storage(),user["actor"],body.settings,body.revision)

    @api.get("/accounts")
    def accounts(request:Request):
        admin(request)
        with errors():return Accounts(storage()).list()

    @api.post("/accounts",status_code=201)
    def create_account(body:NewAccount,request:Request):
        user=admin(request);same_origin(request)
        with errors():return {"id":Accounts(storage()).create(**body.model_dump(),actor=user["actor"])}

    @api.put("/accounts/{uid}")
    def update_account(uid:UUID,body:UpdateAccount,request:Request):
        user=admin(request);same_origin(request)
        with errors():return {"revision":Accounts(storage()).update(uid,**body.model_dump(),actor=user["actor"])}

    return api
