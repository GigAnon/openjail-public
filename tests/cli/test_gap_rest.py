"""Closing the MED and LOW lines of tests/cli/REVIEW.md (the HIGH ones are in test_gap_high.py, the earlier MED/LOW ones
in test_gap_med.py and test_gap_low.py). Fake engine throughout (tests/cli/fake); golden cases in golden/cases.toml.

CHECKLIST (status of every MED and LOW line; "golden" = a case in golden/cases.toml, "fake" = a change in tests/cli/fake)

Section 1, MED
  1.  project_running current_config only for TOOL ....... covered by test_gap_med.InfoJsonFingerprintPerTool
  2.  info / info --json with 2-3 running containers ....... new: InfoEachRunningContainer (json rows, text lines)
  3.  cross-engine guard only for opencode ................. new: CrossEngineGuard (pi/claude refused, opencode allowed)
  4.  chamber follow semantics (status/stop/logs, pi only) .. covered in part by test_gap_med (status, logs with flag);
                                                              new: ChamberOnTheOneContainer (logs and stop; was ChamberFollowsOnlyPi)
  5.  claude / join on a tty (exec -it) ..................... new: ClaudeOnATerminal (no container; running container)
  6.  fingerprint per tool at run-line level ............... new: FingerprintPerTool (dry-run run lines: label per tool).
                                                              golden normaliser now shows `openjail.fp=<FP>` (the hash
                                                              covers the sandbox path, so its value cannot be pinned)
  7.  claude / pi config mounts in the run line ............ golden serve__claude_config, serve__pi_config (exact -v lines)
Section 1, LOW
  8.  cmd_stop (no flag) calls warn_pi_windows per container  new: StopWarnsOnlyTheContainerWithPiWindows
  9.  probe_container runs SEED for every tool .............. new: ProbeRunsSeedForEveryTool (doctor --pi / --claude)
  10. fake docker and podman share one state file ........... fake: FAKE_ENGINE_STATE_PODMAN (tests/cli/test_fake_engine_r.py);
                                                              new: PodmanStartSequence (keep-id, seccomp file content)
Section 2, MED
  11. golden normalise hides bind addresses (IP regex) ...... fixed in golden.py: 0.0.0.0 and 127.0.0.1 are kept; the
                                                              changed expected files show them (web, chamber__pi, chamber__start)
  12. golden normalise replaces login and host names ........ fixed earlier (golden USER_NAME); pinned by
                                                              test_gap_rest.GoldenIndependentOfTheLogin
  13. (LOW) normalise `memory 8g` -> `<MEM>` ................ fixed in golden.py (value kept; expected files regenerated)
  14. export goldens pin a traceback with line numbers ....... fixed in golden.py (`line <N>`); the bug itself: new
                                                              ExportDryRunWithAnEngineError (expectedFailure)
  15. `<container>` placeholder in dry-run goldens .......... new: PickPlaceholders (join, reload-opencode, plugin, logs,
                                                              web with three tools running; exact engine calls) and
                                                              PickFindsTheOneContainer (was PickErrorNamesTheOtherTool)
  16. (LOW) TestC52 import missing archive asserts rc only .. fixed in test_scen_b.TestC52Import (exact engine line); the
                                                              bug (openjail raises CalledProcessError): new
                                                              ImportMissingArchive (expectedFailure)
  17. (LOW) pi settings.json hashed only for pi ............. covered by test_gap_low.TestFingerprintPiSettingsUnderOpencode
  18. (LOW) nan cpus / malformed toml: SystemExit with no
      message ............................................... fixed in test_unit_b (expectedFailure messages now exact)
  19. (LOW) TestC48 info text: one container, one substring .. new: InfoEachRunningContainer (three containers, exact lines)
  20. (LOW) top-level subcommands counted, not named ......... covered by test_gap_low.TestTopLevelNames
Section 3, MED
  21. OPENCODE_ONLY matrix incomplete ........................ golden logs__pi_refused, plugin__claude_refused,
                                                              reload_opencode__claude_refused (earlier pass); new golden
                                                              export__pi (allowed under --pi)
  22. argv split on opencode|claude|pi|exec ................... test_gap_med.DashCNamedLikeAHarnessWord (-C pi serve);
                                                              new: ArgvWords (-e FOO=pi positive control; `-e pi` and
                                                              `--image exec` expectedFailure)
  23. build goldens: --pi build --plugin, Pi-only labels, export/import
      per tool .............................................. golden build__pi_only, build__pi_plugin_refused, import__pi,
                                                              export__pi. Open question, not a test: `--pi build` also
                                                              moves openjail/opencode:latest to the Pi-only image (golden
                                                              build__pi_only shows the tag); serve then refuses it.
Section 3, LOW
  24. init golden: template content ........................ new: InitTemplate (parsed [env] table, git identity from
                                                              the host's git config, and the defaults without one)
  25. gc, uninstall y/n, completion, llm ................... gc: covered by test_scen_b.TestC50Gc (non-dry);
                                                              uninstall: new UninstallOnATerminal (y and n branches);
                                                              llm status (no config): new LlmStatusWithoutConfig;
                                                              completion: not run here (its answers come from argcomplete
                                                              inside bash, tests/completion.sh, not part of unittest);
                                                              llm up / bench: not testable here (needs the GPU runtime,
                                                              the model files and a running llama server)
Section 4, MED
  26. golden sandbox at the fixed path /tmp/ojcli-golden .... fixed in golden.py (tempfile.mkdtemp per process; paths and
                                                              hash normalised to <WORK>, <HASH>)
  27. golden normaliser env leak (login, host) .............. as 12 (covered; GoldenIndependentOfTheLogin)
Section 4, LOW
  28. unexplained failure of TestC53 once under a probe ..... ran test_scen_b.TestC53Uninstall 20x in a loop: see report
  29. test_scen_a.load_openjail uses load_module ............ already exec_module (before this pass)
  30. SmokeCase PATH keeps the host PATH; GIT_CONFIG_NOSYSTEM .. fixed: SmokeCase, BCase and GapCase put only the fake
                                                              engine and python3 on PATH; GIT_CONFIG_NOSYSTEM=1 everywhere.
                                                              TestC45 free-port race: kept (openjail takes the port from
                                                              the config, so no bound socket can be handed over)
  31. speed (volume) ........................................ golden init runs once per process and is copied per case
  32. golden/cases.toml header names cases that do not exist  already accurate (no cfg__* cases; export noted as crashing)

PROBES (scratch copy /tmp/mut-r/openjail, run with OPENJAIL_UNDER_TEST; each caught, the test that fails in brackets)
  P1  other_engine_guard counts every tool's containers        [CrossEngineGuard]
  P2  fingerprint hashes pi/settings.json for every tool       [FingerprintPerTool]
  P3  stop without a flag skips warn_pi_windows                 [StopWarnsOnlyTheContainerWithPiWindows]
  P4  derived seccomp: clone3 errno 38 -> 1                    [PodmanStartSequence]
  P5  doctor throwaway runs without SEED                       [ProbeRunsSeedForEveryTool]
  P6  uninstall takes n as yes                                 [UninstallOnATerminal]
  P7  info current_config computed for every tool              [InfoEachRunningContainer]
  P8  pick error without the other-tool hint                   [PickFindsTheOneContainer: the hint is gone with follow_running]
Flake check: test_scen_b.TestC53Uninstall run 20 times in a row: 0 failures.

Run: cd tests/cli && python3 -m unittest test_gap_rest test_fake_engine_r -q
"""
import ast
import hashlib
import json
import os
import pty
import re
import shlex
import shutil
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_fake_smoke import FAKE_DIR, GOOD_LABELS, IMG, REPO  # noqa: E402
from test_scen_b import BCase, OC_LOG  # noqa: E402

