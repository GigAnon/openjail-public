"""One container and one home per project, whatever agent (opencode, Claude Code, Pi) a command runs.

The openjail CLI against the fake engine (tests/cli/fake), one engine on PATH. The default image of the fake holds all
three agents (SmokeCase's GOOD_LABELS); a case that needs another image rewrites its labels.
"""
import hashlib
import json
import shlex
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_smoke import GOOD_LABELS, IMG  # noqa: E402
from test_scen_b import BCase  # noqa: E402

ALL = "opencode,claude,pi"
PI_ONLY = {"openjail.opencode": "0", "openjail.pi": "1"}
NO_CLAUDE = {"openjail.pi": "1", "org.opencontainers.image.version": "1"}
OPENCODE_ONLY = {"org.opencontainers.image.version": "1"}
OLD_NOTE = "made by an older openjail"


def labels_of(argv):
    return [argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "--label"]


class Merged(BCase):
    def runs(self):
        return [shlex.split(c)[1:] for c in self.calls() if c.startswith("docker run ")]

    def execs(self):
        return [shlex.split(c)[1:] for c in self.calls() if c.startswith("docker exec ")]

    def stops(self):
        return [c.split()[2] for c in self.calls() if c.startswith("docker stop ")]

    def set_image_labels(self, labels):
        self.edit_state(lambda st: st["images"][IMG].update(labels=labels))

    def project_hash(self):
        return json.loads(self.oj("info", "--json").stdout)["project"]["hash"]

    def add_container(self, name, labels, running=True):
        h = self.project_hash()

        def edit(st):
            st.setdefault("containers", []).append({
                "name": name, "id": hashlib.sha256(name.encode()).hexdigest(), "image": IMG, "running": running, "rm": True,
                "labels": {"openjail": "1", "openjail.project": h, "openjail.role": "server",
                           "openjail.path": str(self.jail), **labels},
                "created": "2026-12-17T10:00:00Z", "ports": {}, "env": [], "mounts": []})
        self.edit_state(edit)

    def add_legacy(self, name="openjail-pi-jail-0a0a", tool="pi", **labels):
        self.add_container(name, {"openjail.tool": tool, **labels})
        return name

    def tool_cfgs(self):
        """A config folder for each agent, found without flags: the jail's opencode/ and pi/, and the toml's claude one."""
        (self.jail / "opencode").mkdir()
        (self.jail / "opencode" / "opencode.jsonc").write_text("{}\n")
        (self.jail / "pi").mkdir()
        (self.jail / "pi" / "models.json").write_text("{}\n")
        cl = Path(self._tmp.name) / "claude-cfg"
        cl.mkdir()
        (cl / "settings.json").write_text("{}\n")
        self.env["OPENJAIL_CLAUDE_CONFIG_DIR"] = str(cl)
        return cl


