#!/usr/bin/python3
"""openjail-netlog: the connection log of a jail with a [network] table.

It runs as the main process of the jail's companion container (image openjail/net), in the network namespace the
jail shares. The companion's nftables rules hand it one packet per new connection (`log group N prefix "VERDICT
RULE"`); it appends one line per packet to a file the jail cannot see:

    2026-01-31T12:00:00+00:00 refuse tcp 10.0.0.5 443 lan

    time, allow or refuse, protocol, destination address, destination port (- when the protocol has none), the rule

One line per attempt: the kernel's retries of an unanswered connection (same source port, within a minute) are not
repeated.

Lines that start with # are its own notes (start, rotation, stop). No payload is ever written.

It is the companion's main process on purpose: if it cannot run or cannot write, it exits, the companion ends with
it and the jail loses its network. No log, no network.

usage: netlog.py FILE GROUP MAX_BYTES [NOTE...]
  FILE       the log; at MAX_BYTES / 2 it is renamed FILE.1 (replacing the previous one) and started again
  NOTE       written in the start line (what the rules open)

Only modules of a minimal Python install are used.
"""
import os
import signal
import socket
import struct
import sys
import time

NETLINK_NETFILTER = 12
NFNL_SUBSYS_ULOG = 4
NFULNL_MSG_PACKET, NFULNL_MSG_CONFIG = 0, 1
NFULNL_CFG_CMD_BIND, NFULNL_CFG_CMD_PF_BIND, NFULNL_CFG_CMD_PF_UNBIND = 1, 3, 4
NFULA_CFG_CMD, NFULA_CFG_MODE = 1, 2
NFULNL_COPY_PACKET = 2
NFULA_PAYLOAD, NFULA_PREFIX = 9, 10
NLM_F_REQUEST, NLM_F_ACK = 1, 4
NLMSG_ERROR = 2
COPY_RANGE = 128  # the headers are all that is read
PROTOS = {1: "icmp", 6: "tcp", 17: "udp", 58: "icmpv6", 132: "sctp"}
V6_EXT = {0, 43, 44, 60}  # hop-by-hop, routing, fragment, destination options


def attr(kind, payload):
    n = 4 + len(payload)
    return struct.pack("=HH", n, kind) + payload + b"\0" * (-n % 4)


def config(sock, seq, family, group, *attrs):
    """One NFULNL_MSG_CONFIG request, acknowledged: raises OSError when the kernel refuses it."""
    body = struct.pack("=BBH", family, 0, socket.htons(group)) + b"".join(attrs)
    kind = (NFNL_SUBSYS_ULOG << 8) | NFULNL_MSG_CONFIG
    sock.send(struct.pack("=IHHII", 16 + len(body), kind, NLM_F_REQUEST | NLM_F_ACK, seq, 0) + body)
    while True:
        data = sock.recv(65536)
        _n, mtype, _flags, mseq, _pid = struct.unpack_from("=IHHII", data)
        if mtype == NLMSG_ERROR and mseq == seq:
            err = struct.unpack_from("=i", data, 16)[0]
            if err:
                raise OSError(-err, os.strerror(-err))
            return


def bind(group):
    """A netlink socket that receives the packets logged to `group` in this network namespace (CAP_NET_ADMIN)."""
    sock = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_NETFILTER)
    sock.bind((0, 0))
    seq = 1
    for family in (socket.AF_INET, socket.AF_INET6):  # older kernels want the families bound first; harmless on others
        for cmd in (NFULNL_CFG_CMD_PF_UNBIND, NFULNL_CFG_CMD_PF_BIND):
            try:
                config(sock, seq, family, 0, attr(NFULA_CFG_CMD, struct.pack("=B", cmd)))
            except OSError:
                pass
            seq += 1
    config(sock, seq, socket.AF_UNSPEC, group, attr(NFULA_CFG_CMD, struct.pack("=B", NFULNL_CFG_CMD_BIND)))
    config(sock, seq + 1, socket.AF_UNSPEC, group,
           attr(NFULA_CFG_MODE, struct.pack("!IBB", COPY_RANGE, NFULNL_COPY_PACKET, 0)))
    try:  # a burst must not lose lines for want of buffer; best effort
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    except OSError:
        pass
    return sock


def attrs_of(data, start, end):
    """{type: payload} of the netlink attributes in data[start:end]."""
    out = {}
    while start + 4 <= end:
        n, kind = struct.unpack_from("=HH", data, start)
        if n < 4 or start + n > end:
            break
        out[kind & 0x7fff] = data[start + 4:start + n]
        start += (n + 3) & ~3
    return out


