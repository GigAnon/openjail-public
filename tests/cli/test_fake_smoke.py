"""Smoke tests: the real openjail CLI against the fake engine (tests/cli/fake), in an isolated HOME."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAKE_DIR = REPO / "tests" / "cli" / "fake"
IMG = "openjail/opencode:latest"
GOOD_LABELS = {"openjail.claude": "1", "openjail.pi": "1", "openjail.pi.packages": "",
               "org.opencontainers.image.version": "1.0.0"}


class SmokeCase(unittest.TestCase):
    labels = GOOD_LABELS

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.home = base / "home"
        self.home.mkdir()
        self.jail = base / "jail"
        self.state = base / "state.json"
        self.log = base / "log"
        self.state.write_text(json.dumps({"images": {IMG: {"labels": self.labels, "id": "sha256:" + "c" * 64}}}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "OPENJAIL_", "GIT_"))}
        # PATH: the fake engine and python3 only, so no host git, ss or ip is reached (BCase narrows it further)
        smoke_bin = base / "smoke-bin"
        smoke_bin.mkdir()
        (smoke_bin / "python3").symlink_to(sys.executable)
        env.update({"HOME": str(self.home), "OPENJAIL_ENGINE": "docker", "GIT_CONFIG_NOSYSTEM": "1",
                    "PATH": f"{FAKE_DIR}{os.pathsep}{smoke_bin}",
                    "FAKE_ENGINE_STATE": str(self.state), "FAKE_ENGINE_LOG": str(self.log)})
        self.env = env
        r = subprocess.run([sys.executable, str(REPO / "openjail"), "init", str(self.jail)],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.workspace = self.jail / "workspace"

    def tearDown(self):
        self._tmp.cleanup()

    def oj(self, *args):
        return subprocess.run([sys.executable, str(REPO / "openjail"), *args], capture_output=True, text=True,
                              env=self.env, cwd=self.workspace)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def containers(self):
        return json.loads(self.state.read_text()).get("containers", []) if self.state.exists() else []


class TestServe(SmokeCase):
    def test_serve_starts_opencode_container_and_service(self):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        runs = [c for c in self.calls() if c.startswith("docker run ")]
        self.assertEqual(len(runs), 1)
        self.assertIn("--label openjail.tools=opencode,claude,pi", runs[0])  # what the image holds
        self.assertIn(f" {IMG} sleep infinity", runs[0])
        cs = self.containers()
        self.assertEqual(len(cs), 1)
        self.assertTrue(cs[0]["running"])
        self.assertTrue(cs[0]["name"].startswith("openjail-"))
        self.assertTrue(any(c.startswith("docker exec ") and c.endswith("opencode service start") for c in self.calls()))

    def test_second_serve_reports_already_running(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("already running", r.stdout)
        self.assertEqual(len(self.containers()), 1)

    def test_stop_removes_the_container(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker stop {name}", self.calls())
        self.assertEqual(self.containers(), [])  # started with --rm

    def test_missing_image_is_refused_without_a_run(self):
        self.state.write_text(json.dumps({"images": {}}))
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not found", r.stderr)
        self.assertFalse(any(c.startswith("docker run ") for c in self.calls()))

    def test_failing_run_surfaces_the_engine_error(self):
        self.state.write_text(json.dumps({"images": {IMG: {"labels": self.labels}},
                                          "fail": [{"match": "^docker run ", "stderr": "boom from daemon\n", "rc": 1}]}))
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("boom from daemon", r.stderr)
        self.assertIn("could not start", r.stderr)


class TestAgents(SmokeCase):
    def test_pi_serve_starts_the_one_container_with_the_opencode_service(self):
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        run = next(c for c in self.calls() if c.startswith("docker run "))
        self.assertIn("--label openjail.tools=opencode,claude,pi", run)
        self.assertNotIn("openjail.tool=", run)
        self.assertTrue(self.containers()[0]["name"].startswith("openjail-jail-"))
        self.assertTrue(any("opencode service start" in c for c in self.calls()))  # the image holds opencode

    def test_pi_only_image_starts_no_opencode_service(self):
        self.state.write_text(json.dumps({"images": {IMG: {"labels": {"openjail.opencode": "0", "openjail.pi": "1"}}}}))
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        self.assertFalse(any("opencode service start" in c for c in self.calls()))
        self.assertIn("--label openjail.tools=pi", next(c for c in self.calls() if c.startswith("docker run ")))

    def test_claude_serve_starts_the_same_kind_of_container(self):
        r = self.oj("--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        run = next(c for c in self.calls() if c.startswith("docker run "))
        self.assertIn("--label openjail.tools=opencode,claude,pi", run)
        self.assertTrue(self.containers()[0]["name"].startswith("openjail-jail-"))

    def test_pi_serve_refuses_an_image_without_pi(self):
        self.state.write_text(json.dumps({"images": {IMG: {"labels": {"org.opencontainers.image.version": "1"}}}}))
        r = self.oj("--pi", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has no Pi", r.stderr)


class TestReadOnly(SmokeCase):
    def test_list_shows_the_running_container(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        r = self.oj("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(name, r.stdout)

    def test_info_starts_nothing(self):
        r = self.oj("info", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["format"], "openjail-info/1")
        self.assertFalse(any(c.startswith("docker run ") for c in self.calls()))
        self.assertEqual(self.containers(), [])


if __name__ == "__main__":
    unittest.main()
