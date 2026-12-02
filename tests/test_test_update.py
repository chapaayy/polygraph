"""Test-channel admission only; stable release tests remain unchanged."""
import unittest
from scripts.test_update import test_offer,REQUIRED
from infrastructure.host.release_source import sha
OLD="a"*40
TARGET="b"*40
MAIN="c"*40
class TestChannelTests(unittest.TestCase):
    def records(self):
        return [{"id":100+i,"workflow_id":200+i,"run_attempt":1,"path":".github/workflows/"+workflow,
                 "head_sha":TARGET,"head_branch":"main","event":"push","status":"completed","conclusion":"success",
                 "repository":{"full_name":"chapaayy/polygraph"}} for i,workflow in enumerate(REQUIRED)]
    def api(self,path,records=None):
        if path=="/commits/main":return {"sha":MAIN}
        if path.startswith("/compare/"):
            return {"status":"ahead","merge_base_commit":{"sha":path.split("/")[2].split("...")[0]}}
        rows=self.records() if records is None else records
        if path=="/actions/runs?per_page=30":return {"workflow_runs":rows}
        if path.startswith("/actions/runs/"):
            return next((r.copy() for r in rows if r["id"]==int(path.rsplit("/",1)[1])),{})
        raise AssertionError(path)
    def test_exact_main_descendant_and_all_required(self):
        called=[]
        def api(path):called.append(path);return self.api(path)
        v=test_offer(OLD,TARGET,api,sha)
        self.assertEqual(v["channel"],"test")
        self.assertIsNone(v["published_at"])
        self.assertEqual(v["sha"],TARGET)
        self.assertEqual(sum(p.startswith("/actions/runs/") for p in called),len(REQUIRED))
        self.assertEqual(called.count("/actions/runs?per_page=30"),1)
    def test_missing_failed_pending_wrong_commit_or_branch(self):
        for workflow in REQUIRED:
            for changed in (None,{"conclusion":"failure"},{"status":"in_progress"},{"head_sha":MAIN},{"head_branch":"other"},{"event":"pull_request"},{"path":".github/workflows/unrelated.yml"},{"repository":{"full_name":"other/repo"}}):
                rows=self.records()
                record=next(r for r in rows if r["path"]==".github/workflows/"+workflow)
                if changed is None:rows.remove(record)
                else:record.update(changed)
                with self.subTest(workflow=workflow,changed=changed),self.assertRaises(RuntimeError):
                    test_offer(OLD,TARGET,lambda path:self.api(path,rows),sha)
    def test_newest_failure_not_masked_by_older_success(self):
        rows=self.records()
        rows.append({**rows[0],"id":999,"conclusion":"failure"})
        with self.assertRaises(RuntimeError):test_offer(OLD,TARGET,lambda path:self.api(path,rows),sha)
    def test_direct_run_rechecked_for_rerun_and_identity(self):
        for changes in ({"run_attempt":2,"status":"in_progress"},{"run_attempt":0},{"id":999},{"workflow_id":999},{"head_sha":MAIN},{"path":".github/workflows/other.yml"}):
            def api(path):
                v=self.api(path)
                if path=="/actions/runs/100":v.update(changes)
                return v
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):test_offer(OLD,TARGET,api,sha)
    def test_bounded_pagination(self):
        rows=self.records()
        foreign=[{**rows[0],"id":1000+i,"head_sha":MAIN} for i in range(30)]
        def api(path):
            if path=="/actions/runs?per_page=30":return {"workflow_runs":foreign}
            if path=="/actions/runs?per_page=30&page=2":return {"workflow_runs":rows}
            return self.api(path)
        self.assertEqual(test_offer(OLD,TARGET,api,sha)["sha"],TARGET)
        calls=[]
        def absent(path):
            if path.startswith("/actions/runs?"):calls.append(path);return {"workflow_runs":foreign}
            return self.api(path)
        with self.assertRaises(RuntimeError):test_offer(OLD,TARGET,absent,sha)
        self.assertEqual(len(calls),5)
    def test_reject_downgrade_and_divergence(self):
        for pair in (TARGET+"..."+MAIN,OLD+"..."+TARGET):
            def api(path):
                return {"status":"diverged","merge_base_commit":{"sha":"d"*40}} if path.endswith(pair) else self.api(path)
            with self.assertRaises(RuntimeError):test_offer(OLD,TARGET,api,sha)
        with self.assertRaises(ValueError):test_offer(OLD,"main",self.api,sha)
        with self.assertRaises(RuntimeError):test_offer(TARGET,TARGET,self.api,sha)
