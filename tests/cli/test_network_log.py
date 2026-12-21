"""The connection log of a [network] table (step 4), against the fake engine and as functions: the companion's command,
its mount and the folder's mode; the image label; a listener that cannot start; how a companion is stopped; `net log`
(and `-f`), `net status`, `info` and the audit line; what `gc` and `uninstall` do to the folder.

The fake plays one thing of the listener: its start line (or a failure line, state key "netlog"), because the start of
the companion waits for it. Nothing here shows the listener at work in a container: net/netlog.py is checked by
tests/cli/test_netlog.py and by hand in a network namespace."""
import json
import os
import select
import signal
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_network import NET, NetCase  # noqa: E402
from test_gap_high import OJ, values  # noqa: E402
from test_unit_a import OpenjailUnit  # noqa: E402

LISTENER = ["python3", "/usr/local/bin/openjail-netlog"]


def logfile(case):
    return case.net_dir() / "connections.log"


class Companion(NetCase):
    def comp(self):
        return self.runs()[0]

    def test_the_listener_is_the_main_process_and_the_folder_is_mounted_at_log(self):
        self.table()
        self.assertEqual(self.oj("serve").returncode, 0)
        comp = self.comp()
        i = comp.index(NET)
        self.assertEqual(comp[i + 1:], [*LISTENER, "/log/connections.log", "1", str(16 * 1024 * 1024), "nothing"])
        self.assertEqual(values(comp, "-v"), [f"{self.net_dir()}:/log"])
        labels = values(comp, "--label")
        self.assertIn("openjail.role=net", labels)  # labels as before, and what the rules opened (step 5)
        self.assertEqual([l for l in labels if l.startswith("openjail.net.opens=")], ["openjail.net.opens=nothing"])
        self.assertEqual(values(comp, "--cap-add"), ["NET_ADMIN"])

    def test_the_command_says_what_the_rules_open_and_the_cap(self):
        self.table('internet = true\nlan = ["10.0.0.5:443"]\nhost = [11435]\nlog_max_mib = 2')
        self.oj("serve")
        comp = self.comp()
        i = comp.index(NET)
        self.assertEqual(comp[i + 5:], ["2097152", "internet, lan 10.0.0.5:443, host ports 11435"])

    def test_the_folder_is_writable_by_anyone_whatever_the_umask(self):
        self.table()
        old = os.umask(0o077)
        try:
            self.assertEqual(self.oj("serve").returncode, 0)
        finally:
            os.umask(old)
        mode = stat.S_IMODE(self.net_dir().stat().st_mode)
        self.assertEqual(mode, 0o777, oct(mode))
        self.assertEqual(stat.S_IMODE(self.net_dir().parent.stat().st_mode), 0o700)  # the project's own folder stays private

    def test_a_folder_that_exists_is_put_right(self):
        self.table()
        self.oj("serve")
        self.net_dir().chmod(0o700)
        self.oj("reload")
        self.assertEqual(stat.S_IMODE(self.net_dir().stat().st_mode), 0o777)

    def test_log_files_left_by_an_earlier_run_are_opened_to_the_next_writer(self):
        """The same project under another engine is another user on the host: a file it must append to stays 0666."""
        self.table()
        self.net_dir().mkdir(parents=True)
        for name in ("connections.log", "connections.log.1"):
            (self.net_dir() / name).write_text("# earlier\n")
            (self.net_dir() / name).chmod(0o644)
        self.assertEqual(self.oj("serve").returncode, 0)
        for name in ("connections.log", "connections.log.1"):
            self.assertEqual(stat.S_IMODE((self.net_dir() / name).stat().st_mode), 0o666, name)

    def test_the_jail_never_gets_the_folder(self):
        self.table()
        self.oj("serve")
        jail = self.runs()[1]
        text = " ".join(jail)
        self.assertNotIn(str(self.net_dir()), text)
        self.assertNotIn(":/log", text)
        by = self.by_role()
        mounts = by["server"]["mounts"]
        self.assertNotIn("/log", [m["Destination"] for m in mounts])
        self.assertIn("/log", [m["Destination"] for m in by["net"]["mounts"]])

    def test_log_off_is_the_companion_of_before(self):
        self.table('log = "off"')
        self.oj("serve")
        comp = self.comp()
        self.assertEqual(comp[comp.index(NET) + 1:], ["sleep", "infinity"])
        self.assertEqual(values(comp, "-v"), [])
        self.assertFalse(self.net_dir().exists())

    def test_both_other_modes_run_the_listener(self):
        for mode in ("all", "refused"):
            with self.subTest(mode=mode):
                self.clear_log()
                self.oj("stop")
                self.table(f'log = "{mode}"')
                self.oj("serve")
                self.assertEqual(self.comp()[self.comp().index(NET) + 1:][:2], LISTENER)
                toml = self.jail / "config" / "openjail.toml"
                toml.write_text(toml.read_text().replace(f'\n[network]\nlog = "{mode}"\n', "\n"))

    def test_the_rules_are_loaded_after_the_listener_started(self):
        self.table()
        self.oj("serve")
        steps = [a for a in self.argvs() if a[0] in ("run", "inspect", "exec") and "--type" not in a]
        self.assertEqual([a[0] for a in steps[:3]], ["run", "inspect", "inspect"])  # the companion, is it running, its networks
        self.assertEqual(steps[1][:3], ["inspect", "-f", "{{.State.Running}}"])
        nft = next(i for i, a in enumerate(steps) if "nft" in a)
        self.assertGreater(nft, 1)


