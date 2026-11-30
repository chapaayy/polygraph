from collections import deque
from threading import Lock
from time import monotonic
import os

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
import psycopg
from .auth import verify_password, issue_token, valid_token
from .config import dsn, secret, storage
from .storage.host import filesystem
from .storage.guard import snapshot

app=FastAPI(title="Polygraph",docs_url=None,redoc_url=None,openapi_url=None)
COOKIE="__Host-polygraph"
attempts=deque(maxlen=10)
attempt_lock=Lock()

class Login(BaseModel):
    password: str=Field(min_length=1,max_length=256)

def same_origin(request):
    if request.headers.get("origin")!="https://"+os.environ["DOMAIN"]:
        raise HTTPException(403,"Invalid origin")

def admin(request):
    if not valid_token(secret("SESSION_KEY_FILE"),request.cookies.get(COOKIE)):
        raise HTTPException(401,"Authentication required")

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
    if not verify_password(body.password,secret("ADMIN_HASH_FILE")):
        raise HTTPException(401,"Invalid credentials")
    response.set_cookie(COOKIE,issue_token(secret("SESSION_KEY_FILE")),httponly=True,
                        secure=True,samesite="strict",path="/",max_age=8*3600)
    return {"authenticated":True}

@app.post("/api/logout")
def logout(request:Request,response:Response):
    same_origin(request)
    response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="strict")
    return {"authenticated":False}

@app.get("/api/session")
def session(request:Request):
    admin(request)
    return {"authenticated":True,"role":"admin"}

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
app.include_router(import_router(admin,same_origin,storage))
