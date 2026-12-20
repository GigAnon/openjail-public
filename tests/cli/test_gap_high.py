"""HIGH gaps of tests/cli/REVIEW.md, pinned against the fake engine (tests/cli/fake).

Pins today's behaviour before the refactor that merges the per-harness homes and gives OpenChamber one instance per
harness on separate ports: container names and labels per tool, home directories on disk and their mode, the
OpenChamber start / launch / connector exec sequences and ports, openchamber_autostart per tool, reload with
unlabelled and with all three tools running, doctor / audit / info / list under --claude and --pi, and the run
line for ports, [[mounts]] (ro and rw), path and gpu.

OPENJAIL_UNDER_TEST=/path/to/openjail runs these tests against another copy of the script (default: the repo's).

Mutation probes (scratch copies in /tmp/mut-h, run with OPENJAIL_UNDER_TEST): 13 of 13 caught. REVIEW's HIGH probes
that were not caught before are M1 (#6), M2 (#9), M3 (#10), M4 (#12), M5 (#16), M6 (#17), M7 (#18). Failing tests:

  M1  running_tools unlabelled default -> claude                  test_unlabelled_container_is_the_opencode_one_and_is_restarted
  M2  pi openchamber_autostart disabled                          test_pi_serve_starts_the_chamber_after_the_run
  M3  OC_PI_PORT 4096 -> 4097                                    test_exec_sequence_for_pi, test_launch_env_is_exact_for_pi,
                                                                 test_start_uses_the_connector_on_4096_for_the_jail
  M4  state_dirs chmod 0700 -> 0755                              test_three_tools_share_one_project_directory
  M5  [[mounts]] ro/rw flipped                                   test_mounts_read_only_and_read_write_are_exact
  M6  ports published as host:port (no bind address)             test_ports_publish_each_entry_on_its_bind_address
  M7  path folders after the image PATH                          test_a_single_path_string_is_one_folder,
                                                                 test_path_goes_in_front_of_the_image_path
  M8  reload order: pi listed before claude in TOOL_NAMES        test_reload_restarts_opencode_claude_pi_in_that_order
  M9  doctor: no FAIL for a pi jail without Pi in the image      test_pi_doctor_without_pi_in_the_image_is_a_fail
  M10 audit: opencode service check also for Pi                  test_pi_audit_does_not_probe_the_opencode_service
  M11 pi launch loses OPENJAIL_OPENCODE_COMPAT                   test_exec_sequence_for_pi, test_launch_env_is_exact_for_pi
  M12 chamber_run_args also for claude                           test_claude_never_gets_the_chamber
  M13 project_running current_config for every tool              test_info_current_config_is_for_the_active_tool_only
"""
import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_fake_smoke import FAKE_DIR, GOOD_LABELS, IMG, REPO, SmokeCase  # noqa: E402

OJ = Path(os.environ.get("OPENJAIL_UNDER_TEST") or REPO / "openjail")

OC_CLI = "/opt/openchamber/resources/app.asar/node_modules/@openchamber/web/bin/cli.js"
OC_PGREP = f"'[/]{OC_CLI[1:]} serve --foreground --port 3000 --host'"  # one pattern per instance: the port tells them apart
OC_PI_UI_PGREP = f"'[/]{OC_CLI[1:]} serve --foreground --port 3001 --host'"
OC_PI_DATA = "/home/openjail/.config/openchamber-pi"
OC_PI_UI_LOG = "/home/openjail/.local/state/openchamber-pi-ui.log"
OC_PI = "/opt/openjail/pi/openchamber-pi/dist/cli.js"
OC_PI_PORT = 4096
OPENCODE_PIN = "2.2.7"
CONNECTOR_CMD = f"curl -sf -o /dev/null http://127.0.0.1:{OC_PI_PORT}/global/health"
OC_LOG = "/home/openjail/.local/state/openchamber.log"
IMAGE_PATH = "/image/bin:/usr/bin"


def argv_of(line):
    """A logged call line as its argv (the program name dropped)."""
    return shlex.split(line)[1:]


