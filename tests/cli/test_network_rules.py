"""The [network] table's openings, as functions (no engine): the parser (net_cfg), the facts (net_facts) and the
ruleset (net_rules, a pure function of the two). What the rules do in a kernel is checked by hand and by
tests/net/probe.sh, never here: the suite does not need nft."""
import json
import re
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_unit_a import OpenjailUnit  # noqa: E402

FACTS = {"host4": ["10.89.0.1", "192.168.1.20"], "host6": ["fd00::20"], "subnets4": ["10.89.0.0/24"],
         "subnets6": ["fd00:1::/64"], "dns": ["10.89.0.1"]}
EMPTY = {"host4": [], "host6": [], "subnets4": [], "subnets6": [], "dns": []}


ND = 'icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit } accept comment "ipv6 neighbours"'
REFUSE = 'reject with icmpx type admin-prohibited'  # what a refused packet gets: an answer at once, not a silent drop
MLD = 'icmpv6 type { mld-listener-report, mld-listener-done, mld2-listener-report } drop comment "ipv6 multicast reports"'


class Base(OpenjailUnit):
    def cfg(self, **table):
        """net_cfg() of a [network] table with these keys; the connection log is off unless the test says otherwise:
        most tests here are about the openings, and the log statements are in LogStatements."""
        self.mod.PRJ = types.SimpleNamespace(cfg={"network": {"log": "off", **table}})
        return self.mod.net_cfg()

    def refused(self, **table):
        with self.assertRaises(SystemExit) as e:
            self.cfg(**table)
        return str(e.exception)

    def rules(self, facts=FACTS, **table):
        text = self.mod.net_rules(self.cfg(**table), facts)
        return [l.strip() for l in text.splitlines()[3:-2]]


