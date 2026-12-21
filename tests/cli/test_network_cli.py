"""Network rules on the command line (step 5): --net RULE (adds to the [network] table) and --net-only RULE (replaces what
it opens), global options. The parser and the merge as functions, then commands against the fake engine: a project with
no table, the warning, the fingerprint, the label a companion carries, `net status`, `info`, Claude Code, `reload`."""
import json
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_network import NetCase  # noqa: E402
from test_gap_high import values  # noqa: E402
from test_unit_a import OpenjailUnit  # noqa: E402

LIST = "nft list table inet openjail"
RULES = 'table inet openjail {\n\tchain out {\n\t\ttype filter hook output priority filter; policy drop;\n\t}\n}\n'
WARNING = "no [network] table in openjail.toml"


class Unit(OpenjailUnit):
    def parse(self, add=None, only=None):
        return self.mod.net_cli_parse(add, only)

    def refused(self, add=None, only=None):
        with self.assertRaises(SystemExit) as e:
            self.parse(add, only)
        return str(e.exception)

    def effective(self, table, add=None, only=None):
        """net_cfg() of a project whose [network] table is `table` (None: no table), with these options."""
        self.mod.PRJ = types.SimpleNamespace(cfg={} if table is None else {"network": table})
        self.mod.NET_CLI = self.parse(add, only) if add is not None or only is not None else None
        self.addCleanup(setattr, self.mod, "NET_CLI", None)
        return self.mod.net_cfg()


class Parser(Unit):
    def test_the_four_keys_alone_mean_true(self):
        for key in ("internet", "lan", "host", "containers"):
            with self.subTest(key=key):
                self.assertEqual(self.parse([key])["add"], [(key, True, key)])
                self.assertEqual(self.parse(None, [key])["only"], [(key, True, key)])

    def test_entries_are_those_of_the_toml_lists(self):
        got = self.parse(["lan=10.0.0.5:443", "host=11435", "host=8000-8100", "host=53/udp", "containers=openjail-llm:11435",
                          "containers=cache", "lan=[fd00::1]:443", "lan=192.168.1.0/24"])["add"]
        self.assertEqual([(k, e["text"]) for k, e, _ in got], [
            ("lan", "10.0.0.5:443"), ("host", "11435"), ("host", "8000-8100"), ("host", "53/udp"),
            ("containers", "openjail-llm:11435"), ("containers", "cache"), ("lan", "[fd00::1]:443"), ("lan", "192.168.1.0/24")])
        lan = got[0][1]
        self.assertEqual((str(lan["net"]), lan["ports"], lan["proto"]), ("10.0.0.5/32", [(443, 443)], "tcp"))
        self.assertEqual(got[1][1]["ports"], [(11435, 11435)])
        self.assertEqual(got[4][1]["name"], "openjail-llm")

    def test_the_entry_syntax_is_the_toml_one_even_for_an_int_looking_port(self):
        (rule,) = self.parse(["host=11435"])["add"]
        self.assertEqual({k: v for k, v in rule[1].items() if k != "cli"}, self.mod.net_host_entry(11435))
        self.assertIs(rule[1]["cli"], True)  # so that a refusal says it came from the command line

    def test_none_only_with_net_only_and_alone(self):
        self.assertEqual(self.parse(None, ["none"])["only"], [])  # replaces the table by nothing
        self.assertEqual(self.parse(["internet"], ["none"]), {"add": [("internet", True, "internet")], "only": []})

    def test_options_not_given(self):
        self.assertEqual(self.parse(None, None), {"add": [], "only": None})
        self.assertEqual(self.parse([], None), {"add": [], "only": None})

    def test_refusals_name_the_option(self):
        cases = [
            (["none"], None, "--net none: `none` only goes with --net-only"),
            (["wan"], None, "--net 'wan': the rule is internet, lan, host or containers"),
            (None, ["wan=1"], "--net-only 'wan=1': the rule is"),
            (["internet=true"], None, "--net 'internet=true': internet takes no entry"),
            (["internet="], None, "internet takes no entry"),
            ([""], None, "the rule is internet, lan, host or containers"),
            (["none=1"], None, "the rule is"),
            (None, ["none", "lan"], "--net-only none: `none` stands alone"),
            (None, ["lan", "none"], "--net-only none: `none` stands alone"),
            (["lan=not-an-address"], None, "--net lan=ENTRY ('lan=not-an-address'): 'not-an-address' is not an IPv4/IPv6"),
            (["lan="], None, "--net lan=ENTRY ('lan='): each entry is a string"),
            (None, ["lan=10.0.0.5:0"], "--net-only lan=ENTRY ('lan=10.0.0.5:0'): ports go from 1 to 65535"),
            (["host=0"], None, "--net host=ENTRY ('host=0'): ports go from 1 to 65535"),
            (["host=abc"], None, "--net host=ENTRY ('host=abc'): ports are numbers"),
            (["host="], None, "--net host=ENTRY"),
            (["containers=-db"], None, "--net containers=ENTRY ('containers=-db'): '-db' is not a container name"),
            (["containers=db:x"], None, "--net containers=ENTRY ('containers=db:x'): ports are numbers"),
            (["containers="], None, "--net containers=ENTRY"),
        ]
        for add, only, text in cases:
            with self.subTest(add=add, only=only):
                msg = self.refused(add, only)
                self.assertIn(text, msg)
                self.assertNotIn("openjail.toml", msg)
                self.assertNotIn("\n", msg)

    def test_spaces_around_a_rule_are_ignored(self):
        (rule,) = self.parse([" lan = 10.0.0.5 "])["add"]
        self.assertEqual((rule[0], rule[1]["text"]), ("lan", "10.0.0.5"))


