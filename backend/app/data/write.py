"""One bounded database-write adapter, using the existing storage lock domain."""
from contextlib import contextmanager
import time
from ..storage.catalog import MIB

MAX_SECONDS=25

def budget(payload_bytes,rows):
    # Conservative initial estimate for heap/TOAST, indexes, membership,
    # full-page WAL and aborted tuple overhead. Not a physical hard quota.
    if not 0<=payload_bytes<=8*MIB or not 0<=rows<=10_000:
        raise ValueError("database batch limit")
    return 32*MIB+8*payload_bytes+8192*rows

@contextmanager
def admitted(manager,payload_bytes,rows):
    # All managed filesystem categories and PGDATA share the validated root FS.
    # Root flock excludes backup/updater; existing PG advisory xact lock
    # excludes competing managed writers through COMMIT/rollback.
    with manager.paths.open() as root:
        connection=None
        try:
            with manager.transaction() as conn:
                connection=conn
                manager._capacity(conn,root,extra=budget(payload_bytes,rows),inodes=128)
                deadline=time.monotonic()+MAX_SECONDS
                def checkpoint():
                    if time.monotonic()>deadline:
                        raise TimeoutError("database batch deadline")
                    manager._capacity(conn,root)
                yield conn,checkpoint
                checkpoint()
        finally:
            # psycopg 3.2 can leave a connection open if a deferred constraint
            # rejects COMMIT in Connection.__exit__. Always release it here,
            # before the root flock is released, even on commit failure.
            if connection is not None and not connection.closed:
                connection.close()
