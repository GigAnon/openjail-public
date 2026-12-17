"""migrate_homes: the per-tool homes of a project (claude-home, pi-home) merged into home, once, without ever
following a symlink found in a folder the jail could write."""
import contextlib
import importlib.machinery
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
mod = importlib.machinery.SourceFileLoader("openjail_migrate_mod", str(REPO / "openjail")).load_module()


def put(root, rel, text="x"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def tree(root):
    """Every path below root (links not followed) -> its text, 'DIR' or '-> target'."""
    out = {}
    for dp, dns, fns in os.walk(root, followlinks=False):
        for n in dns + fns:
            p = Path(dp) / n
            rel = str(p.relative_to(root))
            out[rel] = ("-> " + os.readlink(p)) if p.is_symlink() else ("DIR" if p.is_dir() else p.read_text())
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.base = Path(self._t.name) / "base"
        self.base.mkdir()

    def run_mig(self, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            mod.migrate_homes(self.base, **kw)
        return err.getvalue()

    def three(self):
        b = self.base
        put(b, "home/.gitconfig", "home-git")
        put(b, "home/.config/openchamber/settings.json", "oc-opencode")
        put(b, "home/.cache/a", "ha")
        put(b, "home/.local/share/s1", "hs1")
        put(b, "home/.local/state/openjail-seeded", "h-seed")
        put(b, "claude-home/.gitconfig", "claude-git")
        put(b, "claude-home/.claude/creds.json", "cc")
        put(b, "claude-home/.claude.json", "cj")
        put(b, "claude-home/.cache/b", "cb")
        put(b, "claude-home/.cache/a", "ca")
        put(b, "claude-home/.local/share/s2", "cs2")
        put(b, "claude-home/.local/state/openjail-seeded", "c-seed")
        put(b, "pi-home/.gitconfig", "pi-git")
        put(b, "pi-home/.pi/agent/auth.json", "pa")
        put(b, "pi-home/.cache/c", "pc")
        put(b, "pi-home/.local/share/s3", "ps3")
        put(b, "pi-home/.local/state/openjail-seeded", "p-seed")
        put(b, "pi-home/.config/openchamber/settings.json", "oc-pi")
        put(b, "path", "/p\n")
        put(b, "tmp/t", "t")


class Full(Base):
    def test_three_homes(self):
        self.three()
        err = self.run_mig()
        t = tree(self.base)
        self.assertEqual(t["home/.gitconfig"], "home-git")
        self.assertEqual(t["home/.claude/creds.json"], "cc")
        self.assertEqual(t["home/.claude.json"], "cj")
        self.assertEqual(t["home/.pi/agent/auth.json"], "pa")
        self.assertEqual(t["home/.cache/a"], "ha")
        self.assertEqual(t["home/.cache/b"], "cb")
        self.assertEqual(t["home/.cache/c"], "pc")
        self.assertEqual(t["home/.local/share/s1"], "hs1")
        self.assertEqual(t["home/.local/share/s2"], "cs2")
        self.assertEqual(t["home/.local/share/s3"], "ps3")
        self.assertEqual(t["home/.local/state/openjail-seeded"], "h-seed")
        self.assertEqual(t["home/.config/openchamber/settings.json"], "oc-opencode")
        self.assertEqual(t["home/.config/openchamber-pi/settings.json"], "oc-pi")
        # leftovers: only what conflicted, content intact, emptied directories gone
        self.assertEqual({k: v for k, v in t.items() if k.startswith("claude-home.merged")},
                         {"claude-home.merged": "DIR", "claude-home.merged/.gitconfig": "claude-git",
                          "claude-home.merged/.cache": "DIR", "claude-home.merged/.cache/a": "ca",
                          "claude-home.merged/.local": "DIR", "claude-home.merged/.local/state": "DIR",
                          "claude-home.merged/.local/state/openjail-seeded": "c-seed"})
        self.assertEqual({k: v for k, v in t.items() if k.startswith("pi-home.merged")},
                         {"pi-home.merged": "DIR", "pi-home.merged/.gitconfig": "pi-git",
                          "pi-home.merged/.local": "DIR", "pi-home.merged/.local/state": "DIR",
                          "pi-home.merged/.local/state/openjail-seeded": "p-seed"})
        self.assertEqual(t["claude-home"], "-> home")
        self.assertEqual(t["pi-home"], "-> home")
        self.assertEqual(t["path"], "/p\n")
        self.assertEqual(t["tmp/t"], "t")
        marker = (self.base / "merged").read_text()
        self.assertIn("claude-home", marker)
        self.assertIn("pi-home", marker)
        lines = err.splitlines()
        self.assertEqual(len(lines), 2, err)
        self.assertTrue(lines[0].startswith("merged claude-home into home: "), lines[0])
        self.assertRegex(lines[0], r"\d+ entries moved, 3 left in claude-home\.merged \(already in home\): "
                                   r"\.cache/a, \.gitconfig, \.local/state/openjail-seeded$")
        self.assertRegex(lines[1], r"^merged pi-home into home: \d+ entries moved, 2 left in pi-home\.merged "
                                   r"\(already in home\): \.gitconfig, \.local/state/openjail-seeded$")

    def test_second_run_does_nothing(self):
        self.three()
        self.run_mig()
        before = tree(self.base)
        self.assertEqual(self.run_mig(), "")
        self.assertEqual(tree(self.base), before)

    def test_interrupted_before_marker_completes(self):
        self.three()
        with mock.patch.object(Path, "write_text", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.run_mig()
        self.assertFalse((self.base / "merged").exists())
        self.run_mig()
        self.assertTrue((self.base / "merged").exists())
        self.assertEqual((self.base / "claude-home").readlink(), Path("home"))
        self.assertEqual((self.base / "home/.claude.json").read_text(), "cj")
        self.assertEqual((self.base / "claude-home.merged/.gitconfig").read_text(), "claude-git")
        self.assertFalse((self.base / "claude-home.merged.1").exists())

    def test_interrupted_after_first_move_completes(self):
        self.three()
        real = os.rename
        n = []

        def boom(a, b, *x, **k):
            n.append(a)
            if len(n) == 3:
                raise KeyboardInterrupt
            return real(a, b, *x, **k)
        with mock.patch("os.rename", boom):
            with self.assertRaises(KeyboardInterrupt):
                self.run_mig()
        self.run_mig()
        t = tree(self.base)
        self.assertEqual(t["home/.pi/agent/auth.json"], "pa")
        self.assertEqual(t["home/.claude/creds.json"], "cc")
        self.assertEqual(t["home/.cache/b"], "cb")
        self.assertEqual(t["pi-home"], "-> home")
        self.assertTrue((self.base / "merged").exists())


class Partial(Base):
    def test_only_pi_home(self):
        put(self.base, "pi-home/.pi/x", "px")
        put(self.base, "pi-home/.config/openchamber/s.json", "o")
        err = self.run_mig()
        self.assertEqual(tree(self.base)["home/.pi/x"], "px")
        self.assertEqual(tree(self.base)["home/.config/openchamber-pi/s.json"], "o")
        self.assertNotIn("home/.config/openchamber", tree(self.base))
        self.assertFalse((self.base / "pi-home.merged").exists())  # ended empty: removed
        self.assertEqual((self.base / "pi-home").readlink(), Path("home"))
        self.assertEqual((self.base / "claude-home").readlink(), Path("home"))
        self.assertIn("merged pi-home into home: 2 entries moved", err)
        self.assertNotIn("claude-home", err)

    def test_only_claude_home(self):
        put(self.base, "claude-home/.claude.json", "c")
        err = self.run_mig()
        self.assertEqual(tree(self.base)["home/.claude.json"], "c")
        self.assertIn("merged claude-home into home: 1 entries moved", err)
        self.assertTrue((self.base / "merged").exists())

    def test_neither(self):
        put(self.base, "home/f", "h")
        before = tree(self.base)
        self.assertEqual(self.run_mig(), "")
        self.assertEqual(tree(self.base), before)
        self.assertFalse((self.base / "merged").exists())

    def test_empty_old_home_removed_silently(self):
        (self.base / "claude-home").mkdir()
        self.assertEqual(self.run_mig(), "")
        self.assertFalse((self.base / "claude-home").is_dir() and not (self.base / "claude-home").is_symlink())
        self.assertFalse((self.base / "claude-home.merged").exists())
        self.assertTrue((self.base / "merged").exists())

    def test_existing_leftover_name_gets_a_number(self):
        put(self.base, "claude-home.merged/old", "o")
        put(self.base, "home/f", "h")
        put(self.base, "claude-home/f", "c")
        self.run_mig()
        self.assertEqual((self.base / "claude-home.merged.1/f").read_text(), "c")
        self.assertEqual((self.base / "claude-home.merged/old").read_text(), "o")

    def test_marker_present_means_nothing_happens(self):
        put(self.base, "claude-home/f", "c")
        (self.base / "merged").write_text("done\n")
        self.assertEqual(self.run_mig(), "")
        self.assertTrue((self.base / "claude-home/f").exists())
        self.assertFalse((self.base / "home").exists())

    def test_more_than_eight_names(self):
        put(self.base, "home/.keep", "k")
        for i in range(10):
            put(self.base, f"home/f{i}", "h")
            put(self.base, f"claude-home/f{i}", "c")
        err = self.run_mig()
        self.assertIn("10 left in claude-home.merged", err)
        self.assertTrue(err.strip().endswith("f7, ..."), err)


class Symlinks(Base):
    def test_link_in_old_home_moved_as_link(self):
        outside = Path(self._t.name) / "outside"
        put(outside, "sentinel", "s")
        (self.base / "claude-home").mkdir()
        os.symlink(outside, self.base / "claude-home/.cache")
        os.symlink("/nonexistent", self.base / "claude-home/dangling")
        self.run_mig()
        self.assertEqual(os.readlink(self.base / "home/.cache"), str(outside))
        self.assertEqual(os.readlink(self.base / "home/dangling"), "/nonexistent")
        self.assertEqual(tree(outside), {"sentinel": "s"})

    def test_link_in_old_home_when_home_has_the_name(self):
        outside = Path(self._t.name) / "outside"
        put(outside, "sentinel", "s")
        put(self.base, "home/.cache/a", "ha")
        (self.base / "claude-home").mkdir()
        os.symlink(outside, self.base / "claude-home/.cache")
        self.run_mig()
        self.assertTrue((self.base / "claude-home.merged/.cache").is_symlink())
        self.assertEqual(tree(self.base / "home"), {".cache": "DIR", ".cache/a": "ha"})
        self.assertEqual(tree(outside), {"sentinel": "s"})

    def test_home_entry_is_a_link_to_outside(self):
        outside = Path(self._t.name) / "outside"
        put(outside, "sentinel", "s")
        (self.base / "home").mkdir()
        os.symlink(outside, self.base / "home/.claude")
        put(self.base, "claude-home/.claude/creds.json", "cc")
        err = self.run_mig()
        self.assertEqual(tree(outside), {"sentinel": "s"})
        self.assertEqual((self.base / "claude-home.merged/.claude/creds.json").read_text(), "cc")
        self.assertIn("1 left in claude-home.merged", err)
        self.assertIn(".claude", err)

    def test_nested_link_in_home_not_followed(self):
        outside = Path(self._t.name) / "outside"
        put(outside, "sentinel", "s")
        (self.base / "home/.local").mkdir(parents=True)
        os.symlink(outside, self.base / "home/.local/share")
        put(self.base, "claude-home/.local/share/new", "n")
        self.run_mig()
        self.assertEqual(tree(outside), {"sentinel": "s"})
        self.assertEqual((self.base / "claude-home.merged/.local/share/new").read_text(), "n")

    def test_pi_openchamber_with_home_config_a_link(self):
        outside = Path(self._t.name) / "outside"
        put(outside, "sentinel", "s")
        (self.base / "home").mkdir()
        os.symlink(outside, self.base / "home/.config")
        put(self.base, "pi-home/.config/openchamber/s.json", "o")
        self.run_mig()
        self.assertEqual(tree(outside), {"sentinel": "s"})
        self.assertEqual((self.base / "pi-home.merged/.config/openchamber/s.json").read_text(), "o")

    def test_old_home_already_a_link(self):
        outside = Path(self._t.name) / "outside"
        put(outside, "f", "o")
        os.symlink(outside, self.base / "claude-home")
        self.assertEqual(self.run_mig(), "")
        self.assertEqual(tree(outside), {"f": "o"})
        self.assertFalse((self.base / "home").exists())
        self.assertFalse((self.base / "merged").exists())

    def test_home_is_a_link_refused(self):
        outside = Path(self._t.name) / "outside"
        outside.mkdir()
        os.symlink(outside, self.base / "home")
        put(self.base, "claude-home/f", "c")
        with self.assertRaises(SystemExit) as cm:
            self.run_mig()
        self.assertIn(str(self.base / "home"), str(cm.exception))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((self.base / "claude-home/f").exists())


class Errors(Base):
    def test_rename_failure_is_reported_and_kept(self):
        put(self.base, "claude-home/ok", "o")
        put(self.base, "claude-home/stuck", "s")
        real = os.rename

        def rename(a, b, *x, **k):
            if Path(a).name == "stuck":
                raise PermissionError(13, "Permission denied")
            return real(a, b, *x, **k)
        with mock.patch("os.rename", rename):
            err = self.run_mig()
        self.assertEqual((self.base / "home/ok").read_text(), "o")
        self.assertEqual((self.base / "claude-home.merged/stuck").read_text(), "s")
        self.assertIn("stuck: not moved (Permission denied)", err)
        self.assertIn("1 left in claude-home.merged", err)
        self.assertTrue((self.base / "merged").exists())
        self.assertEqual((self.base / "claude-home").readlink(), Path("home"))

    def test_path_and_tmp_untouched(self):
        self.three()
        self.run_mig()
        self.assertEqual((self.base / "path").read_text(), "/p\n")
        self.assertEqual((self.base / "tmp/t").read_text(), "t")


class Dry(Base):
    def test_dry_run_changes_nothing(self):
        self.three()
        before = tree(self.base)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mod, "DRY", True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            mod.migrate_homes(self.base)
        self.assertEqual(tree(self.base), before)
        self.assertEqual(len(out.getvalue().splitlines()), 1, out.getvalue())
        self.assertIn("would merge claude-home and pi-home", out.getvalue())
        self.assertEqual(err.getvalue(), "")

    def test_dry_run_silent_when_nothing_to_do(self):
        out = io.StringIO()
        with mock.patch.object(mod, "DRY", True), contextlib.redirect_stdout(out):
            mod.migrate_homes(self.base)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