OJ = Path(os.environ.get("OPENJAIL_UNDER_TEST") or REPO / "openjail")
OC_PI_LOG = "/home/openjail/.local/state/openchamber-pi.log"  # openjail's OC_PI_LOG
OC_PI_UI_LOG = "/home/openjail/.local/state/openchamber-pi-ui.log"  # Pi's OpenChamber UI log
OC_PI_PGREP = "'[/]opt/openjail/pi/openchamber-pi/dist/cli.js serve'"
LOG_PATH = "/home/openjail/.local/share/opencode/log/opencode.log"
PROFILE = {"defaultAction": "SCMP_ACT_ERRNO", "syscalls": [
    {"names": ["read", "clone", "unshare"], "action": "SCMP_ACT_ALLOW"},
    {"names": ["setns", "clone"], "includes": {"caps": ["CAP_SYS_ADMIN"]}, "action": "SCMP_ACT_ALLOW"}]}
# the profile openjail derives from PROFILE (Docker's rules on top of Podman's): clone/unshare dropped from rules without
# capability includes, then the namespace rules appended
DERIVED_SYSCALLS = [
    {"names": ["read"], "action": "SCMP_ACT_ALLOW"},
    {"names": ["setns", "clone"], "includes": {"caps": ["CAP_SYS_ADMIN"]}, "action": "SCMP_ACT_ALLOW"},
    {"names": ["clone"], "action": "SCMP_ACT_ALLOW",
     "args": [{"index": 0, "value": 0x7E020000, "valueTwo": 0, "op": "SCMP_CMP_MASKED_EQ"}]},
    {"names": ["clone3"], "action": "SCMP_ACT_ERRNO", "errnoRet": 38},
    {"names": ["unshare", "setns"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1}]


def argv_of(line):
    """A logged call line as its argv (program name dropped)."""
    return shlex.split(line)[1:]


def values(argv, flag):
    return [argv[i + 1] for i, x in enumerate(argv[:-1]) if x == flag]


def has_pair(argv, flag, value):
    return any(argv[i] == flag and argv[i + 1] == value for i in range(len(argv) - 1))


def free_port():
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


def free_ports(n):
    """n distinct free ports: all the sockets are held until the last one is bound, or the kernel can hand the same
    port out twice."""
    socks = [socket.socket() for _ in range(n)]
    try:
        for so in socks:
            so.bind(("127.0.0.1", 0))
        return [so.getsockname()[1] for so in socks]
    finally:
        for so in socks:
            so.close()


def seed_script():
    """The SEED string of openjail (a concatenation of literals: read by ast, not by pattern)."""
    tree = ast.parse(OJ.read_text())
    node = next(n.value for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "SEED")
    return ast.literal_eval(node)


def tty_run(case, argv, input_bytes=b""):
    """Run openjail with a terminal on stdin (the pty's master gets input_bytes first); stdout and stderr are pipes."""
    master, slave = pty.openpty()
    try:
        if input_bytes:
            os.write(master, input_bytes)
        return subprocess.run([sys.executable, str(OJ), *argv], stdin=slave, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, env=case.env, cwd=case.workspace, timeout=60)
    finally:
        os.close(slave)
        os.close(master)


class RCase(BCase):
    """BCase (one engine, the fake) with the script under test taken from OJ (OPENJAIL_UNDER_TEST)."""

    def oj(self, *args):
        return subprocess.run([sys.executable, str(OJ), *args], capture_output=True, text=True, env=self.env,
                              cwd=self.workspace, stdin=subprocess.DEVNULL)

    def ecalls(self, prog="docker"):
        """argv (program dropped) of every logged call of one engine. A call may span lines (env values), so the log
        is split where a new call starts."""
        if not self.log.exists():
            return []
        parts = re.split(r"^(?=docker |podman )", self.log.read_text(), flags=re.M)
        return [argv_of(p.rstrip("\n")) for p in parts if p.startswith(prog + " ")]

    def execs(self, prog="docker"):
        return [a for a in self.ecalls(prog) if a[:1] == ["exec"]]

    def runs(self, prog="docker"):
        return [a for a in self.ecalls(prog) if a[:1] == ["run"]]

    def set_engine_podman(self):
        """Switch the environment to Podman: its own state file (containers and images), the docker state stays the
        docker engine's. The PATH has docker and podman (the fake, both names), so the other engine is found."""
        bindir = Path(self._tmp.name) / "podman-bin"
        bindir.mkdir(exist_ok=True)
        for n in ("docker", "podman"):
            (bindir / n).symlink_to(FAKE_DIR / "docker")
        (bindir / "python3").symlink_to(sys.executable)
        self.pstate = Path(self._tmp.name) / "podman-state.json"
        self.pstate.write_text(json.dumps({"images": {IMG: {"labels": GOOD_LABELS, "id": "sha256:" + "d" * 64}}}))
        self.profile = Path(self._tmp.name) / "seccomp.json"
        self.profile.write_text(json.dumps(PROFILE))
        self.env.update(PATH=str(bindir), OPENJAIL_ENGINE="podman", FAKE_ENGINE_STATE_PODMAN=str(self.pstate),
                        FAKE_ENGINE_SECCOMP=str(self.profile))

    def pcontainers(self):
        return json.loads(self.pstate.read_text()).get("containers", [])

    def chamber_setup(self):
        """An OpenChamber AppImage stand-in and a free port (as test_gap_med.ChamberBase), on this RCase's engine."""
        cfg = self.jail / "config"
        app = cfg / "OpenChamber.AppImage"
        app.write_text("#!/bin/sh\nPATH=/usr/bin:/bin\n[ \"$1\" = --appimage-extract ] || exit 2\n"
                       "mkdir -p squashfs-root/resources && : > squashfs-root/openchamber "
                       "&& : > squashfs-root/resources/app.asar\n")
        app.chmod(0o755)
        toml = cfg / "openjail.toml"
        port, pi_port = free_ports(2)
        toml.write_text(f'openchamber = "OpenChamber.AppImage"\nweb_password = "pw"\n'
                        f"openchamber_port = {port}\nopenchamber_pi_port = {pi_port}\n" + toml.read_text())


# ------------------------------------------------------------------------------------------------- info, several tools

class InfoEachRunningContainer(RCase):
    """info with the project's one container, and with one an older openjail made (text per container)."""

    def setUp(self):
        super().setUp()
        self.oc = self.serve()
        self.created = {c["name"]: c["created"] for c in self.containers()}

    def started(self, name):
        return self.created[name][:19].replace("T", " ")

    def add_legacy(self):
        def edit(st):
            c = json.loads(json.dumps(st["containers"][0]))
            c["name"], c["id"] = "openjail-pi-jail-0a0a", "e" * 64
            c["labels"] = {k: v for k, v in c["labels"].items() if k != "openjail.tools"} | {"openjail.tool": "pi"}
            st["containers"].append(c)
        self.edit_state(edit)
        self.created["openjail-pi-jail-0a0a"] = self.created[self.oc]

    def test_info_json_rows_carry_engine_tools_role_status_started_and_config_state(self):
        r = self.oj("info", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(r.stdout)["running"]
        self.assertEqual([(c["name"], c["engine"], c["tools"], c["legacy"], c["role"], c["status"]) for c in rows], [
            (self.oc, "docker", ["opencode", "claude", "pi"], False, "server", "running")])
        self.assertEqual([c["started"] for c in rows], [self.started(self.oc)])
        self.assertEqual([c["current_config"] for c in rows], [True])

    def test_an_older_openjails_container_is_listed_as_legacy_without_a_config_verdict(self):
        self.add_legacy()
        rows = {c["name"]: c for c in json.loads(self.oj("info", "--json").stdout)["running"]}
        old = rows["openjail-pi-jail-0a0a"]
        self.assertEqual((old["tools"], old["legacy"], old["current_config"]), (["pi"], True, None))
        self.assertIs(rows[self.oc]["current_config"], True)

    def test_info_text_has_one_running_line_per_container_and_the_config_state(self):
        self.add_legacy()
        r = self.oj("info")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([l for l in r.stdout.splitlines() if l.startswith("running ")], [
            f"running    {self.oc} (docker, opencode+claude+pi, server, running since {self.started(self.oc)})   current config",
            f"running    openjail-pi-jail-0a0a (docker, pi, server, running since {self.started(self.oc)})"
            "   made by an older openjail: stopped at the next start"])

    def test_info_for_claude_gives_the_same_verdict(self):
        r = self.oj("--claude", "info")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([l for l in r.stdout.splitlines() if l.startswith("running ")], [
            f"running    {self.oc} (docker, opencode+claude+pi, server, running since {self.started(self.oc)})   current config"])


# ------------------------------------------------------------------------------------------------- cross-engine guard

GUARD = ("this project runs under {eng} ({names}): stop it with `OPENJAIL_ENGINE={eng} openjail stop`, or keep using "
         "{eng} (OPENJAIL_ENGINE={eng}, or engine = \"{eng}\" in openjail.toml)\n")


class CrossEngineGuard(RCase):
    """other_engine_guard is per project: any agent's start is refused while the other engine runs the project's
    container (one container, one home)."""

    def test_every_agent_is_refused_under_podman_while_the_docker_container_runs(self):
        docker_name = self.serve("--pi")
        self.set_engine_podman()
        for args in (("--pi", "serve"), ("--claude", "serve"), ("serve",)):
            with self.subTest(args=args):
                r = self.oj(*args)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertEqual(r.stderr, GUARD.format(eng="docker", names=docker_name))
                self.assertEqual(self.runs("podman"), [])


# ------------------------------------------------------------------------------------------------- claude on a terminal

class ClaudeOnATerminal(RCase):
    """REVIEW section 1 MED: `claude` and `join` for claude with a terminal on stdin (exec -it), with and without a
    running container. Only the dry run and the non-terminal path were pinned before."""

    def test_claude_without_a_container_starts_one_and_execs_claude_with_a_tty(self):
        r = tty_run(self, ["claude"])
        self.assertEqual(r.returncode, 0, r.stderr)
        name = self.containers()[0]["name"]
        self.assertEqual(self.containers()[0]["labels"]["openjail.tools"], "opencode,claude,pi")
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(self.execs()[-1], ["exec", "-it", "-w", "/workspace", name, "claude"])
        self.assertEqual(self.execs()[1], ["exec", name, "opencode", "service", "start"])  # the image holds opencode too
        self.assertEqual(len(self.execs()), 3)  # seed, service, claude

    def test_claude_with_a_running_container_says_so_and_execs_on_the_tty(self):
        name = self.serve("--claude")
        self.clear_log()
        r = tty_run(self, ["claude"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, f"already running: {name}\n")
        self.assertEqual(self.runs(), [])
        self.assertEqual(self.execs(), [["exec", "-it", "-w", "/workspace", name, "claude"]])

    def test_claude_join_on_a_tty_execs_claude_in_the_running_container(self):
        name = self.serve("--claude")
        self.clear_log()
        r = tty_run(self, ["--claude", "join"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", "-it", "-w", "/workspace", name, "claude"]])


# ------------------------------------------------------------------------------------------------- fingerprint per tool

class FingerprintPerTool(RCase):
    """REVIEW section 1 MED: the fingerprint label of each tool's run line depends on that tool's config only. Dry runs
    show the run line the engine would get (fingerprint() is computed in the dry run too)."""

    def fp(self, *args):
        r = self.oj("--dry-run", *args, "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        found = re.findall(r"openjail\.fp=(\w+)", r.stdout)
        self.assertEqual(len(found), 1, r.stdout)
        return found[0]

    def test_each_tools_label_moves_only_with_its_own_config(self):
        cl_dir = Path(self._tmp.name) / "claude-cfg"
        cl_dir.mkdir()
        (cl_dir / "settings.json").write_text("{}\n")
        self.env["OPENJAIL_CLAUDE_CONFIG_DIR"] = str(cl_dir)
        (self.jail / "pi").mkdir()
        (self.jail / "pi" / "settings.json").write_text("{}\n")
        (self.jail / "pi" / "models.json").write_text("{}\n")
        oc0, cl0, pi0 = self.fp(), self.fp("--claude"), self.fp("--pi")
        self.assertEqual(len({oc0, cl0, pi0}), 3)  # three different configs, three labels
        (self.jail / "pi" / "settings.json").write_text('{"theme": "b"}\n')  # hashed for pi only
        self.assertEqual((self.fp(), self.fp("--claude")), (oc0, cl0))
        self.assertNotEqual(self.fp("--pi"), pi0)
        pi1 = self.fp("--pi")
        (cl_dir / "CLAUDE.md").write_text("# notes\n")  # mounted for claude
        self.assertEqual((self.fp(), self.fp("--pi")), (oc0, pi1))
        self.assertNotEqual(self.fp("--claude"), cl0)


# ------------------------------------------------------------------------------------------------- chamber follow

class ChamberOnTheOneContainer(RCase):
    """`chamber logs` and `chamber stop` reach the project's one container, even one that Pi started; the flag says
    which instance they are about."""

    def setUp(self):
        super().setUp()
        self.chamber_setup()
        self.pi = self.serve("--pi")
        self.clear_log()

    def test_chamber_logs_without_a_flag_tails_the_opencode_log(self):
        r = self.oj("chamber", "logs")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", self.pi, "tail", "-n", "100", OC_LOG]])

    def test_chamber_logs_with_pi_tails_both_logs(self):
        r = self.oj("--pi", "chamber", "logs")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", self.pi, "tail", "-n", "100", OC_PI_UI_LOG, OC_PI_LOG]])

    def test_chamber_stop_with_pi_ends_the_connector_then_the_chamber(self):
        self.add_exec("pkill -f", stdout="stopped\n")
        r = self.oj("--pi", "chamber", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [
            ["exec", self.pi, "sh", "-c", f"pkill -f {OC_PI_PGREP}"],
            ["exec", self.pi, "sh", "-c", "pkill -f '[/]opt/openchamber/resources/app.asar/node_modules/@openchamber/web/bin/cli.js serve --foreground --port 3001 --host' && echo stopped || echo 'not running'"]])


# ------------------------------------------------------------------------------------------------- stop warnings

class StopWarnsOnlyTheContainerWithPiWindows(RCase):
    """REVIEW section 1 LOW: `stop` with no flag calls warn_pi_windows for each container; only `--pi stop` was pinned."""

    def test_stop_without_a_flag_asks_the_pi_container_for_its_windows_before_stopping_it(self):
        pi = self.serve("--pi")
        self.add_exec("list-windows", stdout="0|pi|pi|running\n")  # the fake matches the command, not the name
        self.clear_log()
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.splitlines(), [
            f"{pi}: ending 1 Pi window(s) running in tmux (sessions are saved: `/resume` in a new Pi)"])
        self.assertEqual([a[1] for a in self.ecalls() if a[:1] == ["stop"]], [pi])
        self.assertEqual(self.containers(), [])


# ------------------------------------------------------------------------------------------------- probe SEED

class ProbeRunsSeedForEveryTool(RCase):
    """REVIEW section 1 LOW: a doctor / audit throwaway container gets the SEED script whatever the tool."""

    def test_doctor_throwaway_runs_seed_once_then_is_removed(self):
        for flags in (["--pi"], ["--claude"]):
            with self.subTest(tool=flags[0]):
                self.clear_log()
                self.add_exec("getent hosts", stdout="172.17.0.1 host.docker.internal\n")
                r = self.oj(*flags, "doctor")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                run = self.runs()[0]
                name = values(run, "--name")[0]
                seeds = [a for a in self.execs() if a[1] == name and a[2:4] == ["sh", "-c"] and a[4].startswith("S=")]
                self.assertEqual(seeds, [["exec", name, "sh", "-c", seed_script() + "true"]])
                self.assertEqual([a for a in self.ecalls() if a[:2] == ["rm", "-f"]], [["rm", "-f", name]])
                self.assertEqual([c for c in self.containers() if c["name"] == name], [])


# ------------------------------------------------------------------------------------------------- podman start sequence

class PodmanStartSequence(RCase):
    """REVIEW section 1 LOW: the podman start has its own arguments (keep-id, a seccomp file derived from Podman's
    profile). Only unit tests of the helpers existed."""

    def test_podman_run_gets_keep_id_and_the_derived_seccomp_profile(self):
        self.set_engine_podman()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        run = self.runs("podman")[0]
        self.assertEqual(run.count("--userns=keep-id"), 1)
        raw = self.profile.read_bytes()
        digest = hashlib.sha1(raw + b"v1").hexdigest()[:10]
        cache = Path(self.home) / ".cache" / "openjail" / f"seccomp-podman-{digest}.json"
        self.assertTrue(has_pair(run, "--security-opt", f"seccomp={cache}"), run)
        self.assertEqual(values(run, "--user"), [f"{os.getuid()}:{os.getgid()}"])
        self.assertEqual(json.loads(cache.read_text()), {"defaultAction": "SCMP_ACT_ERRNO", "syscalls": DERIVED_SYSCALLS})

    def test_docker_run_has_neither_keep_id_nor_a_seccomp_file(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        run = self.runs()[0]
        self.assertNotIn("--userns=keep-id", run)
        self.assertFalse(any(x.startswith("seccomp=") for x in run))


# ------------------------------------------------------------------------------------------------- argv split

class ArgvWords(RCase):
    """REVIEW section 3 MED: the argv split cuts at the first standalone opencode|claude|pi|exec word. A word inside a
    longer token does not cut (control); a value that is exactly one of those words does (fixed: the command word counts only in command position)."""

    def test_control_an_env_value_that_contains_pi_does_not_cut_the_argv(self):
        r = self.oj("-e", "FOO=pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(has_pair(self.runs()[0], "-e", "FOO"))  # the value travels in the client's environment

    def test_bare_env_name_pi_before_the_command_is_passed(self):
        r = self.oj("-e", "pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs()), 1)

    def test_image_named_exec_gets_the_missing_image_message(self):
        r = self.oj("--image", "exec", "serve")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "exec not found in docker: openjail build, or openjail import (images are never pulled)\n")


# ------------------------------------------------------------------------------------------------- <container> placeholder

class PickPlaceholders(RCase):
    """REVIEW section 2 MED: goldens show `<container>`; these run the commands with three tools running and pin which
    container each one reaches."""

    def setUp(self):
        super().setUp()
        self.oc = self.serve()
        self.cl = self.serve("--claude")
        self.pi = self.serve("--pi")
        self.clear_log()

    def test_join_goes_to_the_opencode_container(self):
        r = self.oj("join")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", "-i", "-w", "/workspace", self.oc, "opencode"]])

    def test_reload_opencode_goes_to_the_opencode_container(self):
        r = self.oj("reload-opencode")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", self.oc, "opencode", "reload"]])

    def test_logs_goes_to_the_opencode_container(self):
        r = self.oj("logs")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", self.oc, "tail", "-n", "100", LOG_PATH]])

    def test_plugin_add_stages_in_the_opencode_container(self):
        self.add_exec(r"opencode\.json$", stdout=json.dumps({"plugins": ["x@1.0.0"]}))
        r = self.oj("plugin", "add", "x@1.0.0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [
            ["exec", self.oc, "rm", "-rf", "/tmp/openjail-stage"],
            ["exec", "-e", "XDG_CONFIG_HOME=/tmp/openjail-stage", self.oc, "opencode", "plugin", "add", "x@1.0.0"],
            ["exec", self.oc, "cat", "/tmp/openjail-stage/opencode/opencode.json"]])

    def test_web_asks_the_opencode_container_for_its_service_and_pairing(self):
        self.add_exec("service status", stdout="listening on 0.0.0.0:4555\n")
        self.add_exec(" pair", stdout="open http://127.0.0.1:4555/auth/connect/tok\n")
        r = self.oj("web")
        self.assertEqual(r.returncode, 0, r.stderr)
        execs = self.execs()
        self.assertEqual(execs[:2], [["exec", self.oc, "opencode", "service", "status"],
                                     ["exec", self.oc, "opencode", "pair"]])
        self.assertTrue(all(a[-4] == self.oc or a[-3] == self.oc or a[2] == self.oc for a in execs), execs)
        self.assertIn("/auth/connect/tok", r.stdout)


class PickFindsTheOneContainer(RCase):
    """`join` with only the container Pi started: it is the project's container, opencode runs in it."""

    def test_join_after_pi_started_the_container_execs_opencode_in_it(self):
        pi = self.serve("--pi")
        self.clear_log()
        r = self.oj("join")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.execs(), [["exec", "-i", "-w", "/workspace", pi, "opencode"]])


# ------------------------------------------------------------------------------------------------- uninstall on a terminal

class UninstallOnATerminal(RCase):
    """REVIEW section 3 LOW: uninstall's interactive y/N branch (the non-terminal refusal is in test_scen_b)."""

    def setUp(self):
        super().setUp()
        self.name = self.serve()
        self.data = self.home / ".local" / "share" / "openjail"
        self.assertEqual(len(list(self.data.iterdir())), 1)

    def test_an_answer_other_than_y_removes_nothing(self):
        r = tty_run(self, ["uninstall"], input_bytes=b"n\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.endswith("[y/N] nothing removed\n"), r.stdout[-200:])
        self.assertEqual([c["name"] for c in self.containers()], [self.name])
        self.assertEqual(len(list(self.data.iterdir())), 1)

    def test_y_removes_the_container_and_the_project_directories(self):
        r = tty_run(self, ["uninstall"], input_bytes=b"y\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"removed container {self.name}\n", r.stdout)
        self.assertIn("done. Left: ", r.stdout)
        self.assertEqual(self.containers(), [])
        self.assertFalse(self.data.exists() and any(self.data.iterdir()))


# ------------------------------------------------------------------------------------------------- llm status

class LlmStatusWithoutConfig(RCase):
    """REVIEW section 3 LOW (llm beyond config/help): `llm status` with no LLM config says what to do (exact message)."""

    def test_status_without_a_config_names_the_init_and_push_commands(self):
        r = self.oj("llm", "status")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr + r.stdout,
                         "no LLM config: `openjail llm init` writes a template, `openjail llm config push FILE` installs it\n")


# ------------------------------------------------------------------------------------------------- init template

class InitTemplate(RCase):
    """REVIEW section 3 LOW: init's template. The uncommented keys are exact; the git identity comes from the host's
    git config (here a test HOME's) and falls back to fixed defaults without one."""

    def init_config(self, gitconfig):
        home = Path(self._tmp.name) / f"home-{len(gitconfig or '')}"
        home.mkdir(exist_ok=True)
        if gitconfig:
            (home / ".gitconfig").write_text(gitconfig)
        target = Path(self._tmp.name) / f"new-{len(gitconfig or '')}"
        env = dict(self.env, HOME=str(home), GIT_CONFIG_NOSYSTEM="1")
        env["PATH"] = os.pathsep.join([self.env["PATH"], os.path.dirname(shutil.which("git") or "/usr/bin/git")])
        r = subprocess.run([sys.executable, str(OJ), "init", str(target)], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        import tomllib
        return tomllib.loads((target / "config" / "openjail.toml").read_text())

    def test_the_uncommented_template_keys_come_from_the_git_config(self):
        cfg = self.init_config("[user]\n\tname = Test Person\n\temail = test@example.com\n")
        self.assertEqual(cfg, {"env": {
            "PYTHONUNBUFFERED": "1", "OPENCODE_DISABLE_FREE_MODELS": "1",
            "GIT_AUTHOR_NAME": "Test Person", "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test Person", "GIT_COMMITTER_EMAIL": "test@example.com"}})

    def test_without_a_git_identity_the_template_uses_its_fixed_defaults(self):
        cfg = self.init_config("")
        self.assertEqual(cfg["env"]["GIT_AUTHOR_NAME"], "Your Name")
        self.assertEqual(cfg["env"]["GIT_AUTHOR_EMAIL"], "you@example.com")
        self.assertEqual(sorted(cfg), ["env"])  # no other key is live: every option is a comment


# ------------------------------------------------------------------------------------------------- export / import bugs

class ExportDryRunWithAnEngineError(RCase):
    """REVIEW section 2 MED (export goldens pin a traceback): `--dry-run export` runs `image ls` for real."""

    def test_dry_run_export_with_a_failing_engine_is_a_message_not_a_traceback(self):
        self.add_fail("^docker image ls", stderr="cannot list images\n")
        r = self.oj("--dry-run", "export")
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.returncode, 1)


class ImportMissingArchive(RCase):
    """REVIEW section 2 LOW (import of a missing archive): the engine refuses; openjail should say so without a traceback."""

    def test_missing_archive_is_a_message_not_a_traceback(self):
        path = Path(self._tmp.name) / "nope.json"
        r = self.oj("import", str(path))
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(r.returncode, 1)


# ------------------------------------------------------------------------------------------------- golden independence

class GoldenIndependentOfTheLogin(unittest.TestCase):
    """REVIEW section 2 MED and 4 MED (login and host names): a golden case renders the same under another login name.
    `claude` is the login here, a word of the output (--claude): a normaliser that replaced it would fail."""

    def test_a_claude_case_matches_its_snapshot_when_the_host_login_is_claude(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("golden_r", HERE / "golden.py")
        golden = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(golden)
        case = next(c for c in golden.load_cases() if c["name"] == "serve__claude")
        with mock.patch.dict(os.environ, {"LOGNAME": "claude", "USER": "claude"}):
            ok, msg = golden.check_case(case)
        self.assertTrue(ok, msg)


if __name__ == "__main__":
    unittest.main()
