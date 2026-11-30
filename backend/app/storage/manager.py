"""Bounded temporary objects with durable PostgreSQL intents.

Lock order: storage-root flock -> category flock -> PostgreSQL advisory xact.
Category shared locks cover all live readers/writers; cleanup takes exclusive
nonblocking locks. No feature can publish an object by looking at its path.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import errno
import os
import stat
from uuid import uuid4, UUID

import psycopg
from psycopg.rows import dict_row
from .catalog import CATEGORIES, MANAGED, TEMPORARY_POOL, MIB
from .host import _mount_id
from .paths import Paths, UnsafeStorage, object_name

LOCK_ID = 732148210
CHUNK = MIB
# Space for filesystem metadata and rounding; no promise of external isolation.
OVERHEAD = 64*1024
MAX_OBJECTS = 4096

class InsufficientStorage(RuntimeError):
    pass

def _lock(conn):
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))

def _sync(fd):
    os.fsync(fd)

def _inspect(fd, directory):
    s = os.fstat(fd)
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.geteuid() or _mount_id(fd) != _mount_id(directory):
        raise UnsafeStorage("unexpected object type, owner, link or mount")
    return s

@dataclass(frozen=True)
class Object:
    id: UUID
    category: str

class StorageManager:
    def __init__(self, dsn, paths: Paths, *, reserve_bytes=None, reserve_inodes=None, admission_gate=None, infrastructure_bytes=0, policy_provider=None):
        self.dsn, self.paths = dsn, paths
        self.admission_gate=admission_gate
        self.policy_provider=policy_provider
        if type(infrastructure_bytes) is not int or infrastructure_bytes < 0:
            raise ValueError('invalid infrastructure headroom')
        self.infrastructure_bytes=infrastructure_bytes
        self.reserve_bytes, self.reserve_inodes = reserve_bytes, reserve_inodes
        for v in (reserve_bytes, reserve_inodes):
            if v is not None and (type(v) is not int or v <= 0):
                raise ValueError("reserve must be positive")

    @contextmanager
    def transaction(self):
        with psycopg.connect(self.dsn, connect_timeout=5, row_factory=dict_row,
                             options="-c statement_timeout=15000 -c lock_timeout=10000 -c idle_in_transaction_session_timeout=30000") as conn:
            _lock(conn)
            yield conn

    def _capacity(self, conn, fd, *, extra=0, inodes=0):
        if self.admission_gate is not None:
            self.admission_gate()
        s = os.fstatvfs(fd)
        unit = s.f_frsize or s.f_bsize
        available = s.f_bavail*unit
        rb = self.reserve_bytes if self.reserve_bytes is not None else max(5*1024**3, (s.f_blocks*unit+9)//10)
        if self.policy_provider is not None:
            from .policy import reserve_for
            rb=max(rb,reserve_for(s.f_blocks*unit,self.policy_provider()))
        ri = self.reserve_inodes if self.reserve_inodes is not None else max(1024, (s.f_files+19)//20)
        if not s.f_files or not unit:
            raise UnsafeStorage("filesystem metrics unavailable")
        # Registry belongs to the single, UUID-identified deployment root.
        # Linux device numbers can change across reboot; never drop old promises
        # from accounting just because the kernel assigned a different number.
        outstanding = conn.execute("SELECT coalesce(sum(remaining_bytes),0) AS b, coalesce(sum(remaining_inodes),0) AS i FROM storage_objects").fetchone()
        if available-rb-self.infrastructure_bytes-outstanding["b"]-extra < 0 or s.f_favail-ri-outstanding["i"]-inodes < 0:
            raise InsufficientStorage("filesystem protective reserve would be violated")

    def _reserve(self, directory, category, task_id, maximum, oid, lease):
        c = CATEGORIES[category]
        if type(maximum) is not int or not 0 < maximum <= c.object_limit:
            raise ValueError("object size exceeds category limit")
        growth = maximum + OVERHEAD
        with self.transaction() as conn:
            self._capacity(conn, directory, extra=growth, inodes=1)
            totals = conn.execute("SELECT count(*) AS n, coalesce(sum(max_logical + %s) FILTER (WHERE category=%s),0) AS category_bytes, coalesce(sum(max_logical + %s) FILTER (WHERE category IN ('uploads','import','exports')),0) AS temp FROM storage_objects", (OVERHEAD,category,OVERHEAD)).fetchone()
            pool=TEMPORARY_POOL if self.policy_provider is None else self.policy_provider()['temp_pool_mib']*MIB
            if totals["n"] >= MAX_OBJECTS or (totals["category_bytes"] or 0)+growth > c.pool_limit or (c.kind=="temporary" and totals["temp"]+growth>pool):
                raise InsufficientStorage("category or global temporary budget exhausted")
            conn.execute("INSERT INTO storage_objects(id,category,task_id,device,max_logical,remaining_bytes,remaining_inodes,state,lease_id,expires_at) VALUES (%s,%s,%s,%s,%s,%s,1,'reserved',%s,now()+make_interval(secs=>%s))",
                         (oid,category,task_id,os.fstat(directory).st_dev,maximum,growth,lease,c.ttl))

    @contextmanager
    def open_temp(self, category, task_id, maximum):
        """Reserve, write, and commit a leased object. Exception => abort.
        After normal exit the caller must consume/delete it via lease/delete.
        No raw filesystem path is exposed.
        """
        if category not in MANAGED:
            raise ValueError("invalid managed category")
        task_id = UUID(str(task_id))
        oid, lease = uuid4(), uuid4()
        obj = Object(oid, category)
        failed = False
        reserved = False
        try:
            with self.paths.open() as root, self.paths.category(root, category) as directory:
                self._reserve(directory,category,task_id,maximum,oid,lease)
                reserved = True
                fd = None
                try:
                    # The intent is committed before the file exists.
                    with self.transaction() as conn:
                        self._capacity(conn,directory)
                        fd = os.open(object_name(oid), os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC, 0o600, dir_fd=directory)
                        s = _inspect(fd,directory)
                        _sync(directory)
                        conn.execute("UPDATE storage_objects SET state='staging', inode=%s, remaining_inodes=0, updated_at=now() WHERE id=%s", (s.st_ino,oid))
                    writer = Writer(self, directory, fd, obj, lease, maximum)
                    yield writer
                    with self.transaction() as conn:
                        self._capacity(conn,directory)
                        _sync(fd)
                        s = _inspect(fd,directory)
                        row=conn.execute("SELECT logical_bytes,allocated_bytes FROM storage_objects WHERE id=%s AND lease_id=%s AND state='staging'",(oid,lease)).fetchone()
                        if writer.poisoned or not row or s.st_size>maximum or (s.st_size,s.st_blocks*512)!=(row["logical_bytes"],row["allocated_bytes"]):
                            raise UnsafeStorage("uncommitted or failed write")
                        conn.execute("UPDATE storage_objects SET state='committed',logical_bytes=%s,allocated_bytes=%s,remaining_bytes=0,expires_at=now()+make_interval(secs=>%s),updated_at=now() WHERE id=%s AND lease_id=%s AND state='staging'", (s.st_size,s.st_blocks*512,CATEGORIES[category].ttl,oid,lease))
                    writer.closed=True
                except BaseException:
                    # If PG is down, preserve durable intent; cleanup after recovery.
                    if fd is not None:
                        os.close(fd)
                        fd=None
                    try:
                        with self.transaction() as conn:
                            conn.execute("UPDATE storage_objects SET state='cleanup_pending',expires_at=now(),updated_at=now(),error_code='write_aborted' WHERE id=%s", (oid,))
                    except Exception:
                        pass
                    raise
                finally:
                    if 'writer' in locals():
                        writer.closed=True
                    if fd is not None:
                        os.close(fd)
        except BaseException:
            failed = True
            raise
        finally:
            if failed and reserved:
                try:
                    self.delete(obj)
                except Exception:
                    # Durable intent remains for the periodic/startup recovery.
                    pass
        # no cleanup here for committed objects; explicit consumer deletion

    @contextmanager
    def lease(self, obj: Object):
        with self.paths.open() as root, self.paths.category(root,obj.category) as directory, ExitStack() as stack:
            with self.transaction() as conn:
                row=conn.execute("SELECT * FROM storage_objects WHERE id=%s AND category=%s AND state='committed'", (obj.id,obj.category)).fetchone()
                if not row:
                    raise KeyError("committed object not found")
                fd=os.open(object_name(obj.id), os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory)
                stream=stack.enter_context(os.fdopen(fd,"rb"))
                s=_inspect(fd,directory)
                if (s.st_ino,s.st_size)!=(row["inode"],row["logical_bytes"]):
                    raise UnsafeStorage("object identity changed")
                conn.execute("UPDATE storage_objects SET device=%s,expires_at=now()+make_interval(secs=>%s),updated_at=now() WHERE id=%s",(s.st_dev,CATEGORIES[obj.category].ttl,obj.id))
            yield stream

    def _remove(self, directory, obj, *, expired_only):
        # Durable deleting intent before unlink. Retry is safe after crash.
        with self.transaction() as conn:
            row=conn.execute("SELECT *, expires_at<=now() AS expired FROM storage_objects WHERE id=%s AND category=%s",(obj.id,obj.category)).fetchone()
            if not row or (expired_only and not row["expired"]):
                return False
            # Paths has already authenticated the deployment root marker and
            # category mount. Device number is a measurement, not durable identity.
            # The UUID filename and recorded inode are checked before unlink.
            conn.execute("UPDATE storage_objects SET state='deleting',updated_at=now() WHERE id=%s",(obj.id,))
        try:
            try:
                fd=os.open(object_name(obj.id),os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=directory)
            except FileNotFoundError:
                fd=None
            if fd is not None:
                try:
                    s=_inspect(fd,directory)
                    if row["inode"] is None:
                        if s.st_size != 0:
                            raise UnsafeStorage("unidentified nonempty object")
                    elif s.st_ino!=row["inode"]:
                        raise UnsafeStorage("registered inode changed")
                    os.unlink(object_name(obj.id),dir_fd=directory)
                finally:
                    os.close(fd)
            _sync(directory)
        except Exception as exc:
            with self.transaction() as conn:
                conn.execute("UPDATE storage_objects SET state='cleanup_pending', remaining_bytes=0, remaining_inodes=0, error_code=%s,expires_at=now()+interval '5 minutes',updated_at=now() WHERE id=%s",(type(exc).__name__,obj.id))
            raise
        with self.transaction() as conn:
            conn.execute("DELETE FROM storage_objects WHERE id=%s AND state='deleting'",(obj.id,))
        return True

    def delete(self,obj):
        with self.paths.open() as root, self.paths.category(root,obj.category,exclusive=True,blocking=False) as directory:
            return self._remove(directory,obj,expired_only=False)

    def cleanup(self, *, startup=False):
        results={"deleted":0,"busy":0,"errors":0}
        with self.paths.open() as root:
            for category in MANAGED:
                try:
                    with self.paths.category(root,category,exclusive=True,blocking=False) as directory:
                        with self.transaction() as conn:
                            rows=conn.execute("SELECT id FROM storage_objects WHERE category=%s AND (expires_at<=now() OR state IN ('reserved','staging','deleting')) ORDER BY expires_at LIMIT 128",(category,)).fetchall()
                        for row in rows:
                            try:
                                results["deleted"]+=int(self._remove(directory,Object(row["id"],category),expired_only=False))
                            except (OSError,UnsafeStorage):
                                results["errors"]+=1
                except BlockingIOError:
                    results["busy"]+=1
        return results

    def reconcile(self):
        """Independent directory scan. Busy categories reported, not zeroed."""
        report={}
        with self.paths.open() as root:
            for category in MANAGED:
                try:
                    with self.paths.category(root,category,exclusive=True,blocking=False) as directory:
                        with self.transaction() as conn:
                            rows=conn.execute("SELECT id,device,inode,logical_bytes,allocated_bytes,state FROM storage_objects WHERE category=%s",(category,)).fetchall()
                        known={str(r["id"]):r for r in rows}
                        seen=set()
                        unknown=missing=changed=logical=allocated=unknown_allocated=registered_allocated=excluded=0
                        examples=[]
                        inode_set=set()
                        with os.scandir(directory) as entries:
                            for index,entry in enumerate(entries):
                                if index>=10000:
                                    raise UnsafeStorage("reconciliation entry limit")
                                child=os.open(entry.name,os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=directory)
                                try:
                                    s=os.fstat(child)
                                    if _mount_id(child)!=_mount_id(directory) or s.st_dev!=os.fstat(directory).st_dev:
                                        excluded+=1;continue
                                finally:os.close(child)
                                key=(s.st_dev,s.st_ino)
                                if key not in inode_set:
                                    inode_set.add(key)
                                    logical+=s.st_size
                                    allocated+=s.st_blocks*512
                                row=known.get(entry.name)
                                if row is None:
                                    unknown+=1
                                    unknown_allocated+=s.st_blocks*512
                                    if len(examples)<10: examples.append("unknown")
                                else:
                                    seen.add(entry.name)
                                    registered_allocated+=row["allocated_bytes"]
                                    if (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or
                                        (s.st_dev,s.st_ino,s.st_size,s.st_blocks*512)!=(row["device"],row["inode"],row["logical_bytes"],row["allocated_bytes"])):
                                        changed+=1
                                        if len(examples)<10: examples.append("changed:"+entry.name)
                        missing=len(known.keys()-seen)
                        expected=sum(r["allocated_bytes"] for r in rows)
                        report[category]={"status":"incomplete" if excluded else "measured","logical":logical,"allocated":allocated,
                                          "unknown":unknown,"missing":missing,"changed":changed,"examples":examples,
                                          "unknown_allocated":unknown_allocated,"registry_allocated":expected,"excluded_mounts":excluded,
                                          "unexplained":None if excluded else allocated-expected}
                except BlockingIOError:
                    report[category]={"status":"busy"}
                except (OSError,UnsafeStorage) as exc:
                    report[category]={"status":"error","error":type(exc).__name__}
        return report

class Writer:
    def __init__(self,manager,directory,fd,obj,lease,maximum):
        self.manager,self.directory,self.fd,self.object,self.lease,self.maximum=manager,directory,fd,obj,lease,maximum
        self.closed=False
        self.poisoned=False

    def write(self,data):
        if self.poisoned:
            raise UnsafeStorage("previous write failed")
        try:
            return self._write(data)
        except BaseException:
            self.poisoned=True
            raise

    def _write(self,data):
        if self.closed:
            raise ValueError("closed writer")
        if not isinstance(data,bytes) or len(data)>CHUNK:
            raise ValueError("write bounded bytes chunks")
        with self.manager.transaction() as conn:
            self.manager._capacity(conn,self.directory)
            row=conn.execute("SELECT * FROM storage_objects WHERE id=%s AND lease_id=%s AND state='staging'",(self.object.id,self.lease)).fetchone()
            if row is None:
                raise UnsafeStorage("missing active intent")
            before=_inspect(self.fd,self.directory)
            if before.st_size!=row["logical_bytes"] or before.st_size+len(data)>self.maximum:
                raise InsufficientStorage("object maximum or recorded size exceeded")
            view=memoryview(data)
            while view:
                n=os.write(self.fd,view)
                if not n:
                    raise OSError(errno.EIO,"zero length write")
                view=view[n:]
            _sync(self.fd)
            after=_inspect(self.fd,self.directory)
            remaining=max(0,self.maximum+OVERHEAD-after.st_blocks*512)
            conn.execute("UPDATE storage_objects SET logical_bytes=%s,allocated_bytes=%s,remaining_bytes=%s,expires_at=now()+make_interval(secs=>%s),updated_at=now() WHERE id=%s",
                         (after.st_size,after.st_blocks*512,remaining,CATEGORIES[self.object.category].ttl,self.object.id))
        return len(data)