class Merge(Unit):
    TABLE = {"internet": False, "lan": ["10.0.0.5:443"], "host": [22], "containers": ["db"]}

    def test_without_options_it_is_the_table(self):
        self.assertEqual(self.effective(self.TABLE)["lan"][0]["text"], "10.0.0.5:443")
        self.mod.NET_CLI = None
        self.assertIsNone(self.effective(None))
        self.assertIsNone(self.mod.net_cfg())
        self.mod.NET_CLI = self.parse(None, None)  # parsed, nothing given
        self.assertIsNone(self.mod.net_cfg())
        self.assertFalse(self.mod.net_cli_active())

    def test_net_adds_to_the_table(self):
        cfg = self.effective(self.TABLE, ["internet", "lan=10.0.0.6", "host=8000-8100", "containers=cache"])
        self.assertTrue(cfg["internet"])
        self.assertEqual([e["text"] for e in cfg["lan"]], ["10.0.0.5:443", "10.0.0.6"])
        self.assertEqual([e["text"] for e in cfg["host"]], ["22", "8000-8100"])
        self.assertEqual([e["text"] for e in cfg["containers"]], ["db", "cache"])

    def test_net_only_replaces_what_the_table_opens(self):
        cfg = self.effective(dict(self.TABLE, internet=True), None, ["lan=10.0.0.9"])
        self.assertEqual((cfg["internet"], cfg["host"], cfg["containers"]), (False, False, False))
        self.assertEqual([e["text"] for e in cfg["lan"]], ["10.0.0.9"])

    def test_net_only_none_opens_nothing_and_net_still_adds(self):
        cfg = self.effective(dict(self.TABLE, internet=True), None, ["none"])
        self.assertEqual({k: cfg[k] for k in self.mod.NET_TARGETS}, {"internet": False, "lan": False, "host": False, "containers": False})
        self.assertEqual(self.mod.net_opens(cfg), [])
        cfg = self.effective(self.TABLE, ["internet"], ["none"])
        self.assertEqual(self.mod.net_opens(cfg), ["internet"])

    def test_net_only_then_net_are_both_added(self):
        cfg = self.effective(self.TABLE, ["lan=10.0.0.7"], ["lan=10.0.0.6", "host"])
        self.assertEqual([e["text"] for e in cfg["lan"]], ["10.0.0.6", "10.0.0.7"])  # --net-only first, then --net
        self.assertIs(cfg["host"], True)

    def test_true_wins_over_a_list_whichever_comes_first(self):
        for table, add in (({"lan": True}, ["lan=10.0.0.6"]), ({"lan": ["10.0.0.5"]}, ["lan"]), ({"lan": False}, ["lan", "lan=10.0.0.6"]),
                           ({"lan": False}, ["lan=10.0.0.6", "lan"])):
            with self.subTest(table=table, add=add):
                self.assertIs(self.effective(table, add)["lan"], True)
        self.assertIs(self.effective({"host": ["22"]}, ["host"])["host"], True)
        self.assertIs(self.effective({}, ["containers=db", "containers"])["containers"], True)

    def test_duplicates_are_dropped_by_their_text(self):
        cfg = self.effective(self.TABLE, ["lan=10.0.0.5:443", "lan=10.0.0.5:443", "lan=10.0.0.5:8443", "host=22", "containers=db"])
        self.assertEqual([e["text"] for e in cfg["lan"]], ["10.0.0.5:443", "10.0.0.5:8443"])
        self.assertEqual([e["text"] for e in cfg["host"]], ["22"])
        self.assertEqual([e["text"] for e in cfg["containers"]], ["db"])

    def test_internet_is_true_if_any_says_so(self):
        self.assertTrue(self.effective({"internet": True}, ["lan"])["internet"])
        self.assertTrue(self.effective({"internet": False}, ["internet"])["internet"])
        self.assertTrue(self.effective({"internet": True}, None, ["internet"])["internet"])
        self.assertFalse(self.effective({"internet": True}, None, ["lan"])["internet"])

    def test_the_table_is_not_changed_by_a_merge(self):
        table = {"lan": ["10.0.0.5"]}
        self.effective(table, ["lan=10.0.0.6"])
        self.mod.NET_CLI = None
        self.assertEqual([e["text"] for e in self.mod.net_cfg()["lan"]], ["10.0.0.5"])

    def test_no_table_with_options_is_filtered_with_the_log_defaults(self):
        cfg = self.effective(None, ["host=11435"])
        self.assertEqual(self.mod.net_opens(cfg), ["host ports 11435"])
        self.assertEqual((cfg["log"], cfg["log_max_mib"]), ("all", 16))
        self.assertTrue(self.mod.net_cli_active())
        cfg = self.effective(None, None, ["none"])
        self.assertEqual((self.mod.net_opens(cfg), cfg["log"]), ([], "all"))

    def test_the_log_settings_are_the_tables_whatever_the_options(self):
        for add, only in ((["internet"], None), (None, ["internet"]), (None, ["none"])):
            with self.subTest(add=add, only=only):
                cfg = self.effective({"log": "refused", "log_max_mib": 3, "lan": True}, add, only)
                self.assertEqual((cfg["log"], cfg["log_max_mib"]), ("refused", 3))

    def test_a_bad_table_is_refused_even_when_net_only_replaces_it(self):
        with self.assertRaises(SystemExit) as e:
            self.effective({"lan": "nope"}, None, ["internet"])
        self.assertIn("[network] lan in openjail.toml", str(e.exception))

    def test_the_text_of_the_options_for_the_fingerprint(self):
        self.mod.NET_CLI = None
        self.assertEqual(self.mod.net_cli_text(), "")
        self.effective(self.TABLE, ["internet", "lan=10.0.0.6"], ["none"])
        self.assertEqual(self.mod.net_cli_text(), "only:;add:internet,lan=10.0.0.6")
        self.effective(self.TABLE, ["internet"])
        self.assertEqual(self.mod.net_cli_text(), "add:internet")
        self.effective(self.TABLE, None, ["host=22"])
        self.assertEqual(self.mod.net_cli_text(), "only:host=22;add:")

    def test_what_a_companion_was_started_with_is_the_opens_text(self):
        self.assertEqual(self.mod.net_opens_text(self.effective({}, ["lan=10.0.0.6", "internet"])), "internet, lan 10.0.0.6")
        self.assertEqual(self.mod.net_opens_text(self.effective({})), "nothing")

    def test_the_completer_offers_the_bare_keys(self):
        self.assertEqual(self.mod.complete_net_rules("")[:4], ["internet", "lan", "host", "containers"])
        self.assertEqual(self.mod.complete_net_rules("h"), ["host"])
        self.assertIn("none", self.mod.complete_net_only_rules(""))
        self.assertNotIn("none", self.mod.complete_net_rules(""))


