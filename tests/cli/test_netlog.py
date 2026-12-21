"""net/netlog.py, the connection log's listener, by its pure parts: describe (an IP packet's first bytes), lines_of
(netlink messages as the kernel sends them, built by hand here) and Log (the file and its rotation). No netlink socket
is opened: binding to the kernel's log group needs CAP_NET_ADMIN in a network namespace of its own and is checked by
hand (docs/NETWORK-AUDIT.md says how far)."""
import importlib.machinery
import importlib.util
import re
import socket
import struct
import tempfile
import unittest
from pathlib import Path

NETLOG = Path(__file__).resolve().parents[2] / "net" / "netlog.py"


def load():
    loader = importlib.machinery.SourceFileLoader("openjail_netlog", str(NETLOG))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("openjail_netlog", loader))
    loader.exec_module(mod)
    return mod


nl = load()


def ipv4(proto, dst, l4=b"", ihl=5, frag=0):
    """An IPv4 header (ihl words, with zeroed options when ihl > 5) followed by l4."""
    head = struct.pack("!BBHHHBBH4s4s", (4 << 4) | ihl, 0, 20 + len(l4), 1, frag, 64, proto, 0,
                       socket.inet_aton("10.0.0.2"), socket.inet_aton(dst))
    return head + b"\0" * ((ihl - 5) * 4) + l4


def ipv6(next_header, dst, rest=b""):
    return (struct.pack("!IHBB", 6 << 28, len(rest), next_header, 64) + socket.inet_pton(socket.AF_INET6, "fd00::2")
            + socket.inet_pton(socket.AF_INET6, dst) + rest)


def ports(dport):
    return struct.pack("!HH", 40000, dport) + b"\0" * 16


def message(prefix=None, packet=None, mtype=None, pad=0):
    """One NFULNL_MSG_PACKET netlink message: 16 bytes of header, 4 of nfgenmsg, then the attributes."""
    attrs = b""
    if packet is not None:
        attrs += nl.attr(nl.NFULA_PAYLOAD, packet)
    if prefix is not None:
        attrs += nl.attr(nl.NFULA_PREFIX, prefix.encode() + b"\0")
    body = struct.pack("=BBH", socket.AF_INET, 0, 0) + attrs
    kind = (nl.NFNL_SUBSYS_ULOG << 8) | nl.NFULNL_MSG_PACKET if mtype is None else mtype
    msg = struct.pack("=IHHII", 16 + len(body), kind, 0, 1, 0) + body
    return msg + b"\0" * (-len(msg) % 4 + pad)


class Describe(unittest.TestCase):
    def test_ipv4_tcp_udp_icmp(self):
        self.assertEqual(nl.describe(ipv4(6, "93.184.216.34", ports(443))), ("tcp", "93.184.216.34", "443"))
        self.assertEqual(nl.describe(ipv4(17, "10.89.0.1", ports(53))), ("udp", "10.89.0.1", "53"))
        self.assertEqual(nl.describe(ipv4(1, "192.168.1.1", b"\x08\0\0\0\0\0\0\0")), ("icmp", "192.168.1.1", "-"))

    def test_ipv4_options_move_the_ports(self):
        self.assertEqual(nl.describe(ipv4(6, "10.0.0.5", ports(8080), ihl=7)), ("tcp", "10.0.0.5", "8080"))

    def test_other_protocols_are_numbers_or_names(self):
        self.assertEqual(nl.describe(ipv4(132, "10.0.0.5", ports(9))), ("sctp", "10.0.0.5", "9"))
        self.assertEqual(nl.describe(ipv4(47, "10.0.0.5", b"\0" * 8)), ("47", "10.0.0.5", "-"))

    def test_ipv4_non_first_fragment_has_no_port(self):
        self.assertEqual(nl.describe(ipv4(6, "10.0.0.5", ports(443), frag=185)), ("tcp", "10.0.0.5", "-"))
        self.assertEqual(nl.describe(ipv4(6, "10.0.0.5", ports(443), frag=0x2000)), ("tcp", "10.0.0.5", "443"))  # first, more follow

    def test_ipv6_tcp(self):
        self.assertEqual(nl.describe(ipv6(6, "2001:db8::1", ports(8443))), ("tcp", "2001:db8::1", "8443"))
        self.assertEqual(nl.describe(ipv6(58, "ff02::1", b"\x87\0\0\0\0\0\0\0")), ("icmpv6", "ff02::1", "-"))

    def test_ipv6_with_an_extension_header(self):
        hop_by_hop = bytes([6, 0]) + b"\0" * 6  # next header tcp, length 0: 8 bytes
        self.assertEqual(nl.describe(ipv6(0, "2001:db8::1", hop_by_hop + ports(443))), ("tcp", "2001:db8::1", "443"))
        two = bytes([60, 0]) + b"\0" * 6 + bytes([17, 0]) + b"\0" * 6  # hop-by-hop, then destination options, then udp
        self.assertEqual(nl.describe(ipv6(0, "2001:db8::1", two + ports(53))), ("udp", "2001:db8::1", "53"))

    def test_ipv6_non_first_fragment_has_no_port(self):
        frag = bytes([17, 0]) + struct.pack("!HI", 185 << 3, 7)  # next header udp, fragment offset 185
        self.assertEqual(nl.describe(ipv6(44, "2001:db8::1", frag + ports(53))), ("udp", "2001:db8::1", "-"))
        first = bytes([17, 0]) + struct.pack("!HI", 1, 7)  # offset 0, more fragments
        self.assertEqual(nl.describe(ipv6(44, "2001:db8::1", first + ports(53))), ("udp", "2001:db8::1", "53"))

    def test_a_cut_packet_has_no_port(self):
        self.assertEqual(nl.describe(ipv4(6, "10.0.0.5", b"\x9c")), ("tcp", "10.0.0.5", "-"))
        self.assertEqual(nl.describe(ipv6(6, "2001:db8::1", b"")), ("tcp", "2001:db8::1", "-"))

    def test_garbage_is_none(self):
        for packet in (b"", b"\0", b"\x45" * 10, b"\x50" + b"\0" * 60, b"\x75" * 40, b"\x60" * 10):
            with self.subTest(packet=packet):
                self.assertIsNone(nl.describe(packet))


