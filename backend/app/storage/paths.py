"""Descriptor-relative access. Runtime never creates missing storage roots."""
from contextlib import contextmanager
import fcntl
import os
import stat
from uuid import UUID
from .catalog import CATEGORIES, MANAGED
from .host import _open_root, _mount_id

class UnsafeStorage(RuntimeError):
    pass

class Paths:
    def __init__(self, root: str, *, identity: str, require_mount: bool = False, category_binds: bool = False):
        self.root = root
        self.identity = str(UUID(identity))
        self.require_mount = require_mount
        self.category_binds = category_binds

    @contextmanager
    def open(self, *, exclusive=False, blocking=True):
        fd = _open_root(self.root)
        try:
            if self.require_mount:
                parent = _open_root(os.path.dirname(self.root))
                try:
                    if _mount_id(parent) == _mount_id(fd):
                        raise UnsafeStorage("required storage mount missing")
                finally:
                    os.close(parent)
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(fd, mode | (0 if blocking else fcntl.LOCK_NB))
            marker = os.open(".polygraph-storage", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                s = os.fstat(marker)
                if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or _mount_id(marker) != _mount_id(fd):
                    raise UnsafeStorage("invalid storage identity marker")
                if os.read(marker, 128).decode("ascii").strip() != self.identity:
                    raise UnsafeStorage("unexpected storage identity")
            finally:
                os.close(marker)
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def category(self, root_fd, name, *, exclusive=False, blocking=True):
        if name not in MANAGED:
            raise ValueError("not a managed file category")
        fd = os.dup(root_fd)
        try:
            parts = CATEGORIES[name].path.split("/")
            for index, part in enumerate(parts):
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                os.close(fd)
                fd = child
                different = _mount_id(fd) != _mount_id(root_fd)
                final_bind = self.category_binds and index == len(parts)-1
                if different != final_bind or os.fstat(fd).st_dev != os.fstat(root_fd).st_dev:
                    raise UnsafeStorage("unexpected category mount layout")
            s = os.fstat(fd)
            if s.st_uid != os.geteuid() or s.st_mode & 0o022:
                raise UnsafeStorage("unsafe managed directory ownership or permissions")
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB))
            yield fd
        finally:
            os.close(fd)

def object_name(value):
    return str(UUID(str(value)))
