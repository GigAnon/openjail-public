"""The [network] table: outbound traffic closed by a second container (the companion), against the fake engine
(tests/cli/fake). The fake runs no command, so these check what openjail asks of the engine and in which order: the
rules themselves are checked on a real engine by tests/net/probe.sh.

- no table: nothing changes (no companion, the jail keeps its ports and its host alias);
- a table: the companion starts first with the ports and the alias, the rules are loaded, then the jail joins its
  network namespace; a failure at any step leaves no container and no open jail;
- stop, reload, list, info and the config checks know the companion.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_smoke import IMG  # noqa: E402
from test_gap_high import GapCase, free_ports, values  # noqa: E402

NET = "openjail/net:latest"


ND = 'icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit } accept comment "ipv6 neighbours"'


class NetCase(GapCase):
    def setUp(self):
        super().setUp()
        self.edit_state(lambda st: st["images"].update({NET: {"labels": {"openjail.net": "2"}, "id": "sha256:" + "d" * 64}}))

    def table(self, text=""):
        toml = self.jail / "config" / "openjail.toml"  # after the template's tables
        toml.write_text(toml.read_text() + "\n[network]\n" + text + "\n")

    def state_containers(self):
        return json.loads(self.state.read_text()).get("containers", [])

    def by_role(self):
        return {c["labels"].get("openjail.role"): c for c in self.state_containers()}

    def runs(self):
        return [a for a in self.argvs() if a[:1] == ["run"]]

    def project_hash(self):
        return json.loads(self.oj("info", "--json").stdout)["project"]["hash"]

    def log_keys(self, mode="all"):
        """What `info --json` says about the connection log of a table that does not set it, and that no command-line
        rules are in effect."""
        return {"log": mode, "log_file": str(self.net_dir() / "connections.log"), "cli": False}

    def net_dir(self):
        """The folder of the connection log on the host (the project's `net` folder)."""
        return self.data / self.project_hash() / "net"


class NoTable(NetCase):
    def test_no_companion_and_the_jail_keeps_its_alias(self):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        (run,) = self.runs()
        self.assertNotIn("--network", run)
        self.assertEqual(values(run, "--add-host"), ["host.docker.internal:host-gateway"])
        self.assertEqual([c["labels"]["openjail.role"] for c in self.state_containers()], ["server"])

    def test_stop_removes_only_the_jail(self):
        self.oj("serve")
        self.clear_log()
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a[0] for a in self.argvs() if a[0] in ("stop", "rm")], ["stop"])