class Parser(Base):
    def test_no_table(self):
        self.mod.PRJ = types.SimpleNamespace(cfg={})
        self.assertIsNone(self.mod.net_cfg())

    def test_empty_table_opens_nothing(self):
        self.assertEqual(self.cfg(), {"internet": False, "lan": False, "host": False, "containers": False, "log": "off",
                                      "log_max_mib": 16})

    def test_empty_lists_mean_false(self):
        self.assertEqual(self.cfg(lan=[], host=[], containers=[]),
                         {"internet": False, "lan": False, "host": False, "containers": False, "log": "off", "log_max_mib": 16})

    def test_booleans(self):
        self.assertEqual(self.cfg(internet=True, lan=True, host=True, containers=True),
                         {"internet": True, "lan": True, "host": True, "containers": True, "log": "off", "log_max_mib": 16})
        self.assertEqual(self.cfg(containers=False)["containers"], False)

    def test_lan_entries(self):
        got = self.cfg(lan=["192.168.1.0/24", "10.0.0.5", "10.0.0.5:443", "10.0.0.0/8:22,443", "10.0.0.7:8000-8100",
                            "10.0.0.53:53/udp", "fd00::/8", "[fd00::1]:443", "[fd00::2]"])["lan"]
        self.assertEqual([(str(e["net"]), e["ports"], e["proto"]) for e in got], [
            ("192.168.1.0/24", None, "tcp"), ("10.0.0.5/32", None, "tcp"), ("10.0.0.5/32", [(443, 443)], "tcp"),
            ("10.0.0.0/8", [(22, 22), (443, 443)], "tcp"), ("10.0.0.7/32", [(8000, 8100)], "tcp"),
            ("10.0.0.53/32", [(53, 53)], "udp"), ("fd00::/8", None, "tcp"), ("fd00::1/128", [(443, 443)], "tcp"),
            ("fd00::2/128", None, "tcp")])
        self.assertEqual(got[0]["text"], "192.168.1.0/24")  # as written, for info

    def test_containers_entries(self):
        got = self.cfg(containers=["openjail-llm:11435", "some-db:5432,5433", "cache", "a.b_c-1:8000-8100", "dns:53/udp"])["containers"]
        self.assertEqual([(e["text"], e["name"], e["ports"], e["proto"]) for e in got], [
            ("openjail-llm:11435", "openjail-llm", [(11435, 11435)], "tcp"),
            ("some-db:5432,5433", "some-db", [(5432, 5432), (5433, 5433)], "tcp"),
            ("cache", "cache", None, "tcp"), ("a.b_c-1:8000-8100", "a.b_c-1", [(8000, 8100)], "tcp"),
            ("dns:53/udp", "dns", [(53, 53)], "udp")])

    def test_containers_true_false_and_empty(self):
        self.assertIs(self.cfg(containers=True)["containers"], True)
        self.assertIs(self.cfg(containers=False)["containers"], False)
        self.assertIs(self.cfg(containers=[])["containers"], False)
        self.mod.PRJ = types.SimpleNamespace(cfg={"network": {}})
        self.assertIs(self.mod.net_cfg()["containers"], False)

    def test_lan_host_bits_are_masked(self):
        self.assertEqual(str(self.cfg(lan=["10.0.0.5/8"])["lan"][0]["net"]), "10.0.0.0/8")

    def test_host_entries(self):
        got = self.cfg(host=[11435, "8000-8100", "53/udp", "22,443", "80/tcp"])["host"]
        self.assertEqual([(e["text"], e["ports"], e["proto"]) for e in got], [
            ("11435", [(11435, 11435)], "tcp"), ("8000-8100", [(8000, 8100)], "tcp"), ("53/udp", [(53, 53)], "udp"),
            ("22,443", [(22, 22), (443, 443)], "tcp"), ("80/tcp", [(80, 80)], "tcp")])

    def test_refusals_name_the_key_and_show_an_example(self):
        cases = [
            ({"internet": "yes"}, "[network] internet", "internet = true"),
            ({"internet": ["10.0.0.0/8"]}, "[network] internet", "internet = true"),
            ({"lan": "10.0.0.0/8"}, "[network] lan", "lan = true"),
            ({"lan": 3}, "[network] lan", "lan = true"),
            ({"host": "11435"}, "[network] host", "host = true"),
            ({"host": 11435}, "[network] host", "host = true"),
            ({"lan": [5]}, "[network] lan", "each entry is a string"),
            ({"lan": [""]}, "[network] lan", "each entry is a string"),
            ({"lan": ["not-an-address"]}, "[network] lan", "is not an IPv4/IPv6 address"),
            ({"lan": ["10.0.0.0/33"]}, "[network] lan", "is not an IPv4/IPv6 address"),
            ({"lan": ["10.0.0.5:0"]}, "[network] lan", "ports go from 1 to 65535"),
            ({"lan": ["10.0.0.5:65536"]}, "[network] lan", "ports go from 1 to 65535"),
            ({"lan": ["10.0.0.5:9-3"]}, "[network] lan", "ports go from 1 to 65535"),
            ({"lan": ["10.0.0.5:http"]}, "[network] lan", "ports are numbers"),
            ({"lan": ["10.0.0.5:22,"]}, "[network] lan", "ports are numbers"),
            ({"lan": ["10.0.0.5:22/icmp"]}, "[network] lan", "must be tcp or udp"),
            ({"lan": ["[fd00::1"]}, "[network] lan", "[ADDRESS]"),
            ({"lan": ["[fd00::1]443"]}, "[network] lan", "[ADDRESS]"),
            ({"lan": ["[10.0.0.5:443"]}, "[network] lan", "[ADDRESS]"),
            ({"host": [0]}, "[network] host", "ports go from 1 to 65535"),
            ({"host": [70000]}, "[network] host", "ports go from 1 to 65535"),
            ({"host": ["9-3"]}, "[network] host", "ports go from 1 to 65535"),
            ({"host": ["abc"]}, "[network] host", "ports are numbers"),
            ({"host": [True]}, "[network] host", "each entry is a port number"),
            ({"host": [1.5]}, "[network] host", "each entry is a port number"),
            ({"host": ["53/sctp"]}, "[network] host", "must be tcp or udp"),
            ({"containers": "openjail-llm"}, "[network] containers", "containers = true"),
            ({"containers": 5}, "[network] containers", "containers = true"),
            ({"containers": [5]}, "[network] containers", "each entry is a string"),
            ({"containers": [""]}, "[network] containers", "each entry is a string"),
            ({"containers": ["-db"]}, "[network] containers", "is not a container name"),
            ({"containers": ["some db"]}, "[network] containers", "is not a container name"),
            ({"containers": [":5432"]}, "[network] containers", "is not a container name"),
            ({"containers": ["db:"]}, "[network] containers", "ports are numbers"),
            ({"containers": ["db:0"]}, "[network] containers", "ports go from 1 to 65535"),
            ({"containers": ["db:80-9"]}, "[network] containers", "ports go from 1 to 65535"),
            ({"containers": ["db:http"]}, "[network] containers", "ports are numbers"),
            ({"containers": ["db:53/icmp"]}, "[network] containers", "must be tcp or udp"),
            ({"log": "everything"}, "[network] log", '"all", "refused" or "off"'),
            ({"log": True}, "[network] log", '"all", "refused" or "off"'),
            ({"log_max_mib": 0}, "[network] log_max_mib", "from 1 to 1024"),
            ({"log_max_mib": 1025}, "[network] log_max_mib", "from 1 to 1024"),
            ({"log_max_mib": "16"}, "[network] log_max_mib", "from 1 to 1024"),
            ({"log_max_mib": 1.5}, "[network] log_max_mib", "from 1 to 1024"),
            ({"log_max_mib": True}, "[network] log_max_mib", "from 1 to 1024"),
        ]
        for table, key, text in cases:
            with self.subTest(table=table):
                msg = self.refused(**table)
                self.assertIn(key, msg)
                self.assertIn(text, msg)
                self.assertNotIn("\n", msg)
                self.assertIn("openjail.toml", msg)
                if "each entry" not in msg:
                    self.assertIn("e.g.", msg)

    def test_an_unbracketed_ipv6_address_is_an_address_not_ports(self):
        (e,) = self.cfg(lan=["fd00::1:443"])["lan"]
        self.assertEqual((str(e["net"]), e["ports"]), ("fd00::1:443/128", None))

    def test_opens_in_words(self):
        none = self.cfg()
        self.assertEqual(self.mod.net_opens(none), [])
        full = self.cfg(internet=True, lan=["10.0.0.5:443"], host=[11435])
        self.assertEqual(self.mod.net_opens(full), ["internet", "lan 10.0.0.5:443", "host ports 11435"])
        self.assertEqual(self.mod.net_opens(self.cfg(lan=True, host=True)), ["lan (all private ranges)", "host (all ports)"])
        self.assertEqual(self.mod.net_opens(self.cfg(containers=["openjail-llm:11435", "cache"])),
                         ["containers openjail-llm:11435, cache"])
        self.assertEqual(self.mod.net_opens(self.cfg(containers=True)), ["containers (all)"])

    def test_net_internet(self):
        self.assertTrue(self.mod.net_internet(None))
        self.assertFalse(self.mod.net_internet(self.cfg()))
        self.assertTrue(self.mod.net_internet(self.cfg(internet=True)))


