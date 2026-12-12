"""Review findings 3, 8 and 9 (code part): uninstall under Podman and across both engines, `--version` and the build
identity, the offline bundle (README, pi/ in --with-project, the secrets warning)."""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_smoke import FAKE_DIR, GOOD_LABELS, IMG, REPO, SmokeCase  # noqa: E402

SCRIPT = REPO / "openjail"
PODMAN_BASE = "localhost/openjail/opencode:latest"
PODMAN_PROJ = "localhost/openjail-proj-1234abcd:t1"
LLM = "localhost/openjail/llm:rocm"


class EngineCase(SmokeCase):
    """SmokeCase with docker and podman (both the fake) on PATH, each with its own state file."""

    def setUp(self):
        super().setUp()
        base = Path(self._tmp.name)
        bindir = base / "both-bin"
        bindir.mkdir()
        for n in ("docker", "podman"):
            (bindir / n).symlink_to(FAKE_DIR / "docker")
        (bindir / "python3").symlink_to(sys.executable)
        self.pstate = base / "podman-state.json"
        self.pstate.write_text(json.dumps({"images": {
            PODMAN_BASE: {"labels": GOOD_LABELS, "id": "sha256:" + "a" * 64},
            PODMAN_PROJ: {"labels": {}, "id": "sha256:" + "b" * 64},
            LLM: {"labels": {"openjail.llm": "1"}, "id": "sha256:" + "c" * 64},
            "localhost/other/thing:1": {"labels": {}, "id": "sha256:" + "d" * 64}}}))
        self.env.update(PATH=str(bindir), FAKE_ENGINE_STATE_PODMAN=str(self.pstate))
        self.use("podman")

    def use(self, engine):
        self.env["OPENJAIL_ENGINE"] = engine

    def only_podman(self):
        """No docker on PATH: the other engine does not exist."""
        (Path(self.env["PATH"].split(os.pathsep)[0]) / "docker").unlink()

    def images(self, state):
        return sorted(json.loads(Path(state).read_text()).get("images", {}))


class TestUninstallPodman(EngineCase):
    def setUp(self):
        super().setUp()
        self.only_podman()

    def test_localhost_images_of_all_three_kinds_are_listed(self):
        r = self.oj("--dry-run", "uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("images (3):", r.stdout)
        for ref in (PODMAN_BASE, PODMAN_PROJ, LLM):
            self.assertIn(ref, r.stdout)
        self.assertNotIn("other/thing", r.stdout)

    def test_yes_removes_them_by_the_listed_reference(self):
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.images(self.pstate), ["localhost/other/thing:1"])
        self.assertIn(f"removed image {PODMAN_BASE}", r.stdout)
        self.assertIn(f"removed image {PODMAN_PROJ}", r.stdout)

    def test_docker_io_names_of_loaded_images_are_found(self):
        self.pstate.write_text(json.dumps({"images": {
            "docker.io/openjail/opencode:latest": {"labels": {}, "id": "sha256:" + "a" * 64}}}))
        r = self.oj("--dry-run", "uninstall")
        self.assertIn("images (1):", r.stdout)
        self.assertIn("docker.io/openjail/opencode:latest", r.stdout)

    def test_none_rows_and_odd_rows_do_not_crash(self):
        self.pstate.write_text(json.dumps({
            "images": {"<none>:<none>": {"labels": {"openjail.llm": "1"}, "id": "sha256:" + "e" * 64}},
            "exec": []}))
        self.add_junk_rows()
        r = self.oj("--dry-run", "uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("images (1):", r.stdout)

    def add_junk_rows(self):
        """A podman whose `image ls` also prints a row without tabs and one with two fields."""
        bindir = Path(self.env["PATH"].split(os.pathsep)[0])
        (bindir / "podman").unlink()
        (bindir / "podman").write_text(
            "#!/bin/sh\n"
            'if [ "$1 $2" = "image ls" ]; then printf \'junk row\\nonly\\ttwo\\n\'; fi\n'
            'exec ' + str(FAKE_DIR / "docker") + ' "$@"\n')
        (bindir / "podman").chmod(0o755)


class TestUninstallBothEngines(EngineCase):
    def setUp(self):
        super().setUp()
        st = json.loads(self.state.read_text())
        st["volumes"] = {"openjail-llm-config": {"labels": {"openjail": "1"}}}
        self.state.write_text(json.dumps(st))

    def test_each_engine_is_listed_under_its_heading_and_both_are_cleaned(self):
        r = self.oj("--dry-run", "uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("\npodman:\ncontainers", r.stdout)
        self.assertIn("\ndocker:\ncontainers", r.stdout)
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.images(self.state), [])
        self.assertEqual(self.images(self.pstate), ["localhost/other/thing:1"])
        self.assertEqual(json.loads(self.state.read_text()).get("volumes"), {})
        self.assertIn("removed volume openjail-llm-config", r.stdout)
        self.assertIn(f"removed image {IMG}", r.stdout)
        self.assertIn(f"removed image {PODMAN_BASE}", r.stdout)

    def test_docker_as_main_engine_cleans_podman_too(self):
        self.use("docker")
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.images(self.state), [])
        self.assertEqual(self.images(self.pstate), ["localhost/other/thing:1"])

    def test_other_engine_failing_is_reported_and_not_fatal(self):
        st = json.loads(self.state.read_text())
        st["fail"] = [{"match": "^docker ps ", "stderr": "permission denied on the docker socket\n", "rc": 1}]
        self.state.write_text(json.dumps(st))
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        left = r.stdout.split("left in place")[1]
        self.assertIn("docker's containers, images and volumes: it could not be queried "
                      "(permission denied on the docker socket)", left)
        self.assertEqual(self.images(self.pstate), ["localhost/other/thing:1"])
        self.assertEqual(self.images(self.state), [IMG])  # untouched: not queried

    def test_a_failed_removal_on_the_other_engine_exits_1(self):
        st = json.loads(self.state.read_text())
        st["fail"] = [{"match": "^docker rmi ", "stderr": "image in use\n", "rc": 1}]
        self.state.write_text(json.dumps(st))
        r = self.oj("uninstall", "--yes", "--keep-data")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"FAILED image {IMG}: image in use", r.stdout)
        self.assertIn("1 failure(s) above", r.stdout)

    def test_dry_run_removes_nothing(self):
        r = self.oj("--dry-run", "uninstall", "--yes")
        self.assertIn("(dry run: nothing removed)", r.stdout)
        self.assertEqual(len(self.images(self.pstate)), 4)
        self.assertEqual(self.images(self.state), [IMG])


if __name__ == "__main__":
    unittest.main()
