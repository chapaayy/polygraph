"""Real TCP HTTP, real PG, real files and SIGKILL at lifecycle boundaries."""
import io
import json
import multiprocessing as mp
import os
from pathlib import Path
import resource
import signal
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime,timezone,timedelta
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
from fastapi import FastAPI,HTTPException
import uvicorn
from backend.app.auth import issue_token,valid_token
from backend.app.data.jobs import Jobs,job_key,Busy
from backend.app.data.snapshots import SnapshotStore
from backend.app.import_api import router
from backend.app.storage.catalog import MANAGED,CATEGORIES
from backend.app.storage.manager import StorageManager
from backend.app.storage.paths import Paths
from fixtures.generate_example import generate

DSN=os.environ["POLYGRAPH_DATA_TEST_DSN"]
KEY="integration-only-session-key"
ORIGIN="https://localhost"
MIB=1024**2

def manager(root,identity):
    return StorageManager(DSN,Paths(root,identity=identity),reserve_bytes=MIB,reserve_inodes=10)

def terminate_before_commit(root,identity,oid,ready):
    jobs=Jobs(manager(root,identity))
    original=jobs.sync.projections._build
    def pause(*args,**kw):
        result=original(*args,**kw)
        ready.send("before_commit")
        time.sleep(60)
        return result
    jobs.sync.projections._build=pause
    jobs._process(oid)

def terminate_after_commit(root,identity,oid,ready):
    jobs=Jobs(manager(root,identity))
    original=jobs.terminal
    def pause(*args,**kw):
        assert args[1]=="applied"
        ready.send("after_commit")
        time.sleep(60)
        return original(*args,**kw)
    jobs.terminal=pause
    jobs._process(oid)

def terminate_upload(root,identity,meta,ready):
    jobs=Jobs(manager(root,identity))
    with jobs.upload(**meta,maximum=4096) as (oid,writer):
        writer.write(b"partial")
        ready.send(oid)
        time.sleep(60)

