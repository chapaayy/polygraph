"""Linux read-only storage measurements and single-snapshot admission arithmetic.

Not a reservation service: a caller must serialize measurement/reservation and
supply outstanding growth for every affected filesystem. st_blocks is not proof
of exclusive allocation on shared-extent filesystems.
"""
from dataclasses import dataclass
import os
import stat
import time

GIB = 1024 ** 3


def _open_root(path: str) -> int:
    path = os.fspath(path)
    if not os.path.isabs(path) or os.path.normpath(path) != path or path.startswith('//'):
        raise ValueError('expected canonical absolute directory')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open('/', flags)
    try:
        for part in path.split('/')[1:]:
            if not part:
                continue
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _mount_id(fd: int) -> int:
    with open(f'/proc/self/fdinfo/{fd}', encoding='ascii') as info:
        for line in info:
            if line.startswith('mnt_id:'):
                return int(line.split()[1])
    raise RuntimeError('mount ID unavailable')


def _fs_type(mount_id: int) -> str:
    with open('/proc/self/mountinfo', encoding='utf-8', errors='surrogateescape') as mounts:
        for line in mounts:
            left, right = line.split(' - ', 1)
            if int(left.split()[0]) == mount_id:
                return right.split()[0]
    raise RuntimeError('mount disappeared during measurement')


@dataclass(frozen=True)
class Filesystem:
    device: int
    mount_id: int
    fs_type: str
    total: int
    used: int
    free: int
    available: int
    reserved_blocks_bytes: int
    inode_total: int
    inode_free: int
    inode_available: int
    measured_at_ns: int


def filesystem(path: str) -> Filesystem:
    fd = _open_root(path)
    try:
        s = os.fstatvfs(fd)
        device = os.fstat(fd).st_dev
        mount_id = _mount_id(fd)
        fs_type = _fs_type(mount_id)
        unit = s.f_frsize or s.f_bsize
        total, free, available = (v * unit for v in (s.f_blocks, s.f_bfree, s.f_bavail))
        if not (0 <= available <= free <= total and 0 <= s.f_favail <= s.f_ffree <= s.f_files):
            raise RuntimeError('inconsistent filesystem counters')
        return Filesystem(device, mount_id, fs_type, total, total-free, free, available,
                          free-available, s.f_files, s.f_ffree, s.f_favail, time.time_ns())
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Tree:
    allocated: int
    logical: int
    unique_inodes: int
    entries: int
    excluded_mounts: int
    symlinks: int
    measured_at_ns: int
    duration_ns: int
    # Traversal is not a transactional snapshot; never claim it is stable.
    consistency: str = 'unverified'


def measure_tree(path: str, *, max_entries: int = 100_000, max_depth: int = 64) -> Tree:
    """Measure a single root; fail rather than report partial bytes as a total.

    Directory descriptors pin objects, symlinks are counted but never followed,
    nested mount IDs (including bind mounts) are excluded. Bounds cap memory and
    recursion. A higher-level reconciler must coordinate writers and overlapping
    categories; this function deduplicates only within one traversal.
    """
    if type(max_entries) is not int or type(max_depth) is not int or max_entries < 1 or not 0 <= max_depth <= 128:
        raise ValueError('invalid scan limits')
    root = _open_root(path)
    start = time.monotonic_ns()
    seen: set[tuple[int, int]] = set()
    allocated = logical = entries = excluded = symlinks = 0
    try:
        root_mount = _mount_id(root)
        root_dev = os.fstat(root).st_dev

        def visit(fd: int, depth: int) -> None:
            nonlocal allocated, logical, entries, excluded, symlinks
            entries += 1
            if entries > max_entries or depth > max_depth:
                raise RuntimeError('scan limit exceeded; no complete measurement')
            s = os.fstat(fd)
            if s.st_dev != root_dev or _mount_id(fd) != root_mount:
                excluded += 1
                return
            key = (s.st_dev, s.st_ino)
            if key in seen:
                return
            seen.add(key)
            allocated += s.st_blocks * 512
            logical += s.st_size
            if stat.S_ISLNK(s.st_mode):
                symlinks += 1
            if not stat.S_ISDIR(s.st_mode):
                return
            directory = os.open('.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            try:
                with os.scandir(directory) as children:
                    for entry in children:
                        child = os.open(entry.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
                        try:
                            visit(child, depth + 1)
                        finally:
                            os.close(child)
            finally:
                os.close(directory)

        visit(root, 0)
        return Tree(allocated, logical, len(seen), entries, excluded, symlinks,
                    time.time_ns(), time.monotonic_ns()-start)
    finally:
        os.close(root)


@dataclass(frozen=True)
class Admission:
    allowed: bool
    bytes_after_reserve: int
    inodes_after_reserve: int
    warning: bool


def evaluate_admission(fs: Filesystem, *, requested_bytes: int, requested_inodes: int,
                       outstanding_bytes: int, outstanding_inodes: int,
                       reserve_bytes: int | None = None, reserve_inodes: int | None = None) -> Admission:
    """Pure arithmetic for a fresh snapshot; NOT an atomic admission or lease."""
    if reserve_bytes is None:
        reserve_bytes = max(5*GIB, (fs.total+9)//10)
    if reserve_inodes is None:
        reserve_inodes = max(1024, (fs.inode_total+19)//20)
    values = (requested_bytes, requested_inodes, outstanding_bytes, outstanding_inodes, reserve_bytes, reserve_inodes)
    if any(type(v) is not int or v < 0 for v in values) or not reserve_bytes or not reserve_inodes:
        raise ValueError('invalid growth or reserve')
    if fs.total <= 0 or fs.inode_total <= 0:
        raise RuntimeError('filesystem capacity or inode accounting unavailable')
    remaining = fs.available - reserve_bytes - outstanding_bytes - requested_bytes
    inodes = fs.inode_available - reserve_inodes - outstanding_inodes - requested_inodes
    allowed = remaining >= 0 and inodes >= 0
    warning = not allowed or fs.available < 2*reserve_bytes or fs.inode_available < 2*reserve_inodes
    return Admission(allowed, remaining, inodes, warning)