class Image(NetCase):
    def label(self, value):
        self.edit_state(lambda st: st["images"][NET].update(labels={} if value is None else {"openjail.net": value}))

    def test_an_image_from_before_the_log_is_refused_before_anything_starts(self):
        self.table()
        for value in ("1", None):
            with self.subTest(label=value):
                self.label(value)
                self.clear_log()
                r = self.oj("serve")
                self.assertEqual(r.returncode, 1)
                self.assertIn("openjail/net:latest is from an older openjail", r.stderr)
                self.assertIn("no connection log", r.stderr)
                self.assertIn("openjail build", r.stderr)
                self.assertIn('log = "off"', r.stderr)
                self.assertEqual(self.runs(), [])

    def test_with_the_log_off_any_image_will_do(self):
        self.label("1")
        self.table('log = "off"')
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.runs()), 2)

    def test_the_new_image_is_accepted(self):
        self.table('log = "refused"')
        self.assertEqual(self.oj("serve").returncode, 0)


class ListenerFails(NetCase):
    def test_a_listener_that_cannot_write_stops_the_start_and_says_why(self):
        self.table()
        self.edit_state(lambda st: st.update(netlog={"fatal": "PermissionError: [Errno 13] Permission denied: '/log/connections.log'"}))
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the connection log could not start", r.stderr)
        self.assertIn("PermissionError", r.stderr)
        self.assertIn(str(self.net_dir()), r.stderr)
        self.assertIn("openjail build", r.stderr)
        self.assertIn("was not started", r.stderr)
        self.assertEqual(len(self.runs()), 1)  # the companion only
        self.assertEqual(self.state_containers(), [])
        self.assertEqual([a for a in self.argvs() if "nft" in a], [])
        self.assertTrue(logfile(self).read_text().rstrip().endswith("Permission denied: '/log/connections.log'"))

    def test_a_companion_that_is_gone_without_a_word(self):
        self.table()
        self.edit_state(lambda st: st.setdefault("fail", []).append(
            {"match": r"inspect -f .*State\.Running", "stderr": "Error: no such container\n", "rc": 1}))
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the connection log could not start (the companion is not running)", r.stderr)
        self.assertNotIn("the listener says", r.stderr)
        self.assertIn("openjail build", r.stderr)
        self.assertEqual(len([a for a in self.runs()]), 1)

    def test_with_the_log_off_the_listener_is_not_waited_for(self):
        self.table('log = "off"')
        self.edit_state(lambda st: st.update(netlog={"fatal": "never played"}))
        self.assertEqual(self.oj("serve").returncode, 0)


