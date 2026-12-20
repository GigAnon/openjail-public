"""OpenChamber: one instance per agent in the project's one container (opencode's on openchamber_port, Pi's on
openchamber_pi_port), side by side. Ports, launch lines, status/stop, autostart per command, secrets.

The fake engine answers `pgrep` with its exec rules: a rule on the port in the pattern says which instance runs.
"""
import json
import re
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_unit_b import mod  # noqa: E402
from test_gap_high import (GapCase, IMG, OC_LOG, OC_PI_DATA, OC_PI_UI_LOG, OC_PI_UI_PGREP, OC_PGREP,  # noqa: E402
                           values)

PI_ONLY = {"openjail.opencode": "0", "openjail.pi": "1"}
OPENCODE_ONLY = {"org.opencontainers.image.version": "1.0.0"}
PW = "pw-secret-456"
UP, DOWN = 0, 1


class ChamberCase(GapCase):
    """GapCase with an OpenChamber configured: both ports (opencode's, Pi's) unless pi_port=False."""

    def setUp(self):
        super().setUp()
        self.envlog = Path(self._tmp.name) / "envlog"
        self.env["FAKE_ENGINE_ENVLOG"] = str(self.envlog)

    def chamber(self, autostart=False, pi_port=True, extra=""):
        """pi_port: True (a free port), False (no key), "same" (openchamber_port's) or the TOML text of the value."""
        toml = self.jail / "config" / "openjail.toml"
        if not hasattr(self, "toml0"):
            self.toml0 = toml.read_text()
        toml.write_text(self.toml0)  # callable again with other keys
        self.chamber_setup(autostart=autostart)
        text = toml.read_text()
        if pi_port is not True:
            new = "" if pi_port is False else f"openchamber_pi_port = {self.port if pi_port == 'same' else pi_port}\n"
            text = text.replace(f"openchamber_pi_port = {self.pi_port}\n", new)
        toml.write_text(extra + text)

    def published(self, text):
        """The -p publications of a dry-run line or a run argv."""
        return re.findall(r"-p (\S+:\d+:\d+)", text if isinstance(text, str) else " ".join(text))

    def image_labels(self, labels):
        self.edit_state(lambda st: st["images"][IMG].update(labels=labels))

    def instances(self, opencode, pi):
        """What pgrep says: UP or DOWN for each instance (the pattern carries the container port)."""
        self.edit_state(lambda st: st.update(exec=[e for e in st.get("exec", []) if "pgrep" not in e["match"]]))
        self.add_exec(r"pgrep -f .*--port 3000 --host", rc=opencode)
        self.add_exec(r"pgrep -f .*--port 3001 --host", rc=pi)

    def launches(self):
        return [a for a in self.argvs() if a[:2] == ["exec", "-d"] and "openchamber" in " ".join(a)
                and "--foreground" in " ".join(a)]

    def launch_port(self, a):
        return re.search(r"--port (\d+)", a[-1]).group(1)

    def ready(self):
        """opencode's service accepts the password, Pi's connector answers: nothing else to set up."""
        self.add_exec("opencode service status", stdout="listening on http://127.0.0.1:4555\n")
        self.add_exec("api/info", stdout="200")
        self.add_exec("global/health", rc=0)


class TestPortsAtCreation(ChamberCase):
    def test_both_ports_are_published_with_both_agents(self):
        self.chamber()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(self.run_argv()),
                         [f"127.0.0.1:{self.port}:3000", f"127.0.0.1:{self.pi_port}:3001"])
        self.assertEqual(len([v for v in values(self.run_argv(), "-v") if v.endswith(":/opt/openchamber:ro")]), 1)

    def test_both_ports_are_published_on_the_bind_address(self):
        self.chamber(extra='openchamber_bind = "0.0.0.0"\n')
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(self.run_argv()), [f"0.0.0.0:{self.port}:3000", f"0.0.0.0:{self.pi_port}:3001"])

    def test_a_wildcard_bind_notes_both_ports(self):
        self.chamber(extra='openchamber_bind = "0.0.0.0"\n')
        r = self.oj("serve")
        self.assertIn(f"0.0.0.0:{self.port} (beyond this host)", r.stderr)
        self.assertIn(f"0.0.0.0:{self.pi_port} (beyond this host)", r.stderr)

    def test_the_url_of_each_instance_uses_its_own_port(self):
        self.chamber()
        self.assertIn(f"http://127.0.0.1:{self.port}/", self.oj("--dry-run", "chamber").stdout)
        self.assertIn(f"http://127.0.0.1:{self.pi_port}/", self.oj("--dry-run", "--pi", "chamber").stdout)

    def test_a_published_port_in_use_is_refused_naming_its_key(self):
        self.chamber()
        with socket.socket() as so:
            so.bind(("127.0.0.1", self.pi_port))
            r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"127.0.0.1:{self.pi_port} is not available", r.stderr)
        self.assertIn("openchamber_pi_port", r.stderr)
        self.assertEqual(self.containers(), [])