class ImportJobs(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=self.temp.name
        self.identity=str(uuid4())
        Path(self.root,".polygraph-storage").write_text(self.identity)
        for name in MANAGED:
            Path(self.root,CATEGORIES[name].path).mkdir(parents=True,mode=0o700)
        self.manager=manager(self.root,self.identity)
        self.jobs=Jobs(self.manager)
        self.source,self.scope=SnapshotStore(self.manager).create_source("job "+self.identity,"default")
        b=io.BytesIO();generate(b);self.data=b.getvalue()
        self.meta=dict(source=self.source,scope=self.scope,actor="admin",filename="synthetic.xlsx",
                       source_at=datetime(2026,11,30,8,tzinfo=timezone.utc),coverage="complete")
        app=FastAPI()
        def admin(req):
            if not valid_token(KEY,req.cookies.get("__Host-polygraph")): raise HTTPException(401)
            return {"actor":"admin","role":"admin","permissions":["read","plan","import","admin"]}
        def origin(req):
            if req.headers.get("origin")!=ORIGIN: raise HTTPException(403)
        app.include_router(router(admin,origin,lambda:self.manager))
        sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen(16)
        self.port=sock.getsockname()[1]
        self.server=uvicorn.Server(uvicorn.Config(app,log_level="critical",access_log=False,lifespan="off"))
        self.thread=threading.Thread(target=self.server.run,kwargs={"sockets":[sock]},daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        for _ in range(100):
            if self.server.started: break
            time.sleep(.02)
        self.assertTrue(self.server.started)
        self.cookie="__Host-polygraph="+issue_token(KEY)

    def stop_server(self):
        self.server.should_exit=True;self.thread.join(10)
        self.assertFalse(self.thread.is_alive())

    def request(self,path,method="GET",body=None,status=200,auth=True,origin=ORIGIN,raw=False):
        headers={"Origin":origin}
        if auth: headers["Cookie"]=self.cookie
        if raw: headers["Content-Type"]="application/octet-stream"
        elif body is not None:
            body=json.dumps(body).encode();headers["Content-Type"]="application/json"
        r=Request(f"http://127.0.0.1:{self.port}/api/imports"+path,data=body,headers=headers,method=method)
        try:
            with urlopen(r,timeout=30) as resp:
                self.assertEqual(resp.status,status)
                return json.load(resp)
        except HTTPError as exc:
            self.assertEqual(exc.code,status)
            return json.load(exc)

    def upload(self,data=None,meta=None,**kw):
        m=dict(meta or self.meta);m.pop("actor")
        query=urlencode({k:str(v) for k,v in m.items()})
        return self.request("/upload?"+query,"POST",self.data if data is None else data,status=kw.pop("status",202),raw=True,**kw)

    def advance(self,oid,state):
        for _ in range(80):
            if self.jobs.get(oid)["state"]==state:return
            self.jobs.tick()
        self.fail(f"job failed to reach {state}: {self.jobs.get(oid)['state']}")

    def confirm(self,oid,view):
        choices={k:v["proposal"]["candidates"][0] for k,v in view["plans"].items()
                 if v["initial"] and v["proposal"]["kind"]=="proposal"}
        return self.request(f"/{oid}/confirm","POST",{"token":view["token"],"choices":choices},status=202)

    def query(self,sql,params=()):
        with psycopg.connect(DSN) as conn: return conn.execute(sql,params).fetchall()

    def clean(self,oid):
        self.assertEqual(self.query("SELECT count(*) FROM storage_objects WHERE task_id=%s",(oid,))[0][0],0)
        self.assertEqual(self.query("SELECT count(*) FROM import_confirmations WHERE job_id=%s",(oid,))[0][0],0)
        self.assertFalse(list(Path(self.root,CATEGORIES["uploads"].path).iterdir()))
        self.assertFalse(list(Path(self.root,CATEGORIES["import"].path).iterdir()))
        self.assertFalse(self.jobs.get(oid)["cleanup_pending"])

    def kill_at(self,target,*args,expected):
        ctx=mp.get_context("spawn")
        rx,tx=ctx.Pipe(duplex=False)
        p=ctx.Process(target=target,args=(self.root,self.identity,*args,tx))
        p.start();tx.close()
        try:
            self.assertTrue(rx.poll(30))
            value=rx.recv()
            if expected is not None:self.assertEqual(value,expected)
            p.kill();p.join(15)
            self.assertEqual(p.exitcode,-signal.SIGKILL)
            return value
        finally:
            rx.close()
            if p.is_alive():p.kill();p.join()

    def test_http_success_repeat_cancel_invalid_expiry(self):
        self.upload(auth=False,status=401)
        self.upload(origin="https://foreign.example",status=403)
        oid=self.upload()["id"]
        self.advance(oid,"preview")
        v=self.request(f"/{oid}/preview")
        self.assertEqual((v["orders"],v["products"],v["observations"]),(21,32,33))
        self.confirm(oid,v);self.advance(oid,"applied");self.clean(oid)
        original=self.jobs.get(oid)
        self.assertEqual(original["revision"],1)
        repeated=self.upload()["id"];self.advance(repeated,"preview")
        v=self.request(f"/{repeated}/preview")
        self.assertEqual(v["status"],"noop")
        self.confirm(repeated,v);self.advance(repeated,"noop");self.clean(repeated)
        self.assertEqual(self.jobs.get(repeated)["snapshot_id"],original["snapshot_id"])
        cancelled=self.upload()["id"];self.advance(cancelled,"preview")
        self.request(f"/{cancelled}/cancel","POST",{},status=200);self.clean(cancelled)
        bad=self.upload(b"invalid xlsx")["id"]
        self.advance(bad,"failed");self.clean(bad)
        expired=self.upload()["id"];self.advance(expired,"preview")
        with self.manager.transaction() as conn:
            conn.execute("UPDATE import_jobs SET expires_at=now()-interval '1 second' WHERE id=%s",(expired,))
        self.advance(expired,"expired");self.clean(expired)
        self.assertEqual(self.query("SELECT count(*) FROM source_snapshots WHERE scope_id=%s",(self.scope,))[0][0],1)
        history=self.request("")
        self.assertTrue({str(oid),str(repeated),str(cancelled),str(bad),str(expired)}<={str(x["id"]) for x in history})

    def test_sigkill_upload_and_before_commit(self):
        oid=self.kill_at(terminate_upload,self.meta,expected=None)
        self.assertTrue(list(Path(self.root,CATEGORIES["uploads"].path).iterdir()))
        self.advance(oid,"failed");self.clean(oid)
        oid=self.upload()["id"];self.advance(oid,"preview");self.confirm(oid,self.request(f"/{oid}/preview"))
        self.kill_at(terminate_before_commit,oid,expected="before_commit")
        self.assertEqual(self.query("SELECT count(*) FROM source_snapshots WHERE scope_id=%s",(self.scope,))[0][0],0)
        self.advance(oid,"applied");self.clean(oid)
        self.assertEqual(self.query("SELECT count(*) FROM source_snapshots WHERE scope_id=%s",(self.scope,))[0][0],1)

    def test_sigkill_after_commit_recovers_receipt_without_original(self):
        oid=self.upload()["id"];self.advance(oid,"preview");self.confirm(oid,self.request(f"/{oid}/preview"))
        self.kill_at(terminate_after_commit,oid,expected="after_commit")
        self.assertEqual(self.jobs.get(oid)["state"],"applying")
        self.assertEqual(self.jobs.get(oid)["outcome"],"applied")
        # Simulate storage TTL cleanup already having deleted the file.
        from backend.app.storage.manager import Object
        self.manager.delete(Object(self.jobs.get(oid)["object_id"],"uploads"))
        self.advance(oid,"applied");self.clean(oid)
        self.assertEqual(self.query("SELECT count(*) FROM source_snapshots WHERE scope_id=%s",(self.scope,))[0][0],1)

    def test_parallel_upload_confirmations_and_cleanup(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b=[f.result(timeout=30)["id"] for f in (pool.submit(self.upload),pool.submit(self.upload))]
        self.advance(a,"preview");self.advance(b,"preview")
        av=self.request(f"/{a}/preview");bv=self.request(f"/{b}/preview")
        self.confirm(a,av);self.confirm(b,bv)
        for _ in range(10): self.jobs.tick()
        states={self.jobs.get(a)["state"],self.jobs.get(b)["state"]}
        self.assertEqual(states,{"applied","preview"})
        stale=a if self.jobs.get(a)["state"]=="preview" else b
        self.assertEqual(self.jobs.get(stale)["error_code"],"preview_changed")
        self.request(f"/{stale}/cancel","POST",{})
        self.clean(a);self.clean(b)
        print("IMPORT_RUNTIME_RSS_KIB",resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)

    def test_interrupted_tcp_upload(self):
        m=dict(self.meta);m.pop("actor")
        query=urlencode({k:str(v) for k,v in m.items()})
        s=socket.create_connection(("127.0.0.1",self.port),timeout=10)
        try:
            head=(f"POST /api/imports/upload?{query} HTTP/1.1\r\nHost: localhost\r\n"
                  f"Origin: {ORIGIN}\r\nCookie: {self.cookie}\r\nContent-Type: application/octet-stream\r\n"
                  "Content-Length: 4096\r\nConnection: close\r\n\r\n").encode()
            s.sendall(head+b"partial")
            oid=None
            for _ in range(100):
                rows=self.query("SELECT id FROM import_jobs WHERE scope_id=%s AND state='uploading'",(self.scope,))
                if rows: oid=rows[0][0];break
                time.sleep(.02)
            self.assertIsNotNone(oid)
        finally: s.close()
        for _ in range(100):
            if self.jobs.get(oid)["state"]=="failed" and not self.jobs.get(oid)["cleanup_pending"]: break
            self.jobs.tick();time.sleep(.02)
        self.assertEqual(self.jobs.get(oid)["state"],"failed")
        self.clean(oid)