class Command(NetCase):
    def started(self, *opts, args=("serve",)):
        r = self.oj(*opts, *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def label(self, role="net", key="openjail.net.opens"):
        return self.by_role()[role]["labels"].get(key)

    def test_a_project_without_a_table_is_filtered_by_the_options(self):
        r = self.started("--net", "host=11435")
        self.assertNotIn(WARNING, r.stderr)
        self.assertEqual(set(self.by_role()), {"net", "server"})
        self.assertEqual(values(self.runs()[1], "--network"), [f"container:{self.by_role()['net']['name']}"])
        self.assertEqual(self.label(), "host ports 11435")

    def test_the_warning_stays_without_options(self):
        r = self.started()
        self.assertIn(WARNING, r.stderr)
        self.assertEqual(set(self.by_role()), {"server"})

    def test_the_rules_have_the_log_defaults(self):
        r = self.oj("--net", "internet", "--dry-run", "serve")
        self.assertIn('counter log group 1 prefix "allow internet" accept comment "internet"', r.stdout)
        self.assertIn("python3 /usr/local/bin/openjail-netlog /log/connections.log 1 16777216 internet", r.stdout)

    def test_net_adds_to_the_table(self):
        self.table("host = [22]")
        r = self.oj("--net", "internet", "--net", "lan=10.0.0.5:443", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('comment "internet"', r.stdout)
        self.assertIn('ip daddr 10.0.0.5 tcp dport { 443 } counter log group 1 prefix "allow lan" accept comment "lan"', r.stdout)
        self.assertIn("1 16777216 internet, lan 10.0.0.5:443, host ports 22", r.stdout)

    def test_net_only_replaces_the_table_and_keeps_its_log_settings(self):
        self.table('internet = true\nlan = true\nlog = "refused"\nlog_max_mib = 2')
        r = self.oj("--net-only", "host=11435", "--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('comment "internet"', r.stdout)
        self.assertNotIn('comment "lan"', r.stdout)
        self.assertIn("1 2097152 host ports 11435", r.stdout)
        self.assertNotIn('prefix "allow', r.stdout)  # refused: only the drops

    def test_net_only_none_with_the_log_off_is_a_closed_companion_that_sleeps(self):
        self.table('internet = true\nlog = "off"')
        self.started("--net-only", "none")
        comp = self.runs()[0]
        self.assertEqual(comp[-2:], ["sleep", "infinity"])
        self.assertEqual(self.label(), "nothing")

    def test_the_options_come_before_the_command_in_both_spellings(self):
        for opts in (["--net=internet"], ["--net", "internet"]):
            with self.subTest(opts=opts):
                r = self.oj(*opts, "--dry-run", "serve")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("openjail.net.opens=internet", r.stdout)

    def test_a_bad_rule_is_refused_before_anything_is_read_or_started(self):
        for opts, text in ((["--net", "none"], "--net none"), (["--net", "wan"], "the rule is internet"),
                           (["--net-only", "none", "--net-only", "lan"], "stands alone"), (["--net", "lan=bad"], "--net lan=ENTRY"),
                           (["--net", "internet=1"], "takes no entry")):
            for command in ("serve", "list", "info"):
                with self.subTest(opts=opts, command=command):
                    self.clear_log()
                    r = self.oj(*opts, command)
                    self.assertEqual(r.returncode, 1)
                    self.assertIn(text, r.stderr)
                    self.assertEqual(self.calls(), [])

    def test_the_options_are_in_the_help(self):
        out = self.oj("--help").stdout
        self.assertIn("--net RULE", out)
        self.assertIn("--net-only RULE", out)


class Fingerprint(NetCase):
    def fp(self, name):
        return next(c for c in self.state_containers() if c["name"] == name)["labels"]["openjail.fp"]

    def server(self):
        return self.by_role()["server"]["name"]

    def test_the_same_options_the_same_fingerprint_none_the_old_one(self):
        self.table()
        fps = {}
        for opts in ((), ("--net", "internet"), ("--net", "internet"), ("--net-only", "none"), ("--net", "lan"), ()):
            self.oj(*opts, "serve")
            fps.setdefault(opts, set()).add(self.fp(self.server()))
            self.oj("stop")
        self.assertEqual({k: len(v) for k, v in fps.items()}, {(): 1, ("--net", "internet"): 1, ("--net-only", "none"): 1,
                                                                ("--net", "lan"): 1})
        distinct = {next(iter(v)) for v in fps.values()}
        self.assertEqual(len(distinct), 4)

    def test_without_options_the_fingerprint_does_not_mention_them(self):
        # no option: the hash is fed what it was fed before step 5 (net_cli_text is "" and adds nothing)
        self.table()
        self.oj("serve")
        plain = self.fp(self.server())
        self.oj("stop")
        self.oj("--net-only", "none", "serve")
        self.assertNotEqual(plain, self.fp(self.server()))

    def test_a_jail_started_with_other_rules_than_the_command_line_says_reload(self):
        self.table()
        self.oj("--net", "internet", "serve")
        for opts in ((), ("--net", "lan")):
            with self.subTest(opts=opts):
                r = self.oj(*opts, "serve")
                self.assertIn("`openjail reload` to apply the current one", r.stderr)
        r = self.oj("--net", "internet", "serve")
        self.assertNotIn("to apply the current one", r.stderr)

    def test_a_jail_started_without_options_says_it_when_options_come(self):
        self.table()
        self.oj("serve")
        r = self.oj("--net", "internet", "serve")
        self.assertIn("`openjail reload` to apply the current one", r.stderr)

    def test_reload_with_the_options_applies_them(self):
        self.table()
        self.oj("serve")
        old = self.by_role()["net"]["name"]
        r = self.oj("--net", "internet", "reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        by = self.by_role()
        self.assertNotEqual(by["net"]["name"], old)
        self.assertEqual(by["net"]["labels"]["openjail.net.opens"], "internet")
        self.assertEqual(self.fp(by["server"]["name"]), self.fp(by["server"]["name"]))
        self.assertNotIn("to apply the current one", self.oj("--net", "internet", "serve").stderr)

    def test_the_documented_consequence_a_later_command_without_them_says_the_configuration_changed(self):
        self.table()
        self.oj("--net", "internet", "serve")
        self.assertIn("different workspace/config", self.oj("serve").stderr)


class Status(NetCase):
    def lines(self, *opts):
        r = self.oj(*opts, "net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.splitlines()

    def setUp(self):
        super().setUp()
        self.add_exec(LIST, stdout=RULES)

    def test_the_companion_records_what_it_was_started_with(self):
        self.table("host = [22]")
        self.oj("--net", "internet", "serve")
        self.assertEqual(self.by_role()["net"]["labels"]["openjail.net.opens"], "internet, host ports 22")

    def test_the_same_options_say_nothing_more(self):
        self.table()
        self.oj("--net", "internet", "serve")
        self.assertFalse([l for l in self.lines("--net", "internet") if l.startswith("in force since")])

    def test_other_rules_now_than_at_the_start(self):
        self.table()
        self.oj("--net", "internet", "serve")
        out = self.lines()
        (line,) = [l for l in out if l.startswith("in force since its start")]
        self.assertEqual(line, "in force since its start: internet; the rules now give nothing: `openjail reload` applies the "
                               "current ones")
        out = self.lines("--net", "lan")
        self.assertIn("in force since its start: internet; the rules now give lan (all private ranges): `openjail reload` "
                      "applies the current ones", out)

    def test_a_table_without_options_has_nothing_to_add(self):
        self.table("lan = true")
        self.oj("serve")
        self.assertFalse([l for l in self.lines() if l.startswith("in force since")])

    def test_an_edited_table(self):
        self.table("lan = true")
        self.oj("serve")
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace("lan = true", "lan = true\nhost = true"))
        self.assertTrue([l for l in self.lines() if l.startswith("in force since its start: lan (all private ranges); the rules now give lan")])

    def test_a_companion_from_before_the_label_is_not_judged(self):
        self.table()
        self.oj("serve")
        self.set_label(self.by_role()["net"]["name"], "openjail.net.opens", None)
        self.assertFalse([l for l in self.lines("--net", "internet") if l.startswith("in force since")])

    def test_the_first_line_says_when_the_rules_come_from_the_command_line(self):
        self.assertIn("[network]  outbound closed except: internet (with --net/--net-only from the command line)",
                      self.lines("--net", "internet"))
        self.assertEqual(self.lines("--net-only", "none")[0],
                         "[network]  outbound closed (the rules open nothing) (with --net/--net-only from the command line)")

    def test_no_table_and_no_options(self):
        self.assertIn("[network]  no table in openjail.toml: the jail is on the engine's network, outbound open", self.lines())

    def test_a_jail_without_a_companion_when_the_options_come(self):
        self.oj("serve")  # no table, no options: on the engine's network
        out = self.lines("--net", "internet")
        self.assertIn("is on the engine's network (it started without a [network] table); `openjail reload` applies the table", out[-1])


class Info(NetCase):
    def network(self, *opts):
        return json.loads(self.oj(*opts, "info", "--json").stdout)["network"]

    def text(self, *opts):
        return next(l for l in self.oj(*opts, "info").stdout.splitlines() if l.startswith("network "))

    def test_json_says_whether_the_options_are_in_effect(self):
        self.table("host = [22]")
        self.assertIs(self.network()["cli"], False)
        j = self.network("--net", "internet")
        self.assertIs(j["cli"], True)
        self.assertEqual((j["internet"], j["host"], j["outbound"]), (True, ["22"], "filtered"))
        self.assertIs(self.network("--net-only", "none")["cli"], True)
        self.assertEqual(self.network("--net-only", "none")["outbound"], "closed")

    def test_no_table_with_options(self):
        j = self.network("--net", "lan=10.0.0.5")
        self.assertEqual((j["filtered"], j["cli"], j["lan"], j["log"]), (True, True, ["10.0.0.5"], "all"))
        self.assertIs(self.network()["filtered"], False)
        self.assertIs(self.network()["cli"], False)

    def test_text(self):
        self.table()
        self.assertNotIn("command line", self.text())
        t = self.text("--net", "internet")
        self.assertIn("except: internet", t)
        self.assertTrue(t.endswith("(with --net/--net-only from the command line)"), t)
        self.assertIn("(with --net/--net-only from the command line)", self.text("--net-only", "none"))


class ClaudeCode(NetCase):
    MSG = "Claude Code needs internet access and this project's [network] table closes it"

    def test_net_internet_lifts_the_refusal_for_this_start(self):
        self.table()
        r = self.oj("--net", "internet", "--dry-run", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(self.MSG, r.stderr)
        r = self.oj("--net", "internet", "--dry-run", "--claude", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_other_rules_do_not(self):
        self.table("internet = true")
        r = self.oj("--net-only", "lan", "--dry-run", "claude")  # replaced: no internet any more
        self.assertEqual(r.returncode, 1)
        self.assertIn(self.MSG, r.stderr)
        self.assertIn("--net internet", r.stderr)
        r = self.oj("--net", "lan", "--dry-run", "claude")  # added: the table's internet stays
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_no_table_with_options_that_close_the_internet(self):
        r = self.oj("--net", "host=11435", "--dry-run", "claude")
        self.assertEqual(r.returncode, 1)
        self.assertIn(self.MSG, r.stderr)
        self.assertEqual(self.oj("--dry-run", "claude").returncode, 0)  # no table, no options: open, as before

    def test_refused_in_a_jail_that_already_runs_too(self):
        self.table()
        self.oj("--net", "internet", "serve")
        self.clear_log()
        r = self.oj("claude")
        self.assertEqual(r.returncode, 1)
        self.assertIn(self.MSG, r.stderr)


class Reload(NetCase):
    def test_a_container_that_is_not_there_is_refused_before_the_jail_is_stopped(self):
        self.table()
        self.oj("serve")
        before = self.state_containers()
        self.clear_log()
        r = self.oj("--net", "containers=missing", "reload")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--net/--net-only containers=missing: missing: container not found", r.stderr)
        self.assertEqual([a for a in self.argvs() if a[0] in ("stop", "rm")], [])
        self.assertEqual(self.state_containers(), before)

    def test_the_same_for_a_serve_that_would_start_one(self):
        r = self.oj("--net", "containers=missing", "serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("missing: container not found", r.stderr)
        self.assertEqual(self.runs(), [])


if __name__ == "__main__":
    unittest.main()