def values(argv, flag):
    """The values that follow each occurrence of flag in an argv."""
    return [argv[i + 1] for i, x in enumerate(argv[:-1]) if x == flag]


def free_ports(n):
    """n distinct free TCP ports on 127.0.0.1 (bound and released: a small race, as in test_scen_b)."""
    socks, ports = [], []
    try:
        for _ in range(n):
            so = socket.socket()
            so.bind(("127.0.0.1", 0))
            socks.append(so)
            ports.append(so.getsockname()[1])
    finally:
        for so in socks:
            so.close()
    return ports


class GapCase(SmokeCase):
    maxDiff = None
    """SmokeCase with one engine (docker) on PATH, the script under test from OJ, and the fake's helpers."""

    def setUp(self):
        super().setUp()
        bindir = Path(self._tmp.name) / "bin"
        bindir.mkdir()
        (bindir / "docker").symlink_to(FAKE_DIR / "docker")
        (bindir / "python3").symlink_to(sys.executable)
        self.env["PATH"] = str(bindir)
        self.edit_state(lambda st: st["images"][IMG].update(env=["PATH=" + IMAGE_PATH]))
        self.data = self.home / ".local" / "share" / "openjail"  # data_dir(): XDG_DATA_HOME is unset in env

    def oj(self, *args):
        return subprocess.run([sys.executable, str(OJ), *args], capture_output=True, text=True, env=self.env,
                              cwd=self.workspace, stdin=subprocess.DEVNULL)

    def edit_state(self, fn):
        st = json.loads(self.state.read_text())
        fn(st)
        self.state.write_text(json.dumps(st))

    def add_exec(self, match, stdout="", rc=0, stderr=""):
        self.edit_state(lambda st: st.setdefault("exec", []).append(
            {"match": match, "stdout": stdout, "rc": rc, "stderr": stderr}))

    def calls(self):
        """One entry per engine call: the fake writes each as `docker ...` at the start of a line, and an argument
        may span lines (the chamber seed script travels in an env value)."""
        if not self.log.exists():
            return []
        return [e.rstrip("\n") for e in re.split(r"^(?=docker )", self.log.read_text(), flags=re.M) if e.strip()]

    def clear_log(self):
        self.log.write_text("")

    def argvs(self):
        return [argv_of(c) for c in self.calls()]

    def execs(self):
        """The docker exec calls only (the engine's ps and inspect of the project are not part of a chamber sequence)."""
        return [a for a in self.argvs() if a[:1] == ["exec"]]

    def run_argv(self, tool=None):
        """The docker run argv (without `docker`) of the last container started (tool: it must offer that agent)."""
        for c in reversed(self.calls()):
            if c.startswith("docker run "):
                a = argv_of(c)
                if tool:
                    tools = next(x for x in values(a, "--label") if x.startswith("openjail.tools="))
                    assert tool in tools.split("=", 1)[1].split(","), tools
                return a
        raise AssertionError("no run")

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

    def add_toml(self, text):
        """Top-level keys go before the [env] table of the template."""
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(text + toml.read_text())

    def project_base(self):
        dirs = [p for p in self.data.iterdir() if p.is_dir()]
        self.assertEqual(len(dirs), 1, dirs)
        return dirs[0]

    def chamber_setup(self, *, autostart=False):
        """An OpenChamber AppImage stand-in (extraction makes the two paths openjail checks), web_password, a free port."""
        cfg = self.jail / "config"
        app = cfg / "OpenChamber.AppImage"
        app.write_text("#!/bin/sh\nPATH=/usr/bin:/bin\n[ \"$1\" = --appimage-extract ] || exit 2\n"
                       "mkdir -p squashfs-root/resources && : > squashfs-root/openchamber "
                       "&& : > squashfs-root/resources/app.asar\n")
        app.chmod(0o755)
        self.port, self.pi_port = free_ports(2)
        extra = 'openchamber = "OpenChamber.AppImage"\nweb_password = "pw"\n' + \
            f"openchamber_port = {self.port}\nopenchamber_pi_port = {self.pi_port}\n" + \
            ("openchamber_autostart = true\n" if autostart else "")
        self.add_toml(extra)
        self.app = app
        self.cache = self.home / ".cache" / "openjail" / "openchamber" / self.chamber_key()

    def chamber_key(self):
        st = self.app.stat()
        return hashlib.sha1(f"{self.app.resolve()}\0{st.st_size}\0{st.st_mtime_ns}".encode()).hexdigest()[:12]

    def expect_launch(self, name, port, *, pi):
        """The docker exec -d argv that starts OpenChamber in the container (exact)."""
        env = [("ELECTRON_RUN_AS_NODE", "1"), ("OPENCHAMBER_DIST_DIR", "/opt/openchamber/resources/web-dist"),
               ("OPENCODE_HOST", f"http://127.0.0.1:{port}"), ("OPENCODE_SKIP_START", "true"),
               ("OPENCODE_SERVER_PASSWORD", "pw"), ("OPENCHAMBER_UI_PASSWORD", "pw"),
               ("npm_config_registry", "http://127.0.0.1:9"), ("OPENCHAMBER_UPDATE_API_URL", "http://127.0.0.1:9"),
               ("OPENCHAMBER_RELAY_HOST", "off"), ("OPENCHAMBER_RELAY_URL", "ws://127.0.0.1:9")]
        if pi:
            env += [("OPENCODE_BINARY", "/opt/openjail/pi/bin/opencode-stub"), ("OPENJAIL_OPENCODE_COMPAT", OPENCODE_PIN),
                    ("OPENCHAMBER_DATA_DIR", OC_PI_DATA)]  # Pi's instance: port 3001, own data dir and UI log
        cmd = (f"mkdir -p /home/openjail/.local/state; exec /opt/openchamber/openchamber {OC_CLI} serve --foreground "
               f"--port {3001 if pi else 3000} --host 0.0.0.0 >>" + (OC_PI_UI_LOG if pi else OC_LOG) + " 2>&1")
        secret = ("OPENCODE_SERVER_PASSWORD", "OPENCHAMBER_UI_PASSWORD")  # name only: the value is in the client's env
        return ["exec", "-d", *[x for k, v in env for x in ("-e", k if k in secret else f"{k}={v}")], name, "sh", "-c", cmd]

    def chamber_url(self, pi=False):
        return f"http://127.0.0.1:{self.pi_port if pi else self.port}/"