def parse(packet):
    """(protocol, destination address, destination port or "-", source port bytes) of an IP packet's first bytes;
    None when it is neither IPv4 nor IPv6."""
    if not packet:
        return None
    version = packet[0] >> 4
    if version == 4 and len(packet) >= 20:
        proto, dst, off = packet[9], socket.inet_ntop(socket.AF_INET, packet[16:20]), (packet[0] & 15) * 4
        if struct.unpack_from("!H", packet, 6)[0] & 0x1fff:  # not the first fragment: no ports in it
            off = len(packet)
    elif version == 6 and len(packet) >= 40:
        proto, dst, off = packet[6], socket.inet_ntop(socket.AF_INET6, packet[24:40]), 40
        while proto in V6_EXT and off + 8 <= len(packet):
            if proto == 44 and struct.unpack_from("!H", packet, off + 2)[0] & 0xfff8:
                proto, off = packet[off], len(packet)
                break
            proto, off = packet[off], off + (8 if proto == 44 else (packet[off + 1] + 1) * 8)
    else:
        return None
    port, source = "-", b""
    if proto in (6, 17, 132) and off + 4 <= len(packet):
        port, source = str(struct.unpack_from("!H", packet, off + 2)[0]), packet[off:off + 2]
    return PROTOS.get(proto, str(proto)), dst, port, source


def describe(packet):
    """(protocol, destination address, destination port or "-"): what a log line says of a packet."""
    p = parse(packet)
    return p and p[:3]


class Repeats:
    """The same attempt seen again: a connection that gets no answer is retried by the kernel (the same packet, a
    few seconds apart, for up to a minute), and every try reaches the rules. One line per attempt is enough. Two
    connections to the same place differ by their source port, so each still gets its line."""

    WINDOW, MAX = 60, 4096

    def __init__(self):
        self.seen = {}

    def again(self, key, when):
        last = self.seen.get(key)
        self.seen[key] = when
        if len(self.seen) > self.MAX:
            self.seen = {k: t for k, t in self.seen.items() if when - t < self.WINDOW}
            if len(self.seen) > self.MAX:
                self.seen = {key: when}
        return last is not None and when - last < self.WINDOW


def lines_of(data, repeats=None, when=0.0):
    """The log lines (without their time) for one datagram read from the socket; with `repeats`, without the tries
    it has already seen."""
    out, pos = [], 0
    while pos + 16 <= len(data):
        n, mtype, _flags, _seq, _pid = struct.unpack_from("=IHHII", data, pos)
        if n < 16 or pos + n > len(data):
            break
        if mtype == (NFNL_SUBSYS_ULOG << 8) | NFULNL_MSG_PACKET:
            a = attrs_of(data, pos + 20, pos + n)  # 16 of header, 4 of nfgenmsg
            what = parse(a.get(NFULA_PAYLOAD, b""))
            verdict, _, rule = a.get(NFULA_PREFIX, b"").split(b"\0")[0].decode("ascii", "replace").strip().partition(" ")
            if what:
                line = f"{verdict or '?'} {what[0]} {what[1]} {what[2]} {rule.strip() or '-'}"
                if repeats is None or not repeats.again((line, what[3]), when):
                    out.append(line)
        pos += (n + 3) & ~3
    return out


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


class Log:
    """The file, appended line by line and rotated once at half the cap, so that FILE and FILE.1 stay under it."""

    def __init__(self, path, max_bytes):
        self.path, self.half = path, max(max_bytes // 2, 4096)
        self.open()

    def open(self):
        try:
            self.f = open(self.path, "a", buffering=1)
        except PermissionError:
            # written by another user (the same project under another engine) and closed to this one: set it aside
            # (the folder lets anyone rename) and start a new file
            os.replace(self.path, self.path + ".1")
            self.f = open(self.path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size

    def write(self, text):
        line = text + "\n"
        if self.size and self.size + len(line) > self.half:
            self.f.close()
            os.replace(self.path, self.path + ".1")
            self.open()
            note = f"# {now()} the older lines are in {os.path.basename(self.path)}.1\n"
            self.f.write(note)
            self.size += len(note)  # counted, or the two files could end up over the cap by the length of a note
        self.f.write(line)
        self.size += len(line)


def main(argv):
    if len(argv) < 4:
        sys.exit(__doc__.split("usage:")[1].split("\n")[0].join(("usage:", "")))
    path, group, max_bytes, note = argv[1], int(argv[2]), int(argv[3]), " ".join(argv[4:])
    os.umask(0)  # the files stay writable for whoever runs the next listener (another engine: another user)
    log = Log(path, max_bytes)
    sock = bind(group)

    def stop(_sig, _frame):
        log.write(f"# {now()} stopped")
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.write(f"# {now()} started{': ' + note if note else ''}")
    repeats = Repeats()
    while True:
        try:
            data = sock.recv(65536)
        except OSError as e:
            if e.errno == 105:  # ENOBUFS: the kernel dropped log packets in a burst; say so and go on
                log.write(f"# {now()} some connections were not logged (burst)")
                continue
            raise
        stamp = now()
        for line in lines_of(data, repeats, time.monotonic()):
            log.write(f"{stamp} {line}")


def run(argv):
    """main, with its failure written where the host can read it: the container is gone when this process ends."""
    try:
        main(argv)
    except Exception as e:  # noqa: BLE001 (whatever it is, say it and end: no log, no network)
        text = f"# {now()} fatal: {type(e).__name__}: {e}"
        print(text, file=sys.stderr)
        try:
            with open(argv[1], "a") as f:
                f.write(text + "\n")
        except (OSError, IndexError):
            pass
        sys.exit(1)


if __name__ == "__main__":
    run(sys.argv)
