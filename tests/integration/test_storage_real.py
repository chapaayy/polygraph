"""Requires a real dedicated PostgreSQL database and mounted ext4 test volume.
No skip: this module is invoked only by the dedicated integration job.
"""
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import signal
import unittest
from uuid import uuid4
import psycopg
from backend.app.storage.catalog import CATEGORIES, MANAGED, MIB
from backend.app.storage.paths import Paths, UnsafeStorage
from backend.app.storage.manager import StorageManager, InsufficientStorage, Object

DSN=os.environ["POLYGRAPH_TEST_DSN"]
ROOT=os.environ["POLYGRAPH_TEST_ROOT"]
IDENTITY="88ff76a0-e51b-4638-95cd-94fa28ef9cd0"

def service(reserve=4*MIB, inodes=10):
    return StorageManager(DSN,Paths(ROOT,identity=IDENTITY,require_mount=True),
                          reserve_bytes=reserve,reserve_inodes=inodes)

def hold(maximum, reserve, ready, release):
    try:
        with service(reserve).open_temp("uploads",uuid4(),maximum) as w:
            w.write(b"a"*4096)
            ready.put(("ok",str(w.object.id)))
            if not release.wait(25):
                raise TimeoutError("test release timeout")
    except InsufficientStorage:
        ready.put(("denied",None))

def crash(ready):
    with service().open_temp("uploads",uuid4(),MIB) as w:
        w.write(b"x"*4096)
        # Real crash after writing/fsync, before registry update.
        os.write(w.fd,b"unregistered"*1024)
        os.fsync(w.fd)
        ready.send(str(w.object.id))
        os.kill(os.getpid(),signal.SIGKILL)