class Rules(Base):
    def test_nothing_open_still_closes_everything(self):
        self.assertEqual(self.rules(), [
            'ip daddr 127.0.0.11 counter reject with icmpx type admin-prohibited comment "engine resolver"',
            'oifname "lo" accept',
            "ct state established,related accept", ND,
            'ip daddr { 10.89.0.1, 192.168.1.20 } counter reject with icmpx type admin-prohibited comment "host"',
            'ip6 daddr { fd00::20 } counter reject with icmpx type admin-prohibited comment "host"',
            'ip daddr { 10.89.0.0/24 } counter reject with icmpx type admin-prohibited comment "containers"',
            'ip6 daddr { fd00:1::/64 } counter reject with icmpx type admin-prohibited comment "containers"',
            MLD, 'counter reject with icmpx type admin-prohibited comment "refused"'])

    def test_the_table_and_the_chain(self):
        text = self.mod.net_rules(self.cfg(), FACTS)
        self.assertTrue(text.startswith("table inet openjail {\n    chain out {\n"
                                        "        type filter hook output priority 0; policy drop;\n"))
        self.assertTrue(text.endswith("    }\n}\n"))

    def test_no_facts_is_the_step_one_ruleset_plus_a_note(self):
        r = self.rules(facts=None)
        self.assertEqual(r[0], "# host addresses, the engine's subnets and the resolvers are read from the companion at start")
        self.assertEqual(r[1:], ['ip daddr 127.0.0.11 counter reject with icmpx type admin-prohibited comment "engine resolver"', 'oifname "lo" accept',
                                 "ct state established,related accept", ND, MLD, 'counter reject with icmpx type admin-prohibited comment "refused"'])

    def test_empty_facts_leave_no_empty_set(self):
        for table in ({}, {"internet": True, "lan": True, "host": True}, {"host": [22]}):
            with self.subTest(table=table):
                text = "\n".join(self.rules(facts=EMPTY, **table))
                self.assertNotIn("{ }", text)
                self.assertNotIn("{  }", text)
        r = self.rules(facts=EMPTY)
        self.assertEqual(r, ['ip daddr 127.0.0.11 counter reject with icmpx type admin-prohibited comment "engine resolver"', 'oifname "lo" accept',
                             "ct state established,related accept", ND, MLD, 'counter reject with icmpx type admin-prohibited comment "refused"'])

    def test_everything_open_in_order(self):
        r = self.rules(internet=True, lan=True, host=True)
        kinds = [x.rsplit('comment "', 1)[1][:-1] if "comment" in x else x for x in r]
        self.assertEqual(kinds, ["engine resolver", 'oifname "lo" accept', "ct state established,related accept", "ipv6 neighbours",
                                 "dns", "dns", "host", "host", "host", "host", "containers", "containers", "lan", "lan",
                                 "internet", "internet", "ipv6 multicast reports", "refused"])
        self.assertIn('ip daddr { 10.89.0.1, 192.168.1.20 } counter accept comment "host"', r)
        self.assertIn('ip6 daddr { fd00::20 } counter accept comment "host"', r)

    def test_host_and_containers_are_closed_before_lan_and_internet(self):
        r = self.rules(internet=True, lan=True, host=[22])
        first = {w: min(i for i, x in enumerate(r) if f'comment "{w}"' in x and "accept" in x) for w in ("lan", "internet")}
        drop = {w: max(i for i, x in enumerate(r) if f'comment "{w}"' in x and REFUSE in x) for w in ("host", "containers")}
        for opening in first.values():
            for closing in drop.values():
                self.assertLess(closing, opening)
        # and the ports opened on the host come before the host is closed
        self.assertLess(min(i for i, x in enumerate(r) if 'accept comment "host"' in x),
                        min(i for i, x in enumerate(r) if 'reject with icmpx type admin-prohibited comment "host"' in x))

    def test_dns_only_with_internet(self):
        self.assertFalse([x for x in self.rules(lan=True, host=True) if "dns" in x])
        r = [x for x in self.rules(internet=True) if "dns" in x]
        self.assertEqual(r, ['ip daddr 10.89.0.1 udp dport 53 accept comment "dns"',
                             'ip daddr 10.89.0.1 tcp dport 53 accept comment "dns"'])

    def test_dns_ipv6_resolver(self):
        r = self.rules(facts=dict(FACTS, dns=["fd00::53"]), internet=True)
        self.assertIn('ip6 daddr fd00::53 udp dport 53 accept comment "dns"', r)
        self.assertIn('ip6 daddr fd00::53 tcp dport 53 accept comment "dns"', r)

    def test_dockers_resolver_is_closed_unless_internet_opens_it(self):
        docker = dict(FACTS, dns=["127.0.0.11"])
        closed = 'ip daddr 127.0.0.11 counter reject with icmpx type admin-prohibited comment "engine resolver"'
        self.assertIn(closed, self.rules(facts=docker))
        self.assertIn(closed, self.rules(facts=docker, lan=True))
        r = self.rules(facts=docker, internet=True)
        self.assertNotIn(closed, r)
        self.assertIn('ip daddr 127.0.0.11 udp dport 53 accept comment "dns"', r)
        self.assertIn(closed, self.rules(facts=FACTS, internet=True))  # another resolver: 127.0.0.11 stays closed

    def test_host_true(self):
        r = self.rules(host=True)
        self.assertEqual(r[4:6], ['ip daddr { 10.89.0.1, 192.168.1.20 } counter accept comment "host"',
                                  'ip6 daddr { fd00::20 } counter accept comment "host"'])

    def test_host_ports_by_protocol(self):
        r = self.rules(host=[11435, "8000-8100", "53/udp", "22,443"])
        self.assertEqual(r[4:8], [
            'ip daddr { 10.89.0.1, 192.168.1.20 } tcp dport { 11435, 8000-8100, 22, 443 } counter accept comment "host"',
            'ip daddr { 10.89.0.1, 192.168.1.20 } udp dport { 53 } counter accept comment "host"',
            'ip6 daddr { fd00::20 } tcp dport { 11435, 8000-8100, 22, 443 } counter accept comment "host"',
            'ip6 daddr { fd00::20 } udp dport { 53 } counter accept comment "host"'])

    def test_host_ports_only_for_the_families_that_exist(self):
        r = self.rules(facts=dict(FACTS, host6=[]), host=[11435])
        self.assertEqual([x for x in r if "accept comment" in x],
                         [ND, 'ip daddr { 10.89.0.1, 192.168.1.20 } tcp dport { 11435 } counter accept comment "host"'])

    def test_lan_true(self):
        r = self.rules(lan=True)
        self.assertIn('ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } '
                      'counter accept comment "lan"', r)
        self.assertIn('ip6 daddr { fc00::/7, fe80::/10 } counter accept comment "lan"', r)
        self.assertFalse([x for x in r if "internet" in x])

    def test_lan_entries_one_rule_each(self):
        r = self.rules(lan=["192.168.1.0/24", "10.0.0.5", "10.0.0.5:443", "10.0.0.0/8:22,443", "10.0.0.7:8000-8100",
                            "10.0.0.53:53/udp", "fd00::/8", "[fd00::1]:443", "[fd00::2]:53/udp"])
        lan = [x for x in r if 'comment "lan"' in x]
        self.assertEqual(lan, [
            'ip daddr 192.168.1.0/24 counter accept comment "lan"',
            'ip daddr 10.0.0.5 counter accept comment "lan"',
            'ip daddr 10.0.0.5 tcp dport { 443 } counter accept comment "lan"',
            'ip daddr 10.0.0.0/8 tcp dport { 22, 443 } counter accept comment "lan"',
            'ip daddr 10.0.0.7 tcp dport { 8000-8100 } counter accept comment "lan"',
            'ip daddr 10.0.0.53 udp dport { 53 } counter accept comment "lan"',
            'ip6 daddr fd00::/8 counter accept comment "lan"',
            'ip6 daddr fd00::1 tcp dport { 443 } counter accept comment "lan"',
            'ip6 daddr fd00::2 udp dport { 53 } counter accept comment "lan"'])

    def test_internet_is_everything_but_the_private_ranges(self):
        r = self.rules(internet=True)
        self.assertIn('ip daddr != { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, '
                      '192.168.0.0/16, 224.0.0.0/4, 240.0.0.0/4 } counter accept comment "internet"', r)
        self.assertIn('ip6 daddr != { ::1, fc00::/7, fe80::/10, ff00::/8 } counter accept comment "internet"', r)
        self.assertEqual(r[-1], 'counter reject with icmpx type admin-prohibited comment "refused"')

    def test_nothing_opened_means_no_accept_but_loopback_and_replies(self):
        r = self.rules()
        self.assertEqual([x for x in r if "accept" in x], ['oifname "lo" accept', "ct state established,related accept", ND])

    def test_every_set_has_an_element(self):
        for table in ({"internet": True, "lan": True, "host": True}, {"lan": ["10.0.0.5"], "host": [1]}):
            for facts in (FACTS, EMPTY, dict(FACTS, host6=[], subnets6=[])):
                text = self.mod.net_rules(self.cfg(**table), facts)
                self.assertNotIn("{ }", text)
                self.assertNotIn("{  }", text)


