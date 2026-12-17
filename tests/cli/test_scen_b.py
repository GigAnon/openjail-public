"""Scenario tests (inventory section 8, cases 44-55): the openjail CLI against the fake engine, one engine only.

Each case is a class named TestC<number>...; the fake's state is written per test (containers, images, exec and fail
rules). PATH holds only `docker` (and python3, for the fake's shebang), so no other-engine path is taken."""
import json
import os
import gzip
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_smoke import FAKE_DIR, GOOD_LABELS, IMG, REPO, SmokeCase  # noqa: E402

OC_LOG = "/home/openjail/.local/state/openchamber.log"


class BCase(SmokeCase):
    """SmokeCase with one engine on PATH, and helpers to script the fake."""

    def setUp(self):
        super().setUp()
        bindir = Path(self._tmp.name) / "bin"
        bindir.mkdir()
        (bindir / "docker").symlink_to(FAKE_DIR / "docker")
        (bindir / "python3").symlink_to(sys.executable)
        self.env["PATH"] = str(bindir)

    def edit_state(self, fn):
        st = json.loads(self.state.read_text())
        fn(st)
        self.state.write_text(json.dumps(st))

    def add_exec(self, match, stdout="", rc=0, stderr=""):
        self.edit_state(lambda st: st.setdefault("exec", []).append(
            {"match": match, "stdout": stdout, "rc": rc, "stderr": stderr}))

    def add_fail(self, match, rc=1, stderr="", stdout=""):
        self.edit_state(lambda st: st.setdefault("fail", []).append(
            {"match": match, "rc": rc, "stderr": stderr, "stdout": stdout}))

    def serve(self, *extra):
        r = self.oj(*extra, "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.containers()[-1]["name"]

    def clear_log(self):
        self.log.write_text("")

    def snapshot(self, root):
        return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*"))


class TestC44PluginAdd(BCase):
    def test_stage_json_is_printed_as_the_plugins_to_merge(self):
        name = self.serve()
        self.add_exec(r"opencode/opencode\.json$", stdout=json.dumps({"plugins": ["a@1.0.0", "b@2.0.0"]}))
        r = self.oj("plugin", "add", "a@1.0.0", "b@2.0.0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"plugins": ["a@1.0.0", "b@2.0.0"]', r.stdout)
        self.assertIn("Add to the opencode config", r.stdout)
        calls = self.calls()
        self.assertIn(f"docker exec {name} rm -rf /tmp/openjail-stage", calls)
        self.assertIn(f"docker exec -e XDG_CONFIG_HOME=/tmp/openjail-stage {name} opencode plugin add a@1.0.0", calls)
        self.assertIn(f"docker exec -e XDG_CONFIG_HOME=/tmp/openjail-stage {name} opencode plugin add b@2.0.0", calls)
        self.assertIn(f"docker exec {name} cat /tmp/openjail-stage/opencode/opencode.json", calls)

    def test_missing_stage_json_is_refused_with_its_path(self):
        self.serve()
        r = self.oj("plugin", "add", "a@1.0.0")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no plugin entry found in /tmp/openjail-stage/opencode/opencode.json", r.stderr)
        self.assertNotIn("Add to the opencode config", r.stdout)

    def test_failed_install_is_a_message_not_a_traceback(self):
        self.serve()
        self.add_exec(r"opencode plugin add", rc=1, stderr="no such package\n")
        r = self.oj("plugin", "add", "nope@1.0.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)


class TestC45Chamber(BCase):
    def setUp(self):
        super().setUp()
        cfg = self.jail / "config"
        app = cfg / "OpenChamber.AppImage"  # a stand-in: --appimage-extract makes the two paths openjail checks
        app.write_text("#!/bin/sh\nPATH=/usr/bin:/bin\n[ \"$1\" = --appimage-extract ] || exit 2\n"
                       "mkdir -p squashfs-root/resources && : > squashfs-root/openchamber "
                       "&& : > squashfs-root/resources/app.asar\n")
        app.chmod(0o755)
        with socket.socket() as so:  # a free port: the bind check must not depend on this host
            so.bind(("127.0.0.1", 0))
            port = so.getsockname()[1]
        toml = cfg / "openjail.toml"  # top-level keys go before the [env] table of the template
        toml.write_text(f'openchamber = "OpenChamber.AppImage"\nweb_password = "pw"\nopenchamber_port = {port}\n'
                        + toml.read_text())

    def test_status_reports_not_running_when_pgrep_fails(self):
        self.serve()
        self.add_exec("pgrep -f", rc=1)
        r = self.oj("chamber", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not running (openjail chamber)", r.stdout)

    def test_status_reports_the_url_and_password_when_running(self):
        self.serve()
        self.add_exec("pgrep -f", rc=0)
        r = self.oj("chamber", "status")
        self.assertIn("OpenChamber running: ", r.stdout)
        self.assertIn("password: pw", r.stdout)

    def test_stop_for_opencode_kills_only_the_openchamber_process(self):
        name = self.serve()
        self.add_exec("pkill -f", stdout="stopped\n")
        self.clear_log()
        r = self.oj("chamber", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("stopped", r.stdout)
        pk = [c for c in self.calls() if "pkill" in c]
        self.assertEqual(len(pk), 1)
        self.assertTrue(pk[0].startswith(f"docker exec {name} sh -c "))
        self.assertIn("opt/openchamber/resources/app.asar/node_modules/@openchamber/web/bin/cli.js serve", pk[0])

    def test_stop_for_pi_also_ends_the_connector(self):
        name = self.serve("--pi")
        self.add_exec("pkill -f", stdout="stopped\n")
        self.clear_log()
        r = self.oj("--pi", "chamber", "stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        pk = [c for c in self.calls() if "pkill" in c]
        self.assertEqual(len(pk), 2)  # the connector first, then the opencode-named process
        self.assertIn("opt/openjail/pi/openchamber-pi/dist/cli.js serve", pk[0])
        self.assertTrue(all(c.startswith(f"docker exec {name} sh -c ") for c in pk))

    def test_logs_tails_the_openchamber_log(self):
        name = self.serve()
        self.clear_log()
        r = self.oj("chamber", "logs")
        self.assertEqual(r.returncode, 0, r.stderr)
        tails = [c for c in self.calls() if " tail " in c]
        self.assertEqual(len(tails), 1)
        self.assertIn(f"docker exec {name} tail -n", tails[0])
        self.assertTrue(tails[0].endswith(OC_LOG))

    def test_start_on_a_running_chamber_says_so(self):
        self.serve()
        self.add_exec("openchamber-pi/dist/cli.js", rc=1)  # no Pi connector: it is opencode's instance
        self.add_exec("pgrep -f", rc=0)
        self.add_exec("test -x /opt/openchamber/openchamber", rc=0)
        r = self.oj("chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OpenChamber running:", r.stdout)

    def test_the_other_agents_instance_running_is_refused_in_one_line(self):
        self.serve()
        self.add_exec("pgrep -f", rc=0)  # OpenChamber runs, and so does Pi's connector
        self.add_exec("test -x /opt/openchamber/openchamber", rc=0)
        r = self.oj("chamber")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip().count("\n"), 0, r.stderr)
        self.assertIn("already runs", r.stderr)
        self.assertIn("for Pi", r.stderr)
        self.assertIn("`openjail --pi chamber stop`", r.stderr)
        r = self.oj("--pi", "chamber")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("OpenChamber running:", r.stdout)

    def test_pi_chamber_refused_while_the_opencode_instance_runs(self):
        self.serve()
        self.add_exec("openchamber-pi/dist/cli.js", rc=1)
        self.add_exec("pgrep -f", rc=0)
        self.add_exec("test -x /opt/openchamber/openchamber", rc=0)
        r = self.oj("--pi", "chamber")
        self.assertEqual(r.returncode, 1)
        self.assertIn("already runs", r.stderr)
        self.assertIn("for opencode", r.stderr)
        self.assertIn("`openjail chamber stop`", r.stderr)

    def test_start_in_a_container_without_openchamber_asks_for_reload(self):
        self.serve()
        self.add_exec("test -x /opt/openchamber/openchamber", rc=1)
        r = self.oj("chamber")
        self.assertEqual(r.returncode, 1)
        self.assertIn("was started without OpenChamber", r.stderr)
        self.assertIn("openjail reload", r.stderr)

    def test_claude_is_refused(self):
        self.serve("--claude")
        r = self.oj("--claude", "chamber", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OpenChamber drives opencode (or Pi, through the connector), not Claude Code", r.stderr)

    def test_missing_appimage_is_refused_before_any_engine_call(self):
        self.serve()
        (self.jail / "config" / "OpenChamber.AppImage").unlink()
        self.clear_log()
        r = self.oj("chamber", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such file", r.stderr)
        self.assertFalse(any(" exec " in c for c in self.calls()))


class TestC45ChamberNotConfigured(BCase):
    def test_chamber_without_openchamber_in_toml_is_refused(self):
        self.serve()
        r = self.oj("chamber", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no openchamber in openjail.toml", r.stderr)


HOST_CONFIG = {"Privileged": False, "Devices": [], "GroupAdd": [], "NetworkMode": "bridge", "PortBindings": {},
               "PidMode": "", "IpcMode": "private", "UTSMode": "", "UsernsMode": "", "CapAdd": [],
               "CapDrop": ["ALL"], "CgroupParent": "", "Memory": 5 * 2 ** 30, "MemorySwap": 5 * 2 ** 30,
               "NanoCpus": 1000000000, "PidsLimit": 4096, "ShmSize": 2 ** 30, "ReadonlyRootfs": True, "Tmpfs": {},
               "LogConfig": {"Type": "json-file"}, "SecurityOpt": ["no-new-privileges:true"],
               "ExtraHosts": ["host.docker.internal:host-gateway"]}
INSIDE = ("CapEff:\t0000000000000000\nNoNewPrivs: 1\nSeccomp: 2\nlsm: unconfined\nuserns: blocked\n"
          "cg memory.max: 5368709120\ncg pids.max: 4096\n")


class TestC46Doctor(BCase):
    def setUp(self):
        super().setUp()
        self.add_exec("getent hosts host.docker.internal", stdout="172.17.0.1 host.docker.internal\n")

    def test_healthy_engine_and_image_pass_with_exit_0(self):
        name = self.serve()
        r = self.oj("doctor")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS  docker: server 27.0.0, usable by you", r.stdout)
        self.assertIn("PASS  image: openjail/opencode:latest: opencode 1.0.0", r.stdout)
        self.assertIn(f"in the container (openjail-", r.stdout)
        self.assertIn(name, r.stdout)
        self.assertIn("0 problem(s)", r.stdout)

    def test_permission_denied_on_the_engine_is_a_fail_and_exit_1(self):
        self.add_fail(r"^docker version ", rc=1, stderr="permission denied while trying to connect to the daemon\n")
        r = self.oj("doctor")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL  docker", r.stdout)
        self.assertIn("permission denied", r.stdout)

    def test_missing_image_is_a_fail_and_exit_1(self):
        self.edit_state(lambda st: st.update(images={}))
        r = self.oj("doctor")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAIL  image: openjail/opencode:latest not found", r.stdout)
        self.assertIn("openjail build", r.stdout)

    def test_without_a_container_a_throwaway_one_is_started_and_removed(self):
        r = self.oj("doctor")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        runs = [c for c in calls if c.startswith("docker run --rm --init ") and c.endswith(" sleep 300")]
        self.assertEqual(len(runs), 1)
        name = re.search(r"--name (\S+)", runs[0]).group(1)
        self.assertIn(f"docker rm -f {name}", calls)


    def test_dry_run_makes_no_exec_or_removal(self):
        self.oj("--dry-run", "doctor")
        self.assertFalse([c for c in self.calls() if c.startswith(("docker exec ", "docker rm "))])


class TestC47Audit(BCase):
    def setUp(self):
        super().setUp()
        self.add_exec("unshare -U true", stdout=INSIDE)
        self.add_exec("getent hosts host.docker.internal", stdout="172.17.0.1 host.docker.internal\n")

    def results(self, *args):
        r = self.oj("audit", "--json", *args)
        self.assertIn(r.returncode, (0, 1), r.stderr)  # 1 also when the host itself fails a rule (e.g. root)
        doc = json.loads(r.stdout)
        return r, doc, {x["id"]: x["level"] for x in doc["results"]}

    def hardened(self, **over):
        hc = {**HOST_CONFIG, **over}
        self.serve()
        self.edit_state(lambda st: st["containers"][0].update(host_config=hc))

    def test_hardened_container_passes_the_container_rules_checked(self):
        self.hardened()
        _, doc, lv = self.results()
        self.assertEqual(doc["format"], "openjail-audit/1")
        for rid in ("R1", "R4", "R10", "R12"):
            self.assertEqual(lv.get(rid), "PASS", rid)
        self.assertIn("counts", doc)
        self.assertEqual(doc["container"]["tool"], "opencode")  # the audited container's facts are in the JSON

    def test_privileged_container_fails_r1_and_exits_1(self):
        self.hardened(Privileged=True)
        r, _, lv = self.results()
        self.assertEqual(lv["R1"], "FAIL")
        self.assertEqual(r.returncode, 1)

    def test_writable_root_fails_r12(self):
        self.hardened(ReadonlyRootfs=False)
        _, _, lv = self.results()
        self.assertEqual(lv["R12"], "FAIL")

    def test_host_network_fails_r4(self):
        self.hardened(NetworkMode="host")
        _, _, lv = self.results()
        self.assertEqual(lv["R4"], "FAIL")

    def test_no_memory_limit_fails_r10(self):
        toml = self.jail / "config" / "openjail.toml"  # [limits] memory = "none": the start asks for no --memory
        toml.write_text(toml.read_text() + '\n[limits]\nmemory = "none"\n')
        self.serve()
        self.edit_state(lambda st: st["containers"][0].update(host_config={**HOST_CONFIG, "Memory": 0, "MemorySwap": 0}))
        _, _, lv = self.results()
        self.assertEqual(lv["R10"], "FAIL")

    def test_no_container_and_no_way_to_start_one_is_refused(self):
        self.add_fail(r"^docker run ", rc=1, stderr="no room on the host\n")
        r = self.oj("audit")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no container to audit", r.stderr)


class TestC48Info(BCase):
    def test_info_json_lists_the_containers_and_changes_nothing(self):
        name = self.serve()
        pi = self.serve("--pi")
        home = Path(self.home)
        before = self.snapshot(home)
        self.clear_log()
        r = self.oj("info", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["format"], "openjail-info/1")
        self.assertIn(name, r.stdout)
        self.assertIn(pi, r.stdout)
        self.assertEqual(self.snapshot(home), before)  # no file created under the home (data dir, cache)
        self.assertFalse([c for c in self.calls() if c.split()[1:2] in (["run"], ["exec"], ["build"], ["start"])])

    def test_info_text_names_each_running_container(self):
        name = self.serve()
        r = self.oj("info")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"running    {name} (docker, opencode+claude+pi, server, running since", r.stdout)


class TestC49List(BCase):
    def test_list_shows_running_containers_with_tools_and_role(self):
        name = self.serve()
        r = self.oj("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines()[0].split()[:4], ["NAMES", "ENGINE", "TOOLS", "ROLE"])
        rows = {l.split()[0]: l.split() for l in r.stdout.splitlines()[1:]}
        self.assertEqual(rows[name][1:4], ["docker", "opencode,claude,pi", "server"])
        self.assertTrue(rows[name][-1] == "running")

    def test_list_shows_an_older_openjails_container_with_its_one_agent(self):
        name = self.serve()
        self.edit_state(lambda st: st["containers"].append({
            **json.loads(json.dumps(st["containers"][0])), "name": "openjail-pi-jail-0a0a", "id": "b" * 64,
            "labels": {k: v for k, v in st["containers"][0]["labels"].items() if k != "openjail.tools"}
                      | {"openjail.tool": "pi"}}))
        r = self.oj("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = {l.split()[0]: l.split() for l in r.stdout.splitlines()[1:]}
        self.assertEqual(rows["openjail-pi-jail-0a0a"][1:4], ["docker", "pi", "(old)"])
        self.assertEqual(rows[name][2], "opencode,claude,pi")

    def test_list_a_shows_stopped_containers_and_list_does_not(self):
        self.serve()
        self.edit_state(lambda st: st["containers"].append(
            {"name": "openjail-old-0000", "id": "cd" * 32, "image": IMG, "labels": {"openjail": "1"},
             "running": False, "ports": {}, "env": [], "mounts": [], "created": "2026-01-01T00:00:00Z"}))
        self.assertNotIn("openjail-old-0000", self.oj("list").stdout)
        r = self.oj("list", "-a")
        self.assertIn("openjail-old-0000", r.stdout)
        row = next(l for l in r.stdout.splitlines() if "openjail-old-0000" in l)
        self.assertEqual(row.split()[2], "opencode")  # no tool label: opencode
        self.assertEqual(row.split()[-1], "exited")

    def test_dry_run_prints_the_engine_call_only(self):
        r = self.oj("--dry-run", "list", "-a")
        self.assertEqual(r.stdout.strip(), "docker ps -a --filter label=openjail=1")


class TestC50Gc(BCase):
    def setUp(self):
        super().setUp()
        self.serve()
        data = Path(self.home) / ".local" / "share" / "openjail"
        (self.tmp,) = [p / "tmp" for p in data.iterdir()]
        self.h = next(data.iterdir()).name
        old, new = self.tmp / "old.txt", self.tmp / "new.txt"
        (self.tmp / "olddir").mkdir()
        (self.tmp / "olddir" / "x.txt").write_text("x")
        (self.tmp / "emptydir").mkdir()
        old.write_text("old")
        new.write_text("new")
        ten_days = os.stat(old).st_mtime - 10 * 86400
        for p in (old, self.tmp / "olddir" / "x.txt", self.tmp / "olddir", self.tmp / "emptydir"):
            os.utime(p, (ten_days, ten_days))
        self.old, self.new = old, new

    def tags(self, *names):
        for t in names:
            self.edit_state(lambda st, t=t: st["images"].__setitem__(f"openjail-proj-{self.h}:{t}", st["images"][IMG]))

    def test_deletes_old_files_and_empty_old_dirs_only(self):
        r = self.oj("gc", "--days", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 file(s) deleted", r.stdout)  # old.txt and the old dir's x.txt
        self.assertFalse(self.old.exists())
        self.assertTrue(self.new.exists())
        self.assertFalse((self.tmp / "emptydir").exists())  # old and empty: removed
        # a dir emptied by this run gets a new mtime from the deletion, so it stays until the next run (pinned)
        self.assertTrue((self.tmp / "olddir").exists())
        self.assertFalse((self.tmp / "olddir" / "x.txt").exists())

    def test_keeps_the_newest_project_image_and_removes_the_older_tags(self):
        self.tags("t2", "t3")  # the engine lists newest first: t2 is kept, t3 goes
        r = self.oj("gc", "--days", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"removed openjail-proj-{self.h}:t3", r.stdout)
        self.assertNotIn(f"removed openjail-proj-{self.h}:t2", r.stdout)
        imgs = json.loads(self.state.read_text())["images"]
        self.assertIn(f"openjail-proj-{self.h}:t2", imgs)
        self.assertNotIn(f"openjail-proj-{self.h}:t3", imgs)
        self.assertIn(IMG, imgs)  # the base image is not a project image

    def test_a_tag_in_use_is_kept_and_reported(self):
        self.tags("t2", "t3")
        self.add_fail(rf"^docker rmi openjail-proj-{self.h}:t3$", rc=1, stderr="image is being used\n")
        r = self.oj("gc", "--days", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"in use, kept openjail-proj-{self.h}:t3", r.stdout)
        self.assertIn(f"openjail-proj-{self.h}:t3", json.loads(self.state.read_text())["images"])


class TestC51Export(BCase):
    def test_bundle_holds_the_script_readme_and_the_image_archive(self):
        out = Path(self._tmp.name) / "bundle.tar"
        r = self.oj("export", "-o", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exporting:", r.stderr)
        with tarfile.open(out) as tar:
            names = set(tar.getnames())
            self.assertTrue({"openjail-bundle/README.md", "openjail-bundle/openjail",
                             "openjail-bundle/images.tar.gz"} <= names)
            readme = tar.extractfile("openjail-bundle/README.md").read().decode()
            arch = json.loads(gzip.decompress(tar.extractfile("openjail-bundle/images.tar.gz").read()))
        self.assertIn(f"`{IMG}`", readme)
        self.assertIn("opencode 1.0.0", readme)
        self.assertIn("Claude Code unknown version", readme)  # the fake runs no command: no version is printed
        self.assertIn(IMG, arch["images"])

    def test_an_llm_image_that_is_not_one_is_refused_before_writing(self):
        out = Path(self._tmp.name) / "bundle.tar"
        r = self.oj("export", "-o", str(out), "--llm", IMG)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not an openjail LLM image", r.stderr)
        self.assertFalse(out.exists())

    def test_failing_save_fails_and_leaves_no_bundle(self):
        out = Path(self._tmp.name) / "bundle.tar"
        self.add_fail(r"^docker save ", rc=1, stderr="save broke\n")
        r = self.oj("export", "-o", str(out))
        self.assertEqual(r.returncode, 1)
        self.assertIn("docker save failed", r.stderr)
        self.assertFalse(out.exists())
        self.assertEqual(list(out.parent.glob("*.part")), [])

    def test_missing_image_is_a_message_not_a_traceback(self):
        self.edit_state(lambda st: st.update(images={}))
        r = self.oj("export", "-o", str(Path(self._tmp.name) / "bundle.tar"))
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)


    def test_dry_run_writes_nothing(self):
        out = Path(self._tmp.name) / "bundle.tar"
        r = self.oj("--dry-run", "export", "-o", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(out.exists())

    def test_dry_run_without_an_engine_is_a_message_not_a_traceback(self):
        empty = Path(self._tmp.name) / "nobin"
        empty.mkdir()
        env = {**self.env, "PATH": str(empty)}
        r = subprocess.run([sys.executable, str(REPO / "openjail"), "--dry-run", "export"], capture_output=True,
                           text=True, env=env, cwd=self.workspace)
        self.assertNotIn("Traceback", r.stderr)


class TestC52Import(BCase):
    def setUp(self):
        super().setUp()
        self.serve()
        self.h = next((Path(self.home) / ".local" / "share" / "openjail").iterdir()).name
        self.archive = Path(self._tmp.name) / "images.json"
        images = {"openjail/llm:rocm": {"labels": {"openjail.llm": "1"}},
                  f"localhost/openjail-proj-0000:t1": {"labels": {}},
                  "openjail/opencode:latest": {"labels": GOOD_LABELS}}
        self.archive.write_text(json.dumps({"fake-engine-archive": 1, "images": images}))

    def test_load_retags_a_foreign_project_image_to_this_project(self):
        r = self.oj("import", str(self.archive))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("LLM image(s) available: openjail/llm:rocm", r.stdout)
        self.assertIn(f"tagged openjail-proj-{self.h}:t1", r.stdout)
        imgs = json.loads(self.state.read_text())["images"]
        self.assertIn(f"openjail-proj-{self.h}:t1", imgs)

    def test_outside_a_jail_the_archive_is_loaded_and_nothing_is_retagged(self):
        r = subprocess.run([sys.executable, str(REPO / "openjail"), "import", str(self.archive)],
                           capture_output=True, text=True, env=self.env, cwd=self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("loaded. (run inside a jail dir", r.stdout)
        self.assertIn("openjail/llm:rocm", json.loads(self.state.read_text())["images"])

    def test_a_missing_archive_is_refused_by_the_engine(self):
        path = Path(self._tmp.name) / "nope.json"
        r = self.oj("import", str(path))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"Error response from daemon: open {path}: no such file or directory", r.stderr.splitlines())


class TestC53Uninstall(BCase):
    def setUp(self):
        super().setUp()
        self.name = self.serve()
        self.edit_state(lambda st: st["volumes"].update({"openjail-llm-config": {"labels": {"openjail": "1"}}}))
        self.data = Path(self.home) / ".local" / "share" / "openjail"
        self.cache = Path(self.home) / ".cache" / "openjail"

    def test_without_yes_on_a_non_terminal_it_lists_and_removes_nothing(self):
        r = self.oj("uninstall")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a terminal: run again with --yes", r.stderr)
        self.assertIn(f"  {self.name}  ({IMG}", r.stdout)
        self.assertIn("volumes (1)", r.stdout)
        self.assertEqual(len(self.containers()), 1)
        self.assertTrue(self.data.exists())

    def test_yes_removes_containers_images_volumes_and_directories(self):
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"removed container {self.name}", r.stdout)
        self.assertIn(f"removed image {IMG}", r.stdout)
        self.assertIn("removed volume openjail-llm-config", r.stdout)
        self.assertEqual(self.containers(), [])
        self.assertEqual(json.loads(self.state.read_text()).get("volumes"), {})
        self.assertFalse(self.data.exists())
        self.assertFalse(self.cache.exists())
        self.assertIn("done. Left:", r.stdout)

    def test_keep_data_keeps_the_project_homes(self):
        r = self.oj("uninstall", "--yes", "--keep-data")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("[kept]", r.stdout)
        self.assertTrue(self.data.exists())

    def test_a_failed_removal_is_counted_and_exits_1(self):
        self.add_fail(rf"^docker rm -f {self.name}$", rc=1, stderr="device busy\n")
        r = self.oj("uninstall", "--yes", "--keep-data")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"FAILED container {self.name}: device busy", r.stdout)
        self.assertIn("1 failure(s) above", r.stdout)

    def test_dry_run_removes_nothing(self):
        r = self.oj("--dry-run", "uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("(dry run: nothing removed)", r.stdout)
        self.assertEqual(len(self.containers()), 1)
        self.assertTrue(self.data.exists())

    def test_nothing_to_remove_on_an_empty_engine(self):
        self.edit_state(lambda st: st.update(images={}, containers=[], volumes={}))
        shutil.rmtree(self.data)  # the directories the setUp's start made
        shutil.rmtree(self.cache)
        r = self.oj("uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("nothing to remove", r.stdout)


class TestC54Labelled(BCase):
    def test_daemon_down_is_a_message_not_a_traceback(self):
        self.add_fail(r"^docker ps ", rc=1, stderr="Cannot connect to the Docker daemon\n")
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)

    def test_a_container_that_vanishes_before_inspect_is_not_listed(self):
        self.serve()
        self.add_fail(r"^docker inspect ", rc=1, stderr="No such container\n")
        r = self.oj("stop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing running for this project", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_malformed_inspect_output_is_treated_as_nothing_found(self):
        self.serve()
        self.add_fail(r"^docker inspect ", rc=0, stdout="not json at all\n")
        r = self.oj("stop")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing running for this project", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class TestC55Rootless(BCase):
    def rootless(self):
        r = self.oj("info", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["engine"]["rootless"]

    def test_detection_asks_the_engine_when_the_variable_is_unset(self):
        self.assertIs(self.rootless(), False)
        self.assertIn("docker info -f '{{json .SecurityOptions}}'", self.calls())

    def test_a_rootless_docker_is_detected_from_its_security_options(self):
        self.env["FAKE_ENGINE_ROOTLESS"] = "1"
        self.assertIs(self.rootless(), True)

    def test_openjail_rootless_one_overrides_detection_without_asking(self):
        self.env["OPENJAIL_ROOTLESS"] = "1"
        self.clear_log()
        self.assertIs(self.rootless(), True)
        self.assertFalse([c for c in self.calls() if "SecurityOptions" in c])

    def test_openjail_rootless_zero_wins_over_a_rootless_engine(self):
        self.env.update(OPENJAIL_ROOTLESS="0", FAKE_ENGINE_ROOTLESS="1")
        self.assertIs(self.rootless(), False)


if __name__ == "__main__":
    unittest.main()