class WaitForTheListener(OpenjailUnit):
    """net_log_wait on its own: what it reads, when it gives up."""

    def setUp(self):
        super().setUp()
        self.log = self.base / "connections.log"

    def running(self, value="true", rc=0):
        return mock.patch.object(self.mod.subprocess, "run", return_value=subprocess.CompletedProcess([], rc, value + "\n", ""))

    def test_a_start_line_after_the_old_content_is_the_answer(self):
        self.log.write_text("# 2026-01-01T00:00:00+00:00 started: old\n")
        with self.running():
            self.mod.NET_LOG_WAIT = 0.4
            self.assertIn("wrote no start line", self.mod.net_log_wait("c", self.log, self.log.stat().st_size))
            with self.log.open("a") as f:
                f.write("# 2026-01-01T00:00:01+00:00 started: nothing\n")
            self.assertIsNone(self.mod.net_log_wait("c", self.log, 0 + len("# 2026-01-01T00:00:00+00:00 started: old\n")))

    def test_a_file_smaller_than_before_was_rotated_and_is_read_from_its_start(self):
        self.log.write_text("# 2026-01-01T00:00:01+00:00 started: x\n")
        with self.running():
            self.assertIsNone(self.mod.net_log_wait("c", self.log, 10_000))

    def test_not_running_is_the_answer_even_with_a_start_line(self):
        self.log.write_text("# 2026-01-01T00:00:01+00:00 started: x\n")
        with self.running("false"):
            self.assertEqual(self.mod.net_log_wait("c", self.log, 0), "the companion is not running")
        with self.running("", rc=1):
            self.assertEqual(self.mod.net_log_wait("c", self.log, 0), "the companion is not running")

    def test_no_file_and_no_start_line_ends_after_the_wait(self):
        self.mod.NET_LOG_WAIT = 0.3
        t = time.monotonic()
        with self.running():
            self.assertIn("wrote no start line in", self.mod.net_log_wait("c", self.log, 0))
        self.assertLess(time.monotonic() - t, 5)

    def test_the_fatal_line_is_only_a_listener_note(self):
        self.assertEqual(self.mod.net_log_last(self.log), "")  # no file
        self.log.write_text("2026-01-01T00:00:00+00:00 refuse tcp 10.0.0.5 22 lan\n")
        self.assertEqual(self.mod.net_log_last(self.log), "")
        self.log.write_text("# 2026-01-01T00:00:00+00:00 fatal: OSError: boom\n")
        self.assertEqual(self.mod.net_log_last(self.log), "# 2026-01-01T00:00:00+00:00 fatal: OSError: boom")
        self.log.write_text("# 2026-01-01T00:00:00+00:00 fatal: OSError: boom\n# 2026-01-01T00:00:00+00:00 stopped\n")
        self.assertEqual(self.mod.net_log_last(self.log), "")


