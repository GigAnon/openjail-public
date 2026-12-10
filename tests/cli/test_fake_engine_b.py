"""Tests of the fake engine's scenario extensions used by test_scen_b.py: HostConfig in inspect, FAKE_ENGINE_ROOTLESS,
and a `stdout` key on fail rules."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FAKE = Path(__file__).resolve().parent / "fake" / "docker"


def container(name, **kw):
    """A complete container record as the fake keeps it in its state file."""
    return {"name": name, "id": "ab" * 32, "image": "x:latest", "labels": {}, "running": True, "ports": {},
            "env": [], "mounts": [], "created": "2026-01-01T00:00:00Z", **kw}


class FakeExtensionCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name) / "state.json"
        self.env = {"PATH": os.environ.get("PATH", ""), "FAKE_ENGINE_STATE": str(self.state)}

    def tearDown(self):
        self._tmp.cleanup()

    def engine(self, *args, env=None):
        return subprocess.run([sys.executable, str(FAKE), *args], capture_output=True, text=True,
                              env={**self.env, **(env or {})})

    def set_state(self, obj):
        self.state.write_text(json.dumps(obj))


class TestHostConfigInInspect(FakeExtensionCase):
    def test_host_config_from_state_is_returned_by_inspect(self):
        self.set_state({"containers": [container("c1", host_config={"Privileged": True, "ReadonlyRootfs": False})]})
        r = self.engine("inspect", "c1")
        self.assertEqual(r.returncode, 0, r.stderr)
        hc = json.loads(r.stdout)[0]["HostConfig"]
        self.assertEqual(hc, {"Privileged": True, "ReadonlyRootfs": False})

    def test_container_without_host_config_has_an_empty_one(self):
        self.set_state({"containers": [container("c1")]})
        r = self.engine("inspect", "c1")
        self.assertEqual(json.loads(r.stdout)[0]["HostConfig"], {})


class TestRootlessSwitch(FakeExtensionCase):
    def test_unset_reports_no_rootless_security_option(self):
        r = self.engine("info", "-f", "{{json .SecurityOptions}}")
        self.assertNotIn("name=rootless", r.stdout)

    def test_env_one_adds_the_rootless_option(self):
        r = self.engine("info", "-f", "{{json .SecurityOptions}}", env={"FAKE_ENGINE_ROOTLESS": "1"})
        self.assertIn("name=rootless", r.stdout)

    def test_podman_info_reports_rootless_unless_env_is_zero(self):
        podman = Path(self._tmp.name) / "podman"
        podman.symlink_to(FAKE)
        r = subprocess.run([str(podman), "info", "-f", "{{.Host.Security.Rootless}}"], capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.stdout.strip(), "true")
        r = subprocess.run([str(podman), "info", "-f", "{{.Host.Security.Rootless}}"], capture_output=True, text=True,
                           env={**self.env, "FAKE_ENGINE_ROOTLESS": "0"})
        self.assertEqual(r.stdout.strip(), "false")


class TestFailRuleStdout(FakeExtensionCase):
    def test_fail_rule_can_print_stdout_with_its_exit_code(self):
        self.set_state({"fail": [{"match": "^docker ps ", "stdout": "garbage\n", "rc": 0}]})
        r = self.engine("ps", "-q")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "garbage\n")

    def test_fail_rule_stderr_and_rc_still_work(self):
        self.set_state({"fail": [{"match": "^docker ps ", "stderr": "down\n", "rc": 1}]})
        r = self.engine("ps", "-q")
        self.assertEqual((r.returncode, r.stderr, r.stdout), (1, "down\n", ""))


if __name__ == "__main__":
    unittest.main()
