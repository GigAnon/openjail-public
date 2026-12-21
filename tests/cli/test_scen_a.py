"""Fake-engine cases 31 to 43 of tests/cli/INVENTORY.md (section 8): the openjail CLI against the scripted engine in
tests/cli/fake, in an isolated HOME (SmokeCase from test_fake_smoke.py).

Each command is a real subprocess with stdin closed (so openjail sees no terminal), except where a case says
otherwise. Engine calls are read from the call log; state changes are made by editing the state JSON between calls.
Cases 39 and 43 need more: a pty for the Pi tmux path, and an in-process load of the script for the web password
flow (the probe that would open a socket to the container, and the 10 one-second retries, are patched).
"""
import argparse
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pty
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_fake_smoke import IMG, REPO, SmokeCase  # noqa: E402

OPENJAIL = REPO / "openjail"
_loads = 0
TMUX = "tmux -L openjail-pi -f /etc/openjail/tmux.conf"


def load_openjail():
    """A fresh openjail module for in-process calls (no bytecode written next to the script)."""
    global _loads
    _loads += 1
    name = f"openjail_scen_a_{_loads}"
    was = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loader = importlib.machinery.SourceFileLoader(name, str(OPENJAIL))  # exec_module: load_module is deprecated
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = was
        sys.modules.pop(name, None)


def values(argv, flag):
    """The values that follow each occurrence of flag in a parsed engine argv."""
    return [argv[i + 1] for i, x in enumerate(argv[:-1]) if x == flag]


def dline(*argv):
    """A call line as the fake engine logs it: `docker` plus the argv, shell-quoted."""
    return "docker " + shlex.join(argv)


def first_index(calls, pred, after=0):
    return next(i for i in range(after, len(calls)) if pred(calls[i]))


class Scen(SmokeCase):
    """SmokeCase with stdin closed, plus helpers for reading and editing the fake engine's state.

    tests/cli/fake also holds a `podman` symlink, so on PATH the other engine exists in every case: openjail's
    cross-engine checks (other_engine_guard, check_image's hint, list's second engine) run in all of them. Both
    engines answer from the same state file.
    """

    def oj(self, *args):
        return subprocess.run([sys.executable, str(OPENJAIL), *args], capture_output=True, text=True,
                              env=self.env, cwd=self.workspace, stdin=subprocess.DEVNULL)

    def edit_state(self, fn):
        st = json.loads(self.state.read_text())
        fn(st)
        self.state.write_text(json.dumps(st))

    def add_exec_rules(self, *rules):
        self.edit_state(lambda st: st.setdefault("exec", []).extend(rules))

    def add_fail_rules(self, *rules):
        self.edit_state(lambda st: st.setdefault("fail", []).extend(rules))

    def runs(self):
        return [c for c in self.calls() if c.startswith("docker run ")]

    def run_argv(self, tool=None):
        """The argv of the last `run`. tool: the agent that container must offer (its `openjail.tools` label)."""
        argv = shlex.split(self.runs()[-1])[1:]
        if tool:
            tools = next(x for x in values(argv, "--label") if x.startswith("openjail.tools="))
            self.assertIn(tool, tools.split("=", 1)[1].split(","))
        return argv

    def name_of(self, tool=None):
        """The project's one container (one for every agent)."""
        (c,) = self.containers()
        return c["name"]

    def set_label(self, name, key, value):
        def edit(st):
            c = next(c for c in st["containers"] if c["name"] == name)
            if value is None:
                c["labels"].pop(key, None)
            else:
                c["labels"][key] = value
        self.edit_state(edit)

    def clone_container(self, name):
        def edit(st):
            c = json.loads(json.dumps(st["containers"][0]))
            c["name"], c["id"] = name, hashlib.sha256(name.encode()).hexdigest()
            st["containers"].append(c)
        self.edit_state(edit)

    def assert_in_order(self, calls, *needles):
        pos = 0
        for n in needles:
            hits = [i for i in range(pos, len(calls)) if n in calls[i]]
            self.assertTrue(hits, f"no call containing {n!r} after position {pos}:\n" + "\n".join(calls))
            pos = hits[0] + 1



