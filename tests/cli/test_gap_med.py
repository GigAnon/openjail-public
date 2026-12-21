"""Gap tests for the MED lines of tests/cli/REVIEW.md (fake engine, one engine on PATH; see test_scen_b.BCase).

Each class names the REVIEW item it closes. Assertions are exact values, not substrings, where the output is fixed.
"""
import json
import subprocess
import re
import socket
import stat
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_smoke import REPO  # noqa: E402
from test_scen_b import BCase, OC_LOG  # noqa: E402

OC_PI_LOG = "/home/openjail/.local/state/openchamber-pi.log"  # the same path openjail tails (OC_PI_LOG)
OC_PI_UI_LOG = "/home/openjail/.local/state/openchamber-pi-ui.log"  # Pi's OpenChamber UI


def stops(calls):
    """The container names of `docker stop NAME` calls, in call order."""
    return [c.split()[2] for c in calls if c.startswith("docker stop ")]


class HomesOnDisk(BCase):
    """Non-dry home creation: serve with each tool and inspect the state folder (one home, one /tmp)."""

    def test_three_serves_create_one_home_and_a_tmp(self):
        for args in ((), ("--claude",), ("--pi",)):
            r = self.oj(*args, "serve")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.containers()), 1)  # the first one serves every agent
        bases = list((self.home / ".local/share/openjail").iterdir())
        self.assertEqual(len(bases), 1, bases)
        base = bases[0]
        self.assertEqual(sorted(p.name for p in base.iterdir()), ["hardening", "home", "path", "tmp"])
        for d in ("home", "tmp"):
            self.assertTrue((base / d).is_dir(), d)
        self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o700)
        self.assertEqual((base / "path").read_text(), f"{self.jail}\n")


class StaleLabelIsOpencode(BCase):
    """A container without a tools label (made before agents were labelled) is the project's container."""

    def test_reload_of_an_unlabelled_container_restarts_it_as_one_container(self):
        name = self.serve()
        self.edit_state(lambda st: [c["labels"].pop("openjail.tools", None) for c in st["containers"]])
        self.clear_log()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(stops(self.calls()), [name])
        new = self.containers()[-1]
        self.assertEqual(new["labels"]["openjail.tools"], "opencode,claude,pi")
        self.assertTrue(new["name"].startswith("openjail-"), new["name"])
        self.assertFalse(new["name"].startswith(("openjail-claude-", "openjail-pi-")), new["name"])


class ReloadStopsTheOneContainer(BCase):
    """Reload with every agent used: one stop and one run, whatever started the container."""

    def test_reload_restarts_the_one_container_once(self):
        name = self.serve()
        self.oj("--claude", "serve")
        self.oj("--pi", "serve")
        self.assertEqual(len(self.containers()), 1)
        self.clear_log()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(stops(self.calls()), [name])
        self.assertEqual(len([c for c in self.calls() if c.startswith("docker run ")]), 1)


class InfoJsonFingerprintPerTool(BCase):
    """project_running current_config: one verdict per container, whatever the active tool."""

    def test_current_config_is_the_same_for_every_tool(self):
        self.oj("serve")
        self.edit_state(lambda st: [c["labels"].__setitem__("openjail.fp", "stale") for c in st["containers"]])
        for args in ((), ("--pi",), ("--claude",)):
            r = self.oj(*args, "info", "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            rows = json.loads(r.stdout)["running"]
            self.assertEqual([(c["tools"], c["legacy"], c["current_config"]) for c in rows],
                             [(["opencode", "claude", "pi"], False, False)])


class ChamberBase(BCase):
    """A project with an OpenChamber configured (the AppImage stand-in of test_scen_b.TestC45Chamber)."""

    def setUp(self):
        super().setUp()
        cfg = self.jail / "config"
        app = cfg / "OpenChamber.AppImage"
        app.write_text("#!/bin/sh\nPATH=/usr/bin:/bin\n[ \"$1\" = --appimage-extract ] || exit 2\n"
                       "mkdir -p squashfs-root/resources && : > squashfs-root/openchamber "
                       "&& : > squashfs-root/resources/app.asar\n")
        app.chmod(0o755)
        with socket.socket() as so, socket.socket() as so2:  # both held: the kernel cannot hand out the same port twice
            so.bind(("127.0.0.1", 0))
            so2.bind(("127.0.0.1", 0))
            port, pi_port = so.getsockname()[1], so2.getsockname()[1]
        toml = cfg / "openjail.toml"
        toml.write_text(f'openchamber = "OpenChamber.AppImage"\nweb_password = "pw"\nopenchamber_port = {port}\n'
                        f"openchamber_pi_port = {pi_port}\n" + toml.read_text())


class ChamberLogsPiTailsBothLogs(ChamberBase):
    """REVIEW section 1, MED chamber logs for pi: tails Pi's UI log and OC_PI_LOG; opencode tails OC_LOG only."""

    @staticmethod
    def tail_files(call):
        m = re.search(r" tail -n \d+ (.*)$", call)
        return tuple(m.group(1).split()) if m else None

    def test_pi_logs_tails_both_files(self):
        name = self.serve("--pi")
        self.clear_log()
        r = self.oj("--pi", "chamber", "logs")
        self.assertEqual(r.returncode, 0, r.stderr)
        tails = [c for c in self.calls() if " tail " in c]
        self.assertEqual(len(tails), 1)
        self.assertTrue(tails[0].startswith(f"docker exec {name} tail"))
        self.assertEqual(self.tail_files(tails[0]), (OC_PI_UI_LOG, OC_PI_LOG))

    def test_opencode_logs_tails_the_opencode_log_only(self):
        self.serve()
        self.clear_log()
        r = self.oj("chamber", "logs")
        self.assertEqual(r.returncode, 0, r.stderr)
        tails = [c for c in self.calls() if " tail " in c]
        self.assertEqual(len(tails), 1)
        self.assertEqual(self.tail_files(tails[0]), (OC_LOG,))


class ChamberStatusOnThePiStartedContainer(ChamberBase):
    """With the one container started by Pi, `chamber status` without a flag reaches it (pick finds the project's
    one container)."""

    def test_status_without_flag_goes_to_the_running_pi_container(self):
        name = self.serve("--pi")
        self.add_exec("pgrep -f", rc=1)
        self.clear_log()
        r = self.oj("chamber", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "OpenChamber (opencode) not running (openjail chamber)\n"
                                   "OpenChamber (Pi) not running (openjail --pi chamber)\n")
        execs = [c for c in self.calls() if c.startswith("docker exec ")]
        self.assertTrue(execs, self.calls())
        self.assertTrue(all(c.split()[2] == name for c in execs), execs)


class DashCNamedLikeAHarnessWord(BCase):
    """REVIEW section 1 (argv-split quirk, MED): the argv split cuts at the first harness word, so `-C pi serve`
    (a project directory called pi) loses its command."""

    def test_project_dir_named_pi_is_accepted_by_dash_c(self):
        base = self.home.parent
        pdir = base / "pi"
        r0 = subprocess.run([sys.executable, str(REPO / "openjail"), "init", str(pdir)], capture_output=True, text=True,
                            env=self.env)
        self.assertEqual(r0.returncode, 0, r0.stderr)
        r = subprocess.run([sys.executable, str(REPO / "openjail"), "-C", "pi", "serve"], capture_output=True,
                           text=True, env=self.env, cwd=base)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