class Stopping(NetCase):
    def ends(self):
        return [a for a in self.argvs() if a[0] in ("stop", "rm")]

    def setUp(self):
        super().setUp()
        self.table()

    def test_stop_gives_the_listener_three_seconds(self):
        self.oj("serve")
        net = self.by_role()["net"]["name"]
        self.clear_log()
        self.assertEqual(self.oj("stop").returncode, 0)
        self.assertIn(["stop", "-t", "3", net], self.ends())
        self.assertNotIn(["rm", "-f", net], self.ends())
        self.assertEqual(self.state_containers(), [])

    def test_when_stop_fails_the_companion_is_removed_by_force(self):
        self.oj("serve")
        net = self.by_role()["net"]["name"]
        self.edit_state(lambda st: st.setdefault("fail", []).append({"match": r"stop -t 3 ", "stderr": "Error: timeout\n", "rc": 1}))
        self.clear_log()
        r = self.oj("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.ends()[-2:], [["stop", "-t", "3", net], ["rm", "-f", net]])
        self.assertEqual(self.state_containers(), [])

    def test_stop_by_name(self):
        self.oj("serve")
        by = self.by_role()
        self.clear_log()
        self.oj("stop", by["server"]["name"])
        self.assertIn(["stop", "-t", "3", by["net"]["name"]], self.ends())

    def test_reload(self):
        self.oj("serve")
        net = self.by_role()["net"]["name"]
        self.clear_log()
        self.assertEqual(self.oj("reload").returncode, 0)
        self.assertIn(["stop", "-t", "3", net], self.ends())
        self.assertNotIn(["rm", "-f", net], self.ends())

    def test_the_companion_a_dead_jail_left_behind(self):
        self.oj("serve")
        by = self.by_role()
        self.edit_state(lambda st: st.update(containers=[c for c in st["containers"] if c["name"] != by["server"]["name"]]))
        self.clear_log()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.assertIn(["stop", "-t", "3", by["net"]["name"]], self.ends())

    def test_rules_that_do_not_load(self):
        self.add_exec(r"nft -f -", rc=1, stderr="Error: Could not process rule\n")
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertEqual([a[:3] for a in self.ends()][:1], [["stop", "-t", "3"]])
        self.assertEqual(self.state_containers(), [])

    def test_a_dry_run_prints_the_stop(self):
        r = self.oj("--dry-run", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("docker stop -t 3 ", r.stdout)
        self.assertNotIn("rm -f", r.stdout)


class DryRun(NetCase):
    def test_the_companion_of_a_dry_run_shows_the_listener_and_the_mount_and_creates_nothing(self):
        self.table()
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        run = next(l for l in r.stdout.splitlines() if l.startswith("docker run ") and "openjail.role=net" in l)
        self.assertIn(":/log ", run)
        self.assertIn("python3 /usr/local/bin/openjail-netlog /log/connections.log 1 16777216 nothing", run)
        self.assertFalse(self.data.exists() and any(self.data.glob("*/net")))


class Rules(NetCase):
    def rules(self, text):
        self.table(text)
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        return [l[4:].strip() for l in r.stdout.splitlines() if l.startswith("#   ")]

    def test_the_default_logs_every_opening_and_the_refusals(self):
        rules = self.rules('internet = true\nlan = ["10.0.0.5:443"]')
        self.assertIn('ip daddr 10.0.0.5 tcp dport { 443 } counter log group 1 prefix "allow lan" accept comment "lan"', rules)
        self.assertEqual(rules[-3], 'counter log group 1 prefix "refuse refused" reject with icmpx type admin-prohibited comment "refused"')

    def test_refused_logs_only_the_drops(self):
        rules = self.rules('internet = true\nlan = ["10.0.0.5:443"]\nlog = "refused"')
        self.assertIn('ip daddr 10.0.0.5 tcp dport { 443 } counter accept comment "lan"', rules)
        self.assertEqual(rules[-3], 'counter log group 1 prefix "refuse refused" reject with icmpx type admin-prohibited comment "refused"')

    def test_off_logs_nothing(self):
        rules = self.rules('internet = true\nlog = "off"')
        self.assertEqual(rules[-3], 'counter reject with icmpx type admin-prohibited comment "refused"')
        self.assertFalse([r for r in rules if "log group" in r])


class NetLog(NetCase):
    def put(self, text, suffix=""):
        self.net_dir().mkdir(parents=True, exist_ok=True)
        (self.net_dir() / ("connections.log" + suffix)).write_text(text)

    def lines(self, prefix, n):
        return "".join(f"{prefix}{i:03d} allow tcp 10.0.0.5 443 lan\n" for i in range(n))

    def net_log(self, *args):
        return self.oj("net", "log", *args)

    def setUp(self):
        super().setUp()
        self.table()

    def test_the_last_hundred_lines_by_default(self):
        self.put(self.lines("m", 150))
        r = self.net_log()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, self.lines("m", 150)[len(self.lines("m", 50)):])
        self.assertEqual(len(r.stdout.splitlines()), 100)

    def test_n(self):
        self.put(self.lines("m", 10))
        self.assertEqual(self.net_log("-n", "3").stdout, self.lines("m", 10)[-3 * len(self.lines("m", 1)):])
        self.assertEqual(self.net_log("-n", "50").stdout, self.lines("m", 10))
        self.assertEqual(self.net_log("--lines", "1").stdout.count("\n"), 1)

    def test_n_zero_is_everything_the_older_half_first(self):
        self.put(self.lines("a", 4), ".1")
        self.put(self.lines("b", 3))
        out = self.net_log("-n", "0").stdout.splitlines()
        self.assertEqual([l.split()[0] for l in out], ["a000", "a001", "a002", "a003", "b000", "b001", "b002"])

    def test_the_tail_runs_over_the_two_files(self):
        self.put(self.lines("a", 4), ".1")
        self.put(self.lines("b", 2))
        out = self.net_log("-n", "3").stdout.splitlines()
        self.assertEqual([l.split()[0] for l in out], ["a003", "b000", "b001"])

    def test_only_the_older_half_is_there(self):
        self.put(self.lines("a", 2), ".1")
        self.assertEqual(len(self.net_log().stdout.splitlines()), 2)

    def test_a_last_line_without_its_newline(self):
        self.put("one\ntwo")
        self.assertEqual(self.net_log().stdout, "one\ntwo\n")

    def test_no_file_yet(self):
        r = self.net_log()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"no connection log yet: {logfile(self)} does not exist (the jail has not "
                                                 "started with the log on)"])

    def test_log_off(self):
        self.table_off()
        self.put("a line\n")  # a file from earlier: not shown, the mode says off
        r = self.net_log()
        self.assertEqual((r.returncode, r.stdout.splitlines()), (0, ['no connection log: log = "off" in [network]']))

    def table_off(self):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace("\n[network]\n\n", '\n[network]\nlog = "off"\n'))

    def test_no_table(self):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace("\n[network]\n\n", "\n"))
        r = self.net_log()
        self.assertEqual((r.returncode, r.stdout.splitlines()), (0, ["no connection log: this project has no [network] table"]))

    def test_a_negative_count_is_refused(self):
        self.put("x\n")
        r = self.net_log("-n", "-1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("net log -n", r.stderr)

    def test_it_needs_no_running_jail_and_no_engine_call(self):
        self.put(self.lines("m", 2))
        self.clear_log()
        self.net_log()
        self.assertEqual(self.calls(), [])

    def test_dry_run_reads_the_files_too(self):
        self.put(self.lines("m", 2))
        self.assertEqual(self.oj("--dry-run", "net", "log").stdout, self.lines("m", 2))


class Follow(NetCase):
    """`net log -f` as a process, ended with SIGINT, and the helper that decides when the file was rotated."""

    def start(self, *extra):
        self.net_dir().mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([sys.executable, str(OJ), "net", "log", "-f", *extra], env=self.env, cwd=self.workspace,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def done():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        self.addCleanup(done)
        self.buf = b""
        return proc

    def read_until(self, proc, text, timeout=30):
        end = time.monotonic() + timeout
        while text not in self.buf:
            left = end - time.monotonic()
            if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                self.fail(f"{text!r} not printed in {timeout} s; got {self.buf!r}; stderr {proc.stderr.read1()!r}" if left <= 0
                          else f"{text!r} not printed; got {self.buf!r}")
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                self.fail(f"it ended before printing {text!r}: {self.buf!r}")
            self.buf += chunk

    def test_it_prints_the_tail_follows_the_file_and_ends_on_sigint(self):
        self.table()
        log = logfile(self)
        self.net_dir().mkdir(parents=True, exist_ok=True)
        log.write_text("old1\nold2\nold3\n")
        proc = self.start("-n", "2")
        self.read_until(proc, b"old3\n")
        self.assertEqual(self.buf, b"old2\nold3\n")
        with log.open("a") as f:
            f.write("new1\n")
        self.read_until(proc, b"new1\n")
        # rotated by the listener: the file goes to .1 and a new one starts; the lines of both are printed once
        with log.open("a") as f:
            f.write("last-of-the-old\n")
        os.replace(log, str(log) + ".1")
        log.write_text("# the older lines are in connections.log.1\nfresh\n")
        self.read_until(proc, b"fresh\n")
        self.assertEqual(self.buf.count(b"last-of-the-old\n"), 1)
        self.assertLess(self.buf.index(b"last-of-the-old"), self.buf.index(b"fresh"))
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=30), 0)
        self.assertNotIn(b"Traceback", proc.stderr.read())

    def test_a_log_that_does_not_exist_yet_is_not_followed(self):
        self.table()
        r = self.oj("net", "log", "-f")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no connection log yet", r.stdout)


