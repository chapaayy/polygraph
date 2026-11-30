from collections import deque
from threading import Lock
from time import monotonic
import os

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
import psycopg
from .auth import verify_password, issue_token, valid_token,issue_user_token,parse_user_token
from .data.accounts import Accounts,ROLES
from .config import dsn, secret, storage
from .storage.host import filesystem
from .storage.guard import snapshot

app=FastAPI(title="Polygraph",docs_url=None,redoc_url=None,openapi_url=None)
COOKIE="__Host-polygraph"
attempts=deque(maxlen=10)
attempt_lock=Lock()

@app.middleware("http")
async def maintenance_barrier(request,call_next):
    from .storage.maintenance import active
    from fastapi.responses import JSONResponse
    if request.method not in ("GET","HEAD","OPTIONS") and request.url.path not in ("/api/login","/api/logout") and active(os.environ["STORAGE_ID"]):
        return JSONResponse({"detail":"maintenance"},status_code=503,headers={"Retry-After":"30"})
    return await call_next(request)

class Login(BaseModel):
    username: str|None=Field(default=None,max_length=64)
    password: str=Field(min_length=1,max_length=256)

def same_origin(request):
    if request.headers.get("origin")!="https://"+os.environ["DOMAIN"]:
        raise HTTPException(403,"Invalid origin")

def principal(request):
    token=request.cookies.get(COOKIE)
    key=secret("SESSION_KEY_FILE")
    if valid_token(key,token):
        return {"id":None,"actor":"admin","display_name":"Администратор","role":"admin","permissions":list(ROLES["admin"])}
    parsed=parse_user_token(key,token)
    if parsed:
        try: user=Accounts(storage()).session(*parsed)
        except psycopg.Error: raise HTTPException(503,"Authentication unavailable") from None
        if user:return user
    raise HTTPException(401,"Authentication required")

def require(permission):
    def authorize(request):
        user=principal(request)
        if permission not in user["permissions"]:raise HTTPException(403,"Permission denied")
        return user
    return authorize

admin=require("admin")
can_import=require("import")
can_read=require("read")
can_plan=require("plan")

@app.get("/api/live")
def live():
    return {"status":"alive"}

@app.get("/api/ready")
def ready():
    try:
        with storage().paths.open() as root:
            from .storage.catalog import MANAGED
            for name in MANAGED:
                with storage().paths.category(root,name): pass
            with psycopg.connect(dsn()) as conn:
                conn.execute("SELECT count(*) FROM storage_objects").fetchone()
        return {"status":"ready"}
    except Exception:
        raise HTTPException(503,"Dependencies unavailable") from None

@app.post("/api/login")
def login(body: Login,request:Request,response:Response):
    same_origin(request)
    with attempt_lock:
        now=monotonic()
        while attempts and now-attempts[0]>60: attempts.popleft()
        if len(attempts)>=10: raise HTTPException(429,"Try again later")
        attempts.append(now)
    username=body.username or "admin"
    key=secret("SESSION_KEY_FILE")
    dummy=secret("ADMIN_HASH_FILE")
    if username=="admin":
        if not verify_password(body.password,dummy):raise HTTPException(401,"Invalid credentials")
        token=issue_token(key)
    else:
        try: user=Accounts(storage()).authenticate(username,body.password,dummy)
        except psycopg.Error:raise HTTPException(503,"Authentication unavailable") from None
        if not user:raise HTTPException(401,"Invalid credentials")
        token=issue_user_token(key,user["id"],user["auth_revision"])
    response.set_cookie(COOKIE,token,httponly=True,
                        secure=True,samesite="strict",path="/",max_age=8*3600)
    return {"authenticated":True}

@app.post("/api/logout")
def logout(request:Request,response:Response):
    same_origin(request)
    response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="strict")
    return {"authenticated":False}

@app.get("/api/session")
def session(request:Request):
    return {"authenticated":True,**principal(request)}

@app.get("/api/storage")
def storage_status(request:Request):
    admin(request)
    result={"host_guard":snapshot(os.environ["STORAGE_ID"])}
    try:
        m=storage()
        with m.paths.open():
            result["filesystem"]=filesystem(m.paths.root)
        result["categories"]=m.reconcile()
        result["registry_status"]="available"
    except Exception:
        result["registry_status"]="unavailable"
    return result

from .import_api import router as import_router
app.include_router(import_router(can_import,same_origin,storage))
from .production_api import router as production_router
app.include_router(production_router(can_read,can_plan,admin,same_origin,storage))

from .export_api import router as export_router
app.include_router(export_router(require('export'),same_origin,storage))

from .rule_api import router as rule_router
app.include_router(rule_router(admin,same_origin,storage))

from .storage_api import router as storage_router
app.include_router(storage_router(admin,same_origin,storage))

from .backup_api import router as backup_router
app.include_router(backup_router(admin,same_origin,storage))

from .update_api import router as update_router
app.include_router(update_router(admin,same_origin,storage))
