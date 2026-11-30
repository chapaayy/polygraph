"""First boot updater status must be usable without a persistent write."""
import json
import unittest
from contextlib import nullcontext
from unittest.mock import patch,MagicMock
from infrastructure.host import updater

CONFIG={"STORAGE_ROOT":"/test/storage","CONFIG_ROOT":"/test/config",
        "REQUIRE_MOUNT":"0","STORAGE_ID":"11111111-1111-4111-8111-111111111111",
        "RELEASE_ID":"a"*40}

class UpdaterIdleTests(unittest.TestCase):
    def test_idle_publication_includes_validated_identity(self):
        with patch.object(updater,"read_config",return_value=CONFIG), \
             patch.object(updater,"Paths") as paths, \
             patch.object(updater,"read_json",side_effect=FileNotFoundError), \
             patch.object(updater,"replace") as replace, \
             patch.object(updater.Path,"exists",return_value=False):
            paths.return_value.open.return_value=nullcontext()
            instance=updater.Updater("/test/config/deployment.env")
            instance.sql=MagicMock(return_value=json.dumps({"request_id":None}))
            instance.tick()
            path,state,mode=replace.call_args.args
            self.assertEqual(path,updater.OUT/updater.NAME)
            self.assertEqual(state["storage_id"],CONFIG["STORAGE_ID"])
            self.assertEqual(state["phase"],"idle")
            self.assertEqual(mode,0o644)
            replace.assert_called_once()

    def test_foreign_persistent_identity_rejected(self):
        with patch.object(updater,"read_config",return_value=CONFIG), \
             patch.object(updater,"Paths") as paths, \
             patch.object(updater,"read_json",return_value={"storage_id":"foreign","phase":"idle"}):
            paths.return_value.open.return_value=nullcontext()
            with self.assertRaises(RuntimeError):updater.Updater("/test/config/deployment.env")