class FollowStep(OpenjailUnit):
    """net_log_follow_step: one poll of the follow."""

    def setUp(self):
        super().setUp()
        self.path = self.base / "connections.log"

    def open(self):
        f = open(self.path, "rb")
        self.addCleanup(lambda: f.close())
        return f

    def step(self, f):
        data, f2 = self.mod.net_log_follow_step(str(self.path), f)
        if f2 is not f and f2 is not None:
            self.addCleanup(f2.close)
        return data, f2

    def test_new_lines_only_and_each_once(self):
        self.path.write_text("a\n")
        f = self.open()
        f.read()
        with self.path.open("a") as w:
            w.write("b\nc\n")
        data, f = self.step(f)
        self.assertEqual(data, b"b\nc\n")
        self.assertEqual(self.step(f)[0], b"")

    def test_a_line_being_written_waits_for_its_end(self):
        self.path.write_text("")
        f = self.open()
        with self.path.open("a") as w:
            w.write("half")
        data, f = self.step(f)
        self.assertEqual(data, b"")
        with self.path.open("a") as w:
            w.write(" a line\nnext\n")
        self.assertEqual(self.step(f)[0], b"half a line\nnext\n")

    def test_a_rotated_file_is_read_to_its_end_then_the_new_one_from_its_start(self):
        self.path.write_text("a\n")
        f = self.open()
        f.read()
        with self.path.open("a") as w:
            w.write("b\n")
        os.replace(self.path, str(self.path) + ".1")
        self.path.write_text("# note\nc\n")
        data, f2 = self.step(f)
        self.assertEqual(data, b"b\n# note\nc\n")
        self.assertTrue(f.closed and not f2.closed)
        self.assertEqual(self.step(f2)[0], b"")  # the new file is followed from where it is now
        with self.path.open("a") as w:
            w.write("d\n")
        self.assertEqual(self.step(f2)[0], b"d\n")

    def test_rotated_and_already_bigger_than_before_is_still_noticed(self):
        self.path.write_text("a\n")
        f = self.open()
        f.read()
        os.replace(self.path, str(self.path) + ".1")
        self.path.write_text("this new file is longer than the old one was\n")
        data, f2 = self.step(f)
        self.assertEqual(data, b"this new file is longer than the old one was\n")  # the inode told, not the size

    def test_a_truncated_file_is_read_again_from_its_start(self):
        self.path.write_text("a long first line\n")
        f = self.open()
        f.read()
        self.path.write_text("short\n")  # same inode, shorter
        data, f2 = self.step(f)
        self.assertEqual(data, b"short\n")

    def test_a_file_that_is_not_there_yet(self):
        data, f = self.step(None)
        self.assertEqual((data, f), (b"", None))
        self.path.write_text("first\n")
        data, f = self.step(None)
        self.assertEqual(data, b"first\n")  # opened now, and read from its start
        self.assertEqual(self.step(f)[0], b"")

    def test_a_file_that_goes_away_keeps_being_read_until_a_new_one_comes(self):
        self.path.write_text("a\n")
        f = self.open()
        f.read()
        self.path.unlink()
        self.assertEqual(self.step(f), (b"", f))


