"""Release-selection unit tests: fake API responses, not GitHub runtime acceptance."""
import unittest
import socket,ssl
from unittest.mock import patch
from urllib.error import HTTPError,URLError

from infrastructure.host import release_source as source

OLD="a"*40
TARGET="b"*40
MAIN="c"*40
TAG="v1.0.0"
RELEASE={"draft":False,"prerelease":False,"tag_name":TAG,
         "target_commitish":TARGET,"published_at":"2026-11-30T12:00:00Z"}
CI_PATH="/actions/workflows/ci.yml/runs?head_sha="+TARGET+"&status=success&per_page=5"
TAG_PATH="/git/ref/tags/"+TAG
GATE_PATH="/actions/workflows/production-release.yml/runs?head_sha="+TARGET+"&branch=main&per_page=10"

def responses():
    return {
        "/releases/latest":dict(RELEASE),
        TAG_PATH:{"ref":"refs/tags/"+TAG,"object":{"type":"commit","sha":TARGET}},
        "/commits/main":{"sha":MAIN},
        "/compare/"+TARGET+"..."+MAIN:{"status":"ahead","merge_base_commit":{"sha":TARGET}},
        "/compare/"+OLD+"..."+TARGET:{"status":"ahead","merge_base_commit":{"sha":OLD}},
        GATE_PATH:{"workflow_runs":[{"head_sha":TARGET,"head_branch":"main","event":"workflow_dispatch","status":"completed","conclusion":"success"}]},
        CI_PATH:{"workflow_runs":[{"head_sha":TARGET,"head_branch":"main",
                                  "status":"completed","conclusion":"success"}]},
    }

class ReleaseSelectionTests(unittest.TestCase):
    def call(self,api,current=OLD):
        with patch.object(source,"github",side_effect=lambda path:api[path]):
            return source.available(current)

    def test_network_errors_are_safe_and_bounded(self):
        for cause,code,attempts in (
            (socket.gaierror(socket.EAI_AGAIN,"example"),"github_dns",3),
            (ssl.SSLCertVerificationError("example"),"github_tls_certificate",1),
            (TimeoutError("example"),"github_timeout",3),
        ):
            with self.subTest(code=code),patch.object(source.urllib.request,"urlopen",side_effect=URLError(cause)) as call,patch.object(source.time,"sleep"):
                with self.assertRaises(source.GitHubNetworkError) as caught:source.github("/releases/latest")
                self.assertEqual(str(caught.exception),code)
                self.assertEqual(call.call_count,attempts)
                self.assertTrue(all(0<x.kwargs["timeout"]<=20 for x in call.call_args_list))

    def test_actual_http_404_is_preserved(self):
        with patch.object(source.urllib.request,"urlopen",side_effect=HTTPError("https://api.github.com",404,"missing",{},None)) as call:
            self.assertEqual(source.available(OLD)["reason"],"no_release")
            call.assert_called_once()

    def test_selects_published_commit_not_main(self):
        offer=self.call(responses())
        self.assertEqual(offer["sha"],TARGET)
        self.assertTrue(offer["update"])

    def test_no_release_never_falls_back_to_main(self):
        with patch.object(source,"github",side_effect=HTTPError("https://api.github.com",404,"missing",{},None)) as github:
            result=source.available(OLD)
        self.assertEqual(result["sha"],OLD)
        self.assertFalse(result["update"])
        self.assertEqual(result["reason"],"no_release")
        github.assert_called_once_with("/releases/latest")

    def test_network_failure_is_not_no_release(self):
        with patch.object(source,"github",side_effect=HTTPError("https://api.github.com",503,"unavailable",{},None)):
            with self.assertRaises(HTTPError):source.available(OLD)

    def test_draft_prerelease_and_floating_commit_rejected(self):
        for changed in ({"draft":True},{"prerelease":True},{"target_commitish":"main"},{"tag_name":"v1.0.0-rc.1"}):
            with self.subTest(changed=changed):
                api=responses()
                api["/releases/latest"].update(changed)
                with self.assertRaises((ValueError,RuntimeError)):self.call(api)

    def test_moved_tag_and_foreign_history_rejected(self):
        api=responses()
        api[TAG_PATH]["object"]["sha"]=MAIN
        with self.assertRaises(RuntimeError):self.call(api)
        api=responses()
        api["/compare/"+TARGET+"..."+MAIN]["merge_base_commit"]["sha"]=OLD
        with self.assertRaises(RuntimeError):self.call(api)

    def test_annotated_tag(self):
        api=responses()
        annotation="d"*40
        api[TAG_PATH]["object"]={"type":"tag","sha":annotation}
        api["/git/tags/"+annotation]={"object":{"type":"commit","sha":TARGET}}
        self.assertTrue(self.call(api)["update"])

    def test_wrong_commit_branch_or_unsuccessful_ci_rejected(self):
        for changed in ({"head_sha":MAIN},{"head_branch":"other"},
                        {"conclusion":"failure"},{"status":"in_progress"}):
            with self.subTest(changed=changed):
                api=responses()
                api[CI_PATH]["workflow_runs"][0].update(changed)
                with self.assertRaises(RuntimeError):self.call(api)

    def test_no_downgrade_and_diverged_installation_rejected(self):
        api=responses()
        api["/compare/"+OLD+"..."+TARGET]={"status":"behind","merge_base_commit":{"sha":TARGET}}
        self.assertEqual(self.call(api)["reason"],"installed_ahead")
        self.assertFalse(self.call(api)["update"])
        api["/compare/"+OLD+"..."+TARGET]={"status":"diverged","merge_base_commit":{"sha":"e"*40}}
        with self.assertRaises(RuntimeError):self.call(api)

    def test_fast_ci_alone_never_approves_release(self):
        for changed in ({"head_sha":MAIN},{"head_branch":"other"},
                        {"conclusion":"failure"},{"status":"in_progress"},{"event":"push"}):
            with self.subTest(changed=changed):
                api=responses()
                api[GATE_PATH]["workflow_runs"][0].update(changed)
                with self.assertRaises(RuntimeError):self.call(api)
        api=responses()
        api[GATE_PATH]["workflow_runs"]=[]
        with self.assertRaises(RuntimeError):self.call(api)

    def test_current_approved_release(self):
        self.assertFalse(self.call(responses(),TARGET)["update"])

if __name__=="__main__":
    unittest.main()
