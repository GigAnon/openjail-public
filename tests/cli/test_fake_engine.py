"""Tests of the fake container engine itself (tests/cli/fake/docker), one call at a time."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

FAKE_DIR = Path(__file__).resolve().parent / "fake"
IMG = "openjail/opencode:latest"


class FakeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        self.state = d / "state.json"
        self.log = d / "log"
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "FAKE_ENGINE_STATE": str(self.state),
                    "FAKE_ENGINE_LOG": str(self.log)}

    def tearDown(self):
        self._tmp.cleanup()

    def write_state(self, obj):
        self.state.write_text(json.dumps(obj))

    def read_state(self):
        return json.loads(self.state.read_text())

    def logged(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def eng(self, *args, prog="docker", env=None):
        e = dict(self.env)
        e.update(env or {})
        return subprocess.run([str(FAKE_DIR / prog), *args], capture_output=True, text=True, env=e)

    def container(self, name, running=True, **kw):
        c = {"name": name, "id": (name.encode().hex() * 8)[:64], "image": IMG, "labels": {}, "running": running,
             "ports": {}, "env": [], "mounts": [], "created": "2026-01-01T00:00:00Z"}
        c.update(kw)
        return c

    def image_state(self, labels=None):
        return {"images": {IMG: {"labels": labels or {}, "id": "sha256:" + "a" * 64}}}


class TestVersionInfo(FakeCase):
    def test_version_flag_docker_and_podman(self):
        self.assertEqual(self.eng("--version").stdout, "Docker version 27.0.0, build fake\n")
        self.assertEqual(self.eng("--version", prog="podman").stdout, "podman version 5.0.0\n")

    def test_version_template(self):
        r = self.eng("version", "-f", "{{.Server.Version}}")
        self.assertEqual((r.returncode, r.stdout), (0, "27.0.0\n"))
        self.assertEqual(self.eng("version", "-f", "{{.Client.Version}}", prog="podman").stdout, "5.0.0\n")

    def test_info_security_options_template(self):
        r = self.eng("info", "-f", "{{json .SecurityOptions}}")
        self.assertIsInstance(json.loads(r.stdout), list)

    def test_podman_info_rootless_template(self):
        r = self.eng("info", "-f", "{{.Host.Security.Rootless}}", prog="podman")
        self.assertEqual(r.stdout, "true\n")

    def test_info_json_is_docker_shaped(self):
        self.assertEqual(json.loads(self.eng("info", "--format", "{{json .}}").stdout)["ServerVersion"], "27.0.0")


class TestLogAndState(FakeCase):
    def test_every_call_is_logged_with_program_name(self):
        self.eng("ps", "-q", "--filter", "label=a=b one")
        self.eng("run", "--name", "x", "nosuch:image")  # fails, still logged
        self.eng("version", prog="podman")
        lines = self.logged()
        self.assertEqual(lines[0], "docker ps -q --filter 'label=a=b one'")
        self.assertEqual(lines[1], "docker run --name x nosuch:image")
        self.assertTrue(lines[2].startswith("podman version"))

    def test_missing_state_file_is_empty_state(self):
        r = self.eng("image", "inspect", IMG)
        self.assertEqual(r.returncode, 1)
        self.assertIn("No such image", r.stderr)
        self.assertFalse(self.state.exists())

    def test_state_written_only_when_changed(self):
        self.write_state(self.image_state())
        before = self.state.read_text()
        self.eng("ps", "-a")
        self.eng("image", "ls")
        self.assertEqual(self.state.read_text(), before)
        self.eng("run", "-d", "--name", "w", IMG, "sleep", "1")
        self.assertIn('"name": "w"', self.state.read_text())

    def test_unsupported_subcommand_exits_2(self):
        r = self.eng("swarm", "init")
        self.assertEqual(r.returncode, 2)
        self.assertIn("fake engine: unsupported", r.stderr)

    def test_unsupported_option_exits_2(self):
        r = self.eng("ps", "--no-such-option")
        self.assertEqual(r.returncode, 2)
        self.assertIn("fake engine: unsupported", r.stderr)

    def test_unsupported_template_exits_2(self):
        self.write_state(self.image_state())
        r = self.eng("image", "inspect", "-f", "{{.Config.Labels.x | printf}}", IMG)
        self.assertEqual(r.returncode, 2)
        self.assertIn("fake engine: unsupported template:", r.stderr)


class TestTemplates(FakeCase):
    def setUp(self):
        super().setUp()
        self.write_state({"containers": [self.container("a", labels={"openjail.tool": "pi", "k": "v"}),
                                         self.container("b", running=False)], "images": {IMG: {"labels": {"x": "1"}}}})

    def test_names_image_status_tab_separated(self):
        r = self.eng("ps", "-a", "--format", "{{.Names}}\\t{{.Image}}\\t{{.Status}}")
        self.assertEqual(r.stdout.splitlines()[0], f"a\t{IMG}\tUp")
        self.assertEqual(r.stdout.splitlines()[1], f"b\t{IMG}\tExited (0)")

    def test_label_method(self):
        r = self.eng("ps", "--format", '{{.Names}} {{.Label "openjail.tool"}}')
        self.assertEqual(r.stdout, "a pi\n")

    def test_json_of_row(self):
        row = json.loads(self.eng("ps", "--format", "{{json .}}").stdout)
        self.assertEqual(row["Names"], "a")
        self.assertEqual(row["Labels"]["openjail.tool"], "pi")

    def test_inspect_index_and_bool(self):
        r = self.eng("inspect", "-f", '{{index .Config.Labels "openjail.tool"}}|{{.State.Running}}', "a")
        self.assertEqual(r.stdout, "pi|true\n")

    def test_index_of_missing_label_is_empty(self):
        r = self.eng("inspect", "-f", '{{index .Config.Labels "nope"}}', "a")
        self.assertEqual(r.stdout, "\n")

    def test_range_over_networks_and_ip(self):
        r = self.eng("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "a")
        self.assertRegex(r.stdout.strip(), r"^172\.17\.0\.\d+$")
        self.assertEqual(self.eng("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "b").stdout, "\n")

    def test_image_inspect_labels_json(self):
        r = self.eng("image", "inspect", "-f", "{{json .Config.Labels}}", IMG)
        self.assertEqual(json.loads(r.stdout), {"x": "1"})


class TestPsFilters(FakeCase):
    def setUp(self):
        super().setUp()
        self.write_state({"containers": [self.container("alpha", labels={"p": "1", "t": "pi"}),
                                         self.container("beta", running=False, labels={"p": "2"}),
                                         self.container("alphabet", labels={"p": "1"})]})

    def names(self, *args):
        return self.eng("ps", "-a", "--format", "{{.Names}}", *args).stdout.split()

    def test_running_only_without_a(self):
        self.assertEqual(self.eng("ps", "--format", "{{.Names}}").stdout.split(), ["alpha", "alphabet"])

    def test_label_key_and_key_value(self):
        self.assertEqual(self.names("--filter", "label=t"), ["alpha"])
        self.assertEqual(self.names("--filter", "label=p=2"), ["beta"])

    def test_name_regex_and_status(self):
        self.assertEqual(self.names("--filter", "name=^alpha$"), ["alpha"])
        self.assertEqual(self.names("--filter", "status=exited"), ["beta"])

    def test_quiet_ids_are_short(self):
        out = self.eng("ps", "-q", "--filter", "label=t").stdout.split()
        self.assertEqual(len(out), 1)
        self.assertEqual(len(out[0]), 12)

    def test_unknown_filter_exits_2(self):
        self.assertEqual(self.eng("ps", "-a", "--filter", "id=x").returncode, 2)


class TestRunLifecycle(FakeCase):
    def test_detached_run_prints_id_and_is_running(self):
        self.write_state(self.image_state())
        r = self.eng("run", "-d", "--rm", "--name", "web", "--label", "openjail.tool=pi", "-v", "/h:/c",
                     "-e", "A=1", "-p", "127.0.0.1:8080:80/tcp", IMG, "sleep", "infinity")
        self.assertRegex(r.stdout.strip(), r"^[0-9a-f]{64}$")
        c = self.read_state()["containers"][0]
        self.assertEqual((c["name"], c["running"], c["rm"]), ("web", True, True))
        self.assertEqual(c["labels"], {"openjail.tool": "pi"})
        self.assertEqual(c["env"], ["A=1"])
        self.assertEqual(c["mounts"][0]["Destination"], "/c")
        self.assertEqual(self.eng("port", "web").stdout, "80/tcp -> 127.0.0.1:8080\n")

    def test_duplicate_name_is_rc_125(self):
        self.write_state({**self.image_state(), "containers": [self.container("dup")]})
        r = self.eng("run", "-d", "--name", "dup", IMG)
        self.assertEqual(r.returncode, 125)
        self.assertIn("already in use", r.stderr)

    def test_missing_image_is_rc_125(self):
        r = self.eng("run", "-d", "--pull", "never", "--name", "x", "nosuch/img", "true")
        self.assertEqual(r.returncode, 125)
        self.assertIn("Unable to find image", r.stderr)

    def test_foreground_run_is_recorded_exited_and_rm_drops_it(self):
        self.write_state(self.image_state())
        self.eng("run", "--name", "fg", IMG, "true")
        self.assertEqual(self.read_state()["containers"][0]["running"], False)
        self.eng("run", "--rm", "--name", "fg2", IMG, "true")
        self.assertEqual([c["name"] for c in self.read_state()["containers"]], ["fg"])

    def test_stop_start_and_rm_rules(self):
        self.write_state({**self.image_state(), "containers": [self.container("s", labels={}), self.container("r", rm=True)]})
        self.assertEqual(self.eng("stop", "s").returncode, 0)
        self.assertFalse(self.read_state()["containers"][0]["running"])
        self.assertEqual(self.eng("start", "s").returncode, 0)
        self.assertTrue(self.read_state()["containers"][0]["running"])
        self.assertEqual(self.eng("rm", "s").returncode, 1)  # running: refused
        self.assertEqual(self.eng("rm", "-f", "s").returncode, 0)
        self.assertEqual([c["name"] for c in self.read_state()["containers"]], ["r"])
        self.eng("stop", "r")  # --rm container is removed on stop
        self.assertEqual(self.read_state()["containers"], [])

    def test_missing_container_is_rc_1(self):
        self.assertEqual(self.eng("stop", "ghost").returncode, 1)
        self.assertEqual(self.eng("inspect", "ghost").returncode, 1)


class TestExec(FakeCase):
    def setUp(self):
        super().setUp()
        self.write_state({**self.image_state(), "containers": [self.container("e"), self.container("off", running=False)],
                          "exec": [{"match": "^opencode service status", "stdout": "ok\n", "rc": 0},
                                   {"match": "^false$", "stderr": "nope\n", "rc": 3},
                                   {"match": "service", "stdout": "second\n"}]})

    def test_first_matching_rule_wins(self):
        r = self.eng("exec", "e", "opencode", "service", "status")
        self.assertEqual((r.returncode, r.stdout), (0, "ok\n"))

    def test_rule_stderr_and_rc(self):
        r = self.eng("exec", "-it", "-w", "/x", "e", "false")
        self.assertEqual((r.returncode, r.stderr), (3, "nope\n"))

    def test_default_is_empty_rc_0(self):
        r = self.eng("exec", "-d", "e", "sh", "-c", "echo hi")
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_not_running_and_missing_are_rc_1(self):
        self.assertEqual(self.eng("exec", "off", "true").returncode, 1)
        self.assertEqual(self.eng("exec", "ghost", "true").returncode, 1)


class TestFailRules(FakeCase):
    def test_fail_rule_blocks_call_but_logs_it(self):
        self.write_state({**self.image_state(), "fail": [{"match": r"^docker run .*--name boom", "stderr": "daemon says no\n", "rc": 7}]})
        r = self.eng("run", "-d", "--name", "boom", IMG)
        self.assertEqual((r.returncode, r.stderr), (7, "daemon says no\n"))
        self.assertTrue(self.logged()[-1].startswith("docker run -d --name boom"))
        self.assertEqual(self.read_state().get("containers", []), [])

    def test_default_fail_rc_is_1(self):
        self.write_state({"fail": [{"match": "^docker info"}]})
        self.assertEqual(self.eng("info").returncode, 1)


class TestImagesAndArchives(FakeCase):
    def test_image_ls_filters_format_and_positional(self):
        self.write_state({"images": {IMG: {"labels": {"openjail.claude": "1"}, "id": "sha256:" + "b" * 64},
                                     "other:1": {"labels": {}}}})
        r = self.eng("image", "ls", "--filter", "label=openjail.claude", "--format", "{{.Repository}}:{{.Tag}} {{.ID}}")
        self.assertEqual(r.stdout, f"{IMG} {'b' * 12}\n")
        self.assertEqual(self.eng("image", "ls", "openjail/opencode", "-q").stdout, "b" * 12 + "\n")
        self.assertEqual(self.eng("images", "-q", "--filter", "label=nope").stdout, "")

    def test_tag_rmi_pull(self):
        self.write_state(self.image_state({"k": "v"}))
        self.assertEqual(self.eng("tag", IMG, "new/tag:1").returncode, 0)
        self.assertEqual(self.eng("image", "inspect", "-f", "{{json .Config.Labels}}", "new/tag:1").stdout, '{"k":"v"}\n')
        self.assertEqual(self.eng("rmi", "new/tag:1").returncode, 0)
        self.assertEqual(self.eng("rmi", "new/tag:1").returncode, 1)
        self.assertIn("Status: Image is up to date", self.eng("pull", IMG).stdout)
        self.assertEqual(self.eng("pull", "nosuch:1").returncode, 1)

    def test_save_load_round_trip(self):
        self.write_state(self.image_state({"k": "v"}))
        archive = self.eng("save", IMG).stdout
        other = Path(self._tmp.name) / "other.json"
        self.state.unlink()
        self.assertEqual(self.eng("save", IMG).returncode, 1)  # nothing in an empty state
        other.write_text(archive)
        r = self.eng("load", "-i", str(other))
        self.assertIn(f"Loaded image: {IMG}", r.stdout)
        self.assertEqual(self.read_state()["images"][IMG]["labels"], {"k": "v"})

    def test_load_rejects_non_archive(self):
        bad = Path(self._tmp.name) / "bad.tar"
        bad.write_text("not json")
        self.assertEqual(self.eng("load", "-i", str(bad)).returncode, 1)

    def test_build_logs_and_succeeds(self):
        r = self.eng("build", "-t", "x", "--build-arg", "A=1", ".")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(self.logged()), 1)


class TestMiscCalls(FakeCase):
    def test_logs_tail(self):
        self.write_state({"containers": [self.container("l", logs="a\nb\nc\n")]})
        self.assertEqual(self.eng("logs", "--tail", "2", "l").stdout, "b\nc\n")
        self.assertEqual(self.eng("logs", "ghost").returncode, 1)

    def test_cp_checks_container_side(self):
        self.write_state({"containers": [self.container("c")]})
        self.assertEqual(self.eng("cp", "/tmp/x", "c:/y").returncode, 0)
        self.assertEqual(self.eng("cp", "/tmp/x", "ghost:/y").returncode, 1)

    def test_network_inspect_bridge_gateway(self):
        r = self.eng("network", "inspect", "bridge", "-f", "{{range .IPAM.Config}}{{.Gateway}}{{end}}")
        self.assertEqual(r.stdout, "172.17.0.1\n")
        self.assertEqual(self.eng("network", "inspect", "nope").returncode, 1)

    def test_volume_lifecycle(self):
        self.assertEqual(self.eng("volume", "create", "--label", "openjail=1", "openjail-v").returncode, 0)
        self.assertEqual(self.eng("volume", "ls", "--filter", "label=openjail", "--format", "{{.Name}}").stdout, "openjail-v\n")
        self.assertEqual(self.eng("volume", "inspect", "-f", "{{.Name}}", "openjail-v").stdout, "openjail-v\n")
        self.assertEqual(self.eng("volume", "rm", "openjail-v").returncode, 0)
        self.assertEqual(self.eng("volume", "inspect", "openjail-v").returncode, 1)

    def test_inspect_unknown_object_message(self):
        r = self.eng("inspect", "-f", "{{.Id}}", "nothing")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Error: No such object: nothing", r.stderr)


if __name__ == "__main__":
    unittest.main()