class TestOneContainer(Merged):
    def test_serve_then_every_agents_serve_finds_it(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        (c,) = self.containers()
        for flag in ("--claude", "--pi"):
            r = self.oj(flag, "serve")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"already running: {c['name']}", r.stdout)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(len(self.containers()), 1)

    def test_a_container_started_by_claude_or_pi_is_found_by_opencode(self):
        for flag in ("--claude", "--pi"):
            with self.subTest(flag=flag):
                self.assertEqual(self.oj(flag, "serve").returncode, 0)
                (c,) = self.containers()
                self.assertTrue(c["name"].startswith("openjail-jail-"), c["name"])  # no agent in the name
                r = self.oj("serve")
                self.assertIn(f"already running: {c['name']}", r.stdout)
                self.assertEqual(self.oj("stop").returncode, 0)

    def test_labels_list_the_agents_of_the_image_and_not_openjail_tool(self):
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        labels = labels_of(self.runs()[0])
        self.assertIn(f"openjail.tools={ALL}", labels)
        self.assertFalse([x for x in labels if x.startswith("openjail.tool=")], labels)
        for keep in ("openjail=1", "openjail.role=server"):
            self.assertIn(keep, labels)
        for prefix in ("openjail.project=", "openjail.path=", "openjail.fp="):
            self.assertTrue(any(x.startswith(prefix) for x in labels), prefix)

    def test_the_tools_label_follows_the_image(self):
        for labels, want in ((PI_ONLY, "pi"), (NO_CLAUDE, "opencode,pi"), (OPENCODE_ONLY, "opencode"),
                             ({"openjail.claude": "1"}, "opencode,claude")):
            with self.subTest(want=want):
                self.set_image_labels(labels)
                flag = ["--pi"] if labels is PI_ONLY else []
                self.assertEqual(self.oj(*flag, "serve").returncode, 0)
                self.assertIn(f"openjail.tools={want}", labels_of(self.runs()[-1]))
                self.assertEqual(self.oj("stop").returncode, 0)

    def test_claude_pi_and_opencode_exec_into_the_same_container(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        (c,) = self.containers()
        name = c["name"]
        for args, last in ((("claude", "-p", "x"), [name, "claude", "-p", "x"]),
                           (("pi", "-p", "x"), [name, "pi", "-p", "x"]),  # print mode: no tmux, run directly
                           (("opencode", "x"), [name, "opencode", "x"])):
            with self.subTest(args=args):
                self.log.write_text("")
                r = self.oj(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual([x for x in self.runs()], [])
                self.assertEqual(self.execs()[-1][-len(last):], last)
        self.assertEqual(len(self.containers()), 1)

    def test_opencode_without_a_container_starts_the_project_container_and_leaves_it_running(self):
        r = self.oj("opencode", "a")
        self.assertEqual(r.returncode, 0, r.stderr)
        (run,) = self.runs()
        self.assertIn("openjail.role=server", labels_of(run))
        self.assertNotIn("openjail.role=tui", labels_of(run))
        self.assertIn("-d", run)
        self.assertNotIn("sh -c", " ".join(run))  # no throwaway `sh -c SEED exec opencode`
        (c,) = self.containers()
        self.assertTrue(c["running"])
        name = c["name"]
        calls = self.calls()
        self.assertIn(f"docker exec {name} opencode service start", calls)
        self.assertEqual(self.execs()[-1], ["exec", "-i", "-w", "/workspace", name, "opencode", "a"])
        self.assertEqual(len(self.runs()), 1)

    def test_opencode_options_apply_when_it_creates_the_container(self):
        r = self.oj("-e", "FOO=1", "--gpu", "amd", "opencode")
        self.assertEqual(r.returncode, 0, r.stderr)
        run = self.runs()[0]
        self.assertIn("FOO", [run[i + 1] for i, x in enumerate(run[:-1]) if x == "-e"])
        self.assertTrue(any(x.startswith("/dev/kfd") for x in run[:-1] if x != "--device"), run)
        self.assertNotIn("ignored", r.stderr)

    def test_a_second_opencode_attaches_and_creates_nothing(self):
        self.assertEqual(self.oj("opencode").returncode, 0)
        r = self.oj("opencode")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(len(self.containers()), 1)


class TestImageWithoutAnAgent(Merged):
    def test_a_missing_agent_is_refused_for_that_agent_only(self):
        self.set_image_labels(NO_CLAUDE)
        r = self.oj("--claude", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"{IMG} has no Claude Code: rebuild with `openjail build --claude`", r.stderr)
        self.assertEqual(self.runs(), [])
        for args in (("serve",), ("--pi", "serve")):
            self.assertEqual(self.oj(*args).returncode, 0)
            self.assertEqual(self.oj("stop").returncode, 0)

    def test_each_message_is_the_one_of_before(self):
        cases = ((OPENCODE_ONLY, ("--pi", "serve"), f"{IMG} has no Pi: rebuild with `openjail build --pi`"),
                 (PI_ONLY, ("serve",), f"{IMG} has no opencode (a Pi-only image"),
                 ({"openjail.pi": "1"}, ("claude",), f"{IMG} has no Claude Code: rebuild"))
        for labels, args, msg in cases:
            with self.subTest(args=args):
                self.set_image_labels(labels)
                r = self.oj(*args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(msg, r.stderr)
                self.assertEqual(self.runs(), [])

    def test_a_running_container_whose_image_lacks_the_agent_refuses_it_too(self):
        self.set_image_labels(NO_CLAUDE)
        self.assertEqual(self.oj("serve").returncode, 0)
        self.assertIn("openjail.tools=opencode,pi", labels_of(self.runs()[0]))
        for args in (("--claude", "serve"), ("claude",), ("--claude", "join")):
            with self.subTest(args=args):
                self.log.write_text("")
                r = self.oj(*args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("has no Claude Code: rebuild with `openjail build --claude`", r.stderr)
                self.assertEqual(self.execs(), [])  # nothing runs in the container
        r = self.oj("--pi", "serve")  # the agents it holds still work
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_running_container_made_before_the_image_gained_the_agent_asks_for_a_reload(self):
        self.set_image_labels(OPENCODE_ONLY)
        self.assertEqual(self.oj("serve").returncode, 0)
        self.set_image_labels(GOOD_LABELS)  # rebuilt with Claude Code since
        r = self.oj("claude")
        self.assertNotEqual(r.returncode, 0)  # the container's own label is what it holds
        self.assertIn("has no Claude Code", r.stderr)
        self.assertEqual(self.oj("reload").returncode, 0)
        self.assertEqual(self.oj("claude").returncode, 0)

    def test_reload_of_a_pi_only_image_needs_no_flag(self):
        self.set_image_labels(PI_ONLY)
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.containers()), 1)
        self.assertEqual(len(self.runs()), 2)


class TestOneHome(Merged):
    def home(self):
        (base,) = list((self.home / ".local/share/openjail").iterdir())
        return base / "home"

    def test_every_agent_uses_the_one_home_and_creates_no_other(self):
        for args in ((), ("--claude",), ("--pi",)):
            self.assertEqual(self.oj(*args, "serve").returncode, 0)
            self.assertEqual(self.oj("stop").returncode, 0)
        base = self.home / ".local/share/openjail"
        (project,) = list(base.iterdir())
        self.assertEqual(sorted(p.name for p in project.iterdir()), ["hardening", "home", "path", "tmp"])
        for run in self.runs():
            vols = [run[i + 1] for i, x in enumerate(run[:-1]) if x == "-v"]
            self.assertIn(f"{project}/home:/home/openjail", vols)

    def test_the_home_has_the_mountpoints_of_every_agent_in_the_image(self):
        self.tool_cfgs()
        self.assertEqual(self.oj("--claude", "serve").returncode, 0)
        home = next((self.home / ".local/share/openjail").iterdir()) / "home"
        self.assertTrue((home / ".config/opencode/opencode.jsonc").is_file())
        self.assertTrue((home / ".claude/settings.json").is_file())
        self.assertTrue((home / ".pi/agent/models.json").is_file())
        self.assertTrue((home / ".pi/agent/settings.json").is_file())  # Pi's settings, generated at each start

    def test_pi_settings_are_written_when_a_claude_command_creates_the_container(self):
        self.assertEqual(self.oj("--claude", "serve").returncode, 0)
        self.assertTrue((self.home / ".local/share/openjail").is_dir())
        home = next((self.home / ".local/share/openjail").iterdir()) / "home"
        self.assertTrue((home / ".pi/agent/settings.json").is_file())

    def test_an_image_without_pi_gets_no_pi_folder_or_settings(self):
        self.set_image_labels(NO_CLAUDE | {"openjail.pi": "0"})
        self.assertEqual(self.oj("serve").returncode, 0)
        home = next((self.home / ".local/share/openjail").iterdir()) / "home"
        self.assertFalse((home / ".pi").exists())
        self.assertFalse((home / ".claude").exists())
        self.assertTrue((home / ".config/opencode").is_dir())

    def test_the_symlink_refusal_covers_every_agents_folder(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        self.assertEqual(self.oj("stop").returncode, 0)
        home = next((self.home / ".local/share/openjail").iterdir()) / "home"
        target = Path(self._tmp.name) / "target"
        target.mkdir()
        for rel in (".claude", ".pi", ".config/opencode"):
            with self.subTest(rel=rel):
                shutil.rmtree(home / rel)
                (home / rel).symlink_to(target)
                r = self.oj("--claude", "serve")  # a Claude command also prepares Pi's and opencode's folders
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("symlink", r.stderr)
                (home / rel).unlink()
        self.assertEqual(list(target.iterdir()), [])


class TestHomesOfAnOlderOpenjail(Merged):
    """The first start merges claude-home and pi-home into home (migrate_homes), after the old containers stopped."""

    def old_homes(self):
        base = self.home / ".local" / "share" / "openjail" / self.project_hash()
        (base / "claude-home" / ".claude").mkdir(parents=True)
        (base / "claude-home" / ".claude.json").write_text("login")
        (base / "pi-home" / ".pi" / "agent").mkdir(parents=True)
        (base / "pi-home" / ".pi" / "agent" / "auth.json").write_text("key")
        (base / "pi-home" / ".config" / "openchamber").mkdir(parents=True)
        (base / "pi-home" / ".config" / "openchamber" / "settings.json").write_text("{}")
        return base

    def test_serve_merges_them_once_and_says_so(self):
        base = self.old_homes()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("merged claude-home into home", r.stderr)
        self.assertIn("merged pi-home into home", r.stderr)
        self.assertEqual((base / "home" / ".claude.json").read_text(), "login")
        self.assertEqual((base / "home" / ".pi" / "agent" / "auth.json").read_text(), "key")
        self.assertTrue((base / "home" / ".config" / "openchamber-pi" / "settings.json").is_file())
        self.assertTrue((base / "claude-home").is_symlink() and (base / "pi-home").is_symlink())
        self.assertTrue((base / "merged").is_file())
        self.assertEqual(self.oj("stop").returncode, 0)
        r = self.oj("serve")
        self.assertNotIn("merged", r.stderr)

    def test_a_dry_run_and_info_change_nothing(self):
        base = self.old_homes()
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would merge", r.stdout + r.stderr)
        self.assertEqual(self.oj("info").returncode, 0)
        self.assertTrue((base / "claude-home" / ".claude.json").is_file())
        self.assertFalse((base / "merged").exists())

    def test_claude_and_pi_commands_find_their_logins_after_it(self):
        base = self.old_homes()
        r = self.oj("--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        home_mount = next(x for run in self.runs() for x in run if x.endswith(":/home/openjail"))
        self.assertEqual(home_mount, f"{base / 'home'}:/home/openjail")
        self.assertTrue((base / "home" / ".claude.json").is_file())


class TestMountsAndFingerprint(Merged):
    def vols(self, argv):
        return [argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "-v"]

    def test_mounts_are_the_union_over_the_agents_of_the_image(self):
        cl = self.tool_cfgs()
        for args in ((), ("--claude",), ("--pi",)):  # the same mounts whatever agent creates the container
            with self.subTest(args=args):
                self.assertEqual(self.oj(*args, "serve").returncode, 0)
                vols = self.vols(self.runs()[-1])
                self.assertIn(f"{(self.jail / 'opencode' / 'opencode.jsonc').resolve()}:/home/openjail/.config/opencode/opencode.jsonc:ro", vols)
                self.assertIn(f"{(cl / 'settings.json').resolve()}:/home/openjail/.claude/settings.json:ro", vols)
                self.assertIn(f"{(self.jail / 'pi' / 'models.json').resolve()}:/home/openjail/.pi/agent/models.json:ro", vols)
                self.assertEqual(self.oj("stop").returncode, 0)

    def test_an_agent_not_in_the_image_has_no_mounts(self):
        self.tool_cfgs()
        self.set_image_labels(PI_ONLY)
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        vols = " ".join(self.vols(self.runs()[0]))
        self.assertIn("/home/openjail/.pi/agent/models.json", vols)
        self.assertNotIn("/.claude/", vols)
        self.assertNotIn("/.config/opencode/", vols)

    def test_config_dir_names_the_config_of_the_agent_the_command_runs(self):
        other = Path(self._tmp.name) / "other-pi"
        other.mkdir()
        (other / "AGENTS.md").write_text("x\n")
        self.tool_cfgs()
        self.assertEqual(self.oj("--pi", "--config-dir", str(other), "serve").returncode, 0)
        vols = self.vols(self.runs()[0])
        self.assertIn(f"{(other / 'AGENTS.md').resolve()}:/home/openjail/.pi/agent/AGENTS.md:ro", vols)
        self.assertFalse(any("models.json" in v for v in vols))  # the jail's pi/ folder is not the one given
        self.assertTrue(any(v.endswith(":/home/openjail/.claude/settings.json:ro") for v in vols))  # Claude's: its own
        self.assertTrue(any(v.endswith("/.config/opencode/opencode.jsonc:ro") for v in vols))  # opencode's: its own

    def test_a_missing_config_root_of_one_agent_leaves_the_others_mounted(self):
        (self.jail / "pi").mkdir()
        (self.jail / "pi" / "models.json").write_text("{}\n")
        self.assertEqual(self.oj("serve").returncode, 0)  # no opencode, no Claude Code config on this host
        vols = self.vols(self.runs()[0])
        self.assertTrue(any(v.endswith(":/home/openjail/.pi/agent/models.json:ro") for v in vols))
        self.assertFalse(any("/.claude/" in v or "/.config/opencode/" in v for v in vols))

    def test_the_fingerprint_moves_with_any_agents_config(self):
        cl = self.tool_cfgs()
        changes = (("opencode", lambda: (self.jail / "opencode" / "opencode.jsonc").write_text('{"a": 1}\n')),
                   ("claude", lambda: (cl / "settings.json").write_text('{"a": 1}\n')),
                   ("pi", lambda: (self.jail / "pi" / "models.json").write_text('{"a": 1}\n')),
                   ("pi settings", lambda: (self.jail / "pi" / "settings.json").write_text('{"theme": "x"}\n')))
        for name, change in changes:
            with self.subTest(change=name):
                self.assertEqual(self.oj("serve").returncode, 0)
                r = self.oj("--pi", "serve")  # nothing changed: no warning, whatever the agent
                self.assertNotIn("different workspace/config", r.stderr)
                change()
                for flag in ((), ("--claude",), ("--pi",)):
                    r = self.oj(*flag, "serve")
                    self.assertIn("was started with a different workspace/config", r.stderr, flag)
                    self.assertIn("`openjail reload` to apply", r.stderr)
                self.assertEqual(self.oj("reload").returncode, 0)
                self.assertEqual(self.oj("stop").returncode, 0)

    def test_the_fingerprint_of_a_dry_run_is_the_active_agents_only(self):
        # the image cannot be inspected in a dry run: only the agent the command runs is known
        cl = self.tool_cfgs()
        a = self.oj("--dry-run", "serve").stdout
        (cl / "settings.json").write_text('{"a": 1}\n')
        self.assertEqual(self.oj("--dry-run", "serve").stdout.split("openjail.fp=")[1].split()[0],
                         a.split("openjail.fp=")[1].split()[0])


class TestLegacyContainers(Merged):
    def test_they_are_stopped_automatically_with_a_message_before_the_new_container_starts(self):
        legacy = self.add_legacy("openjail-pi-jail-0a0a", "pi")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stopping 1 container(s) of this project made by an older openjail: openjail-pi-jail-0a0a (pi)",
                      r.stderr)
        calls = self.calls()
        stop = calls.index(f"docker stop {legacy}")
        run = next(i for i, c in enumerate(calls) if c.startswith("docker run "))
        self.assertLess(stop, run)
        self.assertEqual([c["name"] for c in self.containers() if c["name"] == legacy], [])
        self.assertEqual(len(self.containers()), 1)

    def test_every_kind_of_legacy_container_is_recognised(self):
        self.add_legacy("openjail-jail-aaaa", "opencode")  # label openjail.tool
        self.add_container("openjail-claude-jail-bbbb", {})  # a name prefix only
        self.add_container("openjail-jail-cccc", {"openjail.role": "tui"})  # a throwaway TUI
        r = self.oj("--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stopping 3 container(s) of this project made by an older openjail", r.stderr)
        self.assertEqual(sorted(self.stops()), ["openjail-claude-jail-bbbb", "openjail-jail-aaaa", "openjail-jail-cccc"])
        self.assertEqual(len(self.containers()), 1)

    def test_pi_windows_and_what_ends_are_said_before_stopping(self):
        self.add_legacy()
        self.add_exec("list-windows", stdout="0|pi|pi|running\n1|pi|node|running\n")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("openjail-pi-jail-0a0a: ending 2 Pi window(s) running in tmux", r.stderr)
        self.assertLess(r.stderr.index("stopping 1 container(s)"), r.stderr.index("ending 2 Pi window(s)"))

    def test_a_name_that_only_looks_like_a_legacy_one_is_not(self):
        # a project called claude-x: its new container is openjail-claude-x-<hex>, and carries openjail.tools
        self.add_container("openjail-claude-jail-1234", {"openjail.tools": ALL, "openjail.fp": "x"})
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("older openjail", r.stderr)
        self.assertIn("already running: openjail-claude-jail-1234", r.stdout)
        self.assertEqual(self.runs(), [])

    def test_a_legacy_container_is_never_the_projects_container(self):
        legacy = self.add_legacy()
        for args in (("exec", "ls"), ("bash",), ("join",), ("logs",)):
            with self.subTest(args=args):
                r = self.oj(*args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("name needed; running for this project: none", r.stderr)
                self.assertIn(legacy, r.stderr)
                self.assertIn("older openjail", r.stderr)
        self.assertEqual(self.execs(), [])

    def test_info_and_list_show_it_and_stop_and_uninstall_still_reach_it(self):
        legacy = self.add_legacy()
        info = json.loads(self.oj("info", "--json").stdout)
        (row,) = info["running"]
        self.assertEqual((row["name"], row["tools"], row["legacy"], row["current_config"]), (legacy, ["pi"], True, None))
        text = self.oj("info").stdout
        self.assertIn(f"running    {legacy} (docker, pi, server, running since", text)
        self.assertIn("made by an older openjail: stopped at the next start", text)
        rows = {l.split()[0]: l.split() for l in self.oj("list").stdout.splitlines()[1:]}
        self.assertEqual(rows[legacy][1:4], ["docker", "pi", "(old)"])
        u = self.oj("uninstall")  # not a terminal: it lists and removes nothing
        self.assertIn(f"  {legacy}  (", u.stdout)
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.stops(), [legacy])
        self.assertEqual(self.containers(), [])

    def test_stop_stops_the_project_container_and_a_legacy_one_together(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        (new,) = [c["name"] for c in self.containers()]
        legacy = self.add_legacy()
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(self.stops()), sorted([new, legacy]))

    def test_reload_stops_legacy_ones_when_it_starts_the_container(self):
        legacy = self.add_legacy()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(legacy, self.stops())
        self.assertEqual(len(self.runs()), 1)

    def test_a_failed_stop_of_a_legacy_container_starts_nothing(self):
        legacy = self.add_legacy()
        self.add_fail(rf"^docker stop {legacy}$", rc=1, stderr="busy\n")
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"stop {legacy} failed", r.stderr)
        self.assertEqual(self.runs(), [])

    def test_a_dry_run_stops_nothing(self):
        self.add_legacy()
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("older openjail", r.stderr)
        self.assertEqual(self.stops(), [])


class TestStopAndReload(Merged):
    def test_agent_flags_are_ignored_with_one_note_on_stderr(self):
        for flag in ("--claude", "--pi"):
            for cmd in ("stop", "reload"):
                with self.subTest(flag=flag, cmd=cmd):
                    self.assertEqual(self.oj("serve").returncode, 0)
                    (c,) = self.containers()
                    r = self.oj(flag, cmd)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    note = f"note: {flag} ignored: one container serves every agent of this project"
                    self.assertEqual(r.stderr.splitlines().count(note), 1, r.stderr)
                    self.assertIn(f"docker stop {c['name']}", self.calls())
                    if self.containers():  # reload started a new one
                        self.assertEqual(self.oj("stop").returncode, 0)

    def test_no_note_without_a_flag(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        r = self.oj("reload")
        self.assertNotIn("ignored", r.stderr)

    def test_reload_says_what_it_ends_before_stopping(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        (c,) = self.containers()
        self.add_exec("list-windows", stdout="0|pi|pi|running\n")
        self.add_exec("pgrep -x claude", stdout="12\n34\n56\n")
        self.log.write_text("")
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        err = r.stderr
        for line in (f"{c['name']}: ending 1 Pi window(s)", f"{c['name']}: ending 3 running Claude Code session(s)",
                     f"{c['name']}: the opencode service restarts"):
            self.assertIn(line, err)
        calls = self.calls()
        self.assertIn(f"docker exec {c['name']} pgrep -x claude", calls)
        self.assertLess(calls.index(f"docker exec {c['name']} pgrep -x claude"), calls.index(f"docker stop {c['name']}"))

    def test_reload_with_no_claude_sessions_and_no_pgrep_says_nothing_about_them(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        self.add_exec("pgrep -x claude", rc=127, stderr="exec: pgrep: not found\n")
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Claude Code session", r.stderr)

    def test_reload_of_an_image_without_opencode_does_not_mention_the_service(self):
        self.set_image_labels(PI_ONLY)
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        r = self.oj("--pi", "reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("opencode service", r.stderr)

    def test_reload_refuses_before_stopping_when_the_agent_is_not_in_the_container(self):
        self.set_image_labels(NO_CLAUDE)
        self.assertEqual(self.oj("serve").returncode, 0)
        self.set_image_labels(NO_CLAUDE)
        self.log.write_text("")
        r = self.oj("--claude", "reload")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has no Claude Code", r.stderr)
        self.assertEqual(self.stops(), [])
        self.assertEqual(len(self.containers()), 1)


class TestReporting(Merged):
    def test_list_has_a_tools_column(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        r = self.oj("list")
        head = r.stdout.splitlines()[0].split()
        self.assertEqual(head[:5], ["NAMES", "ENGINE", "TOOLS", "ROLE", "PATH"])
        (c,) = self.containers()
        row = next(l for l in r.stdout.splitlines() if c["name"] in l).split()
        self.assertEqual(row[2], ALL)

    def test_info_json_shape(self):
        self.tool_cfgs()
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        i = json.loads(self.oj("--pi", "info", "--json").stdout)
        self.assertEqual(i["project"]["tool"], "pi")
        self.assertEqual(i["project"]["tools"], ["opencode", "claude", "pi"])
        dirs = i["state"]["dirs"]
        self.assertEqual([(d["name"], d["container"], d["used_by"]) for d in dirs],
                         [("home", "/home/openjail", "all"), ("tmp", "/tmp", "all")])
        self.assertTrue(dirs[0]["host"].endswith(f"/{i['project']['hash']}/home"))
        m = i["mounts"]
        self.assertEqual([c["tool"] for c in m["configs"]], ["opencode", "claude", "pi"])
        by = {c["tool"]: c for c in m["configs"]}
        self.assertEqual(by["pi"]["source"], "the jail's pi/ folder")
        self.assertEqual([e["container"] for e in by["pi"]["entries"]], ["/home/openjail/.pi/agent/models.json"])
        self.assertEqual([e["container"] for e in by["claude"]["entries"]], ["/home/openjail/.claude/settings.json"])
        self.assertEqual(m["config_root"], by["pi"]["root"])  # the keys of before describe the agent the command runs
        self.assertEqual(m["config_source"], by["pi"]["source"])
        self.assertEqual([e["container"] for e in m["config_entries"]], [e["container"] for e in by["pi"]["entries"]])
        (run,) = i["running"]
        self.assertEqual((run["tools"], run["legacy"], run["current_config"]), (["opencode", "claude", "pi"], False, True))
        self.assertNotIn("tool", run)
        self.assertNotIn("claude-home", [d["name"] for d in dirs])

    def test_info_for_an_image_without_pi_lists_only_the_agents_it_holds(self):
        self.set_image_labels(NO_CLAUDE | {"openjail.pi": "0"})
        i = json.loads(self.oj("info", "--json").stdout)
        self.assertEqual(i["project"]["tools"], ["opencode"])
        self.assertEqual([c["tool"] for c in i["mounts"]["configs"]], ["opencode"])

    def test_info_text_names_each_agents_config_root_when_there_are_several(self):
        self.tool_cfgs()
        t = self.oj("info").stdout
        for who in ("opencode: ", "Claude Code: ", "Pi: "):
            self.assertIn(f"config     {who}", t)
        self.assertIn("  home         -> /home/openjail", t)
        self.assertNotIn("claude-home", t)

    def test_doctor_checks_the_config_root_of_every_agent_in_the_image(self):
        self.tool_cfgs()
        self.add_exec("getent hosts host.docker.internal", stdout="172.17.0.1 host.docker.internal\n")
        r = self.oj("doctor")
        for who in ("opencode", "Claude Code", "Pi"):
            self.assertIn(f"config root ({who})", r.stdout)

    def test_doctor_with_one_agent_keeps_the_plain_name(self):
        self.set_image_labels(OPENCODE_ONLY)
        self.add_exec("getent hosts host.docker.internal", stdout="172.17.0.1 host.docker.internal\n")
        r = self.oj("doctor")
        self.assertIn("config root:", r.stdout)
        self.assertNotIn("config root (", r.stdout)

    def test_audit_says_the_credentials_share_one_home(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        r = self.oj("audit", "--json")
        rows = [x for x in json.loads(r.stdout)["results"] if "share one home" in x["what"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["level"], "INFO")
        self.assertIn("opencode, Claude Code, Pi", rows[0]["what"])
        self.assertIn("by design", rows[0]["detail"])

    def test_the_git_identity_hint_does_not_name_per_agent_homes(self):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text('[env]\nGIT_AUTHOR_NAME = "x"\n')
        r = self.oj("doctor")
        hint = next(l for l in r.stdout.splitlines() if "git identity" in l and "missing" in l)
        self.assertIn("missing GIT_AUTHOR_EMAIL", hint)
        self.assertNotIn("each have their own", hint)
        self.assertNotIn("agent's home", hint)


if __name__ == "__main__":
    unittest.main()