class TestChamberStartOpencode(GapCase):
    """`chamber` on an opencode jail, run for real: exec sequence, password, launch env, ports."""

    def setUp(self):
        super().setUp()
        self.chamber_setup()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.name = self.containers()[0]["name"]
        self.add_exec("pgrep -f", rc=1)                       # not running yet
        self.add_exec("opencode service status", stdout="listening on http://127.0.0.1:4555\n")
        self.add_exec("api/info", stdout="200")               # the service already accepts web_password
        self.opts = self.run_argv("opencode")
        self.clear_log()
        self.r = self.oj("chamber")

    def test_run_line_publishes_the_port_and_mounts_the_extracted_app_read_only(self):
        argv = self.opts
        self.assertEqual(values(argv, "-p"), [f"127.0.0.1:{self.port}:3000", f"127.0.0.1:{self.pi_port}:3001"])
        self.assertEqual([v for v in values(argv, "-v") if v.startswith(f"{self.cache}")],
                         [f"{self.cache}:/opt/openchamber:ro"])

    def test_start_prints_the_url_and_the_password_and_the_local_only_hint(self):
        self.assertEqual(self.r.returncode, 0, self.r.stderr)
        self.assertEqual(self.r.stdout.splitlines(), [
            f"already running: {self.name}",
            f"OpenChamber: {self.chamber_url()}  password: pw",
            "  (on this host only: openchamber_bind = \"<VPN address>\" for a phone, then openjail reload)"])

    def test_exec_sequence_is_check_then_password_then_seed_then_launch_then_health(self):
        n = self.name
        seed = ["exec", "-e", f"S={seed_text()}", "-e", "OJ_NAME=jail", n, "sh", "-c", 'exec python3 -c "$S"']
        self.assertEqual(self.execs(), [
            ["exec", n, "sh", "-c", "test -x /opt/openchamber/openchamber"],
            ["exec", n, "sh", "-c", f"pgrep -f {OC_PGREP} >/dev/null"],
            ["exec", n, "opencode", "service", "status"],
            ["exec", "-e", "P", n, "sh", "-c",
             'curl -s -o /dev/null -w "%{http_code}" -u "opencode:$P" http://127.0.0.1:4555/api/info'],
            seed,
            self.expect_launch(n, 4555, pi=False),
            ["exec", n, "sh", "-c", "curl -sf -o /dev/null http://127.0.0.1:3000/health"],
        ])

    def test_opencode_launch_has_no_pi_only_environment(self):
        launch = next(a for a in self.argvs() if a[:2] == ["exec", "-d"])
        keys = [x.split("=", 1)[0] for x in launch if "=" in x and x.startswith(("OPENCODE_BINARY", "OPENJAIL_OPENCODE"))]
        self.assertEqual(keys, [])


