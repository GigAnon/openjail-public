"""Gap tests for the LOW lines of tests/cli/REVIEW.md that are local to unit tests (no engine, fresh module per test)."""
import argparse
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_unit_a import OpenjailUnit  # noqa: E402  (the fixture base only: its tests are not re-run here)

# The 28 top-level commands (inventory 1.1), by name: a renamed or misspelled subcommand must fail, not just a count.
TOP_LEVEL = ["build", "init", "trust", "opencode", "claude", "pi", "serve", "join", "run", "exec", "bash", "reload",
             "reload-opencode", "plugin", "chamber", "web", "logs", "gc", "export", "import", "stop", "doctor", "info",
             "audit", "list", "uninstall", "llm", "completion"]


class TestTopLevelNames(OpenjailUnit):
    """REVIEW section 2, LOW: test_every_top_level_subcommand_shows_help asserts a count, not the names."""

    def test_the_top_level_commands_are_exactly_these(self):
        p = self.mod.build_parser()
        sub = next(a for a in p._actions if isinstance(a, argparse._SubParsersAction))
        self.assertEqual(sorted(sub.choices), sorted(TOP_LEVEL))


class TestFingerprintPiSettingsUnderOpencode(OpenjailUnit):
    """REVIEW section 2, LOW: pi's settings.json is hashed only for pi. The same change under opencode must leave the
    fingerprint alone; a positive control under pi shows the change is really seen there (so the first assert is not
    vacuous)."""

    def test_pi_settings_json_is_hashed_only_for_pi(self):
        jail = self.make_jail()
        self.mod.PRJ = self.mod.Project(jail / "workspace")
        pi_dir = jail / "pi"
        pi_dir.mkdir(exist_ok=True)
        (pi_dir / "settings.json").write_text('{"theme": "a"}\n')
        cfg = self.base / "cfg"
        cfg.mkdir()
        (cfg / "opencode.jsonc").write_text("{}\n")
        with mock.patch.dict(os.environ, {"OPENJAIL_PI_CONFIG_DIR": str(pi_dir)}):
            self.mod.TOOL = "opencode"
            a = self.parse("--config-dir", str(cfg), "serve")
            before = self.mod.fingerprint(a)
            (pi_dir / "settings.json").write_text('{"theme": "b"}\n')
            self.assertEqual(self.mod.fingerprint(a), before)  # opencode: the pi folder is not its config root
            self.mod.TOOL = "pi"
            b = self.parse("--pi", "serve")  # no --config-dir: pi_root is the OPENJAIL_PI_CONFIG_DIR folder
            pi_before = self.mod.fingerprint(b)
            (pi_dir / "settings.json").write_text('{"theme": "c"}\n')
            self.assertNotEqual(self.mod.fingerprint(b), pi_before)  # control: pi does hash its settings.json


class TestLimitsCpusZeroMessage(OpenjailUnit):
    """REVIEW section 2, LOW: the refusal of a bad [limits] value is checked by its message, not only SystemExit."""

    def test_cpus_zero_is_refused_with_its_message(self):
        with self.assertRaises(SystemExit) as cm:
            self.mod.limit_args({"cpus": "0", "pids": 1, "shm": "1g", "memory": "none"})
        self.assertEqual(cm.exception.code, "[limits] cpus = '0': a number above 0, or \"none\"")


if __name__ == "__main__":
    unittest.main()
