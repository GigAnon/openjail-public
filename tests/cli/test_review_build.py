"""`openjail build`: the opencode tarball is SHA-256 checked (pinned version), or warned about (other versions).

Nothing is downloaded: `fetch` and the engine call are replaced, the tarball is built in memory.
"""
import contextlib
import hashlib
import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_unit_a import load_openjail


def tarball(payload=b"#!/bin/sh\n"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo("opencode")
        info.size = len(payload)
        info.mode = 0o755
        t.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


class BuildChecksum(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        (base / "home").mkdir()
        p = mock.patch.dict(os.environ, {"HOME": str(base / "home"), "XDG_CACHE_HOME": str(base / "cache"),
                                         "OPENJAIL_DATA_DIR": str(base / "data"), "OPENJAIL_ENGINE": "docker",
                                         "OPENJAIL_ROOTLESS": "0"})
        p.start()
        self.addCleanup(p.stop)
        self.mod = load_openjail()
        self.data = tarball()
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.fetched = []

    def build(self, *argv, data=None, pin_sha=None):
        data = self.data if data is None else data
        mod = self.mod

        def fake_fetch(url):
            self.fetched.append(url)
            return data

        mod.DRY = False
        a = mod.build_parser().parse_args(["build", *argv])
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mod, "fetch", fake_fetch), mock.patch.object(mod, "docker") as dock, \
                mock.patch.object(mod, "OPENCODE_SHA256", pin_sha or self.sha), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                mod.cmd_build(a)
                code = None
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue(), dock

    def test_pinned_version_match_is_accepted(self):
        code, out, err, dock = self.build()
        self.assertIsNone(code)
        self.assertEqual(err, "")
        self.assertIn(self.mod.BIN_URL.format(v=self.mod.OPENCODE_PIN), self.fetched)
        self.assertTrue(dock.called)

    def test_pinned_version_mismatch_is_refused(self):
        code, out, err, dock = self.build(data=tarball(b"tampered"))
        self.assertIsInstance(code, str)
        self.assertIn("SHA-256", code)
        self.assertIn(self.sha, code)  # the expected value
        self.assertIn("OPENCODE_SHA256", code)
        self.assertFalse(dock.called)

    def test_the_pin_has_a_hash(self):
        self.assertRegex(self.mod.OPENCODE_SHA256, r"^[0-9a-f]{64}$")

    def test_other_version_warns_and_prints_the_hash(self):
        code, out, err, dock = self.build("--version", "9.9.9")
        self.assertIsNone(code)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("not verified", err)
        self.assertIn(self.sha, err)
        self.assertTrue(dock.called)

    def test_explicit_hash_is_accepted(self):
        code, out, err, dock = self.build("--version", "9.9.9", "--opencode-sha256", self.sha.upper())
        self.assertIsNone(code)
        self.assertEqual(err, "")
        self.assertTrue(dock.called)

    def test_explicit_hash_mismatch_is_refused(self):
        code, out, err, dock = self.build("--version", "9.9.9", "--opencode-sha256", "0" * 64)
        self.assertIsInstance(code, str)
        self.assertIn(self.sha, code)
        self.assertIn("--opencode-sha256", code)
        self.assertFalse(dock.called)

    def test_malformed_hash_is_refused(self):
        code, out, err, dock = self.build("--opencode-sha256", "abc")
        self.assertIn("64 hexadecimal", code)
        self.assertEqual(self.fetched, [])

    def test_refused_for_a_pi_only_build(self):
        mod = self.mod
        a = mod.build_parser().parse_args(["--pi", "build", "--opencode-sha256", "0" * 64])
        mod.set_tool(a)
        with mock.patch.object(mod, "fetch") as f, self.assertRaises(SystemExit) as cm:
            mod.cmd_build(a)
        self.assertIn("--opencode-sha256", str(cm.exception))
        f.assert_not_called()


if __name__ == "__main__":
    unittest.main()