class LinesOf(unittest.TestCase):
    def test_the_prefix_is_split_into_verdict_and_rule(self):
        data = message("refuse lan", ipv4(6, "10.0.0.5", ports(443)))
        self.assertEqual(nl.lines_of(data), ["refuse tcp 10.0.0.5 443 lan"])

    def test_the_rule_keeps_its_spaces(self):
        data = message("allow container openjail-llm", ipv4(6, "172.20.0.5", ports(11435)))
        self.assertEqual(nl.lines_of(data), ["allow tcp 172.20.0.5 11435 container openjail-llm"])

    def test_a_prefix_without_a_rule_and_no_prefix(self):
        self.assertEqual(nl.lines_of(message("refuse", ipv4(17, "10.0.0.5", ports(53)))), ["refuse udp 10.0.0.5 53 -"])
        self.assertEqual(nl.lines_of(message(None, ipv4(17, "10.0.0.5", ports(53)))), ["? udp 10.0.0.5 53 -"])

    def test_several_messages_in_one_datagram(self):
        data = (message("allow dns", ipv4(17, "10.89.0.1", ports(53))) + message("allow internet", ipv6(6, "2001:db8::1", ports(443)))
                + message("refuse refused", ipv4(1, "192.168.1.1", b"\x08\0\0\0\0\0\0\0"), pad=4))
        self.assertEqual(nl.lines_of(data), ["allow udp 10.89.0.1 53 dns", "allow tcp 2001:db8::1 443 internet",
                                             "refuse icmp 192.168.1.1 - refused"])

    def test_what_is_not_a_logged_packet_is_skipped(self):
        ack = message("allow dns", ipv4(17, "10.89.0.1", ports(53)), mtype=(nl.NFNL_SUBSYS_ULOG << 8) | nl.NFULNL_MSG_CONFIG)
        garbage = message("allow dns", b"\xff" * 30)
        good = message("refuse lan", ipv4(6, "10.0.0.5", ports(22)))
        self.assertEqual(nl.lines_of(ack + garbage + good), ["refuse tcp 10.0.0.5 22 lan"])

    def test_a_cut_datagram_gives_what_is_whole(self):
        one, two = message("refuse lan", ipv4(6, "10.0.0.5", ports(22))), message("refuse lan", ipv4(6, "10.0.0.6", ports(22)))
        self.assertEqual(nl.lines_of(one + two[:-8]), ["refuse tcp 10.0.0.5 22 lan"])
        self.assertEqual(nl.lines_of(b""), [])
        self.assertEqual(nl.lines_of(b"\1\2\3"), [])

    def test_a_prefix_is_text_only(self):
        data = message("refuse lan\x01\xff", ipv4(6, "10.0.0.5", ports(22)))
        (line,) = nl.lines_of(data)
        self.assertTrue(line.startswith("refuse tcp 10.0.0.5 22 lan"))


