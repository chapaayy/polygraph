"""Static fail-closed checks for reproducible production inputs."""
from pathlib import Path
import json,re,unittest

ROOT=Path(__file__).resolve().parents[1]
class DependencyPins(unittest.TestCase):
    def test_base_images_and_postgres_digest(self):
        for p in ("backend/Dockerfile","infrastructure/caddy/Dockerfile"):
            for line in (ROOT/p).read_text().splitlines():
                if line.startswith("FROM "):
                    self.assertRegex(line,r"^FROM [^ ]+@sha256:[a-f0-9]{64}(?: AS \w+)?$")
        self.assertRegex((ROOT/"compose.yaml").read_text(),r"image: postgres:16\.9-bookworm@sha256:[a-f0-9]{64}")
    def test_python_versions_and_hashes(self):
        source=(ROOT/"backend/requirements.txt").read_text().replace("\\\n","")
        lines=[l for l in source.splitlines() if l.strip() and not l.startswith("#")]
        self.assertGreaterEqual(len(lines),19)
        for line in lines:
            self.assertRegex(line,r"^[A-Za-z0-9_-]+(?:\[binary\])?==[0-9.]+(?:\s+--hash=sha256:[a-f0-9]{64})+$")
        self.assertIn("--require-hashes --only-binary=:all:",(ROOT/"backend/Dockerfile").read_text())
    def test_npm_lock(self):
        package=json.loads((ROOT/"frontend/package.json").read_text())
        lock=json.loads((ROOT/"frontend/package-lock.json").read_text())
        for key in ("dependencies","devDependencies"):
            self.assertEqual(package[key],lock["packages"][""][key])
        for path,entry in lock["packages"].items():
            if path:
                self.assertTrue(entry["resolved"].startswith("https://registry.npmjs.org/"))
                self.assertRegex(entry["integrity"],r"^sha(?:512|1)-[A-Za-z0-9+/=]+$")
        self.assertIn("RUN npm ci ",(ROOT/"infrastructure/caddy/Dockerfile").read_text())