class LogSettings(Base):
    """The log keys of the table: defaults, values, refusals (the refused values are in Parser)."""

    def table(self, **table):
        self.mod.PRJ = types.SimpleNamespace(cfg={"network": table})
        return self.mod.net_cfg()

    def test_defaults(self):
        cfg = self.table()
        self.assertEqual((cfg["log"], cfg["log_max_mib"]), ("all", 16))

    def test_values(self):
        for mode in ("all", "refused", "off"):
            for mib in (1, 16, 1024):
                with self.subTest(mode=mode, mib=mib):
                    cfg = self.table(log=mode, log_max_mib=mib)
                    self.assertEqual((cfg["log"], cfg["log_max_mib"]), (mode, mib))

    def test_the_log_keys_are_known_to_the_unknown_key_check(self):
        self.assertTrue({"log", "log_max_mib"} <= self.mod.NET_KEYS)


class ActiveRefusal(Base):
    """Refused traffic is answered at once, so that a tool fails fast instead of waiting for its timeout; the answer
    is "administratively prohibited", which a program sees as "No route to host", not as a closed port."""

    def test_every_closing_rule_refuses_actively_and_none_drops_silently(self):
        mod = self.mod
        facts = {"host4": ["10.89.0.1"], "host6": ["fd00::20"], "subnets4": ["10.89.0.0/24"], "subnets6": [],
                 "dns": ["127.0.0.53"], "targets": []}
        body = [l.strip() for l in mod.net_rules({"internet": True, "lan": True, "host": [], "containers": False,
                                                  "log": "off", "log_max_mib": 16}, facts).splitlines()]
        closing = [l for l in body if 'comment "' in l and not l.endswith(('"dns"', '"lan"', '"internet"', '"ipv6 neighbours"'))]
        self.assertEqual([l for l in closing if " drop " in l], [MLD])  # the kernel's own group reports only
        for word in ("engine resolver", "host", "containers", "refused"):
            self.assertTrue([l for l in closing if l.endswith(f'{REFUSE} comment "{word}"')], word)
        self.assertEqual(mod.NET_REFUSE, REFUSE)