class Status(NetCase):
    def test_net_status_has_a_line_for_the_log(self):
        self.table("log_max_mib = 4")
        self.oj("serve")
        self.net_dir().mkdir(parents=True, exist_ok=True)
        logfile(self).write_text("x" * 2048)
        (self.net_dir() / "connections.log.1").write_text("y" * 1024)
        self.add_exec("nft list table inet openjail", stdout="table inet openjail {\n}\n")
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = next(l for l in r.stdout.splitlines() if l.startswith("log "))
        self.assertIn("all: ", line)
        self.assertIn(str(logfile(self)), line)
        self.assertIn("3.0 KiB", line)
        self.assertIn("cap 4 MiB", line)

    def test_off_and_no_table(self):
        self.table('log = "off"')
        self.assertIn("log        off", self.oj("net", "status").stdout.splitlines())
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('\n[network]\nlog = "off"\n', "\n"))
        self.assertNotIn("log  ", self.oj("net", "status").stdout)

    def test_info(self):
        self.table('log = "refused"')
        j = json.loads(self.oj("info", "--json").stdout)["network"]
        self.assertEqual((j["log"], j["log_file"]), ("refused", str(logfile(self))))
        self.assertIn(f"connection log refused ({logfile(self)})", next(l for l in self.oj("info").stdout.splitlines()
                                                                           if l.startswith("network ")))
        self.table_replace('log = "off"')
        j = json.loads(self.oj("info", "--json").stdout)["network"]
        self.assertEqual((j["log"], j["log_file"]), ("off", None))
        self.assertIn("connection log off", next(l for l in self.oj("info").stdout.splitlines() if l.startswith("network ")))

    def table_replace(self, text):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('log = "refused"', text))

    def test_audit_says_whether_connections_are_logged_and_where(self):
        self.table()
        self.oj("serve")
        self.add_exec("nft list table inet openjail", stdout="table inet openjail {\n type filter hook output priority filter; policy drop;\n}\n")
        out = self.oj("audit").stdout
        info = [l for l in out.splitlines() if l.startswith("R3") and "INFO" in l]
        self.assertEqual(len(info), 1, out)
        self.assertIn("outbound connections are logged (allowed and refused)", info[0])
        self.assertIn(str(logfile(self)), info[0])
        self.assertIn("at most 16 MiB", info[0])

    def test_audit_with_the_log_off_and_without_a_table(self):
        self.table('log = "off"')
        self.oj("serve")
        self.add_exec("nft list table inet openjail", stdout="table inet openjail {\n type filter hook output priority filter; policy drop;\n}\n")
        info = [l for l in self.oj("audit").stdout.splitlines() if l.startswith("R3") and "INFO" in l]
        self.assertEqual(len(info), 1)
        self.assertIn("outbound connections are not logged", info[0])
        self.oj("stop")
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('\n[network]\nlog = "off"\n', "\n"))
        self.oj("serve")
        info = [l for l in self.oj("audit").stdout.splitlines() if l.startswith("R3") and "INFO" in l]
        self.assertEqual(len(info), 1)
        self.assertIn("outbound connections are not logged", info[0])

    def test_audit_json_has_the_info_result(self):
        self.table()
        self.oj("serve")
        self.add_exec("nft list table inet openjail", stdout="table inet openjail {\n type filter hook output priority filter; policy drop;\n}\n")
        res = json.loads(self.oj("audit", "--json").stdout)["results"]
        self.assertEqual([r["level"] for r in res if r["id"] == "R3"], ["PASS", "INFO"])