class TestIpv6Brackets(unittest.TestCase):
    """chamber_run_args with both agents in the image, called directly (a host may have no IPv6 to bind)."""

    def run_args(self, bind):
        oc = {"appimage": Path("/x"), "bind": bind, "port": 3100, "pi_port": 3101, "password": "pw"}
        a = SimpleNamespace(tool="opencode", tool_flag=False)
        with mock.patch.object(mod, "chamber_cfg", return_value=oc), \
                mock.patch.object(mod, "image_tools", return_value=["opencode", "pi"]), \
                mock.patch.object(mod, "port_check") as check, \
                mock.patch.object(mod, "chamber_extract", return_value=Path("/app")):
            out = mod.chamber_run_args(a)
        self.assertEqual([c.args[:2] for c in check.call_args_list], [(bind, 3100), (bind, 3101)])  # both checked
        return out

    def test_ipv6_is_bracketed_on_both_ports(self):
        for bind in ("::1", "::"):
            self.assertEqual(self.run_args(bind), ["-v", "/app:/opt/openchamber:ro", "-p", f"[{bind}]:3100:3000",
                                                   "-p", f"[{bind}]:3101:3001"])

    def test_ipv4_is_not(self):
        self.assertEqual(self.run_args("127.0.0.1")[2:], ["-p", "127.0.0.1:3100:3000", "-p", "127.0.0.1:3101:3001"])


