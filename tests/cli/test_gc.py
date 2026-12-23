"""`openjail gc --all` and `openjail llm gc`: host-wide clean-ups over both engines, against the fake engine.

gc --all: old /tmp files of every project; project images that are not their project's newest (over both engines) or
whose project is gone; /tmp volumes of older versions. A Docker daemon is shared by its users, so projects this user
has no state for are left there unless --orphans; a rootless Podman store is the user's own.
llm gc: LLM images that no container uses, that the config does not name and that no moving tag points at.
"""
import json
import os
import re
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_bundle import EngineCase  # noqa: E402


def img(n, created=None, **labels):
    return {"labels": labels, "id": "sha256:" + f"{n:02x}" * 32, **({"created": created} if created else {})}


class GcCase(EngineCase):
    def setUp(self):
        super().setUp()
        self.data = self.home / ".local" / "share" / "openjail"
        self.live = self.project("aaaa1111", self.jail)  # a project whose directory exists
        gone = Path(self._tmp.name) / "deleted-project"
        self.project("dddd4444", gone)  # state left, directory gone

    def project(self, h, path):
        d = self.data / h
        (d / "tmp").mkdir(parents=True)
        (d / "path").write_text(f"{path}\n")
        return d

    def set_state(self, state, images, **rest):
        Path(state).write_text(json.dumps({"images": images, **rest}))

    def refs(self, state):
        return sorted(json.loads(Path(state).read_text()).get("images", {}))


