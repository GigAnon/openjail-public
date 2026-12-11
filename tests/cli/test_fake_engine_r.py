"""Tests of the fake engine's own changes for the REVIEW gap pass (tests/cli/fake/docker): the Podman state file, the
seccomp path Podman reports, and the refusal of a missing archive. Run as a plain unittest (no openjail involved)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FAKE = Path(__file__).resolve().parent / "fake"
DOCKER = FAKE / "docker"
PODMAN = FAKE / "podman"  # a symlink to the same file: the program name is what selects Podman


def run(prog, args, env_extra, tmp):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp)}
    env.update(env_extra)
    return subprocess.run([sys.executable, str(prog), *args], capture_output=True, text=True, env=env)


class TestPodmanStateFile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.docker_state = self.tmp / "docker.json"
        self.podman_state = self.tmp / "podman.json"
        self.docker_state.write_text(json.dumps({"containers": [{"name": "d1", "id": "a" * 12, "image": "i",
                                                                  "labels": {}, "running": True, "created": "2026-01-01T00:00:00Z"}]}))
        self.podman_state.write_text(json.dumps({"containers": [{"name": "p1", "id": "b" * 12, "image": "i",
                                                                  "labels": {}, "running": True, "created": "2026-01-01T00:00:00Z"}]}))
        self.env = {"FAKE_ENGINE_STATE": str(self.docker_state), "FAKE_ENGINE_STATE_PODMAN": str(self.podman_state),
                    "FAKE_ENGINE_LOG": str(self.tmp / "log")}

    def tearDown(self):
        self._tmp.cleanup()

    def names(self, prog):
        r = run(prog, ["ps", "--format", "{{.Names}}"], self.env, self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split()

    def test_podman_sees_only_its_own_containers(self):
        self.assertEqual(self.names(PODMAN), ["p1"])

    def test_docker_sees_only_its_own_containers(self):
        self.assertEqual(self.names(DOCKER), ["d1"])

    def test_without_the_podman_variable_podman_shares_the_docker_state(self):
        env = {k: v for k, v in self.env.items() if k != "FAKE_ENGINE_STATE_PODMAN"}
        r = run(PODMAN, ["ps", "--format", "{{.Names}}"], env, self.tmp)
        self.assertEqual(r.stdout.split(), ["d1"])


class TestSeccompPath(unittest.TestCase):
    def test_podman_info_reports_the_configured_profile_path(self):
        with tempfile.TemporaryDirectory() as d:
            r = run(PODMAN, ["info", "--format", "{{json .}}"],
                    {"FAKE_ENGINE_SECCOMP": "/x/seccomp.json"}, Path(d))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["host"]["security"]["seccompProfilePath"], "/x/seccomp.json")

    def test_podman_info_default_path_without_the_variable(self):
        with tempfile.TemporaryDirectory() as d:
            r = run(PODMAN, ["info", "--format", "{{json .}}"], {}, Path(d))
            self.assertEqual(json.loads(r.stdout)["host"]["security"]["seccompProfilePath"],
                             "/usr/share/containers/seccomp.json")


class TestMissingArchive(unittest.TestCase):
    def test_load_of_a_missing_file_is_the_engine_refusal_not_a_python_traceback(self):
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "nope.json"
            r = run(DOCKER, ["load", "-i", str(missing)], {}, Path(d))
            self.assertEqual(r.returncode, 1)
            self.assertEqual(r.stderr, f"Error response from daemon: open {missing}: no such file or directory\n")
            self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
