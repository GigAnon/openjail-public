"""The [network] openings (internet, lan, host), against the fake engine: the facts are read from the companion
between its start and the load of the rules, `net status`, `info`, the audit line and Claude Code. The fake runs
nothing and logs no stdin: the rules themselves are checked through --dry-run and tests/cli/test_network_rules.py."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_network import NetCase  # noqa: E402
from test_gap_high import values  # noqa: E402

LIST = "nft list table inet openjail"
RULES = ('table inet openjail {\n\tchain out {\n\t\ttype filter hook output priority filter; policy drop;\n'
         '\t\toifname "lo" accept\n\t\tcounter packets 12 bytes 840 reject with icmpx type admin-prohibited comment "refused"\n\t}\n}\n')


class Facts(NetCase):
    def test_facts_are_read_after_the_companion_starts_and_before_the_rules_load(self):
        self.table("internet = true")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        argvs = [a for a in self.argvs() if a[0] in ("run", "inspect", "exec")]
        steps = argvs[:argvs.index(next(a for a in argvs[1:] if a[0] == "run")) + 1]  # up to the jail's run
        comp = values(steps[0], "--name")[0]
        self.assertEqual([s[0] for s in steps], ["run", "inspect", "inspect", "exec", "exec", "exec", "run"])
        self.assertEqual(steps[1], ["inspect", "-f", "{{.State.Running}}", comp])  # the connection log's listener is up
        self.assertEqual(steps[2], ["inspect", "-f", "{{json .NetworkSettings.Networks}}", comp])
        self.assertEqual(steps[3][2:], ["getent", "hosts", "host.docker.internal", "host.containers.internal"])
        self.assertEqual(steps[4][2:], ["cat", "/etc/resolv.conf"])
        self.assertEqual(steps[5], ["exec", "-i", comp, "nft", "-f", "-"])
        self.assertEqual(values(steps[6], "--network"), [f"container:{comp}"])

    def test_facts_are_read_even_when_nothing_is_open(self):
        self.table()
        self.oj("serve")
        self.assertEqual(len([a for a in self.argvs() if a[0] == "exec" and "getent" in a]), 1)

    def test_no_table_reads_nothing(self):
        self.oj("serve")
        self.assertEqual([a for a in self.argvs() if a[0] == "exec" and "getent" in a], [])

    def test_a_companion_that_cannot_be_inspected_stops_the_start(self):
        self.table("internet = true")
        self.edit_state(lambda st: st.setdefault("fail", []).append(
            {"match": r"inspect -f .*NetworkSettings\.Networks.* \S+-net", "stderr": "Error: no such container\n", "rc": 1}))
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("could not read the networks of", r.stderr)
        self.assertIn("the jail was not started", r.stderr)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(self.state_containers(), [])
        self.assertEqual([a for a in self.argvs() if "nft" in a], [])

    def test_the_facts_come_from_the_exec_rules(self):
        # the answers are the tests' (the fake runs nothing); a failing getent and a missing resolv.conf are fine
        self.table("internet = true")
        self.add_exec(r"getent hosts", rc=2)
        self.add_exec(r"cat /etc/resolv.conf", rc=1, stderr="cat: no such file\n")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)


class DryRun(NetCase):
    def rules(self, text):
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.table_text = r.stdout
        return [l[4:].strip() for l in r.stdout.splitlines() if l.startswith("#   ")]

    def test_the_rules_with_the_openings_and_a_note_about_the_facts(self):
        self.table('internet = true\nlan = ["10.0.0.0/8:22,443"]\nhost = [11435]\nlog = "off"')  # the log: test_network_log
        rules = self.rules("")
        self.assertIn("# host addresses, the engine's subnets and the resolvers are read from the companion at start", rules)
        self.assertIn('ip daddr 10.0.0.0/8 tcp dport { 22, 443 } counter accept comment "lan"', rules)
        self.assertIn('ip daddr != { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, '
                      '192.168.0.0/16, 224.0.0.0/4, 240.0.0.0/4 } counter accept comment "internet"', rules)
        self.assertEqual(rules[-3:], ['counter reject with icmpx type admin-prohibited comment "refused"', "}", "}"])
        # nothing is read from the engine under --dry-run, and no rule that needs what would be read
        self.assertNotIn("inspect", self.table_text)
        self.assertFalse([l for l in rules if 'comment "host"' in l or 'comment "containers"' in l])

    def test_the_order_of_the_commands_is_the_same(self):
        self.table("internet = true")
        r = self.oj("--dry-run", "serve")
        kinds = [("companion" if "openjail.role=net" in l else "rules" if " nft -f -" in l else "jail")
                 for l in r.stdout.splitlines() if l.startswith("docker run ") or " nft -f -" in l]
        self.assertEqual(kinds, ["companion", "rules", "jail"])


class NetStatus(NetCase):
    def test_a_jail_with_a_companion_shows_what_it_opens_and_the_rules(self):
        self.table('internet = true\nhost = [11435]')
        self.oj("serve")
        comp = self.by_role()["net"]["name"]
        self.add_exec(LIST, stdout=RULES)
        self.clear_log()
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("outbound closed except: internet, host ports 11435", r.stdout)
        self.assertIn(f"companion  {comp}", r.stdout)
        self.assertIn('counter packets 12 bytes 840 reject with icmpx type admin-prohibited comment "refused"', r.stdout)
        self.assertEqual([a for a in self.argvs() if a[0] == "exec"], [["exec", comp, "nft", "list", "table", "inet", "openjail"]])

    def test_a_table_that_opens_nothing(self):
        self.table()
        self.oj("serve")
        self.add_exec(LIST, stdout=RULES)
        r = self.oj("net", "status")
        self.assertIn("closed (the table opens nothing)", r.stdout)

    def test_nothing_runs(self):
        self.table("lan = true")
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("outbound closed except: lan (all private ranges)", r.stdout)
        self.assertIn("nothing runs for this project", r.stdout)
        self.assertEqual([a for a in self.argvs() if a[0] == "exec"], [])

    def test_no_table_and_nothing_runs(self):
        r = self.oj("net", "status")
        self.assertIn("no table in openjail.toml", r.stdout)
        self.assertIn("nothing runs for this project", r.stdout)

    def test_a_running_jail_without_a_companion(self):
        self.oj("serve")
        self.table("internet = true")
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("is on the engine's network (it started without a [network] table); `openjail reload` applies the table",
                      r.stdout)
        self.assertEqual([a for a in self.argvs() if a[:1] == ["exec"] and "nft" in a], [])

    def test_a_running_jail_without_a_companion_and_without_a_table(self):
        self.oj("serve")
        r = self.oj("net", "status")
        self.assertIn("is on the engine's network", r.stdout)
        self.assertNotIn("reload", r.stdout)

    def test_rules_that_cannot_be_read_are_an_error(self):
        self.table()
        self.oj("serve")
        self.add_exec(LIST, rc=1, stderr="Error: No such file or directory\n")
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("No such file or directory", r.stderr)

    def test_dry_run_prints_the_engine_command(self):
        self.table("internet = true")
        r = self.oj("--dry-run", "net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("docker exec <container>-net nft list table inet openjail", r.stdout.splitlines())
        self.assertEqual(self.argvs(), [])

    def test_an_invalid_table_is_an_error(self):
        self.table("lan = [1]")
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("[network] lan", r.stderr)

    def test_the_action_is_required_and_known(self):
        self.assertEqual(self.oj("net").returncode, 2)
        self.assertEqual(self.oj("net", "allow").returncode, 2)

    def test_it_is_in_the_help(self):
        self.assertIn("net status", self.oj("--help").stdout)


class Claude(NetCase):
    def test_claude_starts_with_the_internet_open(self):
        self.table("internet = true")
        r = self.oj("--dry-run", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Claude Code needs internet access", r.stderr)

    def test_claude_is_refused_when_only_the_lan_or_the_host_is_open(self):
        for text in ("lan = true", "host = true", "internet = false"):
            with self.subTest(text=text):
                self.table(text)
                r = self.oj("--dry-run", "claude")
                self.assertEqual(r.returncode, 1)
                self.assertIn("set `internet = true` in [network]", r.stderr)
                toml = self.jail / "config" / "openjail.toml"
                toml.write_text(toml.read_text().split("\n[network]")[0] + "\n")

    def test_claude_runs_in_a_jail_with_the_internet_open(self):
        self.table("internet = true")
        r = self.oj("--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)


class Info(NetCase):
    def info(self):
        return json.loads(self.oj("info", "--json").stdout)["network"]

    def text(self):
        return next(l for l in self.oj("info").stdout.splitlines() if l.startswith("network "))

    def test_no_table(self):
        self.assertEqual(self.info(), {"filtered": False, "outbound": "open", "log": None, "log_file": None,
                                      "cli": False})

    def test_closed(self):
        self.table()
        self.assertEqual(self.info(), {"filtered": True, "outbound": "closed", "internet": False, "lan": False, "host": False,
                                       "containers": False, **self.log_keys()})

    def test_filtered_json_keeps_the_entries_as_written(self):
        self.table('internet = true\nlan = ["10.0.0.0/8:22,443", "192.168.1.0/24"]\nhost = [11435, "8000-8100"]')
        self.assertEqual(self.info(), {"filtered": True, "outbound": "filtered", "internet": True,
                                       "lan": ["10.0.0.0/8:22,443", "192.168.1.0/24"], "host": ["11435", "8000-8100"],
                                       "containers": False, **self.log_keys()})

    def test_filtered_booleans(self):
        self.table("lan = true\nhost = true")
        self.assertEqual(self.info(), {"filtered": True, "outbound": "filtered", "internet": False, "lan": True, "host": True,
                                       "containers": False, **self.log_keys()})

    def test_text_says_what_is_open(self):
        self.table('internet = true\nlan = ["10.0.0.5:443"]\nhost = [11435]')
        t = self.text()
        self.assertIn("outbound closed ([network] table) except: internet, lan 10.0.0.5:443, host ports 11435; "
                      "other containers stay closed", t)

    def test_text_names_only_what_is_open(self):
        self.table("host = true")
        t = self.text()
        self.assertIn("except: host (all ports);", t)
        self.assertNotIn("internet", t)

    def test_an_invalid_table_keeps_the_error(self):
        self.table("internet = 3")
        self.assertIn("error", self.info())
        self.assertIn("[network] internet", self.info()["error"])
        self.assertIn("[network] internet", self.text())


class Audit(NetCase):
    def line(self):
        return next(l for l in self.oj("audit").stdout.splitlines() if "R3" in l)

    def test_r3_names_what_the_table_opens(self):
        self.table("internet = true\nhost = [11435]")
        self.oj("serve")
        self.add_exec(LIST, stdout=RULES)
        line = self.line()
        self.assertIn("PASS", line)
        self.assertIn("outbound closed by its rules ([network] table), except: internet, host ports 11435", line)

    def test_r3_for_a_table_that_opens_nothing(self):
        self.table()
        self.oj("serve")
        self.add_exec(LIST, stdout=RULES)
        self.assertNotIn("except", self.line())


if __name__ == "__main__":
    unittest.main()