class DenyAll(NetCase):
    def setUp(self):
        super().setUp()
        self.table()

    def test_companion_first_then_rules_then_the_jail(self):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        steps = [a for a in self.argvs() if a[0] == "run" or (a[0] == "exec" and "nft" in a)]
        self.assertEqual([s[0] for s in steps], ["run", "exec", "run"])
        comp, load, jail = steps
        name = values(jail, "--name")[0]
        self.assertEqual(values(comp, "--name"), [name + "-net"])
        self.assertEqual(load, ["exec", "-i", name + "-net", "nft", "-f", "-"])
        self.assertEqual(values(jail, "--network"), [f"container:{name}-net"])

    def test_the_companion_has_one_capability_and_the_jail_none(self):
        self.oj("serve")
        comp, jail = self.runs()
        self.assertEqual(values(comp, "--cap-drop"), ["ALL"])
        self.assertEqual(values(comp, "--cap-add"), ["NET_ADMIN"])
        self.assertIn("--read-only", comp)
        self.assertEqual(values(comp, "--pull"), ["never"])
        self.assertIn(NET, comp)
        # with the connection log on (the default) the listener is the main process, and the log's folder the one mount:
        # no workspace, no home, no credentials (log = "off": `sleep infinity` and no mount, see test_network_log)
        self.assertEqual(comp[comp.index(NET) + 1:comp.index(NET) + 3], ["python3", "/usr/local/bin/openjail-netlog"])
        self.assertEqual(values(comp, "-v"), [f"{self.net_dir()}:/log"])
        self.assertEqual(values(jail, "--cap-drop"), ["ALL"])
        self.assertEqual(values(jail, "--cap-add"), [])

    def test_the_alias_and_the_ports_move_to_the_companion(self):
        (port,) = free_ports(1)
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(f'ports = ["{port}:8080"]\n' + toml.read_text())
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        comp, jail = self.runs()
        self.assertEqual(values(comp, "-p"), [f"127.0.0.1:{port}:8080"])
        self.assertEqual(values(comp, "--add-host"), ["host.docker.internal:host-gateway"])
        self.assertEqual(values(jail, "-p"), [])  # the engines refuse both on a container that joins a namespace
        self.assertEqual(values(jail, "--add-host"), [])

    def test_labels_tie_the_companion_to_the_project_and_the_jail(self):
        self.oj("serve")
        roles = self.by_role()
        self.assertEqual(set(roles), {"net", "server"})
        net, jail = roles["net"]["labels"], roles["server"]["labels"]
        self.assertEqual(net["openjail.project"], jail["openjail.project"])
        self.assertEqual(net["openjail.jail"], roles["server"]["name"])
        self.assertNotIn("openjail.tools", net)

    def test_the_rules_close_everything_but_loopback_and_replies(self):
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        rules = [l[4:] for l in r.stdout.splitlines() if l.startswith("#   ")]
        self.assertEqual(rules[0], "table inet openjail {")
        body = [l.strip() for l in rules]
        self.assertIn("type filter hook output priority 0; policy drop;", body)
        accepts = [l for l in body if "accept" in l]
        self.assertEqual(accepts, ['oifname "lo" accept', "ct state established,related accept", ND])
        # the engine's resolver address is closed before loopback is accepted
        self.assertLess(body.index('ip daddr 127.0.0.11 counter log group 1 prefix "refuse engine resolver" reject with icmpx type admin-prohibited comment '
                                   '"engine resolver"'), body.index('oifname "lo" accept'))

    def test_a_second_start_reuses_the_running_jail(self):
        self.oj("serve")
        self.clear_log()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("already running", r.stdout)
        self.assertEqual(self.runs(), [])

    def test_stop_stops_the_jail_then_removes_the_companion(self):
        self.oj("serve")
        roles = self.by_role()
        self.clear_log()
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        ends = [a for a in self.argvs() if a[0] in ("stop", "rm")]
        self.assertEqual(ends, [["stop", roles["server"]["name"]], ["stop", "-t", "3", roles["net"]["name"]]])
        self.assertEqual(self.state_containers(), [])

    def test_stop_by_name_removes_its_companion(self):
        self.oj("serve")
        roles = self.by_role()
        r = self.oj("stop", roles["server"]["name"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state_containers(), [])

    def test_reload_replaces_both(self):
        self.oj("serve")
        before = {c["name"] for c in self.state_containers()}
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.by_role()
        self.assertEqual(set(after), {"net", "server"})
        self.assertFalse(before & {c["name"] for c in after.values()})
        self.assertEqual(after["net"]["name"], after["server"]["name"] + "-net")

    def test_a_companion_left_without_its_jail_is_removed_at_the_next_start(self):
        self.oj("serve")
        roles = self.by_role()
        self.edit_state(lambda st: st.update(containers=[c for c in st["containers"] if c["name"] != roles["server"]["name"]]))
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        names = {c["name"] for c in self.state_containers()}
        self.assertNotIn(roles["net"]["name"], names)
        self.assertEqual(len(names), 2)

    def test_the_companion_is_not_a_jail_for_the_other_commands(self):
        self.oj("serve")
        roles = self.by_role()
        self.clear_log()
        r = self.oj("exec", "true")  # picks the project's one container
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a[-2] for a in self.argvs() if a[0] == "exec"], [roles["server"]["name"]])
        r = self.oj("list")
        row = next(l for l in r.stdout.splitlines() if l.startswith(roles["net"]["name"]))
        self.assertEqual(row.split()[2:4], ["-", "net"])


class Failures(NetCase):
    def setUp(self):
        super().setUp()
        self.table()

    def test_no_net_image_is_refused_before_anything_starts(self):
        self.edit_state(lambda st: st["images"].pop(NET))
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("openjail/net:latest not found in docker", r.stderr)
        self.assertIn("openjail build", r.stderr)
        self.assertEqual(self.runs(), [])

    def test_rules_that_do_not_load_leave_no_container_and_no_jail(self):
        self.add_exec(r"nft -f -", rc=1, stderr="Error: Could not process rule: Operation not permitted\n")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the outbound rules did not load", r.stderr)
        self.assertIn("Operation not permitted", r.stderr)
        self.assertIn("the jail was not started", r.stderr)
        self.assertEqual(len(self.runs()), 1)  # the companion only
        self.assertEqual(self.state_containers(), [])

    def test_a_jail_that_does_not_start_takes_its_companion_with_it(self):
        self.edit_state(lambda st: st["images"].pop(IMG))
        self.edit_state(lambda st: st["images"].update({IMG: {"labels": {"org.opencontainers.image.version": "1"}}}))
        self.oj("serve")
        self.assertEqual(len(self.state_containers()), 2)
        self.oj("stop")
        self.assertEqual(self.state_containers(), [])


class AuditRule(NetCase):
    def test_r3_passes_on_the_companion_rules_and_fails_without_them(self):
        self.table()
        self.oj("serve")
        self.add_exec(r"nft list table inet openjail", stdout="table inet openjail {\n chain out {\n  type filter hook output priority filter; policy drop;\n }\n}\n")
        r = self.oj("audit")
        line = next(l for l in r.stdout.splitlines() if "R3" in l)
        self.assertIn("PASS", line)
        self.assertIn("outbound closed by its rules", line)

    def test_r3_fails_when_the_rules_cannot_be_read(self):
        self.table()
        self.oj("serve")
        self.add_exec(r"nft list table inet openjail", rc=1, stderr="Error: No such file or directory\n")
        r = self.oj("audit")
        line = next(l for l in r.stdout.splitlines() if "R3" in l)
        self.assertIn("FAIL", line)


