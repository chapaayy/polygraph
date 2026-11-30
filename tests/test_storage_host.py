import os
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace

from backend.app.storage.host import filesystem, measure_tree, evaluate_admission, GIB


class HostStorageTests(unittest.TestCase):
    def test_real_filesystem(self):
        with tempfile.TemporaryDirectory() as root:
            fs = filesystem(root)
            v = os.statvfs(root)
            self.assertEqual(fs.total, v.f_blocks*v.f_frsize)
            self.assertEqual(fs.used+fs.free, fs.total)
            self.assertEqual(fs.available+fs.reserved_blocks_bytes, fs.free)
            self.assertGreater(fs.mount_id, 0)
            self.assertTrue(fs.fs_type)
            self.assertGreater(fs.inode_total, 0)

    def test_actual_allocated_hardlink_sparse_symlink(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
            p = Path(root)
            (p/'folder').mkdir()
            (p/'data').write_bytes(b'x'*8192)
            os.link(p/'data', p/'folder'/'hardlink')
            with open(p/'sparse', 'wb') as f:
                f.truncate(8*1024*1024)
            (Path(outside)/'not-counted').write_bytes(b'x'*8192)
            (p/'link').symlink_to(outside, target_is_directory=True)
            known = [p, p/'folder', p/'data', p/'sparse', p/'link']
            stats = [x.lstat() for x in known]
            measured = measure_tree(root)
            self.assertEqual(measured.allocated, sum(x.st_blocks*512 for x in stats))
            self.assertEqual(measured.logical, sum(x.st_size for x in stats))
            self.assertEqual(measured.unique_inodes, 5)
            self.assertEqual(measured.entries, 6)
            self.assertEqual(measured.symlinks, 1)
            self.assertEqual(measured.consistency, 'unverified')

    def test_symlink_root_and_noncanonical_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            (p/'link').symlink_to('/tmp', target_is_directory=True)
            with self.assertRaises(OSError):
                measure_tree(str(p/'link'))
            with self.assertRaises(ValueError):
                filesystem(root+'/../tmp')

    def test_scan_bounds_fail_not_partial_success(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root)/'a').mkdir()
            with self.assertRaises(RuntimeError):
                measure_tree(root, max_entries=1)
            with self.assertRaises(RuntimeError):
                measure_tree(root, max_depth=0)

    def test_real_snapshot_denies_excess_growth(self):
        with tempfile.TemporaryDirectory() as root:
            fs = filesystem(root)
            r = evaluate_admission(fs, requested_bytes=fs.available+1, requested_inodes=0,
                                   outstanding_bytes=0, outstanding_inodes=0)
            self.assertFalse(r.allowed)
            self.assertTrue(r.warning)
            self.assertLess(r.bytes_after_reserve, 0)

    def test_arithmetic_boundary_and_inode_denial(self):
        with tempfile.TemporaryDirectory() as root:
            # Synthetic arithmetic on a real snapshot shape, not an ENOSPC test.
            fs = replace(filesystem(root), total=100*GIB, available=20*GIB,
                         inode_total=10000, inode_available=3000)
            kwargs = dict(requested_bytes=5*GIB, requested_inodes=1000,
                          outstanding_bytes=5*GIB, outstanding_inodes=1000,
                          reserve_bytes=10*GIB, reserve_inodes=1000)
            r = evaluate_admission(fs, **kwargs)
            self.assertTrue(r.allowed)
            self.assertEqual((r.bytes_after_reserve, r.inodes_after_reserve), (0, 0))
            self.assertFalse(evaluate_admission(fs, **(kwargs | {'requested_inodes':1001})).allowed)
            self.assertFalse(evaluate_admission(fs, **(kwargs | {'requested_bytes':5*GIB+1})).allowed)
            with self.assertRaises(ValueError):
                evaluate_admission(fs, **(kwargs | {'requested_bytes':-1}))


if __name__ == '__main__':
    unittest.main()