class TestC31ServeFromNothing(Scen):
    def test_sequence_and_run_arguments(self):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        name = self.containers()[0]["name"]
        argv = self.run_argv("opencode")
        self.assertEqual(argv[-3:], [IMG, "sleep", "infinity"])
        self.assertIn("-d", argv)
        self.assertEqual(values(argv, "--name"), [name])
        labels = values(argv, "--label")
        self.assertIn("openjail.role=server", labels)
        self.assertTrue(any(x.startswith("openjail.project=") for x in labels))
        self.assertTrue(any(x.startswith("openjail.fp=") for x in labels))
        self.assertEqual(values(argv, "-w"), ["/workspace"])
        self.assertIn(f"{self.workspace.resolve()}:/workspace", values(argv, "-v"))
        self.assertIn("--read-only", argv)
        self.assertEqual(values(argv, "--pull"), ["never"])
        self.assert_in_order(self.calls(),
                             "docker ps -q --filter label=openjail.project=",
                             f"docker image inspect {IMG}",
                             "docker run --rm --init",
                             f"docker exec {name} sh -c",
                             f"docker exec {name} opencode service start")
        self.assertEqual([(c["running"], c["image"]) for c in self.containers()], [(True, IMG)])


class TestC32ServeWithOneRunning(Scen):
    def test_matching_fingerprint_reports_already_running(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.set_label(name, "openjail.tools", None)  # a container from before the tools label existed
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"already running: {name}", r.stdout)
        self.assertNotIn("warning", r.stderr)
        self.assertEqual(len(self.runs()), 1)

    def test_moved_config_warns_to_reload_opencode(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.set_label(name, "openjail.fp", "0000000000")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("was started with a different workspace/config", r.stderr)
        self.assertIn("`openjail reload` to apply", r.stderr)
        self.assertEqual(len(self.runs()), 1)

    def test_the_reload_hint_is_the_same_for_every_agent(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        self.set_label(self.name_of(), "openjail.fp", "0000000000")
        for flag in ("--claude", "--pi"):
            with self.subTest(flag=flag):
                r = self.oj(flag, "serve")  # the same container: nothing else to start
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("`openjail reload` to apply", r.stderr)
                self.assertNotIn(f"openjail {flag} reload", r.stderr)
        self.assertEqual(len(self.runs()), 1)


class TestC33OpencodeWithRunningContainer(Scen):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.name = self.containers()[0]["name"]
        self.cfg = Path(self._tmp.name) / "cfg"
        self.cfg.mkdir()

    def test_attaches_with_exec_and_starts_nothing(self):
        r = self.oj("opencode", "a", "b")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -i -w /workspace {self.name} opencode a b", self.calls())
        self.assertEqual(len(self.runs()), 1)

    def test_run_only_options_are_ignored_with_a_note(self):
        r = self.oj("-e", "FOO=1", "--gpu", "amd", "--config-dir", str(self.cfg), "opencode")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("container already running; -e/--gpu/--config-dir ignored", r.stderr)
        self.assertIn(f"docker exec -i -w /workspace {self.name} opencode", self.calls())
        self.assertEqual(len(self.runs()), 1)


class TestC34NameNeededWhenNotOneIsRunning(Scen):
    COMMANDS = (("join",), ("bash",), ("logs",), ("web",), ("plugin", "add", "x@1.0.0"), ("reload-opencode",),
                ("exec", "ls"))
    NEEDED = "name needed; running for this project: "

    def test_none_running(self):
        for cmd in self.COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.oj(*cmd)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(self.NEEDED + "none", r.stderr)

    def test_two_running_lists_both(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        first = self.containers()[0]["name"]
        second = "openjail-jail-beef"
        self.clone_container(second)
        for cmd in self.COMMANDS:
            with self.subTest(cmd=cmd):
                r = self.oj(*cmd)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(self.NEEDED, r.stderr)
                self.assertIn(first, r.stderr)
                self.assertIn(second, r.stderr)

    def test_a_name_argument_picks_the_container(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        first = self.containers()[0]["name"]
        second = "openjail-jail-beef"
        self.clone_container(second)
        r = self.oj("join", second)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -i -w /workspace {second} opencode", self.calls())
        r = self.oj("bash", first)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -it -w /workspace {first} bash", self.calls())


class TestC35OneContainerForEveryAgent(Scen):
    def test_every_agent_finds_the_same_container(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.name_of()
        for flag in ("--claude", "--pi"):
            r = self.oj(flag, "exec", "ls")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"docker exec -i -w /workspace {name} ls", self.calls())
        self.assertEqual(len(self.runs()), 1)

    def test_a_container_started_by_claude_or_pi_is_found_without_a_flag(self):
        for flag in ("--claude", "--pi"):
            with self.subTest(flag=flag):
                self.assertEqual(self.oj(flag, "serve").returncode, 0)
                name = self.name_of()
                r = self.oj("exec", "ls")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"docker exec -i -w /workspace {name} ls", self.calls())
                self.assertEqual(self.oj("stop").returncode, 0)

    def test_opencode_attaches_to_the_container_the_other_agents_started(self):
        self.assertEqual(self.oj("--claude", "serve").returncode, 0)
        name = self.name_of()
        before = len(self.calls())
        r = self.oj("opencode")
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self.calls()[before:]
        self.assertFalse(any(c.startswith("docker run ") for c in new), new)
        self.assertIn(f"docker exec -i -w /workspace {name} opencode", new)

    def test_stop_stops_the_container(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.name_of()
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker stop {name}", self.calls())
        self.assertEqual(self.containers(), [])

    def test_agent_flags_on_stop_are_ignored_with_a_note(self):
        for flag in ("--claude", "--pi"):
            with self.subTest(flag=flag):
                self.assertEqual(self.oj("serve").returncode, 0)
                name = self.name_of()
                r = self.oj(flag, "stop")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"note: {flag} ignored: one container serves every agent of this project", r.stderr)
                self.assertIn(f"docker stop {name}", self.calls())
                self.assertEqual(self.containers(), [])

    def test_stop_with_a_name_stops_that_one(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        first = self.name_of()
        self.clone_container("openjail-jail-beef")
        r = self.oj("stop", "openjail-jail-beef")
        self.assertEqual(r.returncode, 0, r.stderr)
        # the stop, then its network companion if it had one (always tried: the config may have changed since): `stop -t 3`,
        # and `rm -f` when that fails, which it does here since there is none
        self.assertEqual(self.calls()[-3:], ["docker stop openjail-jail-beef", "docker stop -t 3 openjail-jail-beef-net",
                                             "docker rm -f openjail-jail-beef-net"])
        self.assertEqual([c["name"] for c in self.containers()], [first])


class TestC36UnlabelledContainersAreOpencode(Scen):
    """A container with no tools label at all (from before agents were labelled) is still the project's container."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.name = self.containers()[0]["name"]
        self.set_label(self.name, "openjail.tools", None)

    def test_join_reaches_an_unlabelled_container(self):
        r = self.oj("join")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -i -w /workspace {self.name} opencode", self.calls())

    def test_list_shows_it_as_an_old_opencode_one(self):
        r = self.oj("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        row = " ".join(line for line in r.stdout.splitlines() if self.name in line).split()
        self.assertEqual(row[2:4], ["opencode", "(old)"])  # NAMES ENGINE TOOLS ...

    def test_claude_serve_takes_it(self):
        r = self.oj("--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs()), 1)  # no second container: this one is the project's

    def test_exec_reaches_it(self):
        r = self.oj("exec", "ls")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -i -w /workspace {self.name} ls", self.calls())


class TestC37Reload(Scen):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.name = self.name_of()

    def test_reload_restarts_the_container(self):
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        stop = first_index(calls, lambda c: c == f"docker stop {self.name}")
        run = first_index(calls, lambda c: c.startswith("docker run "), after=stop)
        self.assertLess(stop, run)
        self.assertEqual(self.run_argv("opencode")[-3:], [IMG, "sleep", "infinity"])  # the base image
        self.assertEqual(len(self.containers()), 1)
        self.assertTrue(self.containers()[0]["running"])
        self.assertNotEqual(self.name_of(), self.name)

    def test_agent_flags_on_reload_are_ignored_with_a_note(self):
        for flag in ("--claude", "--pi"):
            with self.subTest(flag=flag):
                r = self.oj(flag, "reload")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"note: {flag} ignored: one container serves every agent of this project", r.stderr)
                self.assertEqual(len(self.containers()), 1)

    def test_reload_says_what_ends_with_the_container(self):
        self.add_exec_rules({"match": "pgrep -x claude", "stdout": "41\n87\n"})
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ending 2 running Claude Code session(s)", r.stderr)
        self.assertIn("the opencode service restarts", r.stderr)

    def test_reload_without_pgrep_does_not_fail(self):
        self.add_exec_rules({"match": "pgrep -x claude", "rc": 127, "stderr": "pgrep: not found\n"})
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Claude Code session", r.stderr)

    def test_a_failed_stop_restarts_nothing(self):
        self.add_fail_rules({"match": "^docker stop ", "stderr": "stop refused\n", "rc": 1})
        runs_before = len(self.runs())
        r = self.oj("reload")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stop refused", r.stderr)
        self.assertEqual(len(self.runs()), runs_before)  # the stop error ends the reload; nothing is started

    def test_a_failed_stop_gives_a_message_not_a_traceback(self):
        self.add_fail_rules({"match": "^docker stop ", "stderr": "stop refused\n", "rc": 1})
        r = self.oj("reload")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("stop refused", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class TestC38PiWindows(Scen):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        self.name = self.containers()[0]["name"]

    def windows(self, stdout):
        self.add_exec_rules({"match": "list-windows", "stdout": stdout})

    def test_one_window_is_reported_before_stop(self):
        self.windows("0|pi|pi|running\n")
        r = self.oj("--pi", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ending 1 Pi window(s)", r.stderr)
        self.assertIn(f"docker stop {self.name}", self.calls())

    def test_three_windows_including_a_dead_pane(self):
        self.windows("0|pi|pi|running\n1|pi|node|running\n2|pi|bash|dead\n")
        r = self.oj("--pi", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ending 3 Pi window(s)", r.stderr)

    def test_reload_reports_the_windows_too(self):
        self.windows("0|pi|pi|running\n1|pi|node|running\n2|pi|bash|dead\n")
        r = self.oj("--pi", "reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ending 3 Pi window(s)", r.stderr)
        self.assertEqual(len(self.runs()), 2)

    def test_list_formats_the_windows(self):
        self.windows("0|pi|pi|running\n1|pi|bash|running\n2|pi|pi|dead\n")
        r = self.oj("pi", "--list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "0  pi  running\n1  pi  running (bash)\n2  pi  dead\n")

    def test_list_without_windows(self):
        self.windows("")
        r = self.oj("pi", "--list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no Pi running in tmux for this project", r.stdout)


class TestC39PiTmuxPath(Scen):
    """`pi` on a terminal. The fake does not copy image labels into container labels (a real engine does), so the
    setUp puts openjail.tmux on the container itself, where the image's label would be."""

    def setUp(self):
        super().setUp()
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        self.name = self.containers()[0]["name"]
        self.set_label(self.name, "openjail.tmux", "1")

    def run_pi(self, *args, colorterm=None):
        try:
            master, slave = pty.openpty()
        except OSError as e:
            self.skipTest(f"needs a pty: {e}")
        try:
            env = dict(self.env, TERM="xterm-256color")
            env.pop("COLORTERM", None)
            if colorterm:
                env["COLORTERM"] = colorterm
            return subprocess.run([sys.executable, str(OPENJAIL), "pi", *args], stdin=slave, stdout=slave,
                                  stderr=subprocess.PIPE, text=True, env=env, cwd=self.workspace)
        finally:
            os.close(slave)
            os.close(master)

    def test_new_session_then_attach(self):
        self.add_exec_rules({"match": "has-session", "rc": 1})
        r = self.run_pi()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        new = dline("exec", "-w", "/workspace", self.name, *shlex.split(TMUX), "new-session", "-d", "-s", "pi",
                    "-n", "pi", "-c", "/workspace", "pi")
        prefix = dline("exec", "-w", "/workspace", self.name, *shlex.split(TMUX), "set", "-g", "prefix", "C-Space",
                       ";", "bind", "C-Space", "send-prefix")
        attach = dline("exec", "-it", "-e", "TERM=xterm-256color", "-w", "/workspace", self.name, *shlex.split(TMUX),
                       "attach", "-t", "pi")
        self.assertIn(new, calls)
        self.assertIn(prefix, calls)
        self.assertIn(attach, calls)
        self.assertLess(calls.index(new), calls.index(prefix))
        self.assertLess(calls.index(prefix), calls.index(attach))

    def test_existing_session_is_attached_without_a_new_window(self):
        self.add_exec_rules({"match": "has-session", "rc": 0})
        r = self.run_pi()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(any("new-session" in c or "new-window" in c for c in self.calls()))
        self.assertTrue(any(c.endswith(f"{TMUX} attach -t pi") and "exec -it" in c for c in self.calls()))

    def test_new_flag_opens_a_window(self):
        self.add_exec_rules({"match": "has-session", "rc": 0})
        r = self.run_pi("--new")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -w /workspace {self.name} {TMUX} new-window -t pi: -n pi -c /workspace pi",
                      self.calls())

    def test_arguments_start_another_pi_window(self):
        self.add_exec_rules({"match": "has-session", "rc": 0})
        r = self.run_pi("--continue")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"docker exec -w /workspace {self.name} {TMUX} new-window -t pi: -n pi -c /workspace pi "
                      "--continue", self.calls())

    def test_image_without_tmux_runs_pi_directly(self):
        self.set_label(self.name, "openjail.tmux", None)
        r = self.run_pi()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: this image has no tmux for Pi", r.stderr)
        self.assertIn(f"docker exec -it -w /workspace {self.name} pi", self.calls())
        self.assertFalse(any(" tmux " in c for c in self.calls()))

    def test_truecolor_terminal_passes_24_bit_colour_to_tmux(self):
        self.add_exec_rules({"match": "has-session", "rc": 1})
        r = self.run_pi(colorterm="truecolor")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(any("-as terminal-features ,xterm-256color:RGB" in c for c in self.calls()))


class TestC40OtherEngineGuard(Scen):
    """The guard reads the other engine (podman, the fake's symlink) while docker's ps is hidden by a fail rule."""

    def test_container_seen_only_by_podman_refuses_the_start(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.add_fail_rules({"match": "^docker ps -q", "rc": 0})  # docker's ps shows nothing; podman's still does
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"this project runs under podman ({name})", r.stderr)
        self.assertEqual(len(self.runs()), 1)

    def test_image_only_in_podman_is_named(self):
        self.add_fail_rules({"match": "^docker image inspect openjail/opencode:latest$", "rc": 1})
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"{IMG} is in podman, not in docker", r.stderr)
        self.assertIn(f"podman image inspect {IMG}", self.calls())
        self.assertEqual(self.runs(), [])


class TestC41ImageChecks(Scen):
    def set_image_labels(self, labels):
        self.state.write_text(json.dumps({"images": {IMG: {"labels": labels, "id": "sha256:" + "c" * 64}}}))

    def test_missing_image_is_refused_without_a_run(self):
        self.state.write_text(json.dumps({"images": {}}))
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(f"{IMG} not found in docker", r.stderr)
        self.assertIn("openjail build, or openjail import", r.stderr)
        self.assertEqual(self.runs(), [])

    def test_claude_needs_its_label(self):
        self.set_image_labels({"openjail.pi": "1", "org.opencontainers.image.version": "1"})
        r = self.oj("--claude", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has no Claude Code: rebuild with `openjail build --claude`", r.stderr)
        self.assertTrue(any("{{json .Config.Labels}}" in c for c in self.calls()))
        self.assertEqual(self.runs(), [])

    def test_pi_needs_its_label(self):
        self.set_image_labels({"openjail.claude": "1", "org.opencontainers.image.version": "1"})
        r = self.oj("--pi", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has no Pi: rebuild with `openjail build --pi`", r.stderr)
        self.assertTrue(any("{{json .Config.Labels}}" in c for c in self.calls()))
        self.assertEqual(self.runs(), [])

    def test_pi_only_image_is_refused_for_opencode(self):
        self.set_image_labels({"openjail.opencode": "0", "openjail.pi": "1", "org.opencontainers.image.version": "1"})
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("has no opencode (a Pi-only image", r.stderr)
        self.assertEqual(self.runs(), [])

    def test_pi_only_image_serves_pi(self):
        self.set_image_labels({"openjail.opencode": "0", "openjail.pi": "1", "org.opencontainers.image.version": "1"})
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs()), 1)


class TestC42RunFailure(Scen):
    def test_opencode_serve_stops_at_the_failed_run(self):
        self.add_fail_rules({"match": "^docker run ", "stderr": "boom from daemon\n", "rc": 1})
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("boom from daemon", r.stderr)
        self.assertIn("could not start the container", r.stderr)
        self.assertFalse(any(c.startswith("docker exec ") for c in self.calls()))
        self.assertEqual(self.containers(), [])

    def test_pi_serve_stops_at_the_failed_run(self):
        self.add_fail_rules({"match": "^docker run ", "stderr": "boom from daemon\n", "rc": 1})
        r = self.oj("--pi", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("could not start the container", r.stderr)
        self.assertFalse(any(c.startswith("docker exec ") for c in self.calls()))
        self.assertEqual(self.containers(), [])


class TestC43Web(Scen):
    STATUS_PUBLIC = "Listening on 0.0.0.0:4096\n"
    STATUS_LOCAL = "Listening on 127.0.0.1:4096\n"
    PAIR = "Open http://127.0.0.1:4096/auth/connect/TOKEN-1 to pair\n"
    IP = "172.17.0.2"  # the fake's address for the first container it starts

    def setUp(self):
        super().setUp()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.name = self.containers()[0]["name"]

    def set_status(self, stdout, pair=PAIR):
        self.add_exec_rules({"match": "service status", "stdout": stdout}, {"match": "opencode pair$", "stdout": pair})

    def web_in_process(self, accepts=False, accept_seq=None):
        """cmd_web in this process: web_accepts (an HTTP probe of the container) and time.sleep are patched."""
        mod = load_openjail()
        with mock.patch.dict(os.environ, self.env), mock.patch("time.sleep"):
            mod.PRJ = mod.Project(self.workspace)
            kw = {"side_effect": accept_seq} if accept_seq is not None else {"return_value": accepts}
            with mock.patch.object(mod, "web_accepts", **kw):
                out, err = io.StringIO(), io.StringIO()
                exc = None
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        mod.cmd_web(argparse.Namespace(name=None, tool="opencode", tool_flag=False))
                    except SystemExit as e:
                        exc = e
        return out.getvalue(), err.getvalue(), exc

    def test_public_host_prints_a_single_use_pairing_link(self):
        self.set_status(self.STATUS_PUBLIC)
        r = self.oj("web")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"http://{self.IP}:4096/auth/connect/TOKEN-1", r.stdout)
        self.assertIn("(single use, expires in 5 minutes)", r.stdout)
        self.assertFalse(any("service set" in c for c in self.calls()))

    def test_local_host_gets_the_hostname_set_and_the_service_restarted(self):
        self.set_status(self.STATUS_LOCAL)
        r = self.oj("web")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("setting service hostname and restarting it", r.stderr)
        calls = self.calls()
        self.assert_in_order(calls, f"docker exec {self.name} opencode service set hostname 0.0.0.0",
                             f"docker exec {self.name} opencode service restart", "opencode pair")
        self.assertIn(f"http://{self.IP}:4096/auth/connect/TOKEN-1", r.stdout)

    def test_rootless_engine_warns_that_the_ip_is_unreachable(self):
        self.env["OPENJAIL_ROOTLESS"] = "1"
        self.set_status(self.STATUS_PUBLIC)
        r = self.oj("web")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: rootless engine", r.stderr)

    def test_password_already_accepted_prints_the_login(self):
        self.set_password("s3cret")
        self.set_status(self.STATUS_PUBLIC)
        out, err, exc = self.web_in_process(accepts=True)
        self.assertIsNone(exc, err)
        self.assertIn(f"http://{self.IP}:4096/\nlogin: opencode / s3cret", out)
        self.assertFalse(any("service set" in c for c in self.calls()))

    def test_password_is_set_when_not_accepted_then_checked_again(self):
        self.set_password("s3cret")
        self.set_status(self.STATUS_PUBLIC)
        out, err, exc = self.web_in_process(accept_seq=[False, True])
        self.assertIsNone(exc, err)
        self.assertIn("setting service password and restarting it", err)
        self.assert_in_order(self.calls(), f"docker exec -e P {self.name} sh -c 'exec opencode service set password \"$P\"'",
                             f"docker exec {self.name} opencode service restart")
        self.assertNotIn("s3cret", "\n".join(self.calls()))  # in the container's environment only
        self.assertIn("login: opencode / s3cret", out)

    def test_password_never_accepted_exits_after_ten_checks(self):
        self.set_password("s3cret")
        self.set_status(self.STATUS_PUBLIC)
        out, err, exc = self.web_in_process(accepts=False)
        self.assertIsNotNone(exc)
        self.assertIn("does not accept web_password", str(exc.code))
        self.assertIn("openjail logs", str(exc.code))

    def test_pairing_gives_up_after_ten_tries(self):
        self.set_status(self.STATUS_PUBLIC, pair="nothing to see\n")
        out, err, exc = self.web_in_process(accepts=False)
        self.assertIsNotNone(exc)
        self.assertIn(f"could not build the link (ip={self.IP}); pair said:", str(exc.code))
        self.assertEqual(sum(1 for c in self.calls() if c.endswith("opencode pair")), 10)

    def set_password(self, pw):
        cfg = self.jail / "config" / "openjail.toml"
        cfg.write_text(f'web_password = "{pw}"\n' + cfg.read_text())  # a top-level key must come before any table


if __name__ == "__main__":
    unittest.main()