class ClaudeCode(NetCase):
    MSG = "Claude Code needs internet access and this project's [network] table closes it"

    def test_claude_is_refused_before_anything_starts(self):
        self.table()
        for args in (("claude",), ("--claude", "run"), ("--dry-run", "claude")):
            with self.subTest(args=args):
                self.clear_log()
                r = self.oj(*args)
                self.assertEqual(r.returncode, 1)
                self.assertIn(self.MSG, r.stderr)
                self.assertEqual(self.runs(), [])
        self.assertEqual(self.state_containers(), [])

    def test_claude_is_refused_in_a_jail_that_already_runs(self):
        self.table()
        self.oj("serve")
        self.clear_log()
        for args in (("claude",), ("--claude", "join")):
            with self.subTest(args=args):
                r = self.oj(*args)
                self.assertEqual(r.returncode, 1)
                self.assertIn(self.MSG, r.stderr)
        self.assertEqual([a for a in self.argvs() if a[0] == "exec"], [])

    def test_without_the_table_claude_starts(self):
        r = self.oj("--dry-run", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(self.MSG, r.stderr)

    def test_the_other_agents_are_not_refused(self):
        self.table()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)


class Config(NetCase):
    def test_a_bad_containers_value_is_refused_naming_the_key(self):
        for value in ('"openjail-llm"', "5", '["-db"]', '["db:0"]', '["db:x"]'):
            with self.subTest(value=value):
                toml = self.jail / "config" / "openjail.toml"
                keep = toml.read_text()
                self.table(f"containers = {value}")
                r = self.oj("serve")
                self.assertEqual(r.returncode, 1)
                self.assertIn("[network] containers in openjail.toml", r.stderr)
                self.assertEqual(self.runs(), [])
                toml.write_text(keep)

    def test_a_bad_value_is_refused_naming_its_key(self):
        for table, key in (("internet = 1", "internet"), ('lan = "10.0.0.0/8"', "lan"), ("host = [0]", "host"),
                           ('containers = ["a:0"]', "containers")):
            with self.subTest(table=table):
                toml = self.jail / "config" / "openjail.toml"
                keep = toml.read_text()
                self.table(table)
                r = self.oj("serve")
                self.assertEqual(r.returncode, 1)
                self.assertIn(f"[network] {key} in openjail.toml", r.stderr)
                self.assertEqual(self.runs(), [])
                toml.write_text(keep)

    def test_false_is_accepted(self):
        self.table("internet = false\nlan = false\nhost = false\ncontainers = false")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs()), 2)

    def test_log_keys_are_accepted(self):  # step 3 refused them ("not in this version yet"); the bad values: test_network_rules
        self.table('log = "refused"\nlog_max_mib = 4')
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_not_a_table(self):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text("network = true\n" + toml.read_text())
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("network in openjail.toml: a table", r.stderr)

    def test_unknown_key_warns(self):
        self.table("intenet = false")
        r = self.oj("--dry-run", "serve")
        self.assertIn("warning: unknown key 'network.intenet'", r.stderr)

    def test_a_table_added_while_running_says_reload(self):
        self.oj("serve")
        self.table()
        r = self.oj("serve")
        self.assertIn("`openjail reload` to apply the current one", r.stderr)

    def test_info_says_which(self):
        r = self.oj("info")
        self.assertIn("network    the engine's network, outbound open (no [network] table)", r.stdout)
        self.table()
        r = self.oj("info")
        self.assertIn("network    outbound closed ([network] table)", r.stdout)
        j = json.loads(self.oj("info", "--json").stdout)
        self.assertEqual(j["network"], {"filtered": True, "outbound": "closed", "internet": False, "lan": False, "host": False,
                                  "containers": False, **self.log_keys()})

    def test_info_does_not_count_the_companion_as_a_container(self):
        self.table()
        self.oj("serve")
        j = json.loads(self.oj("info", "--json").stdout)
        text = json.dumps(j)
        self.assertNotIn("-net\"", text)


class DryRun(NetCase):
    def test_dry_run_shows_the_companion_the_rules_and_the_jail(self):
        self.table()
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        kinds = [("companion" if "openjail.role=net" in l else "rules" if " nft -f -" in l else "jail")
                 for l in lines if l.startswith("docker run ") or " nft -f -" in l]
        self.assertEqual(kinds, ["companion", "rules", "jail"])
        self.assertEqual(self.state_containers(), [])

    def test_dry_run_stop_names_the_companion(self):
        self.table()
        r = self.oj("--dry-run", "stop")
        self.assertEqual(r.stdout.splitlines(), ["docker stop <container>", "docker stop -t 3 <container>-net"])


if __name__ == "__main__":
    unittest.main()