class Template(OpenjailUnit):
    def test_the_commented_example_has_the_two_keys(self):
        self.assertIn('# log = "all"', self.mod.TEMPLATE)
        self.assertIn("# log_max_mib = 16", self.mod.TEMPLATE)
        self.assertFalse([l for l in self.mod.TEMPLATE.splitlines() if l.startswith(("log", "[network]"))])


class Housekeeping(NetCase):
    """gc leaves the log's folder alone; uninstall removes it with the rest of the data dir."""

    def setUp(self):
        super().setUp()
        self.table()
        self.assertEqual(self.oj("serve").returncode, 0)
        self.old = logfile(self)
        self.old.write_text("2026-01-01T00:00:00+00:00 allow tcp 10.0.0.5 443 lan\n")
        self.older = self.net_dir() / "connections.log.1"
        self.older.write_text("older\n")
        long_ago = time.time() - 400 * 86400
        for p in (self.old, self.older, self.net_dir()):
            os.utime(p, (long_ago, long_ago))
        (self.net_dir().parent / "tmp" / "stale").write_text("x")
        os.utime(self.net_dir().parent / "tmp" / "stale", (long_ago, long_ago))

    def assert_kept(self):
        self.assertEqual(self.old.read_text(), "2026-01-01T00:00:00+00:00 allow tcp 10.0.0.5 443 lan\n")
        self.assertEqual(self.older.read_text(), "older\n")
        self.assertTrue(self.net_dir().is_dir())

    def test_gc(self):
        for args in (("gc",), ("gc", "--days", "0"), ("gc", "--days", "1")):
            with self.subTest(args=args):
                r = self.oj(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_kept()
        self.assertFalse((self.net_dir().parent / "tmp" / "stale").exists())  # gc did run on the /tmp next to it

    def test_gc_all(self):
        for args in (("gc", "--all", "--yes"), ("gc", "--all", "--yes", "--days", "0"), ("gc", "--all", "--yes", "--orphans")):
            with self.subTest(args=args):
                r = self.oj(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_kept()

    def test_uninstall_removes_the_folder_with_the_data_dir(self):
        self.oj("stop")
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.net_dir().exists())
        self.assertFalse(self.data.exists())

    def test_uninstall_keep_data_keeps_it(self):
        self.oj("stop")
        r = self.oj("uninstall", "--yes", "--keep-data")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assert_kept()


if __name__ == "__main__":
    unittest.main()
