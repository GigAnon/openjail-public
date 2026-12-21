"""Unit cases 1, 8 and 18 of tests/cli/INVENTORY.md (section 8): openjail's functions, called in-process.

The script is loaded fresh for every test (no import side effects), so module globals such as DRY or PRJ
never leak between tests and need no reset.
"""
import argparse
import contextlib
import hashlib
import importlib.machinery
import io
import os
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
OPENJAIL = REPO / "openjail"
_loads = 0


def load_openjail():
    """A fresh openjail module. Bytecode is not written next to the script."""
    global _loads
    _loads += 1
    name = f"openjail_unit_a_{_loads}"
    was = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with warnings.catch_warnings():  # load_module is deprecated; SourceFileLoader is the loader the cases ask for
            warnings.simplefilter("ignore", DeprecationWarning)
            return importlib.machinery.SourceFileLoader(name, str(OPENJAIL)).load_module()
    finally:
        sys.dont_write_bytecode = was
        sys.modules.pop(name, None)


class OpenjailUnit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        # Everything openjail writes goes under the temp dir; the engine is never reached in these cases.
        patcher = mock.patch.dict(os.environ, {
            "HOME": str(self.home), "XDG_CACHE_HOME": str(self.base / "cache"),
            "OPENJAIL_DATA_DIR": str(self.base / "data"), "OPENJAIL_ENGINE": "docker", "OPENJAIL_ROOTLESS": "0",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mod = load_openjail()

    def make_jail(self, name="jail"):
        jail = self.base / name
        (jail / "config").mkdir(parents=True)
        (jail / "config" / "openjail.toml").write_text("")
        (jail / "workspace").mkdir()
        return jail

    def parse(self, *argv, tool=None):
        a = self.mod.build_parser().parse_args(list(argv))
        self.mod.set_tool(a)  # a.tool from --claude/--pi, as main() does
        if tool:
            a.tool = tool
        return a


class TestC1ParserAcceptsEverySubcommand(OpenjailUnit):
    def subcommands(self, parser):
        for act in parser._actions:
            if isinstance(act, argparse._SubParsersAction):
                return act.choices
        self.fail("no subcommands in the parser")

    def help_exits_zero(self, parser, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            parser.parse_args([*argv, "--help"])
        self.assertEqual(cm.exception.code, 0, argv)
        self.assertIn("usage:", out.getvalue(), argv)

    def test_every_top_level_subcommand_shows_help(self):
        p = self.mod.build_parser()
        names = list(self.subcommands(p))
        self.assertEqual(len(names), 29, names)  # inventory 1.1: 28 top-level commands (llm and completion included), plus `net`
        for name in names:
            with self.subTest(command=name):
                self.help_exits_zero(p, name)

    def test_every_llm_subcommand_shows_help(self):
        p = self.mod.build_parser()
        choices = self.subcommands(self.subcommands(p)["llm"])
        names = list(choices)
        # inventory 1.4: 16 actions; `log` is an alias of `logs`, so 17 names map to 16 parsers
        self.assertEqual(len({id(sp) for sp in choices.values()}), 16, names)
        for name in names:
            with self.subTest(llm=name):
                self.help_exits_zero(p, "llm", name)

    def test_global_options_before_the_subcommand(self):
        a = self.parse("-C", "/tmp/x", "--config-dir", "/tmp/c", "--gpu", "amd", "-e", "A=1", "--image", "img:1",
                       "--claude", "--dry-run", "serve")
        self.assertEqual((a.project, a.config_dir, a.gpu, a.env, a.image), ("/tmp/x", "/tmp/c", "amd", ["A=1"], "img:1"))
        self.assertTrue(a.claude)
        self.assertFalse(a.pi)
        self.assertTrue(a.dry_run)
        self.assertEqual(a.cmd, "serve")

    def test_build_options(self):
        a = self.parse("build", "--version", "1.2.3", "--plugin", "a", "--plugin", "b", "--claude",
                       "--claude-channel", "latest", "--claude-version", "1.2.3", "--pi-package", "n@1.0.0")
        self.assertEqual((a.version, a.plugin, a.with_claude, a.claude_channel, a.claude_version),
                         ("1.2.3", ["a", "b"], True, "latest", "1.2.3"))  # build's --claude is dest with_claude
        self.assertEqual(a.pi_package, ["n@1.0.0"])

    def test_logs_options(self):
        a = self.parse("logs", "-f", "-n", "5", "web-1")
        self.assertTrue(a.follow)
        self.assertEqual(a.lines, 5)
        self.assertEqual(a.name, "web-1")

    def test_llm_options(self):
        a = self.parse("llm", "build", "--backend", "cpu")
        self.assertEqual((a.cmd, a.backend), ("llm", "cpu"))


class TestC8SlugPhashAndContainerName(OpenjailUnit):
    def test_slug_is_lower_case_dashes_or_proj(self):
        self.assertEqual(self.mod.slug(Path("/x/My Project_2")), "my-project-2")
        self.assertEqual(self.mod.slug(Path("/x/a..b")), "a-b")
        self.assertEqual(self.mod.slug(Path("/x/---")), "proj")

    def test_phash_is_the_sha1_prefix_of_the_path(self):
        p = Path("/some/where")
        self.assertEqual(self.mod.phash(p), hashlib.sha1(str(p).encode()).hexdigest()[:8])
        self.assertEqual(self.mod.phash(p), self.mod.phash(Path("/some/where")))
        self.assertNotEqual(self.mod.phash(p), self.mod.phash(Path("/some/other")))

    def test_container_name_is_the_same_for_every_tool(self):
        # run_args in dry-run builds the argv without touching the engine: the name is in its --name value.
        self.mod.PRJ = self.mod.Project(self.make_jail("My Project_2") / "workspace")
        self.mod.DRY = True
        for tool in ("opencode", "claude", "pi"):
            with self.subTest(tool=tool):
                r = self.mod.run_args(self.parse("serve", tool=tool), "server", detach=True)
                name = r[r.index("--name") + 1]
                self.assertRegex(name, r"^openjail-my-project-2-[0-9a-f]{4}$")
                labels = [r[i + 1] for i, x in enumerate(r[:-1]) if x == "--label"]
                self.assertIn(f"openjail.tools={tool}", labels)  # dry run: the image is not inspected
                self.assertFalse([x for x in labels if x.startswith("openjail.tool=")])
                self.assertIn(f"openjail.project={self.mod.PRJ.hash}", labels)


class TestC18Fingerprint(OpenjailUnit):
    def setUp(self):
        super().setUp()
        self.jail = self.make_jail()
        self.cfg = self.base / "cfg"  # the opencode config root, given explicitly
        self.cfg.mkdir()
        (self.cfg / "opencode.jsonc").write_text("{}\n")
        self.mod.PRJ = self.mod.Project(self.jail / "workspace")
        self.a = self.parse("--config-dir", str(self.cfg), "serve")
        self.fp = self.mod.fingerprint(self.a)  # first call creates the plugin/ and plugins/ folders in the root

    def assertChanged(self, change):
        change()
        new = self.mod.fingerprint(self.a)
        self.assertNotEqual(new, self.fp)
        self.fp = new

    def assertSame(self, change):
        change()
        self.assertEqual(self.mod.fingerprint(self.a), self.fp)

    def test_shape_and_stability(self):
        self.assertRegex(self.fp, r"^[0-9a-f]{10}$")
        self.assertEqual(self.mod.fingerprint(self.a), self.fp)

    def test_toml_text_changes_it_even_a_comment(self):
        self.assertChanged(lambda: (self.jail / "config" / "openjail.toml").write_text("# a note\n"))

    def test_config_root_entry_names_and_small_file_contents_change_it(self):
        self.assertChanged(lambda: (self.cfg / "opencode.jsonc").write_text('{"model": "x"}\n'))
        self.assertChanged(lambda: (self.cfg / "AGENTS.md").write_text("rules\n"))

    def test_dotfiles_in_the_config_root_do_not_change_it(self):
        self.assertSame(lambda: (self.cfg / ".gitignore").write_text("*\n"))
        self.assertSame(lambda: (self.cfg / ".gitignore").write_text("other\n"))

    def test_folder_contents_are_not_hashed_but_its_name_is(self):
        self.assertChanged(lambda: (self.cfg / "agents").mkdir())
        self.assertSame(lambda: (self.cfg / "agents" / "a.md").write_text("one\n"))
        self.assertSame(lambda: (self.cfg / "agents" / "a.md").write_text("two\n"))

    def test_files_of_a_megabyte_or_more_are_not_hashed(self):
        self.assertChanged(lambda: (self.cfg / "big.bin").write_bytes(b"x" * 1_000_001))  # name and size counted
        self.assertSame(lambda: (self.cfg / "big.bin").write_bytes(b"y" * 1_000_001))

    def test_workspace_path_changes_it(self):
        original = self.mod.PRJ.workspace
        self.mod.PRJ.workspace = self.base / "elsewhere"
        try:
            self.assertNotEqual(self.mod.fingerprint(self.a), self.fp)
        finally:
            self.mod.PRJ.workspace = original

    def test_pi_settings_json_is_hashed_only_for_pi(self):
        pi_dir = self.base / "pi"
        pi_dir.mkdir()
        (pi_dir / "settings.json").write_text('{"theme": "a"}\n')
        a = self.parse("--pi", "--config-dir", str(pi_dir), "serve")
        before = self.mod.fingerprint(a)
        (pi_dir / "settings.json").write_text('{"theme": "b"}\n')
        self.assertNotEqual(self.mod.fingerprint(a), before)


if __name__ == "__main__":
    unittest.main()