class TestGcAll(GcCase):
    def setUp(self):
        super().setUp()
        self.set_state(self.pstate, {
            "localhost/openjail-proj-aaaa1111:new": img(1, "2026-12-10 10:00:00 +0000 UTC"),
            "localhost/openjail-proj-aaaa1111:old": img(2, "2026-12-01 10:00:00.123 +0000 UTC"),
            "localhost/openjail-proj-dddd4444:x": img(3),
            "localhost/openjail-proj-eeee5555:x": img(4),  # no state at all
            "localhost/openjail/opencode:latest": img(5),
            "localhost/openjail/llm:rocm": img(6, **{"openjail.llm": "1"})})
        self.set_state(self.state, {
            "openjail-proj-aaaa1111:docker-era": img(7, "2026-11-01 10:00:00 +0100 CET"),
            "openjail-proj-ffff6666:someone": img(8)},
            volumes={"openjail-tmp-aaaa1111": {"labels": {}}, "openjail-tmp-ffff6666": {"labels": {}},
                     "openjail-llm-config": {"labels": {"openjail": "1"}}})

    def test_dry_run_lists_and_removes_nothing(self):
        r = self.oj("--dry-run", "gc", "--all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("localhost/openjail-proj-aaaa1111:old", r.stdout)
        self.assertIn("(superseded)", r.stdout)
        self.assertIn("localhost/openjail-proj-dddd4444:x", r.stdout)
        self.assertIn("(its project is gone)", r.stdout)
        self.assertIn("openjail-proj-aaaa1111:docker-era", r.stdout)
        self.assertNotIn("aaaa1111:new", r.stdout)
        self.assertNotIn("opencode:latest", r.stdout)
        self.assertIn("(dry run: nothing removed)", r.stdout)
        self.assertEqual(len(self.refs(self.pstate)), 6)
        self.assertEqual(len(self.refs(self.state)), 2)

    def test_yes_keeps_the_newest_per_project_and_what_is_not_a_project_image(self):
        r = self.oj("gc", "--all", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.refs(self.pstate), ["localhost/openjail-proj-aaaa1111:new", "localhost/openjail/llm:rocm",
                                                  "localhost/openjail/opencode:latest"])

    def test_docker_keeps_projects_this_user_has_no_state_for_unless_orphans(self):
        r = self.oj("gc", "--all", "--yes")
        self.assertEqual(self.refs(self.state), ["openjail-proj-ffff6666:someone"])
        vols = json.loads(self.state.read_text())["volumes"]
        self.assertEqual(sorted(vols), ["openjail-llm-config", "openjail-tmp-ffff6666"])
        self.assertIn("left on docker: 2 project image(s) or /tmp volume(s)", r.stdout)
        self.assertIn("--orphans", r.stdout)
        r = self.oj("gc", "--all", "--yes", "--orphans")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.refs(self.state), [])
        self.assertEqual(sorted(json.loads(self.state.read_text())["volumes"]), ["openjail-llm-config"])

    def test_the_newest_image_wins_over_both_engines(self):
        st = json.loads(self.state.read_text())
        st["images"]["openjail-proj-aaaa1111:docker-era"]["created"] = "2026-12-20 10:00:00 +0100 CET"
        self.state.write_text(json.dumps(st))
        self.assertEqual(self.oj("gc", "--all", "--yes").returncode, 0)
        self.assertIn("openjail-proj-aaaa1111:docker-era", self.refs(self.state))
        self.assertNotIn("localhost/openjail-proj-aaaa1111:new", self.refs(self.pstate))

    def test_old_tmp_files_of_every_project_go(self):
        old, new = self.live / "tmp" / "old.txt", self.live / "tmp" / "new.txt"
        for f in (old, new):
            f.write_text("x")
        os.utime(old, (time.time() - 30 * 86400,) * 2)
        r = self.oj("gc", "--all", "--yes", "--days", "7")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertIn("1 file(s) older than 7 days deleted", r.stdout)

    def test_old_sockets_and_pipes_in_tmp_stay(self):
        """A server's socket keeps the date the server started: deleting it would cut a running tmux off."""
        d = self.live / "tmp" / "tmux-1000"
        d.mkdir()
        sock, fifo, old = d / "openjail-pi", d / "pipe", d / "old.txt"
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.bind(str(sock))
        os.mkfifo(fifo)
        old.write_text("x")
        for f in (sock, fifo, old, d):
            os.utime(f, (time.time() - 30 * 86400,) * 2)
        for args in (("gc", "--all", "--yes"), ("gc",)):
            r = self.oj(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(sock.is_socket() and fifo.is_fifo(), args)
        self.assertFalse(old.exists())

    def test_works_outside_any_project_and_not_on_a_terminal_wants_yes(self):
        import subprocess
        from test_fake_smoke import REPO
        r = subprocess.run([sys.executable, str(REPO / "openjail"), "gc", "--all"], capture_output=True, text=True,
                           env=self.env, cwd="/", stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 1)
        self.assertIn("run again with --yes", r.stderr)
        self.assertEqual(len(self.refs(self.pstate)), 6)

    def test_other_engine_failing_is_reported_and_its_images_left(self):
        st = json.loads(self.state.read_text())
        st["fail"] = [{"match": "^docker image ls", "stderr": "permission denied on the docker socket\n", "rc": 1}]
        self.state.write_text(json.dumps(st))
        r = self.oj("gc", "--all", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("docker: could not be queried (permission denied on the docker socket)", r.stdout)
        self.assertEqual(len(self.refs(self.state)), 2)

    def test_plain_gc_is_unchanged(self):
        r = self.oj("--dry-run", "gc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would delete files older than 7 days", r.stdout)


class TestLlmGc(GcCase):
    def setUp(self):
        super().setUp()
        cur, old = img(1, **{"openjail.llm": "1"}), img(2, **{"openjail.llm": "1"})
        self.set_state(self.pstate, {
            "localhost/openjail/llm:v1.1.1-rocm10.0.0": cur, "localhost/openjail/llm:rocm": cur,
            "localhost/openjail/llm:v1.1.0-rocm10.0.0": old,
            "localhost/openjail/llm:b12124-cuda12.8.1": img(3),  # from before the label
            "<none>:<none>": img(4, **{"openjail.llm": "1"}),
            "localhost/openjail/opencode:latest": img(5),
            "localhost/openjail-proj-aaaa1111:new": img(6)})
        self.set_state(self.state, {"openjail/llm:b12124-rocm10.0.0": img(7, **{"openjail.llm": "1"})})

    def test_dry_run_lists_what_is_not_current(self):
        r = self.oj("--dry-run", "llm", "gc")
        self.assertEqual(r.returncode, 0, r.stderr)
        for ref in ("localhost/openjail/llm:v1.1.0-rocm10.0.0", "localhost/openjail/llm:b12124-cuda12.8.1",
                    "openjail/llm:b12124-rocm10.0.0", ("04" * 32)[:12]):
            self.assertIn(ref, r.stdout)
        self.assertNotIn("v1.1.1", r.stdout)
        self.assertNotIn("opencode", r.stdout)
        self.assertEqual(len(self.refs(self.pstate)), 7)

    def test_yes_removes_them_on_both_engines(self):
        r = self.oj("llm", "gc", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(self.refs(self.pstate), [
            "localhost/openjail-proj-aaaa1111:new", "localhost/openjail/llm:rocm",
            "localhost/openjail/llm:v1.1.1-rocm10.0.0", "localhost/openjail/opencode:latest"])
        self.assertEqual(self.refs(self.state), [])

    def test_an_image_a_container_uses_is_kept(self):
        st = json.loads(self.pstate.read_text())
        st["containers"] = [{"name": "openjail-llm", "id": "f" * 64, "image": "localhost/openjail/llm:v1.1.0-rocm10.0.0",
                             "labels": {"openjail": "1"}, "running": True, "created": "2026-12-01T00:00:00Z", "env": [],
                             "ports": {}, "mounts": []}]
        self.pstate.write_text(json.dumps(st))
        r = self.oj("--dry-run", "llm", "gc")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("v1.1.0", r.stdout)
        self.assertIn("b12124-cuda12.8.1", r.stdout)

    def test_the_image_the_config_names_is_kept_in_a_dry_run_and_in_a_real_one(self):
        cfg = Path(self._tmp.name) / "llm.toml"
        models = Path(self._tmp.name) / "models"
        models.mkdir()
        r = self.oj("llm", "init", str(cfg))
        self.assertEqual(r.returncode, 0, r.stderr)
        text = re.sub(r"(?m)^#? *(image|models_dir) *=.*\n", "", cfg.read_text())  # the template's own lines
        self.assertIn("\n[container]\n", text)
        cfg.write_text(text.replace("\n[container]\n", '\n[container]\nimage = "openjail/llm:b12124-cuda12.8.1"\n'
                                    f'models_dir = "{models}"\n', 1))
        self.env["OPENJAIL_LLM_CONFIG"] = str(cfg)
        for args in (("--dry-run", "llm", "gc"), ("llm", "gc", "--yes")):
            r = self.oj(*args)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            self.assertNotIn("Traceback", r.stderr)
            self.assertNotIn("is not known", r.stderr)
            self.assertNotIn("b12124-cuda12.8.1", r.stdout)
            self.assertIn("v1.1.0-rocm10.0.0", r.stdout)
        self.assertIn("localhost/openjail/llm:b12124-cuda12.8.1", self.refs(self.pstate))

    def test_nothing_to_remove(self):
        self.set_state(self.pstate, {"localhost/openjail/llm:rocm": img(1, **{"openjail.llm": "1"})})
        self.set_state(self.state, {})
        r = self.oj("llm", "gc", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("none", r.stdout)


if __name__ == "__main__":
    unittest.main()
