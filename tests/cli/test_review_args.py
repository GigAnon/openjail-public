"""Secrets stay off the engine client's command line, malformed openjail.toml values give one-line messages, and
openchamber_bind takes IPv6 addresses.

The fake engine (tests/cli/fake) resolves `-e NAME` from its own environment and records it with FAKE_ENGINE_ENVLOG.
"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_gap_high import GapCase, argv_of, values  # noqa: E402

SECRET = "s3cr3t-value-123"
PW = "pw-secret-456"


class ArgsCase(GapCase):
    def setUp(self):
        super().setUp()
        self.envlog = Path(self._tmp.name) / "envlog"
        self.env["FAKE_ENGINE_ENVLOG"] = str(self.envlog)

    def write_toml(self, text):
        (self.jail / "config" / "openjail.toml").write_text(text)

    def envlog_lines(self):
        return [json.loads(l) for l in self.envlog.read_text().splitlines()] if self.envlog.exists() else []

    def assert_off_the_command_line(self, *secrets):
        text = "\n".join(self.calls())
        for s in secrets:
            self.assertNotIn(s, text)


class TestSecretsOffTheCommandLine(ArgsCase):
    TOML = f'[env]\nAPI_KEY = "{SECRET}"\nPORT_NUM = 8080\nHTTPS_PROXY = "http://proxy.example:3128"\n'

    def test_serve_passes_env_names_only_and_the_value_in_the_client_environment(self):
        self.write_toml(self.TOML)
        r = self.oj("-e", f"EXTRA={SECRET}-x", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_off_the_command_line(SECRET)
        run = self.run_argv("opencode")
        flags = values(run, "-e")
        self.assertIn("API_KEY", flags)
        self.assertIn("PORT_NUM", flags)
        self.assertIn("EXTRA", flags)
        # read by the engine client itself: stays explicit
        self.assertIn("HTTPS_PROXY=http://proxy.example:3128", flags)
        rec = next(e for e in self.envlog_lines() if e["argv"][0] == "run")
        self.assertEqual(rec["env"]["API_KEY"], SECRET)
        self.assertEqual(rec["env"]["PORT_NUM"], "8080")
        self.assertEqual(rec["env"]["EXTRA"], f"{SECRET}-x")
        self.assertNotIn("HTTPS_PROXY", rec["env"])
        env = next(c for c in self.containers())["env"]
        self.assertIn(f"API_KEY={SECRET}", env)

    def test_foreground_run_keeps_the_value_out_of_argv_too(self):
        self.write_toml(self.TOML)
        r = self.oj("opencode")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_off_the_command_line(SECRET)
        rec = next(e for e in self.envlog_lines() if e["argv"][0] == "run")
        self.assertEqual(rec["env"]["API_KEY"], SECRET)

    def test_path_and_client_read_names_stay_explicit(self):
        self.write_toml('path = ["/tools/bin"]\n[env]\nDOCKER_HOST_X = "a"\nDOCKER_HOST = "unix:///nowhere"\n'
                        'XDG_FOO = "b"\nTMPDIR = "/t"\nLD_PRELOAD = "l"\nno_proxy = "x"\nCONTAINER_HOST = "c"\n')
        r = self.oj("-e", "BARE", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        flags = values(self.run_argv("opencode"), "-e")
        for want in ("DOCKER_HOST=unix:///nowhere", "XDG_FOO=b", "TMPDIR=/t", "LD_PRELOAD=l", "no_proxy=x",
                     "CONTAINER_HOST=c", "BARE", "DOCKER_HOST_X=a"):
            self.assertIn(want, flags)
        self.assertTrue(any(f.startswith("PATH=/tools/bin:") for f in flags), flags)

    def test_dry_run_shows_names_only(self):
        self.write_toml(self.TOML)
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(SECRET, r.stdout + r.stderr)
        self.assertIn("-e API_KEY ", r.stdout)

    def test_info_hides_the_values(self):
        self.write_toml(self.TOML)
        r = self.oj("info")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(SECRET, r.stdout + r.stderr)
        self.assertIn("API_KEY", r.stdout)

    def test_web_password_stays_off_the_command_line(self):
        self.write_toml(f'web_password = "{PW}"\n[env]\n')
        self.assertEqual(self.oj("serve").returncode, 0)
        self.add_exec(r"service status", stdout="listening on http://127.0.0.1:4555\n")
        self.add_exec("api/event", stdout="")
        self.clear_log()
        self.envlog.write_text("")
        r = self.oj("web")
        self.assert_off_the_command_line(PW)
        sets = [a for a in self.argvs() if "set password" in " ".join(a)]
        self.assertEqual(len(sets), 1, (self.calls(), r.stderr))
        self.assertEqual(sets[0][-3:], ["sh", "-c", 'exec opencode service set password "$P"'])
        self.assertIn("P", values(sets[0], "-e"))
        rec = next(e for e in self.envlog_lines() if "set password" in " ".join(e["argv"]))
        self.assertEqual(rec["env"], {"P": PW})

    def test_chamber_start_keeps_the_passwords_off_the_command_line(self):
        self.chamber_setup()
        self.write_toml('openchamber = "OpenChamber.AppImage"\n'
                        f'web_password = "{PW}"\nopenchamber_port = {self.port}\n'
                        f"openchamber_pi_port = {self.pi_port}\n[env]\n")
        self.assertEqual(self.oj("serve").returncode, 0)
        self.add_exec("pgrep -f", rc=1)
        self.add_exec("opencode service status", stdout="listening on http://127.0.0.1:4555\n")
        self.add_exec("api/info", stdout="000")   # the service does not accept the password yet: it is set
        self.clear_log()
        self.envlog.write_text("")
        self.oj("chamber")
        recs = self.envlog_lines()
        sets = [e for e in recs if "set password" in " ".join(e["argv"])]
        self.assertEqual([e["env"] for e in sets], [{"P": PW}])
        self.assertEqual(sets[0]["argv"][-3:], ["sh", "-c", 'exec opencode service set password "$P"'])
        self.assertTrue(any(e["env"] == {"P": PW} and "-u" in " ".join(e["argv"]) for e in recs), recs)
        # then the service accepts it: OpenChamber is launched with both passwords in the client's environment
        self.edit_state(lambda st: st.update(exec=[]))
        self.add_exec("pgrep -f", rc=1)
        self.add_exec("opencode service status", stdout="listening on http://127.0.0.1:4555\n")
        self.add_exec("api/info", stdout="200")
        self.envlog.write_text("")
        r = self.oj("chamber")
        self.assertIn("OpenChamber:", r.stdout, r.stderr)
        self.assert_off_the_command_line(PW)
        launch = next(e for e in self.envlog_lines() if e["argv"][:2] == ["exec", "-d"])
        self.assertEqual(launch["env"], {"OPENCODE_SERVER_PASSWORD": PW, "OPENCHAMBER_UI_PASSWORD": PW})
        self.assertIn("ELECTRON_RUN_AS_NODE=1", values(launch["argv"], "-e"))  # not secret: unchanged


class TestMalformedToml(ArgsCase):
    def refused(self, toml, *words, cmd=("info",)):
        self.write_toml(toml)
        r = self.oj(*cmd)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        self.assertNotIn("Traceback", out)
        lines = [l for l in r.stderr.splitlines() if not l.startswith("warning")]
        self.assertEqual(len(lines), 1, r.stderr)
        for w in words:
            self.assertIn(w, lines[0])
        return lines[0]

    def test_mount_without_dst(self):
        self.refused('[[mounts]]\nsrc = "/tmp"\n', "[[mounts]]", "src and dst")

    def test_mounts_not_a_list(self):
        self.refused('mounts = "x"\n', "mounts")

    def test_mounts_list_of_strings(self):
        self.refused('mounts = ["x"]\n', "mounts")

    def test_mount_types_and_paths(self):
        self.refused('[[mounts]]\nsrc = 1\ndst = "/a"\n', "src and dst")
        self.refused('[[mounts]]\nsrc = "/tmp"\ndst = "rel"\n', "absolute")
        self.refused('[[mounts]]\nsrc = "/tmp"\ndst = "/a"\nrw = "yes"\n', "rw")

    def test_mount_over_a_path_openjail_mounts(self):
        for dst in ("/workspace", "/home/openjail", "/tmp", "/etc/passwd", "/etc/group", "/tmp/"):
            self.refused(f'[[mounts]]\nsrc = "/tmp"\ndst = "{dst}"\n', "mounted by openjail")

    def test_env_not_a_table(self):
        self.refused('env = "x"\n', "env")

    def test_env_boolean_says_to_quote_it(self):
        self.refused("[env]\nB = true\n", "boolean", 'B = "true"')

    def test_env_other_types(self):
        self.refused("[env]\nB = [1]\n", "[env] B")

    def test_string_keys(self):
        for k in ("gpu", "engine", "web_password", "pi_tmux_prefix", "openchamber", "openchamber_bind", "config_dir",
                  "claude_config_dir", "pi_config_dir"):
            self.refused(f"{k} = 5\n[env]\n", k, "string")

    def test_every_command_gives_the_same_message(self):
        self.write_toml("[env]\nB = true\n")
        msgs = set()
        for cmd in ("info", "doctor", "serve", "web"):
            r = self.oj(cmd)
            self.assertEqual(r.returncode, 1, (cmd, r.stderr))
            self.assertNotIn("Traceback", r.stderr)
            msgs.add(r.stderr.strip())
        self.assertEqual(len(msgs), 1, msgs)

    def test_good_values_still_pass(self):
        self.write_toml('[[mounts]]\nsrc = "/tmp"\ndst = "/data"\nrw = true\n[env]\nA = "x"\nN = 3\nF = 1.5\n')
        r = self.oj("info")
        self.assertEqual(r.returncode, 0, r.stderr)


class TestChamberBind(ArgsCase):
    def toml(self, bind):
        self.chamber_setup()
        self.write_toml('openchamber = "OpenChamber.AppImage"\nweb_password = "pw"\n'
                        f"openchamber_port = {self.port}\nopenchamber_pi_port = {self.pi_port}\n"
                        f"openchamber_bind = {bind}\n[env]\n")

    def test_ipv6_loopback_is_bracketed(self):
        self.toml('"::1"')
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"-p [::1]:{self.port}:3000 ", r.stdout)

    def test_ipv4_unchanged(self):
        self.toml('"0.0.0.0"')
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"-p 0.0.0.0:{self.port}:3000 ", r.stdout)

    def test_ipv6_wildcard_accepted(self):
        self.toml('"::"')
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"-p [::]:{self.port}:3000 ", r.stdout)

    def test_bad_binds_are_refused(self):
        for bind in ('"localhost"', '"1.2.3"', '""', "5", "true"):
            self.toml(bind)
            r = self.oj("--dry-run", "serve")
            self.assertEqual(r.returncode, 1, (bind, r.stdout, r.stderr))
            self.assertNotIn("Traceback", r.stderr)

    def test_url_brackets_the_ipv6_address(self):
        self.toml('"::1"')
        r = self.oj("--dry-run", "chamber")
        self.assertIn(f"http://[::1]:{self.port}/", r.stdout)


if __name__ == "__main__":
    unittest.main()