class LogStatements(Base):
    """net_rules with the connection log: a statement between `counter` and the verdict, by mode."""

    ALL = {"internet": True, "lan": ["10.0.0.5:443", "fd00::/8"], "host": [22, "8000-8100"], "containers": True}
    LOG = re.compile(r' log group 1 prefix "([^"]*)"')

    def text(self, mode, facts=FACTS, **table):
        return self.mod.net_rules(self.cfg(**{**self.ALL, **table, "log": mode}), facts)

    def lines(self, mode, **kw):
        return [l.strip() for l in self.text(mode, **kw).splitlines()[3:-2]]

    def test_every_rule_that_opens_or_closes_something_is_logged_in_all(self):
        for line in self.lines("all"):
            if line.startswith("#") or any(w in line for w in ('oifname "lo"', "ct state", "icmpv6")):
                continue
            with self.subTest(line=line):
                self.assertRegex(line, r'^.* (counter )?log group 1 prefix "(allow|refuse) [^"]+" (accept|reject with icmpx type admin-prohibited) comment "[^"]+"$')

    def test_the_statement_sits_between_the_counter_and_the_verdict(self):
        r = self.lines("all")
        self.assertIn('ip daddr 10.0.0.5 tcp dport { 443 } counter log group 1 prefix "allow lan" accept comment "lan"', r)
        self.assertIn('ip daddr { 10.89.0.1, 192.168.1.20 } counter log group 1 prefix "refuse host" reject with icmpx type admin-prohibited comment "host"', r)
        self.assertIn('ip daddr 127.0.0.11 counter log group 1 prefix "refuse engine resolver" reject with icmpx type admin-prohibited comment "engine resolver"', r)
        self.assertEqual(r[-1], 'counter log group 1 prefix "refuse refused" reject with icmpx type admin-prohibited comment "refused"')

    def test_dns_has_no_counter_and_the_statement_goes_before_accept(self):
        r = self.lines("all", facts=dict(FACTS, dns=["10.89.0.1", "fd00::53"]))
        self.assertIn('ip daddr 10.89.0.1 udp dport 53 log group 1 prefix "allow dns" accept comment "dns"', r)
        self.assertIn('ip6 daddr fd00::53 tcp dport 53 log group 1 prefix "allow dns" accept comment "dns"', r)

    def test_the_prefix_is_allow_or_refuse_and_the_comment(self):
        cfg = self.cfg(**{**self.ALL, "containers": ["openjail-llm:11435", "db"], "log": "all"})
        by = {e["text"]: e for e in cfg["containers"]}
        targets = [{"name": "openjail-llm", "network": "n", "ip": "172.20.0.5", "entry": by["openjail-llm:11435"]},
                   {"name": "db", "network": "n", "ip": "172.20.0.6", "entry": by["db"]}]
        text = self.mod.net_rules(cfg, dict(FACTS, targets=targets))
        for want in ("allow container openjail-llm", "allow container db", "allow internet", "allow lan", "allow host",
                     "refuse host", "refuse containers", "refuse refused"):
            with self.subTest(prefix=want):
                self.assertIn(f'prefix "{want}"', text)

    def test_refused_logs_the_drops_only(self):
        for line in self.lines("refused"):
            if line.startswith("#"):
                continue
            with self.subTest(line=line):
                if line == MLD:  # the kernel's own group reports: dropped, never logged
                    self.assertNotIn("log group", line)
                elif f" {REFUSE} " in line:
                    self.assertRegex(line, r'counter log group 1 prefix "refuse [^"]+" reject with icmpx type admin-prohibited comment')
                else:
                    self.assertNotIn("log group", line)

    def test_refused_without_the_engine_networks_drop_logs_the_other_drops(self):
        r = self.lines("refused")  # containers = true turns that drop into an accept: not logged
        self.assertFalse([l for l in r if 'comment "containers"' in l and "log group" in l])
        self.assertTrue([l for l in r if 'comment "host"' in l and REFUSE in l and "log group" in l])

    def test_loopback_replies_and_neighbours_are_never_logged(self):
        for mode in ("all", "refused"):
            for line in self.lines(mode):
                if any(w in line for w in ('oifname "lo"', "ct state established", "icmpv6")):
                    with self.subTest(mode=mode, line=line):
                        self.assertNotIn("log", line)

    def test_off_is_what_it_was_before_the_log(self):
        off = self.text("off")
        self.assertNotIn("log", off.replace('comment "', "").replace("table inet openjail", ""))
        # the same rules as `all`, minus the statement: the log adds nothing else
        self.assertEqual(self.LOG.sub("", self.text("all")), off)
        self.assertEqual(self.LOG.sub("", self.text("refused")), off)
        self.assertIn('ip daddr 127.0.0.11 counter reject with icmpx type admin-prohibited comment "engine resolver"', off)
        self.assertIn('\n        counter reject with icmpx type admin-prohibited comment "refused"\n', off)

    def test_a_config_without_log_keys_is_off(self):
        cfg = self.cfg(internet=True)
        del cfg["log"], cfg["log_max_mib"]
        self.assertEqual(self.mod.net_rules(cfg, FACTS), self.text("off", internet=True, lan=False, host=False, containers=False))

    def test_the_prefix_is_cut_to_120_characters_and_the_comment_is_not(self):
        name = "n" * 105
        cfg = self.cfg(containers=[name], log="all")
        targets = [{"name": name, "network": "n", "ip": "172.20.0.5", "entry": cfg["containers"][0]}]
        text = self.mod.net_rules(cfg, dict(FACTS, targets=targets))
        (line,) = [l for l in text.splitlines() if "172.20.0.5" in l]
        (prefix,) = self.LOG.findall(line)
        self.assertEqual(len(prefix), 120)
        self.assertTrue(prefix.startswith("allow container nnnn"))
        self.assertTrue(line.endswith(f'comment "container {name}"'))

    def test_a_short_prefix_is_not_padded(self):
        self.assertEqual(self.mod.net_log_stmt("all", REFUSE, "lan"), 'log group 1 prefix "refuse lan" ')
        self.assertEqual(self.mod.net_log_stmt("off", REFUSE, "lan"), "")
        self.assertEqual(self.mod.net_log_stmt("refused", "accept", "lan"), "")