def seed_text():
    """The CHAMBER_SEED script as the script under test defines it (read from its source)."""
    m = re.search(r'CHAMBER_SEED = r"""(.*?)"""', OJ.read_text(), re.S)
    return m.group(1)


class TestChamberStartPi(GapCase):
    """`chamber` on a Pi jail: the connector on the container's loopback, then Pi's OpenChamber on 3001 (the image holds
    opencode too) with the pi env."""

    def setUp(self):
        super().setUp()
        self.chamber_setup()
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        self.name = self.containers()[0]["name"]
        self.add_exec("pgrep -f", rc=1)
        self.add_exec("global/health", rc=0)                  # the connector already answers on its port
        self.opts = self.run_argv("pi")
        self.clear_log()
        self.r = self.oj("--pi", "chamber")

    def test_start_uses_the_connector_on_4096_for_the_jail(self):
        self.assertEqual(self.r.returncode, 0, self.r.stderr)
        n = self.name
        calls = self.argvs()
        self.assertIn(["exec", n, "sh", "-c", CONNECTOR_CMD], calls)
        launch = next(a for a in calls if a[:2] == ["exec", "-d"])
        self.assertIn("OPENCODE_HOST=http://127.0.0.1:4096", launch)
        self.assertNotIn("OPENCODE_HOST=http://127.0.0.1:4097", launch)

    def test_no_opencode_service_or_password_is_touched_for_pi(self):
        cmds = [" ".join(a) for a in self.argvs()]
        self.assertFalse(any("service" in c or "api/info" in c for c in cmds), cmds)

    def test_launch_env_is_exact_for_pi(self):
        n = self.name
        launch = next(a for a in self.argvs() if a[:2] == ["exec", "-d"])
        self.assertEqual(launch, self.expect_launch(n, OC_PI_PORT, pi=True))

    def test_exec_sequence_for_pi(self):
        n = self.name
        seed = ["exec", "-e", f"S={seed_text()}", "-e", "OJ_NAME=jail", "-e", f"OPENCHAMBER_DATA_DIR={OC_PI_DATA}",
                n, "sh", "-c", 'exec python3 -c "$S"']
        self.assertEqual(self.execs(), [
            ["exec", n, "sh", "-c", "test -x /opt/openchamber/openchamber"],
            ["exec", n, "sh", "-c", f"pgrep -f {OC_PI_UI_PGREP} >/dev/null"],
            ["exec", n, "sh", "-c", f"test -f {OC_PI}"],
            ["exec", n, "sh", "-c", CONNECTOR_CMD],
            seed,
            self.expect_launch(n, OC_PI_PORT, pi=True),
            ["exec", n, "sh", "-c", "curl -sf -o /dev/null http://127.0.0.1:3001/health"],
        ])

    def test_pi_run_line_publishes_the_chamber_port(self):
        argv = self.opts
        self.assertEqual(values(argv, "-p"), [f"127.0.0.1:{self.port}:3000", f"127.0.0.1:{self.pi_port}:3001"])
        self.assertIn(f"{self.cache}:/opt/openchamber:ro", values(argv, "-v"))

    def test_stdout_is_the_url_and_password(self):
        self.assertEqual(self.r.stdout.splitlines()[:2], [f"already running: {self.name}",
                                                          f"OpenChamber: {self.chamber_url(pi=True)}  password: pw"])