class TestPiPortRequired(ChamberCase):
    def test_missing_with_both_agents_is_an_error_naming_the_key(self):
        self.chamber(pi_port=False)
        for args in (("serve",), ("--pi", "serve"), ("--pi", "chamber"), ("chamber",)):
            r = self.oj(*args)
            self.assertEqual(r.returncode, 1, (args, r.stdout, r.stderr))
            self.assertIn("openchamber_pi_port", r.stderr)
            self.assertIn("opencode and Pi", r.stderr)  # why
            self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.containers(), [])

    def test_not_an_error_in_a_dry_run(self):
        self.chamber(pi_port=False)
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(r.stdout), [f"127.0.0.1:{self.port}:3000"])  # the image is not read: the agent it runs

    def test_not_an_error_on_a_pi_only_image_which_keeps_openchamber_port(self):
        self.image_labels(PI_ONLY)
        self.chamber(pi_port=False)
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(self.run_argv()), [f"127.0.0.1:{self.port}:3000"])

    def test_pi_only_uses_the_key_when_given(self):
        self.image_labels(PI_ONLY)
        self.chamber()
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(self.run_argv()), [f"127.0.0.1:{self.pi_port}:3000"])

    def test_not_an_error_on_an_opencode_only_image_where_it_is_ignored(self):
        self.image_labels(OPENCODE_ONLY)
        self.chamber(pi_port=False)
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(self.run_argv()), [f"127.0.0.1:{self.port}:3000"])

    def test_given_on_an_opencode_only_image_it_publishes_nothing_for_it(self):
        self.image_labels(OPENCODE_ONLY)
        self.chamber()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.published(self.run_argv()), [f"127.0.0.1:{self.port}:3000"])

    def test_equal_ports_are_refused(self):
        self.chamber(pi_port="same")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("openchamber_pi_port", r.stderr)
        self.assertIn("different host ports", r.stderr)
        self.assertEqual(self.containers(), [])

    def test_not_an_integer_or_out_of_range_is_refused(self):
        for bad in ('"3001"', "true", "0", "70000", "3001.5", "-1"):
            self.chamber(pi_port=bad)
            r = self.oj("--dry-run", "serve")
            self.assertEqual(r.returncode, 1, (bad, r.stdout, r.stderr))
            self.assertIn("openchamber_pi_port", r.stderr)
            self.assertIn("a port number", r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_doctor_reports_the_missing_key_with_the_fix(self):
        self.chamber(pi_port=False)
        r = self.oj("doctor")
        self.assertIn("FAIL  openchamber ports: openchamber_pi_port is not set", r.stdout)
        self.assertIn("-> set openchamber_pi_port in openjail.toml", r.stdout)

    def test_doctor_passes_with_two_distinct_ports_and_flags_equal_ones(self):
        self.chamber()
        self.assertIn(f"PASS  openchamber ports: opencode {self.port}, Pi {self.pi_port}", self.oj("doctor").stdout)
        self.chamber(pi_port="same")
        self.assertIn("FAIL  openchamber ports: openchamber_port and openchamber_pi_port are both", self.oj("doctor").stdout)

    def test_doctor_says_nothing_on_one_agent_images(self):
        self.image_labels(PI_ONLY)
        self.chamber(pi_port=False)
        self.assertNotIn("openchamber ports", self.oj("doctor", "--pi").stdout)

    def test_info_lists_each_instance(self):
        self.chamber()
        r = self.oj("info", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        oc = json.loads(r.stdout)["openchamber"]
        self.assertEqual(oc["instances"], {"opencode": {"port": self.port, "url": f"http://127.0.0.1:{self.port}/"},
                                           "pi": {"port": self.pi_port, "url": f"http://127.0.0.1:{self.pi_port}/"}})
        self.assertEqual(oc["url"], f"http://127.0.0.1:{self.port}/")
        text = self.oj("info").stdout
        self.assertIn(f"opencode: http://127.0.0.1:{self.port}/", text)
        self.assertIn(f"Pi: http://127.0.0.1:{self.pi_port}/", text)

    def test_info_on_a_one_agent_image_has_one_instance_and_marks_a_missing_key(self):
        self.image_labels(PI_ONLY)
        self.chamber(pi_port=False)
        oc = json.loads(self.oj("info", "--json").stdout)["openchamber"]
        self.assertEqual(list(oc["instances"]), ["pi"])
        self.assertEqual(oc["instances"]["pi"]["port"], self.port)
        self.image_labels({"openjail.pi": "1", "org.opencontainers.image.version": "1.0.0"})  # both again
        oc = json.loads(self.oj("info", "--json").stdout)["openchamber"]
        self.assertEqual(oc["instances"]["pi"], {"port": None, "url": None})


class TestSideBySide(ChamberCase):
    def setUp(self):
        super().setUp()
        self.chamber()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.name = self.containers()[0]["name"]
        self.ready()
        self.instances(DOWN, DOWN)

    def test_each_instance_is_launched_with_its_own_port_data_dir_and_log(self):
        self.clear_log()
        r = self.oj("chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"OpenChamber: http://127.0.0.1:{self.port}/  password: pw", r.stdout)
        (oc,) = self.launches()
        self.assertEqual(self.launch_port(oc), "3000")
        self.assertTrue(oc[-1].endswith(f">>{OC_LOG} 2>&1"), oc[-1])
        self.assertFalse(any(x.startswith("OPENCHAMBER_DATA_DIR") for x in values(oc, "-e")))
        self.clear_log()
        r = self.oj("--pi", "chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"OpenChamber: http://127.0.0.1:{self.pi_port}/  password: pw", r.stdout)
        (pi,) = self.launches()
        self.assertEqual(self.launch_port(pi), "3001")
        self.assertTrue(pi[-1].endswith(f">>{OC_PI_UI_LOG} 2>&1"), pi[-1])
        self.assertIn(f"OPENCHAMBER_DATA_DIR={OC_PI_DATA}", values(pi, "-e"))
        seed = next(a for a in self.argvs() if "python3" in " ".join(a) and "OJ_NAME=jail" in a)
        self.assertIn(f"OPENCHAMBER_DATA_DIR={OC_PI_DATA}", values(seed, "-e"))  # first-run settings in Pi's dir
        health = [" ".join(a) for a in self.execs() if "/health" in " ".join(a) and "global" not in " ".join(a)]
        self.assertEqual(health, ["exec %s sh -c curl -sf -o /dev/null http://127.0.0.1:3001/health" % self.name])

    def test_the_seed_of_opencodes_instance_has_no_data_dir_override(self):
        self.clear_log()
        self.oj("chamber")
        seed = next(a for a in self.argvs() if "python3" in " ".join(a) and "OJ_NAME=jail" in a)
        self.assertFalse(any(x.startswith("OPENCHAMBER_DATA_DIR") for x in values(seed, "-e")))

    def test_pi_starts_while_opencodes_runs_and_the_other_way_round(self):
        self.instances(UP, DOWN)  # opencode's runs: Pi's starts, no refusal
        self.clear_log()
        r = self.oj("--pi", "chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([self.launch_port(a) for a in self.launches()], ["3001"])
        self.instances(DOWN, UP)
        self.clear_log()
        r = self.oj("chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([self.launch_port(a) for a in self.launches()], ["3000"])

    def test_start_of_a_running_instance_says_so_and_launches_nothing(self):
        self.instances(UP, UP)
        for args, port in ((("chamber",), self.port), (("--pi", "chamber"), self.pi_port)):
            self.clear_log()
            r = self.oj(*args)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"OpenChamber running: http://127.0.0.1:{port}/  password: pw", r.stdout)
            self.assertEqual(self.launches(), [])

    def test_the_two_instances_are_told_apart_by_the_port_in_the_pattern(self):
        self.assertNotEqual(OC_PGREP, OC_PI_UI_PGREP)
        self.assertIn("--port 3000 --host", OC_PGREP)
        self.assertIn("--port 3001 --host", OC_PI_UI_PGREP)

    def test_status_shows_both_one_line_each(self):
        self.instances(UP, DOWN)
        r = self.oj("chamber", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            f"OpenChamber (opencode) running: http://127.0.0.1:{self.port}/  password: pw",
            "OpenChamber (Pi) not running (openjail --pi chamber)"])
        self.instances(UP, UP)
        self.assertEqual(self.oj("chamber", "status").stdout.splitlines(), [
            f"OpenChamber (opencode) running: http://127.0.0.1:{self.port}/  password: pw",
            f"OpenChamber (Pi) running: http://127.0.0.1:{self.pi_port}/  password: pw"])

    def test_status_with_the_flag_shows_that_instance_only(self):
        self.instances(UP, DOWN)
        r = self.oj("--pi", "chamber", "status")
        self.assertEqual(r.stdout.splitlines(), ["OpenChamber not running (openjail --pi chamber)"])

    def test_stop_without_the_flag_stops_only_opencodes_instance(self):
        self.add_exec("pkill -f", stdout="stopped\n")
        self.clear_log()
        r = self.oj("chamber", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        kills = [" ".join(a) for a in self.execs() if "pkill" in " ".join(a)]
        self.assertEqual(len(kills), 1, kills)
        self.assertIn("--port 3000 --host", kills[0])
        self.assertNotIn("openchamber-pi", kills[0])

    def test_stop_with_pi_stops_the_connector_and_pis_instance_only(self):
        self.add_exec("pkill -f", stdout="stopped\n")
        self.clear_log()
        r = self.oj("--pi", "chamber", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        kills = [" ".join(a) for a in self.execs() if "pkill" in " ".join(a)]
        self.assertEqual(len(kills), 2, kills)
        self.assertIn("openchamber-pi/dist/cli.js serve", kills[0])
        self.assertIn("--port 3001 --host", kills[1])
        self.assertNotIn("--port 3000", " ".join(kills))

    def test_logs_follow_the_instance(self):
        self.clear_log()
        self.oj("chamber", "logs")
        self.oj("--pi", "chamber", "logs")
        tails = [a for a in self.execs() if "tail" in a]
        self.assertEqual([a[-1:] for a in tails[:1]], [[OC_LOG]])
        self.assertEqual(tails[1][-2:], [OC_PI_UI_LOG, "/home/openjail/.local/state/openchamber-pi.log"])


class TestSingleAgentImages(ChamberCase):
    def test_pi_only_image_chamber_without_the_flag_is_pis_instance(self):
        self.image_labels(PI_ONLY)
        self.chamber(pi_port=False)
        self.assertEqual(self.oj("--pi", "serve").returncode, 0)
        self.add_exec("global/health", rc=0)
        self.instances(DOWN, DOWN)
        self.clear_log()
        r = self.oj("chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"OpenChamber: http://127.0.0.1:{self.port}/", r.stdout)
        (pi,) = self.launches()
        self.assertEqual(self.launch_port(pi), "3000")  # the container port a Pi-only image always published
        self.assertIn(f"OPENCHAMBER_DATA_DIR={OC_PI_DATA}", values(pi, "-e"))
        self.assertEqual(self.oj("chamber", "status").stdout.splitlines()[0][:22], "OpenChamber not runnin")

    def test_pi_flag_on_an_opencode_only_image_is_refused(self):
        self.image_labels(OPENCODE_ONLY)
        self.chamber()
        self.assertEqual(self.oj("serve").returncode, 0)
        r = self.oj("--pi", "chamber", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("has no Pi", r.stderr)


class TestAutostart(ChamberCase):
    def setUp(self):
        super().setUp()
        self.chamber(autostart=True)
        self.ready()
        self.instances(DOWN, DOWN)

    def started(self, *args):
        self.clear_log()
        r = self.oj(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [self.launch_port(a) for a in self.launches()]

    def test_commands_that_run_opencode_start_opencodes_instance(self):
        for args in (("serve",), ("run",), ("opencode",)):
            self.edit_state(lambda st: st.update(containers=[]))
            self.assertEqual(self.started(*args), ["3000"], args)

    def test_commands_that_run_pi_start_pis_instance(self):
        for args in (("--pi", "serve"), ("--pi", "run"), ("pi",)):
            self.edit_state(lambda st: st.update(containers=[]))
            self.assertEqual(self.started(*args), ["3001"], args)

    def test_claude_starts_none(self):
        for args in (("--claude", "serve"), ("claude",)):
            self.edit_state(lambda st: st.update(containers=[]))
            self.assertEqual(self.started(*args), [], args)

    def test_a_running_container_gets_the_other_agents_instance(self):
        self.assertEqual(self.started("--claude", "serve"), [])
        self.assertEqual(self.started("--pi", "serve"), ["3001"])
        self.instances(DOWN, UP)
        self.assertEqual(self.started("serve"), ["3000"])

    def test_a_running_instance_is_left_alone_silently(self):
        self.assertEqual(self.started("--claude", "serve"), [])
        self.instances(UP, UP)
        self.clear_log()
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launches(), [])
        self.assertNotIn("OpenChamber", r.stdout + r.stderr)
        self.assertEqual(self.started("serve"), [])

    def test_a_container_without_openchamber_says_so_and_goes_on(self):
        self.assertEqual(self.started("--claude", "serve"), [])
        self.add_exec("test -x /opt/openchamber/openchamber", rc=1)
        r = self.oj("--pi", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("started without OpenChamber", r.stderr)

    def test_no_autostart_no_start(self):
        self.chamber(autostart=False)
        self.assertEqual(self.started("--claude", "serve"), [])
        self.assertEqual(self.started("--pi", "serve"), [])


class TestNoPasswordInLoggedCalls(ChamberCase):
    def test_both_instances_start_without_the_password_on_any_command_line(self):
        self.chamber()
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('web_password = "pw"', f'web_password = "{PW}"'))
        self.assertEqual(self.oj("serve").returncode, 0)
        self.ready()
        self.instances(DOWN, DOWN)
        self.envlog.write_text("")
        self.assertEqual(self.oj("chamber").returncode, 0)
        self.assertEqual(self.oj("--pi", "chamber").returncode, 0)
        self.assertEqual(self.oj("chamber", "status").returncode, 0)
        self.assertNotIn(PW, "\n".join(c for c in self.calls() if "password:" not in c))
        launches = [json.loads(l) for l in self.envlog.read_text().splitlines()
                    if '"-d"' in l and "--foreground" in l]
        self.assertEqual(len(launches), 2)
        for e in launches:
            self.assertEqual(e["env"], {"OPENCODE_SERVER_PASSWORD": PW, "OPENCHAMBER_UI_PASSWORD": PW})
            self.assertNotIn(PW, " ".join(e["argv"]))


if __name__ == "__main__":
    unittest.main()
