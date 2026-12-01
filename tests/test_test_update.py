"""Test-channel admission only; stable release tests remain unchanged."""
import unittest
from scripts.test_update import test_offer,REQUIRED
from infrastructure.host.release_source import sha
OLD="a"*40
TARGET="b"*40
MAIN="c"*40
class TestChannelTests(unittest.TestCase):
    def api(self,path):
        if path=="/commits/main":return {"sha":MAIN}
        if path.startswith("/compare/"):
            return {"status":"ahead","merge_base_commit":{"sha":path.split("/")[2].split("...")[0]}}
        return {"workflow_runs":[{"head_sha":TARGET,"head_branch":"main","event":"push","status":"completed","conclusion":"success"}]}
    def test_exact_main_descendant_and_all_required(self):
        called=[]
        def api(path):called.append(path);return self.api(path)
        v=test_offer(OLD,TARGET,api,sha)
        self.assertEqual(v["channel"],"test")
        self.assertIsNone(v["published_at"])
        self.assertEqual(v["sha"],TARGET)
        self.assertEqual(sum(p.startswith("/actions/") for p in called),len(REQUIRED))
    def test_missing_failed_pending_wrong_commit_or_branch(self):
        for workflow in REQUIRED:
            for changed in (None,{"conclusion":"failure"},{"status":"in_progress"},{"head_sha":MAIN},{"head_branch":"other"},{"event":"pull_request"}):
                def api(path):
                    v=self.api(path)
                    if "/workflows/"+workflow+"/" in path:
                        if changed is None:return {"workflow_runs":[]}
                        v["workflow_runs"][0].update(changed)
                    return v
                with self.subTest(workflow=workflow,changed=changed),self.assertRaises(RuntimeError):
                    test_offer(OLD,TARGET,api,sha)
    def test_reject_downgrade_and_divergence(self):
        for pair in (TARGET+"..."+MAIN,OLD+"..."+TARGET):
            def api(path):
                return {"status":"diverged","merge_base_commit":{"sha":"d"*40}} if path.endswith(pair) else self.api(path)
            with self.assertRaises(RuntimeError):test_offer(OLD,TARGET,api,sha)
        with self.assertRaises(ValueError):test_offer(OLD,"main",self.api,sha)
        with self.assertRaises(RuntimeError):test_offer(TARGET,TARGET,self.api,sha)