class Targets(Base):
    """The named containers (facts["targets"], what net_targets resolved): their accepts sit between the host's drops and
    the engine networks' drop."""

    def targets(self, table, *found):
        cfg = self.cfg(**table)
        by = {e["text"]: e for e in cfg["containers"]} if isinstance(cfg["containers"], list) else {}
        return cfg, [{"name": n, "network": "bridge", "ip": ip, "entry": by[t]} for t, n, ip in found]

    def body(self, table, *found, facts=FACTS):
        cfg, targets = self.targets(table, *found)
        return [l.strip() for l in self.mod.net_rules(cfg, dict(facts, targets=targets)).splitlines()[3:-2]]

    def test_between_the_host_drops_and_the_containers_drop(self):
        r = self.body({"host": [22], "containers": ["openjail-llm:11435", "cache"]},
                      ("openjail-llm:11435", "openjail-llm", "172.17.0.2"), ("cache", "cache", "172.20.0.5"))
        i = r.index('ip daddr 172.17.0.2 tcp dport { 11435 } counter accept comment "container openjail-llm"')
        self.assertEqual(r[i + 1], 'ip daddr 172.20.0.5 counter accept comment "container cache"')
        self.assertEqual(r[i - 2:i], ['ip daddr { 10.89.0.1, 192.168.1.20 } counter reject with icmpx type admin-prohibited comment "host"',
                                      'ip6 daddr { fd00::20 } counter reject with icmpx type admin-prohibited comment "host"'])
        self.assertEqual(r[i + 2], 'ip daddr { 10.89.0.0/24 } counter reject with icmpx type admin-prohibited comment "containers"')
        self.assertEqual(r[i + 3], 'ip6 daddr { fd00:1::/64 } counter reject with icmpx type admin-prohibited comment "containers"')

    def test_with_lan_and_internet_after_them(self):
        r = self.body({"lan": True, "internet": True, "containers": ["cache"]}, ("cache", "cache", "10.89.0.7"))
        i = r.index('ip daddr 10.89.0.7 counter accept comment "container cache"')
        self.assertLess(i, min(j for j, x in enumerate(r) if 'comment "lan"' in x))
        self.assertLess(i, min(j for j, x in enumerate(r) if 'comment "internet"' in x))

    def test_ports_protocols_and_an_ipv6_target(self):
        r = self.body({"containers": ["a:53/udp", "b:8000-8100,9000", "c", "d:443"]},
                      ("a:53/udp", "a", "10.89.0.3"), ("b:8000-8100,9000", "b", "fd00:1::5"), ("c", "c", "fd00:1::6"),
                      ("d:443", "d", "10.89.0.4"))
        self.assertIn('ip daddr 10.89.0.3 udp dport { 53 } counter accept comment "container a"', r)
        self.assertIn('ip6 daddr fd00:1::5 tcp dport { 8000-8100, 9000 } counter accept comment "container b"', r)
        self.assertIn('ip6 daddr fd00:1::6 counter accept comment "container c"', r)
        self.assertIn('ip daddr 10.89.0.4 tcp dport { 443 } counter accept comment "container d"', r)

    def test_two_entries_for_one_container_are_two_rules(self):
        r = self.body({"containers": ["db:5432", "db:6000-6001"]}, ("db:5432", "db", "10.89.0.9"), ("db:6000-6001", "db", "10.89.0.9"))
        self.assertEqual([x for x in r if "container db" in x],
                         ['ip daddr 10.89.0.9 tcp dport { 5432 } counter accept comment "container db"',
                          'ip daddr 10.89.0.9 tcp dport { 6000-6001 } counter accept comment "container db"'])

    def test_the_engine_networks_stay_closed_for_a_list(self):
        r = self.body({"containers": ["cache"]}, ("cache", "cache", "10.89.0.7"))
        self.assertIn('ip daddr { 10.89.0.0/24 } counter reject with icmpx type admin-prohibited comment "containers"', r)
        self.assertNotIn('ip daddr { 10.89.0.0/24 } counter accept comment "containers"', r)

    def test_true_replaces_the_drop_by_an_accept_in_the_same_place(self):
        before = self.rules(containers=False)
        after = self.rules(containers=True)
        self.assertEqual([x.replace(" accept ", f" {REFUSE} ") if 'comment "containers"' in x else x for x in after], before)
        self.assertIn('ip daddr { 10.89.0.0/24 } counter accept comment "containers"', after)
        self.assertIn('ip6 daddr { fd00:1::/64 } counter accept comment "containers"', after)
        self.assertFalse([x for x in after if REFUSE in x and 'comment "containers"' in x])
        self.assertLess(max(i for i, x in enumerate(after) if 'comment "host"' in x and REFUSE in x),
                        min(i for i, x in enumerate(after) if 'comment "containers"' in x))

    def test_true_still_leaves_the_host_closed(self):
        r = self.rules(containers=True, lan=True)
        self.assertIn('ip daddr { 10.89.0.1, 192.168.1.20 } counter reject with icmpx type admin-prohibited comment "host"', r)

    def test_an_empty_subnet_set_leaves_the_rule_out_for_true(self):
        self.assertFalse([x for x in self.rules(EMPTY, containers=True) if 'comment "containers"' in x])

    def test_without_targets_in_the_facts_a_list_adds_nothing(self):
        self.assertEqual(self.rules(containers=["cache"]), self.rules(containers=False))

    def test_the_dry_run_note(self):
        cfg = self.cfg(containers=["cache"])
        text = self.mod.net_rules(cfg, None)
        self.assertIn("# the named containers' addresses are read from the engine at start", text)
        self.assertNotIn('comment "container', text)
        self.assertNotIn("the named containers", self.mod.net_rules(self.cfg(), None))
        self.assertNotIn("the named containers", self.mod.net_rules(self.cfg(containers=True), None))