class TestAutostart(GapCase):
    """openchamber_autostart per tool: the start runs after the container's run; Claude Code never gets a chamber."""

    def test_pi_serve_starts_the_chamber_after_the_run(self):
        self.chamber_setup(autostart=True)
        self.add_exec("pgrep -f", rc=1)
        self.add_exec("global/health", rc=0)
        self.clear_log()
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        name = self.containers()[0]["name"]
        self.assertEqual(r.stdout.splitlines(), [
            f"OpenChamber: {self.chamber_url(pi=True)}  password: pw",
            "  (on this host only: openchamber_bind = \"<VPN address>\" for a phone, then openjail reload)",
            name])
        calls = self.calls()
        run = next(i for i, c in enumerate(calls) if c.startswith("docker run "))
        self.assertTrue(all(c.startswith(f"docker exec {name} ") or c.startswith("docker exec -d ") or
                            c.startswith("docker exec -e ") for c in calls[run + 1:]), calls[run:])
        argvs = self.argvs()
        self.assertIn(["exec", name, "sh", "-c", "test -x /opt/openchamber/openchamber"], argvs)
        self.assertLess(run, calls.index(next(c for c in calls if c.startswith("docker exec ") and "test -x" in c)))

    def test_pi_serve_without_autostart_starts_no_chamber(self):
        self.chamber_setup(autostart=False)
        self.clear_log()
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(any("test -x" in c for c in self.calls()), self.calls())  # no OpenChamber start
        self.assertEqual(r.stdout.splitlines(), [self.containers()[0]["name"]])

    def test_opencode_serve_starts_the_chamber_after_the_service(self):
        self.chamber_setup(autostart=True)
        self.add_exec("pgrep -f", rc=1)
        self.add_exec("api/info", stdout="200")
        self.add_exec("opencode service status", stdout="listening on http://127.0.0.1:4555\n")
        self.clear_log()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        name = self.containers()[0]["name"]
        cmds = [" ".join(a) for a in self.argvs()]
        self.assertLess(cmds.index(f"exec {name} opencode service start"),
                        cmds.index(f"exec {name} sh -c test -x /opt/openchamber/openchamber"))
        self.assertEqual(r.stdout.splitlines()[:1], [f"OpenChamber: {self.chamber_url()}  password: pw"])  # serve prints no name

    def test_opencode_serve_without_autostart_starts_no_chamber(self):
        self.chamber_setup(autostart=False)
        self.clear_log()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(any("test -x" in c for c in self.calls()), self.calls())

    def test_claude_never_starts_the_chamber(self):
        self.chamber_setup(autostart=True)
        self.clear_log()
        r = self.oj("--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.run_argv("claude")
        # the container is the project's, whoever creates it: it carries the app and the port for the other agents
        self.assertIn("-p", argv)
        self.assertTrue(any(x.endswith(":/opt/openchamber:ro") for x in argv), argv)
        self.assertFalse(any("test -x" in c or "openchamber serve" in c for c in self.calls()), self.calls())


class TestHomes(GapCase):
    """The one home on disk (mode, names), /tmp, and the -v mounts the run line gets whatever the agent."""

    def test_three_tools_share_one_project_directory_and_one_home(self):
        for args in ((), ("--claude",), ("--pi",)):
            self.assertEqual(self.oj(*args, "serve").returncode, 0)
            self.assertEqual(self.oj("stop").returncode, 0)
        base = self.project_base()
        self.assertEqual(sorted(os.listdir(base)), ["hardening", "home", "path", "tmp"])
        self.assertEqual(os.stat(base).st_mode & 0o777, 0o700)
        self.assertEqual((base / "path").read_text(), f"{self.jail.resolve()}\n")
        self.assertEqual(base.name, self.project_hash())

    def project_hash(self):
        r = self.oj("info", "--json")
        return json.loads(r.stdout)["project"]["hash"]

    def test_every_tool_mounts_the_same_home_and_tmp(self):
        for args, tool in ((("serve",), "opencode"), (("--claude", "serve"), "claude"), (("--pi", "serve"), "pi")):
            self.assertEqual(self.oj(*args).returncode, 0)
            base = self.project_base()
            argv = self.run_argv(tool)
            vols = [argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "-v"]
            self.assertIn(f"{base}/home:/home/openjail", vols)
            self.assertIn(f"{base}/tmp:/tmp", vols)
            self.assertEqual(self.oj("stop").returncode, 0)

    def test_the_home_gets_the_config_folder_of_every_agent_in_the_image(self):
        self.assertEqual(self.oj("--claude", "serve").returncode, 0)
        base = self.project_base()
        self.assertEqual(sorted(p for p in os.listdir(base)), ["hardening", "home", "path", "tmp"])
        tree = sorted(str(p.relative_to(base / "home")) for p in (base / "home").rglob("*"))
        self.assertEqual(tree, [".cache", ".claude", ".config", ".config/opencode", ".local", ".local/share",
                                ".local/state", ".pi", ".pi/agent", ".pi/agent/settings.json"])  # opencode, Claude Code, Pi
        self.assertTrue(all((base / d).is_dir() for d in ("tmp",)))

    def test_an_image_without_the_other_agents_gets_only_its_own_config_folder(self):
        self.edit_state(lambda st: st["images"][IMG].update(labels={"openjail.opencode": "0", "openjail.pi": "1"}))
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        base = self.project_base()
        self.assertTrue((base / "home" / ".pi" / "agent").is_dir())
        self.assertFalse((base / "home" / ".claude").exists())
        self.assertFalse((base / "home" / ".config" / "opencode").exists())
        for old in ("pi-home", "claude-home"):
            self.assertFalse((base / old).exists())


class TestReloadUnlabelled(GapCase):
    def test_unlabelled_container_is_the_opencode_one_and_is_restarted(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.set_label(name, "openjail.tools", None)
        self.clear_log()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        stop = calls.index(f"docker stop {name}")
        run = next(i for i, c in enumerate(calls) if c.startswith("docker run ") and "openjail.tools=opencode" in c)
        self.assertLess(stop, run)
        self.assertEqual(len(self.containers()), 1)
        self.assertEqual(self.containers()[0]["labels"]["openjail.tools"], "opencode,claude,pi")


class TestReloadOne(GapCase):
    def setUp(self):
        super().setUp()
        for flag in ((), ("--claude",), ("--pi",)):  # the second and third find the first one's container
            self.assertEqual(self.oj(*flag, "serve").returncode, 0)
        self.name = self.name_of()

    def test_reload_restarts_the_one_container_for_every_agent(self):
        self.clear_log()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        stop = calls.index(f"docker stop {self.name}")
        run = next(i for i, c in enumerate(calls) if i > stop and c.startswith("docker run "))
        self.assertLess(stop, run)
        self.assertEqual(len([c for c in calls if c.startswith("docker run ")]), 1)
        self.assertEqual(self.run_argv("pi")[-3:], [IMG, "sleep", "infinity"])
        self.assertEqual([c["labels"]["openjail.tools"] for c in self.containers()], ["opencode,claude,pi"])
        self.assertTrue(all(c["running"] for c in self.containers()))

    def test_claude_reload_is_the_same_reload_with_a_note(self):
        r = self.oj("--claude", "reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--claude ignored", r.stderr)
        self.assertIn(f"docker stop {self.name}", self.calls())
        self.assertNotIn(self.name, [c["name"] for c in self.containers()])
        self.assertEqual(len(self.containers()), 1)


class TestToolsDoctorAudit(GapCase):
    def setUp(self):
        super().setUp()
        self.add_exec("getent hosts host.docker.internal", stdout="172.17.0.1 host.docker.internal\n")

    def test_pi_doctor_without_pi_in_the_image_is_a_fail(self):
        self.edit_state(lambda st: st["images"][IMG].update(labels={"openjail.claude": "1"}))
        r = self.oj("--pi", "doctor")
        self.assertEqual(r.returncode, 1, r.stdout)
        lines = r.stdout.splitlines()
        self.assertIn("FAIL  image: no Pi in it", lines)
        self.assertIn("      -> openjail build --pi", lines)

    def test_claude_doctor_without_claude_in_the_image_is_a_fail(self):
        self.edit_state(lambda st: st["images"][IMG].update(labels={"openjail.pi": "1"}))
        r = self.oj("--claude", "doctor")
        self.assertEqual(r.returncode, 1, r.stdout)
        lines = r.stdout.splitlines()
        self.assertIn("FAIL  image: no Claude Code in it", lines)
        self.assertIn("      -> openjail build --claude", lines)

    def test_claude_doctor_with_claude_in_the_image_has_no_claude_problem(self):
        r = self.oj("--claude", "doctor")
        lines = r.stdout.splitlines()
        self.assertFalse(any("Claude Code" in l and l.startswith("FAIL") for l in lines), lines)
        self.assertIn("PASS  image: openjail/opencode:latest: opencode 1.0.0; baked plugins: none or unknown; "
                      "Claude Code: yes; Pi: yes", lines)

    def test_pi_doctor_without_a_container_starts_a_pi_throwaway_and_removes_it(self):
        r = self.oj("--pi", "doctor")
        self.assertEqual(r.returncode, 0, r.stdout)
        runs = [argv_of(c) for c in self.calls() if c.startswith("docker run ")]
        self.assertEqual(len(runs), 1)
        name = runs[0][runs[0].index("--name") + 1]
        self.assertTrue(name.startswith("openjail-jail-"), name)
        self.assertIn("openjail.tools=opencode,claude,pi", runs[0])
        self.assertIn(f"docker rm -f {name}", self.calls())

    def test_pi_audit_probes_the_opencode_service_only_when_the_image_holds_opencode(self):
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.clear_log()
        data = json.loads(self.oj("--pi", "audit", "--json").stdout)
        self.assertEqual(data["container"]["tool"], "pi")
        self.assertEqual(data["container"]["name"], name)
        self.assertTrue(any(c.startswith(f"docker exec {name} opencode service status") for c in self.calls()))
        self.assertEqual(self.oj("stop").returncode, 0)
        self.edit_state(lambda st: st["images"][IMG].update(labels={"openjail.opencode": "0", "openjail.pi": "1"}))
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.clear_log()
        self.oj("--pi", "audit", "--json")
        self.assertFalse(any(c.startswith(f"docker exec {name} opencode service status") for c in self.calls()))

    def test_opencode_audit_does_probe_the_opencode_service(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        name = self.containers()[0]["name"]
        self.clear_log()
        r = self.oj("audit", "--json")
        data = json.loads(r.stdout)
        self.assertEqual(data["container"]["tool"], "opencode")
        self.assertIn(f"docker exec {name} opencode service status", self.calls())

    def test_info_current_config_is_the_same_whatever_the_flag(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        by = lambda args: [c["current_config"] for c in json.loads(self.oj(*args, "info", "--json").stdout)["running"]]
        self.assertEqual(by(()), [True])
        self.assertEqual(by(("--pi",)), [True])
        self.set_label(self.name_of(), "openjail.fp", "stale")
        self.assertEqual(by(()), [False])
        self.assertEqual(by(("--pi",)), [False])

    def test_info_json_names_the_active_tool_and_the_one_home(self):
        self.assertEqual(self.oj("--claude", "serve").returncode, 0)
        info = json.loads(self.oj("--claude", "info", "--json").stdout)
        self.assertEqual(info["project"]["tool"], "claude")
        self.assertEqual(info["project"]["tools"], ["opencode", "claude", "pi"])
        self.assertEqual([d["name"] for d in info["state"]["dirs"]], ["home", "tmp"])
        self.assertEqual({d["used_by"] for d in info["state"]["dirs"]}, {"all"})
        self.assertEqual([c["tool"] for c in info["mounts"]["configs"]], ["opencode", "claude", "pi"])
        self.assertEqual([r["tools"] for r in info["running"]], [["opencode", "claude", "pi"]])
        self.assertEqual(json.loads(self.oj("info", "--json").stdout)["project"]["tool"], "opencode")

    def test_list_names_the_containers_tools_under_every_flag(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        plain = self.oj("list")
        rows = [re.split(r"\s{2,}", l.strip()) for l in plain.stdout.splitlines()[1:]]
        self.assertEqual({r[0]: (r[1], r[2], r[3], r[5]) for r in rows},
                         {self.name_of(): ("docker", "opencode,claude,pi", "server", "running")})
        self.assertEqual(self.oj("--pi", "list").stdout, plain.stdout)


class TestRunLines(GapCase):
    """The run line for ports, [[mounts]] (ro, rw), path and gpu, from a real serve."""

    def test_ports_publish_each_entry_on_its_bind_address(self):
        p1, p2, p3, p4, p5 = free_ports(5)
        self.add_toml(f'ports = ["{p1}", "{p2}:{p3}", "127.0.0.1:{p4}:{p5}"]\n')
        self.assertEqual(self.oj("serve").returncode, 0)
        argv = self.run_argv("opencode")
        self.assertEqual([argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "-p"],
                         [f"127.0.0.1:{p1}:{p1}", f"127.0.0.1:{p2}:{p3}", f"127.0.0.1:{p4}:{p5}"])

    def test_mounts_read_only_and_read_write_are_exact(self):
        ro, rw = self.home / "srcs" / "ro", self.home / "srcs" / "rw"
        ro.mkdir(parents=True)
        rw.mkdir(parents=True)
        self.add_toml(f'[[mounts]]\nsrc = "{ro}"\ndst = "/data/ro"\n\n[[mounts]]\nsrc = "{rw}"\ndst = "/data/rw"\n'
                      'rw = true\n\n')
        self.assertEqual(self.oj("serve").returncode, 0)
        vols = values(self.run_argv("opencode"), "-v")
        self.assertIn(f"{ro.resolve()}:/data/ro:ro", vols)
        self.assertIn(f"{rw.resolve()}:/data/rw", vols)
        self.assertNotIn(f"{ro.resolve()}:/data/ro", vols)
        self.assertNotIn(f"{rw.resolve()}:/data/rw:ro", vols)

    def test_path_goes_in_front_of_the_image_path(self):
        self.add_toml('path = ["/tools/bin", "/opt/x/bin"]\n')
        self.assertEqual(self.oj("serve").returncode, 0)
        argv = self.run_argv("opencode")
        self.assertEqual([argv[i + 1] for i, x in enumerate(argv[:-1]) if x == "-e" and argv[i + 1].startswith("PATH=")],
                         ["PATH=/tools/bin:/opt/x/bin:" + IMAGE_PATH])

    def test_a_single_path_string_is_one_folder(self):
        self.add_toml('path = "/one"\n')
        self.assertEqual(self.oj("serve").returncode, 0)
        argv = self.run_argv("opencode")
        self.assertIn("PATH=/one:" + IMAGE_PATH, argv)

    def test_gpu_amd_from_the_toml_and_from_the_flag_give_the_same_devices(self):
        self.add_toml('gpu = "amd"\n')
        self.assertEqual(self.oj("serve").returncode, 0)
        self.assertEqual(values(self.run_argv("opencode"), "--device"), ["/dev/kfd", "/dev/dri"])

    def test_gpu_flag_alone_gives_the_same_devices(self):
        self.assertEqual(self.oj("--gpu", "amd", "serve").returncode, 0)
        self.assertEqual(values(self.run_argv("opencode"), "--device"), ["/dev/kfd", "/dev/dri"])

    def test_an_unknown_gpu_is_refused(self):
        self.add_toml('gpu = "nvidia"\n')
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("only gpu = amd is supported", r.stderr)


if __name__ == "__main__":
    unittest.main()