class Retries(unittest.TestCase):
    """An unanswered connection is retried by the kernel with the same packet: one line per attempt, not per try."""

    def sport(self, dport, source):
        return struct.pack("!HH", source, dport) + b"\0" * 16

    def test_the_same_attempt_seen_again_is_not_repeated(self):
        seen = nl.Repeats()
        syn = message("refuse host", ipv4(6, "10.0.0.5", self.sport(22, 40000)))
        self.assertEqual(nl.lines_of(syn, seen, 100.0), ["refuse tcp 10.0.0.5 22 host"])
        self.assertEqual(nl.lines_of(syn, seen, 101.0), [])
        self.assertEqual(nl.lines_of(syn, seen, 104.0), [])
        self.assertEqual(nl.lines_of(syn, seen, 135.0), [])  # each try extends the window: still the same attempt

    def test_another_connection_to_the_same_place_gets_its_line(self):
        seen = nl.Repeats()
        first = message("allow internet", ipv4(6, "192.0.2.7", self.sport(443, 40000)))
        second = message("allow internet", ipv4(6, "192.0.2.7", self.sport(443, 40001)))
        self.assertEqual(len(nl.lines_of(first, seen, 1.0) + nl.lines_of(second, seen, 1.5)), 2)

    def test_after_the_window_it_is_a_new_attempt(self):
        seen = nl.Repeats()
        syn = message("refuse host", ipv4(6, "10.0.0.5", self.sport(22, 40000)))
        nl.lines_of(syn, seen, 0.0)
        self.assertEqual(nl.lines_of(syn, seen, nl.Repeats.WINDOW + 1.0), ["refuse tcp 10.0.0.5 22 host"])

    def test_a_different_verdict_or_rule_is_another_line(self):
        seen = nl.Repeats()
        p = ipv4(6, "10.0.0.5", self.sport(22, 40000))
        self.assertEqual(len(nl.lines_of(message("refuse host", p), seen, 1.0) + nl.lines_of(message("allow host", p), seen, 1.1)), 2)

    def test_what_it_remembers_stays_bounded(self):
        seen = nl.Repeats()
        for i in range(nl.Repeats.MAX * 3):
            seen.again(("line", i), float(i) / 1000)
        self.assertLessEqual(len(seen.seen), nl.Repeats.MAX + 1)

    def test_without_it_every_packet_is_a_line(self):
        syn = message("refuse host", ipv4(6, "10.0.0.5", self.sport(22, 40000)))
        self.assertEqual(nl.lines_of(syn) + nl.lines_of(syn), ["refuse tcp 10.0.0.5 22 host"] * 2)


class LogFile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = str(Path(self._tmp.name) / "connections.log")

    def log(self, cap):
        log = nl.Log(self.path, cap)
        self.addCleanup(lambda: log.f.close())  # the file in use then, after any rotation
        return log

    def read(self, suffix=""):
        return Path(self.path + suffix).read_text()

    def test_lines_are_appended_and_flushed(self):
        log = self.log(1 << 20)
        log.write("one")
        self.assertEqual(self.read(), "one\n")  # line buffered: the file is readable at once
        log.write("two")
        self.assertEqual(self.read(), "one\ntwo\n")
        self.assertFalse(Path(self.path + ".1").exists())

    def test_an_existing_file_is_continued(self):
        Path(self.path).write_text("old\n")
        log = self.log(1 << 20)
        log.write("new")
        self.assertEqual(self.read(), "old\nnew\n")

    def test_the_two_files_stay_under_the_cap(self):
        cap = 8192
        log = self.log(cap)
        line = "x" * 79
        for i in range(500):
            log.write(f"{i:04d} {line}")
            total = len(self.read()) + (len(self.read(".1")) if Path(self.path + ".1").exists() else 0)
            self.assertLessEqual(total, cap, i)
        self.assertTrue(Path(self.path + ".1").exists())
        self.assertLessEqual(len(self.read()), cap // 2)
        self.assertLessEqual(len(self.read(".1")), cap // 2)

    def test_the_older_half_is_replaced_and_the_new_file_says_where_it_went(self):
        log = self.log(8192)
        seen = []
        for i in range(500):
            log.write(f"{i:04d} " + "y" * 79)
            if Path(self.path + ".1").exists() and (not seen or self.read(".1") != seen[-1]):
                seen.append(self.read(".1"))
        self.assertGreater(len(seen), 2)  # rotated more than once, and each time `.1` was replaced
        first_of = [int(next(l for l in s.splitlines() if l[0] != "#").split()[0]) for s in seen]
        self.assertEqual(first_of, sorted(set(first_of)))  # the older half is always newer than the one before
        note = self.read().splitlines()[0]
        self.assertRegex(note, r"^# \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00 the older lines are in connections\.log\.1$")
        self.assertEqual(self.read().splitlines()[-1][:4], "0499")

    def test_the_first_line_of_a_file_never_rotates_it(self):
        log = self.log(8192)
        log.write("z" * 6000)  # larger than half the cap, in an empty file: written, not rotated
        self.assertFalse(Path(self.path + ".1").exists())
        self.assertEqual(len(self.read()), 6001)

    def test_a_tiny_cap_is_raised_to_one_page_a_half(self):
        self.assertEqual(self.log(10).half, 4096)

    def test_the_time_format(self):
        self.assertRegex(nl.now(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertTrue(re.fullmatch(r"\d+", str(len(nl.now()))))


if __name__ == "__main__":
    unittest.main()