class RealStorage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p=Path(ROOT)
        if not os.path.ismount(p):
            raise RuntimeError("real ext4 test mount required")
        (p/".polygraph-storage").write_text(IDENTITY)
        for key in MANAGED:
            (p/CATEGORIES[key].path).mkdir(parents=True,exist_ok=True,mode=0o700)
        with psycopg.connect(DSN) as conn:
            conn.execute(Path("backend/app/storage/schema.sql").read_text())

    def setUp(self):
        with psycopg.connect(DSN) as conn:
            conn.execute("TRUNCATE storage_objects")
        for key in MANAGED:
            for p in (Path(ROOT)/CATEGORIES[key].path).iterdir():
                p.unlink()
        for name in ("external-fill","inode-fill"):
            p=Path(ROOT)/name
            if p.is_dir(): shutil.rmtree(p)
            elif p.exists(): p.unlink()

    def expire(self):
        with psycopg.connect(DSN) as conn:
            conn.execute("UPDATE storage_objects SET expires_at=now()-interval '1 second'")

    def count(self):
        with psycopg.connect(DSN) as conn:
            return conn.execute("SELECT count(*) FROM storage_objects").fetchone()[0]

    def test_roundtrip_and_active_lease(self):
        m=service()
        with m.open_temp("uploads",uuid4(),MIB) as w:
            w.write(b"hello")
            obj=w.object
        with m.lease(obj) as f:
            self.expire()
            self.assertGreater(m.cleanup()["busy"],0)
            self.assertEqual(f.read(),b"hello")
        self.assertEqual(m.cleanup()["deleted"],1)
        self.assertEqual(self.count(),0)

    def test_abort_cleans(self):
        with self.assertRaises(RuntimeError):
            with service().open_temp("exports",uuid4(),MIB) as w:
                w.write(b"x"*4096)
                raise RuntimeError("abort")
        self.assertEqual(self.count(),0)
        self.assertEqual(list((Path(ROOT)/CATEGORIES["exports"].path).iterdir()),[])

    def test_concurrent_process_reservations(self):
        v=os.statvfs(ROOT)
        available=v.f_bavail*v.f_frsize
        reserve=available-12*MIB
        ctx=mp.get_context("spawn")
        ready=ctx.Queue()
        release=ctx.Event()
        ps=[ctx.Process(target=hold,args=(8*MIB,reserve,ready,release)) for _ in range(2)]
        try:
            for p in ps: p.start()
            results=[ready.get(timeout=30),ready.get(timeout=30)]
            self.assertCountEqual([r[0] for r in results],["ok","denied"])
        finally:
            release.set()
            for p in ps:
                p.join(30)
                if p.is_alive(): p.kill(); p.join()
        self.assertTrue(all(p.exitcode==0 for p in ps))
        self.expire()
        self.assertEqual(service().cleanup()["deleted"],1)

    def test_sigkill_after_actual_write(self):
        ctx=mp.get_context("spawn")
        rx,tx=ctx.Pipe(duplex=False)
        p=ctx.Process(target=crash,args=(tx,))
        p.start(); tx.close()
        try:
            self.assertTrue(rx.poll(30))
            oid=rx.recv()
            p.join(20)
            self.assertEqual(p.exitcode,-signal.SIGKILL)
            self.assertGreater((Path(ROOT)/CATEGORIES["uploads"].path/oid).stat().st_size,4096)
            self.assertEqual(service().cleanup(startup=True)["deleted"],1)
            self.assertEqual(self.count(),0)
        finally:
            rx.close()
            if p.is_alive(): p.kill(); p.join()

    def test_real_external_enospc_and_refusal(self):
        m=service()
        fill=Path(ROOT)/"external-fill"
        try:
            with self.assertRaises(InsufficientStorage):
                with m.open_temp("uploads",uuid4(),MIB) as w:
                    w.write(b"x"*4096)
                    with fill.open("wb",buffering=0) as f:
                        with self.assertRaises(OSError) as exc:
                            while True: f.write(b"x"*MIB)
                        self.assertEqual(exc.exception.errno,28)
                    w.write(b"y"*4096)
        finally:
            fill.unlink(missing_ok=True)
        self.assertEqual(m.cleanup()["errors"],0)
        self.assertEqual(self.count(),0)

    def test_real_inode_exhaustion(self):
        folder=Path(ROOT)/"inode-fill"; folder.mkdir()
        try:
            with self.assertRaises(OSError) as exc:
                for i in range(20000):
                    (folder/str(i)).touch(exist_ok=False)
                self.fail("test volume has too many inodes")
            self.assertEqual(exc.exception.errno,28)
            with self.assertRaises(InsufficientStorage):
                with service().open_temp("uploads",uuid4(),4096):
                    self.fail("admitted without inodes")
        finally:
            shutil.rmtree(folder)

    def test_unknown_and_replaced_object_not_deleted(self):
        m=service()
        directory=Path(ROOT)/CATEGORIES["uploads"].path
        unknown=directory/"unknown"
        unknown.write_text("keep")
        with m.open_temp("uploads",uuid4(),MIB) as w:
            w.write(b"known")
            obj=w.object
        # Keep original inode alive so replacement can't reuse it.
        old=directory/"old"
        (directory/str(obj.id)).rename(old)
        (directory/str(obj.id)).write_text("replacement")
        self.expire()
        self.assertEqual(m.cleanup()["errors"],1)
        self.assertEqual((directory/str(obj.id)).read_text(),"replacement")
        self.assertEqual(unknown.read_text(),"keep")
        self.assertEqual(self.count(),1)

    def test_missing_mount_and_unavailable_database(self):
        wrong=Paths(str(Path(ROOT)/CATEGORIES["uploads"].path),identity=IDENTITY,require_mount=True)
        with self.assertRaises(UnsafeStorage):
            with wrong.open(): self.fail("accepted missing mount")
        bad=StorageManager("host=127.0.0.1 port=1 dbname=missing connect_timeout=1",
                           Paths(ROOT,identity=IDENTITY,require_mount=True))
        with self.assertRaises(psycopg.OperationalError):
            with bad.open_temp("uploads",uuid4(),4096): self.fail("admitted without DB")
        self.assertEqual(list((Path(ROOT)/CATEGORIES["uploads"].path).iterdir()),[])

    def test_caught_failed_write_never_commits(self):
        with self.assertRaises(UnsafeStorage):
            with service().open_temp("uploads",uuid4(),4096) as w:
                w.write(b"a"*4096)
                with self.assertRaises(InsufficientStorage): w.write(b"b")
        self.assertEqual(self.count(),0)

    def test_reconcile_unknown_and_missing(self):
        m=service()
        with m.open_temp("cache",uuid4(),4096) as w:
            w.write(b"known")
            obj=w.object
        directory=Path(ROOT)/CATEGORIES["cache"].path
        (directory/str(obj.id)).unlink()
        (directory/"unknown").write_text("leave intact")
        result=m.reconcile()["cache"]
        self.assertEqual((result["missing"],result["unknown"]),(1,1))
        self.assertTrue((directory/"unknown").exists())

    def test_infrastructure_headroom_real_volume(self):
        v=os.statvfs(ROOT)
        available=v.f_bavail*v.f_frsize
        m=StorageManager(DSN,Paths(ROOT,identity=IDENTITY,require_mount=True),
                         reserve_bytes=4*MIB,reserve_inodes=10,
                         infrastructure_bytes=available-4*MIB)
        with self.assertRaises(InsufficientStorage):
            with m.open_temp("uploads",uuid4(),4096):
                self.fail("admitted into PG headroom")
        self.assertEqual(self.count(),0)
        self.assertEqual(list((Path(ROOT)/CATEGORIES["uploads"].path).iterdir()),[])

    def test_periodic_reclaims_abandoned_without_ttl(self):
        ctx=mp.get_context("spawn")
        rx,tx=ctx.Pipe(duplex=False)
        p=ctx.Process(target=crash,args=(tx,))
        p.start();tx.close()
        try:
            self.assertTrue(rx.poll(30))
            oid=rx.recv()
            p.join(20)
            self.assertEqual(p.exitcode,-signal.SIGKILL)
            self.assertEqual(service().cleanup()["deleted"],1)
            self.assertEqual(self.count(),0)
            self.assertFalse((Path(ROOT)/CATEGORIES["uploads"].path/oid).exists())
        finally:
            rx.close()
            if p.is_alive(): p.kill();p.join()

    def test_device_number_change_does_not_strand_reservation(self):
        # Actual files and database; model the persisted kernel device number
        # from a previous boot (the mount identity is still the same).
        ctx=mp.get_context("spawn")
        rx,tx=ctx.Pipe(duplex=False)
        p=ctx.Process(target=crash,args=(tx,))
        p.start();tx.close()
        try:
            self.assertTrue(rx.poll(30))
            oid=rx.recv()
            p.join(20)
            self.assertEqual(p.exitcode,-signal.SIGKILL)
            with psycopg.connect(DSN) as conn:
                conn.execute("UPDATE storage_objects SET device=device+1 WHERE id=%s",(oid,))
            self.assertEqual(service().cleanup()["deleted"],1)
            self.assertEqual(self.count(),0)
            self.assertFalse((Path(ROOT)/CATEGORIES["uploads"].path/oid).exists())
        finally:
            rx.close()
            if p.is_alive(): p.kill();p.join()


    def test_independent_cross_category_physical_audit(self):
        from backend.app.storage.audit import audit_roots,deleted_open
        import tempfile
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root=Path(folder)
            a=root/"app"/"cache";b=root/"temporary"/"uploads"
            a.mkdir(parents=True);b.mkdir(parents=True)
            regular=a/"regular";regular.write_bytes(b"x"*8192)
            os.link(regular,b/"hardlink")
            sparse=b/"sparse"
            with sparse.open("wb") as s:s.truncate(8*MIB)
            (b/"symlink").symlink_to("/etc")
            before=audit_roots([(str(root),"storage")])
            group=before["devices"][0]["categories"]
            self.assertEqual(group["shared_project"]["allocated"],regular.stat().st_blocks*512)
            self.assertGreater(group["uploads"]["logical"],group["uploads"]["allocated"])
            self.assertEqual(before["cross_category_inodes"],1)
            self.assertEqual(before["symlinks"],1)
            # Independent stat traversal of every inode incl. directories.
            seen=set();total=0
            for p in [root,*root.rglob("*")]:
                st=p.lstat();key=(st.st_dev,st.st_ino)
                if key not in seen:seen.add(key);total+=st.st_blocks*512
            self.assertEqual(sum(v["allocated"] for v in group.values()),total)
            external=Path(ROOT)/"external-link-audit"
            os.link(regular,external)
            try:
                audit=audit_roots([(str(root),"storage")])
                self.assertEqual(audit["external_hardlinks"],1)
                self.assertEqual(audit["devices"][0]["categories"]["external_hardlinks"]["allocated"],regular.stat().st_blocks*512)
            finally:external.unlink()
            path=b/"open-deleted"
            fd=os.open(path,os.O_CREAT|os.O_RDWR,0o600)
            try:
                os.write(fd,b"z"*4096);os.fsync(fd);s=os.fstat(fd);path.unlink()
                result=deleted_open()
                self.assertGreaterEqual(result["devices"][s.st_dev]["allocated"],s.st_blocks*512)
            finally:os.close(fd)
        print("STORAGE_PHYSICAL_HARDLINK_SPARSE_DELETED_OPEN_OK")


    def test_real_inotify_overflow_requires_rescan(self):
        from backend.app.storage.watcher import Watch
        import tempfile
        count=int(Path("/proc/sys/fs/inotify/max_queued_events").read_text())
        self.assertLessEqual(count,262144,"CI kernel queue too large for bounded overflow fixture")
        with tempfile.TemporaryDirectory(dir=ROOT) as folder,Watch() as w:
            w.add(folder)
            p=Path(folder)/"event"
            # No reader until the real kernel queue overflows. Alternating
            # create/close/delete events cannot coalesce into one event.
            for _ in range(count//2+100):
                p.touch();p.unlink()
            result=w.drain(limit=1024)
            self.assertGreater(result["overflow"],0)
            self.assertTrue(result["rebuild"])
        print("STORAGE_REAL_INOTIFY_OVERFLOW_OK")


    def test_nested_bind_mount_excluded_even_same_device(self):
        from backend.app.storage.audit import audit_roots
        import tempfile,subprocess
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root=Path(folder);source=root/"outside";source.mkdir()
            (source/"payload").write_bytes(b"x"*8192)
            target=root/"inside";target.mkdir();mount=target/"nested";mount.mkdir()
            subprocess.run(["sudo","mount","--bind",str(source),str(mount)],check=True)
            try:
                result=audit_roots([(str(target),"storage")])
                self.assertEqual(result["excluded_mounts"],1)
                self.assertIsNone(result["devices"][0]["project_allocated"])
                self.assertEqual(result["devices"][0]["categories"]["structure"]["allocated"],target.stat().st_blocks*512)
            finally:subprocess.run(["sudo","umount",str(mount)],check=True)
        print("STORAGE_NESTED_BIND_EXCLUSION_OK")
