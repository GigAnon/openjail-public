"""Trust boundary between a jail and the host, against the fake engine (tests/cli/fake).

1. A jail dir found inside another jail's workspace/ is refused: the agent can write there, so a config/openjail.toml
   planted in it (a [[mounts]] of the host home, read-write) must never become the project config. A jail elsewhere
   (a sibling of another jail, outside its workspace, or found from deep inside its own workspace) still works.
   A jail dir that is (or is in) a git repository below the user's home, and was never used here, is refused
   until `openjail trust`; so is one inside the workspace of any project used on this host.
2. The host prepares the per-project home (mount stubs, stale stub cleanup, Pi's settings) as the user, in a folder
   the agent can write: a symlink planted there (a home component, or a mount stub itself) stops the start before
   anything is created, written or removed through it.

OPENJAIL_UNDER_TEST=/path/to/openjail runs these tests against another copy of the script (default: the repo's).
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_fake_smoke import IMG  # noqa: E402
from test_gap_high import OJ, GapCase  # noqa: E402

PLANTED = '[[mounts]]\nsrc = "~"\ndst = "/hosthome"\nrw = true\n'


class BoundaryCase(GapCase):
    def oj_in(self, cwd, *args):
        return subprocess.run([sys.executable, str(OJ), *args], capture_output=True, text=True, env=self.env,
                              cwd=cwd, stdin=subprocess.DEVNULL)

    def make_jail(self, root, toml=""):
        (root / "config").mkdir(parents=True)
        (root / "workspace").mkdir()
        (root / "config" / "openjail.toml").write_text(toml)
        return root


class TestNestedJailRefused(BoundaryCase):
    """A jail dir under the outer jail's workspace/ (the reproduction of the review)."""

    def setUp(self):
        super().setUp()
        self.inner = self.make_jail(self.workspace / "repo" / "sub", PLANTED)

    def assert_refused(self, r):
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("not trusted", r.stderr)
        self.assertIn(str(self.inner.resolve()), r.stderr)
        self.assertIn(str(self.jail.resolve()), r.stderr)
        self.assertNotIn("/hosthome", r.stdout + r.stderr)
        self.assertFalse(any(c.startswith("docker run ") for c in self.calls()))
        self.assertFalse(self.data.exists(), "no project state may be created")

    def test_dry_run_serve_is_refused(self):
        self.assert_refused(self.oj_in(self.inner, "--dry-run", "serve"))

    def test_info_is_refused(self):
        self.assert_refused(self.oj_in(self.inner, "info"))
        self.assert_refused(self.oj_in(self.inner, "info", "--json"))

    def test_serve_and_shell_are_refused(self):
        self.assert_refused(self.oj_in(self.inner, "serve"))
        self.assert_refused(self.oj_in(self.inner, "--pi", "serve"))
        self.assert_refused(self.oj_in(self.inner, "--claude", "--dry-run", "bash"))

    def test_refused_from_inside_the_inner_workspace(self):
        deep = self.inner / "workspace" / "a" / "b"
        deep.mkdir(parents=True)
        self.assert_refused(self.oj_in(deep, "--dry-run", "serve"))

    def test_refused_with_project_option(self):
        self.assert_refused(self.oj_in(self.home, "-C", str(self.inner), "--dry-run", "serve"))

    def test_message_says_how_to_proceed(self):
        r = self.oj_in(self.inner, "--dry-run", "serve")
        self.assertIn("workspace", r.stderr)
        self.assertIn("move", r.stderr)

    def test_outer_workspace_itself_as_a_jail_is_refused(self):
        (self.workspace / "config").mkdir()
        (self.workspace / "config" / "openjail.toml").write_text(PLANTED)
        (self.workspace / "workspace").mkdir()
        r = self.oj_in(self.workspace, "--dry-run", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not trusted", r.stderr)
        self.assertNotIn("/hosthome", r.stdout)

    def test_two_levels_of_nesting_are_refused(self):
        inner2 = self.make_jail(self.inner / "workspace" / "x", PLANTED)
        r = self.oj_in(inner2, "--dry-run", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not trusted", r.stderr)


class TestJailsThatStillWork(BoundaryCase):
    def test_sibling_jail_of_another_jail(self):
        other = self.make_jail(self.jail.parent / "other")
        r = self.oj_in(other / "workspace", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("not trusted", r.stderr)
        self.assertIn(f"{other.resolve()}/workspace:/workspace", r.stdout)

    def test_jail_inside_another_jail_but_outside_its_workspace(self):
        tools = self.make_jail(self.jail / "tools" / "j")
        r = self.oj_in(tools / "workspace", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{tools.resolve()}/workspace:/workspace", r.stdout)

    def test_deep_inside_its_own_workspace(self):
        deep = self.workspace / "a" / "b" / "c"
        deep.mkdir(parents=True)
        r = self.oj_in(deep, "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-w /workspace/a/b/c", r.stdout)
        self.assertNotIn("not trusted", r.stderr)

    def test_a_workspace_folder_named_config_is_not_a_jail(self):
        (self.workspace / "repo" / "config").mkdir(parents=True)  # no openjail.toml: nothing to refuse
        r = self.oj_in(self.workspace / "repo", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)


class TestGitClone(BoundaryCase):
    """A jail dir that is, or is inside, a git repository is refused until it was used here or `openjail trust`ed."""

    def test_no_refusal_without_git(self):
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("git repository", r.stderr)

    def test_git_in_the_jail_dir_is_refused_then_trusted(self):
        (self.jail / ".git").mkdir()
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"{self.jail.resolve()} is a git repository and has not been used on this host", r.stderr)
        self.assertIn(f"`openjail trust {self.jail.resolve()}`", r.stderr)
        self.assertEqual(self.oj("info").returncode, 1)
        t = self.oj_in(self.jail.parent, "trust", str(self.jail))
        self.assertEqual(t.returncode, 0, t.stderr)
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("git repository", r.stderr)

    def test_git_in_an_ancestor_of_the_jail_dir(self):
        repo = self.jail.parent / "checkout"
        (repo / ".git").mkdir(parents=True)
        j = self.make_jail(repo / "deploy" / "j")
        r = self.oj_in(j / "workspace", "--dry-run", "serve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"{j.resolve()} is inside the git repository {repo.resolve()}", r.stderr)

    def test_git_file_of_a_worktree_counts(self):
        repo = self.jail.parent / "wt"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: /elsewhere\n")
        j = self.make_jail(repo / "j")
        r = self.oj_in(j / "workspace", "info")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("git repository", r.stderr)

    def test_a_jail_used_before_it_became_a_repository_keeps_working(self):
        self.assertEqual(self.oj("serve").returncode, 0)  # first start: its state folder now names it
        (self.jail / ".git").mkdir()
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_git_at_or_above_the_users_home_does_not_count(self):
        home = Path(self.env["HOME"])
        (home / ".git").mkdir(parents=True, exist_ok=True)
        j = self.make_jail(home / "projects" / "j")
        r = self.oj_in(j, "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        (home / "projects" / ".git").mkdir()  # a repository below the home does
        self.assertEqual(self.oj_in(j, "--dry-run", "serve").returncode, 1)

    def test_git_inside_the_workspace_is_not_a_refusal(self):
        (self.workspace / "repo" / ".git").mkdir(parents=True)
        r = self.oj_in(self.workspace / "repo", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("git repository", r.stderr)

    def test_init_in_a_repository_approves_it(self):
        repo = self.jail.parent / "mine"
        (repo / ".git").mkdir(parents=True)
        self.assertEqual(self.oj_in(repo, "init", str(repo / "j")).returncode, 0)
        r = self.oj_in(repo / "j", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_trust_wants_the_jail_dir_itself(self):
        r = self.oj_in(self.workspace, "trust")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not a jail dir", r.stderr)


class TestKnownWorkspaces(BoundaryCase):
    """Workspaces of projects used on this host count too, not only a jail dir found by walking up."""

    def test_jail_planted_behind_a_symlinked_workspace(self):
        real = self.jail.parent / "elsewhere"
        self.workspace.rmdir()
        real.mkdir()
        self.workspace.symlink_to(real)
        self.assertEqual(self.oj("serve").returncode, 0)  # the project is used once: known
        inner = self.make_jail(real / "repo" / "sub", PLANTED)
        r = self.oj_in(inner, "--dry-run", "serve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not trusted", r.stderr)
        self.assertNotIn("/hosthome", r.stdout + r.stderr)

    def test_jail_planted_in_a_plain_directory_project(self):
        plain = self.jail.parent / "plain"
        plain.mkdir()
        self.assertEqual(self.oj_in(plain, "serve").returncode, 0)  # no jail dir: the directory is the workspace
        inner = self.make_jail(plain / "sub", PLANTED)
        r = self.oj_in(inner, "--dry-run", "serve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not trusted", r.stderr)
        t = self.oj_in(plain, "trust", str(inner))
        self.assertEqual(t.returncode, 0, t.stderr)
        self.assertEqual(self.oj_in(inner, "--dry-run", "serve").returncode, 0)

    def test_init_inside_a_workspace_notes_it_and_approves(self):
        inner = self.workspace / "mine"
        r = self.oj_in(self.workspace, "init", str(inner))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agents running there can edit", r.stderr)
        self.assertEqual(self.oj_in(inner, "--dry-run", "serve").returncode, 0)


class HomeCase(BoundaryCase):
    """Start once (the home exists), stop, plant a symlink in the home, start again."""
    tool_args = ()
    home_name = "home"

    def setUp(self):
        super().setUp()
        self.target = Path(self._tmp.name) / "target"  # a host folder outside the home, with one empty file
        self.target.mkdir()
        (self.target / "keep").touch()
        (self.target / "keepdir").mkdir()
        self.prime()

    def prime(self):
        r = self.oj(*self.tool_args, "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.oj(*self.tool_args, "stop").returncode, 0)
        self.assertEqual(self.containers(), [])
        self.h = self.project_base() / self.home_name

    def plant(self, rel, to=None):
        p = self.h / rel
        if p.is_dir() and not p.is_symlink():
            import shutil
            shutil.rmtree(p)
        elif p.exists() or p.is_symlink():
            p.unlink()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.symlink_to(to or self.target)
        return p

    def assert_refused(self, link):
        self.clear_log()
        r = self.oj(*self.tool_args, "serve")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(str(link), r.stderr)
        self.assertIn("symlink", r.stderr)
        self.assertIn("remove", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(any(c.startswith("docker run ") for c in self.calls()))
        self.assertEqual(sorted(os.listdir(self.target)), ["keep", "keepdir"], "nothing written at the target")
        self.assertTrue(link.is_symlink(), "the link is left for the user to inspect")


class TestOpencodeHome(HomeCase):
    def prime(self):
        oc = self.jail / "opencode"  # the jail's own opencode config folder: one file, one folder mounted
        (oc / "agents").mkdir(parents=True)
        (oc / "opencode.jsonc").write_text("{}\n")
        super().prime()
        self.assertTrue((self.h / ".config/opencode/opencode.jsonc").is_file())

    def test_config_opencode_symlink(self):
        self.assert_refused(self.plant(".config/opencode"))

    def test_config_symlink(self):
        self.assert_refused(self.plant(".config"))

    def test_local_symlink(self):
        self.assert_refused(self.plant(".local"))

    def test_cache_symlink(self):
        self.assert_refused(self.plant(".cache"))

    def test_dangling_symlink_as_a_mount_stub(self):
        link = self.plant(".config/opencode/opencode.jsonc", self.target / "created")
        self.assert_refused(link)

    def test_symlinked_folder_as_a_mount_stub(self):
        self.assert_refused(self.plant(".config/opencode/agents"))

    def test_a_clean_home_still_starts(self):
        self.clear_log()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(any(c.startswith("docker run ") for c in self.calls()))


class TestPiHome(HomeCase):
    tool_args = ("--pi",)
    home_name = "pi-home"
    labels = dict(GapCase.labels, **{"openjail.pi.packages": "@gotgenes/pi-permission-system"})

    def prime(self):
        super().prime()
        self.assertTrue((self.h / ".pi/agent/settings.json").is_file())
        self.assertTrue((self.h / ".pi/agent/extensions/pi-permission-system/config.json").is_file())

    def test_pi_symlink(self):
        self.assert_refused(self.plant(".pi"))

    def test_pi_agent_symlink(self):
        self.assert_refused(self.plant(".pi/agent"))

    def test_extensions_symlink(self):
        self.assert_refused(self.plant(".pi/agent/extensions"))

    def test_symlink_in_extensions_is_removed_not_followed(self):
        link = self.plant(".pi/agent/extensions/pi-permission-system")  # pi_clean_extensions drops the link itself
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removing pi-permission-system", r.stderr)
        self.assertFalse(link.is_symlink())
        self.assertTrue((link / "config.json").is_file())
        self.assertEqual(sorted(os.listdir(self.target)), ["keep", "keepdir"])

    def test_settings_leaf_symlink_keeps_its_message(self):
        self.plant(".pi/agent/settings.json", self.target / "settings.json")
        r = self.oj("--pi", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("expected a plain file", r.stderr)
        self.assertEqual(sorted(os.listdir(self.target)), ["keep", "keepdir"])


class TestClaudeHome(HomeCase):
    tool_args = ("--claude",)
    home_name = "claude-home"

    def test_claude_symlink(self):
        self.assert_refused(self.plant(".claude"))

    def test_local_share_symlink(self):
        self.assert_refused(self.plant(".local/share"))


if __name__ == "__main__":
    unittest.main()
