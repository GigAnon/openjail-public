"""Review findings 3, 8 and 9 (code part): uninstall under Podman and across both engines, `--version` and the build
identity, the offline bundle (README, pi/ in --with-project, the secrets warning)."""
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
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


GIT = shutil.which("git")


def git(cwd, *args, **env):
    e = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
         "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1", **env}
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=e)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class VersionCase(unittest.TestCase):
    """A script copy in a temp dir and a PATH with python3 and, when wanted, git (or a stub that logs its calls)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "python3").symlink_to(sys.executable)
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "LANG": "C.UTF-8"}

    def tearDown(self):
        self._tmp.cleanup()

    def with_git(self):
        if not GIT:
            self.skipTest("git not installed")
        (self.bin / "git").symlink_to(GIT)

    def copy(self, where, text=None):
        where.mkdir(parents=True, exist_ok=True)
        dst = where / "openjail"
        dst.write_bytes(SCRIPT.read_bytes() if text is None else text)
        dst.chmod(0o755)
        return dst

    def version(self, script, cwd=None, *args):
        return subprocess.run([sys.executable, str(script), *(args or ("--version",))], capture_output=True, text=True,
                              env=self.env, cwd=cwd or self.tmp)

    def checkout(self, where, tag="v9.1"):
        script = self.copy(where)
        git(where, "init", "-q")
        git(where, "add", "openjail")
        git(where, "commit", "-q", "-m", "one", GIT_COMMITTER_DATE="2026-03-04T10:00:00Z")
        git(where, "tag", tag)
        return script


class TestVersion(VersionCase):
    def test_a_git_checkout_reports_describe_and_the_commit_date(self):
        self.with_git()
        script = self.checkout(self.tmp / "co")
        r = self.version(script)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout, "openjail v9.1 (2026-03-04)\n")

    def test_commits_after_the_tag_and_a_dirty_tree_show(self):
        self.with_git()
        script = self.checkout(self.tmp / "co")
        script.write_text(script.read_text() + "\n# edit\n")
        self.assertEqual(self.version(script).stdout, "openjail v9.1-dirty (2026-03-04)\n")
        git(script.parent, "commit", "-q", "-am", "two", GIT_COMMITTER_DATE="2026-03-05T10:00:00Z")
        out = self.version(script).stdout
        self.assertRegex(out, r"^openjail v9\.1-1-g[0-9a-f]+ \(2026-03-05\)\n$")

    def test_a_copy_with_build_set_reports_it_without_git(self):
        script = self.copy(self.tmp / "bundle")
        script.write_text(script.read_text().replace('\nBUILD = ""\n', '\nBUILD = "v2.0-rc1-123-g6e2908b (2026-12-11)"\n'))
        r = self.version(script)
        self.assertEqual(r.stdout, "openjail v2.0-rc1-123-g6e2908b (2026-12-11)\n")

    def test_a_plain_copy_says_unknown(self):
        self.with_git()
        r = self.version(self.copy(self.tmp / "plain"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout, "openjail unknown (not a git checkout, not an exported bundle)\n")

    def test_no_git_installed_says_unknown(self):
        r = self.version(self.copy(self.tmp / "plain"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("openjail unknown (", r.stdout)

    def test_a_copy_inside_an_unrelated_repository_does_not_report_it(self):
        self.with_git()
        other = self.tmp / "other"
        other.mkdir()
        (other / "README").write_text("x")
        git(other, "init", "-q")
        git(other, "add", "README")
        git(other, "commit", "-q", "-m", "x")
        git(other, "tag", "unrelated-1")
        for where in (other / "tools", other):  # below the top of that repository; at its top but not tracked
            r = self.version(self.copy(where))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("openjail unknown (", r.stdout)
            self.assertNotIn("unrelated", r.stdout)

    def test_it_works_without_a_command_a_project_or_an_engine(self):
        r = self.version(SCRIPT, self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("openjail "))
        self.assertNotIn("Traceback", r.stderr)

    def test_build_still_takes_its_own_version_option(self):
        r = self.version(SCRIPT, None, "--dry-run", "build", "--version", "1.2.3")
        self.assertNotIn("openjail unknown", r.stdout)
        self.assertNotIn("1.2.3 (", r.stdout)  # not the script's version line
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_git_is_not_called_unless_asked(self):
        log = self.tmp / "gitlog"
        stub = self.bin / "git"
        stub.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nexit 1\n")
        stub.chmod(0o755)
        r = self.version(SCRIPT, None, "init", str(self.tmp / "jail"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("rev-parse", log.read_text() if log.exists() else "")  # (init reads git config, nothing else)
        self.version(SCRIPT)
        self.assertIn("rev-parse", log.read_text())

    def test_a_hanging_or_missing_git_is_not_a_traceback(self):
        import importlib.machinery
        import types
        loader = importlib.machinery.SourceFileLoader("openjail_under_test_version", str(SCRIPT))
        mod = types.ModuleType(loader.name)
        mod.__file__ = str(SCRIPT)
        sys.dont_write_bytecode = True
        loader.exec_module(mod)
        calls = []

        def hang(cmd, **kw):
            calls.append(kw.get("timeout"))
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        mod.subprocess = types.SimpleNamespace(run=hang, TimeoutExpired=subprocess.TimeoutExpired)
        self.assertEqual(mod.build_identity(), "")
        self.assertEqual(calls, [10])

        def missing(cmd, **kw):
            raise FileNotFoundError("git")
        mod.subprocess = types.SimpleNamespace(run=missing, TimeoutExpired=subprocess.TimeoutExpired)
        self.assertEqual(mod.build_identity(), "")


class ExportCase(VersionCase):
    def setUp(self):
        super().setUp()
        (self.bin / "docker").symlink_to(FAKE_DIR / "docker")
        self.state = self.tmp / "state.json"
        self.state.write_text(json.dumps({"images": {IMG: {"labels": GOOD_LABELS, "id": "sha256:" + "c" * 64}}}))
        self.env.update(OPENJAIL_ENGINE="docker", FAKE_ENGINE_STATE=str(self.state))

    def export(self, script, *args, out=None):
        out = out or self.tmp / "bundle.tar"
        r = subprocess.run([sys.executable, str(script), "export", "-o", str(out), *args], capture_output=True,
                           text=True, env=self.env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r, out

    def member(self, out, name):
        with tarfile.open(out) as tar:
            return tar.extractfile(f"openjail-bundle/{name}").read()


class TestExportIdentity(ExportCase):
    def test_the_bundled_script_carries_the_checkouts_identity_and_nothing_else_changes(self):
        self.with_git()
        script = self.checkout(self.tmp / "co")
        before = sorted(p.name for p in script.parent.iterdir())
        _r, out = self.export(script)
        bundled = self.member(out, "openjail")
        src = script.read_bytes()
        self.assertNotEqual(bundled, src)
        a, b = src.decode().splitlines(), bundled.decode().splitlines()
        self.assertEqual(len(a), len(b))
        self.assertEqual([(x, y) for x, y in zip(a, b) if x != y],
                         [('BUILD = ""', 'BUILD = "v9.1 (2026-03-04)"')])
        self.assertEqual(sorted(p.name for p in script.parent.iterdir()), before)  # no temp copy left beside it
        with tarfile.open(out) as tar:
            self.assertEqual(tar.getmember("openjail-bundle/openjail").mode, 0o755)
        readme = self.member(out, "README.md").decode()
        self.assertIn("openjail script: v9.1 (2026-03-04)", readme)

    def test_the_bundled_script_reports_it_and_keeps_it_when_exported_again(self):
        self.with_git()
        _r, out = self.export(self.checkout(self.tmp / "co"))
        unpacked = self.tmp / "unpacked"
        unpacked.mkdir()
        script = unpacked / "openjail"
        script.write_bytes(self.member(out, "openjail"))
        script.chmod(0o755)
        self.assertEqual(self.version(script).stdout, "openjail v9.1 (2026-03-04)\n")
        _r, out2 = self.export(script, out=self.tmp / "second.tar")
        self.assertEqual(self.member(out2, "openjail"), script.read_bytes())
        self.assertIn("openjail script: v9.1 (2026-03-04)", self.member(out2, "README.md").decode())

    def test_without_an_identity_the_script_is_unchanged_and_the_readme_says_unknown(self):
        script = self.copy(self.tmp / "plain")
        _r, out = self.export(script)
        self.assertEqual(self.member(out, "openjail"), script.read_bytes())
        self.assertIn("openjail script: unknown (not a git checkout", self.member(out, "README.md").decode())


class TestExportWithProject(ExportCase):
    def setUp(self):
        super().setUp()
        self.log = self.tmp / "log"
        self.env["FAKE_ENGINE_LOG"] = str(self.log)
        self.script = self.copy(self.tmp / "tool")
        self.jail = self.tmp / "jail"
        r = subprocess.run([sys.executable, str(self.script), "init", str(self.jail)], capture_output=True, text=True,
                           env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        (self.jail / "config" / "Dockerfile").write_text("ARG BASE\nFROM ${BASE}\n")
        (self.jail / "opencode").mkdir()
        (self.jail / "opencode" / "opencode.json").write_text("{}")

    def toml(self, text):
        (self.jail / "config" / "openjail.toml").write_text(text)

    def project_export(self, *extra, dry=False):
        """export --with-project; the fake's build adds no image, so the first run's `docker build -t TAG` tells
        the tag to put in its state."""
        out = self.tmp / "bundle.tar"
        args = [sys.executable, str(self.script), *(["--dry-run"] if dry else []), "-C", str(self.jail), "export",
                "--with-project", "-o", str(out), *extra]
        r = subprocess.run(args, capture_output=True, text=True, env=self.env, cwd=self.tmp)
        build = [l for l in self.log.read_text().splitlines() if l.startswith("docker build ")]
        if build and not dry and r.returncode:
            tag = build[-1].split(" -t ")[1].split()[0]
            st = json.loads(self.state.read_text())
            st["images"][tag] = {"labels": GOOD_LABELS, "id": "sha256:" + "f" * 64}
            self.state.write_text(json.dumps(st))
            r = subprocess.run(args, capture_output=True, text=True, env=self.env, cwd=self.tmp)
        return r, out

    def test_the_pi_folder_is_packed_when_there_is_one(self):
        (self.jail / "pi" / "skills").mkdir(parents=True)
        (self.jail / "pi" / "models.json").write_text("{}")
        (self.jail / "pi" / "skills" / "s.md").write_text("skill")
        r, out = self.project_export()
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(out) as tar:
            names = set(tar.getnames())
        for n in ("project/config/openjail.toml", "project/config/Dockerfile", "project/opencode/opencode.json",
                  "project/pi/models.json", "project/pi/skills/s.md", "project/workspace"):
            self.assertIn(f"openjail-bundle/{n}", names)
        self.assertIn("`opencode/` and `pi/` if", self.member(out, "README.md").decode())

    def test_without_a_pi_folder_none_is_packed(self):
        r, out = self.project_export()
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(out) as tar:
            self.assertFalse([n for n in tar.getnames() if "/project/pi" in n])

    def test_secrets_in_the_toml_are_named_without_their_values(self):
        self.toml('web_password = "hunter2-web"\n[env]\nANTHROPIC_API_KEY = "sk-secret-1"\nGH_TOKEN = "tok-2"\n'
                  'EDITOR = "vim-plain"\n')
        r, out = self.project_export()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: --with-project copies config/openjail.toml as it is", r.stderr)
        self.assertIn("web_password, ANTHROPIC_API_KEY, GH_TOKEN", r.stderr)
        self.assertNotIn("EDITOR", r.stderr.split("warning:")[1].split("\n")[0])
        for value in ("hunter2-web", "sk-secret-1", "tok-2"):
            self.assertNotIn(value, r.stderr)
            self.assertNotIn(value, r.stdout)
        with tarfile.open(out) as tar:  # not stripped: the template is complete
            toml = tar.extractfile("openjail-bundle/project/config/openjail.toml").read().decode()
        self.assertIn("hunter2-web", toml)

    def test_the_warning_is_printed_in_a_dry_run_too(self):
        self.toml('[env]\nMY_SECRET = "s3"\n')
        r, out = self.project_export(dry=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("MY_SECRET", r.stderr)
        self.assertNotIn("s3", r.stderr.replace("--with-project", ""))
        self.assertFalse(out.exists())

    def test_no_warning_without_secrets(self):
        self.toml('[env]\nEDITOR = "vim"\n')
        r, _out = self.project_export()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("warning", r.stderr)


class TestOfflineReadme(ExportCase):
    def readme(self):
        _r, out = self.export(self.copy(self.tmp / "tool"))
        return self.member(out, "README.md").decode()

    def test_it_covers_podman_and_the_other_agents(self):
        t = self.readme()
        for s in ("Docker (your user", "Podman", "Python 3.11+", "Image contents", "`openjail --pi run`",
                  "`openjail --claude run`", "`openjail doctor`", "`openjail --version`"):
            self.assertIn(s, t)

    def test_every_command_it_names_is_in_the_parser(self):
        import re
        helptext = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True,
                                  env=self.env).stdout
        sub = set(re.search(r"\{([a-z,-]+)\}", helptext).group(1).split(","))
        flags = set(re.findall(r"(?<![\w-])(-{1,2}[A-Za-z-]+)", helptext))
        named = 0
        for span in re.findall(r"`(openjail [^`]*)`", self.readme()):
            toks = span.split()[1:]
            while toks and toks[0].startswith("-"):
                self.assertIn(toks.pop(0), flags, span)
                if toks and toks[0] in ("~/myproject",):  # the argument of -C
                    toks.pop(0)
            if toks:
                self.assertIn(toks[0], sub, span)
            named += 1
        self.assertGreater(named, 6)


if __name__ == "__main__":
    unittest.main()