class Facts(Base):
    INSPECT = {"bridge": {"IPAddress": "172.17.0.2", "IPPrefixLen": 16, "Gateway": "172.17.0.1",
                          "GlobalIPv6Address": "fd00:1::2", "GlobalIPv6PrefixLen": 64, "IPv6Gateway": "fd00:1::1"},
               "other": {"IPAddress": "", "IPPrefixLen": 0, "Gateway": ""}}

    def run_with(self, inspect=None, getent="", resolv="", inspect_rc=0, local=("127.0.0.1", "192.168.1.20")):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd[1:])
            if cmd[1] == "inspect":
                return subprocess.CompletedProcess(cmd, inspect_rc, json.dumps(inspect or self.INSPECT), "")
            out = getent if "getent" in cmd else resolv
            return subprocess.CompletedProcess(cmd, 0 if out else 2, out, "")
        with mock.patch.object(self.mod.subprocess, "run", fake_run), mock.patch.object(self.mod, "local_ips6", lambda: set()), mock.patch.object(self.mod, "bridge_subnets", lambda: set()), mock.patch.object(self.mod, "local_ips", lambda: set(local)):
            self.mod.DRY = False
            return self.mod.net_facts("jail-net"), calls

    def test_what_is_read_and_how(self):
        facts, calls = self.run_with(getent="172.17.0.1 host.docker.internal\n172.17.0.1 host.containers.internal\n",
                                     resolv="search lan\nnameserver 127.0.0.11\nnameserver fd00:1::1\noptions ndots:0\n")
        self.assertEqual(calls, [["inspect", "-f", "{{json .NetworkSettings.Networks}}", "jail-net"],
                                 ["exec", "jail-net", "getent", "hosts", "host.docker.internal", "host.containers.internal"],
                                 ["exec", "jail-net", "cat", "/etc/resolv.conf"]])
        self.assertEqual(facts, {"host4": ["172.17.0.1", "192.168.1.20"], "host6": ["fd00:1::1"],
                                 "subnets4": ["172.17.0.0/16"], "subnets6": ["fd00:1::/64"],
                                 "dns": ["127.0.0.11", "fd00:1::1"]})

    def test_a_failing_getent_and_no_resolver_are_fine(self):
        facts, _ = self.run_with()
        self.assertEqual(facts["host4"], ["172.17.0.1", "192.168.1.20"])
        self.assertEqual(facts["dns"], [])

    def test_an_alias_printed_by_a_getent_that_exits_2_is_kept(self):
        """Each engine knows only its own alias: getent prints the one it has and exits 2 for the other."""
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd[1:])
            if cmd[1] == "inspect":
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"pasta": {}}), "")
            if "getent" in cmd:
                return subprocess.CompletedProcess(cmd, 2, "169.254.1.2 host.containers.internal\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        with mock.patch.object(self.mod.subprocess, "run", fake_run), mock.patch.object(self.mod, "local_ips6", lambda: set()), mock.patch.object(self.mod, "bridge_subnets", lambda: set()), mock.patch.object(self.mod, "local_ips", lambda: set()):
            self.mod.DRY = False
            facts = self.mod.net_facts("jail-net")
        self.assertEqual(facts["host4"], ["169.254.1.2"])

    def test_no_engine_network_is_not_a_failure(self):
        """Rootless Podman's default network (pasta) is not an engine network: inspect prints null. The host then
        comes from the engine's alias and this host's own addresses."""
        def fake_run(cmd, **kw):
            if cmd[1] == "inspect":
                return subprocess.CompletedProcess(cmd, 0, "null\n", "")
            if "getent" in cmd:
                return subprocess.CompletedProcess(cmd, 2, "169.254.1.2 host.containers.internal\n", "")
            return subprocess.CompletedProcess(cmd, 0, "nameserver 169.254.1.1\n", "")
        with mock.patch.object(self.mod.subprocess, "run", fake_run), mock.patch.object(self.mod, "local_ips6", lambda: set()), mock.patch.object(self.mod, "bridge_subnets", lambda: set()), \
                mock.patch.object(self.mod, "local_ips", lambda: {"127.0.0.1", "192.168.1.20"}):
            self.mod.DRY = False
            facts = self.mod.net_facts("jail-net")
        self.assertEqual(facts, {"host4": ["169.254.1.2", "192.168.1.20"], "host6": [], "subnets4": [], "subnets6": [],
                                 "dns": ["169.254.1.1"]})

    def test_this_hosts_ipv6_addresses_are_the_host_too(self):
        def fake_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, "null\n" if cmd[1] == "inspect" else "", "")
        with mock.patch.object(self.mod.subprocess, "run", fake_run), mock.patch.object(self.mod, "local_ips", lambda: set()), \
                mock.patch.object(self.mod, "local_ips6", lambda: {"fd00::20", "fe80::1"}):
            self.mod.DRY = False
            facts = self.mod.net_facts("jail-net")
        self.assertEqual(facts["host6"], ["fd00::20", "fe80::1"])
        rules = self.mod.net_rules({"internet": True, "lan": True, "host": False}, facts)
        body = [l.strip() for l in rules.splitlines()]
        closed = body.index('ip6 daddr { fd00::20, fe80::1 } counter reject with icmpx type admin-prohibited comment "host"')
        self.assertLess(closed, next(i for i, l in enumerate(body) if 'comment "lan"' in l))

    def test_local_ips6_reads_the_kernel_table(self):
        table = ("00000000000000000000000000000001 01 80 10 80       lo\n"
                 "fd0000000000000000000000000000ab 02 40 00 00     eth0\n"
                 "fe80000000000000021122fffe334455 02 40 20 80     eth0\n")
        with mock.patch.object(self.mod.Path, "read_text", lambda self, *a, **k: table):
            self.assertEqual(self.mod.local_ips6(), {"fd00::ab", "fe80::211:22ff:fe33:4455"})

    def test_the_hosts_container_bridges_are_closed_with_the_engine_networks(self):
        """A rootless Podman jail has no engine network, but reaches Docker's containers through the host's routes."""
        route = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
                 "eth0\t00000000\t0100A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
                 "eth0\t0000A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n"
                 "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
                 "br-0123abcd4567\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
        with mock.patch.object(self.mod.Path, "read_text", lambda self, *a, **k: route):
            got = self.mod.bridge_subnets()
        self.assertEqual({str(n) for n in got}, {"172.17.0.0/16", "172.18.0.0/16"})  # not the LAN, not the default route

        def fake_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, "null\n" if cmd[1] == "inspect" else "", "")
        with mock.patch.object(self.mod.subprocess, "run", fake_run), mock.patch.object(self.mod, "local_ips", lambda: set()), \
                mock.patch.object(self.mod, "local_ips6", lambda: set()), mock.patch.object(self.mod, "bridge_subnets", lambda: got):
            self.mod.DRY = False
            facts = self.mod.net_facts("jail-net")
        self.assertEqual(facts["subnets4"], ["172.17.0.0/16", "172.18.0.0/16"])
        body = [l.strip() for l in self.mod.net_rules({"internet": False, "lan": True, "host": False}, facts).splitlines()]
        closed = body.index('ip daddr { 172.17.0.0/16, 172.18.0.0/16 } counter reject with icmpx type admin-prohibited comment "containers"')
        self.assertLess(closed, next(i for i, l in enumerate(body) if 'comment "lan"' in l))

    def test_loopback_is_not_the_host(self):
        facts, _ = self.run_with(local=("127.0.0.1", "127.0.1.1"), inspect={"b": {}})
        self.assertEqual(facts["host4"], [])

    def test_a_host_alias_that_is_not_an_address_is_skipped(self):
        facts, _ = self.run_with(getent="not-an-ip name\n", inspect={"b": {}}, local=())
        self.assertEqual(facts["host4"], [])

    def test_dry_run_reads_nothing(self):
        self.mod.DRY = True
        with mock.patch.object(self.mod.subprocess, "run", side_effect=AssertionError("engine called")):
            self.assertIsNone(self.mod.net_facts("jail-net"))

    def test_an_inspect_that_fails_is_an_error(self):
        with self.assertRaises(SystemExit) as e:
            self.run_with(inspect_rc=1)
        self.assertIn("could not read the networks of jail-net", str(e.exception))


if __name__ == "__main__":
    unittest.main()
