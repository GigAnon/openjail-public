"""[network] containers (reaching chosen containers by name), against the fake engine (tests/cli/fake): the lookup of
the named containers before anything starts, the refusals, how the companion joins their networks under Docker
(`network connect`) and Podman (`--network` at creation), the names and the label, stale addresses (`net status`,
a second start), and what `openjail llm` does for it (the server's network under Podman, the summary line,
uninstall). Nothing runs a packet: the rules are checked as text by test_network_rules.py."""
import json
import re
import secrets
import shlex
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_engine import FakeCase  # noqa: E402
from test_fake_smoke import FAKE_DIR  # noqa: E402
from test_gap_high import free_ports, values  # noqa: E402
from test_network import NetCase  # noqa: E402
from test_network_open import LIST, RULES  # noqa: E402

APP = {"IPAddress": "172.20.0.3", "IPPrefixLen": 16, "Gateway": "172.20.0.1"}
BRIDGE = {"IPAddress": "172.17.0.9", "IPPrefixLen": 16, "Gateway": "172.17.0.1"}
LABEL = "openjail.net.targets"


class ContCase(NetCase):
    """NetCase with other containers in the fake's state, named networks, and optionally Podman as the engine."""
    engine = "docker"

    def setUp(self):
        super().setUp()
        self.bindir = Path(self.env["PATH"].split(":")[0])
        if self.engine == "podman":
            (self.bindir / "docker").unlink()
            (self.bindir / "podman").symlink_to(FAKE_DIR / "docker")
            self.env["OPENJAIL_ENGINE"] = "podman"

    # the log of Podman's calls starts with "podman": split on either
    def calls(self):
        if not self.log.exists():
            return []
        return [e.rstrip("\n") for e in re.split(r"^(?=(?:docker|podman) )", self.log.read_text(), flags=re.M) if e.strip()]

    def argvs(self):
        return [shlex.split(c)[1:] for c in self.calls()]

    def add_network(self, name, subnet):
        self.edit_state(lambda st: st.setdefault("networks", {}).update({name: {"labels": {}, "subnet": subnet}}))

    def add_container(self, name, networks=None, running=True, **kw):
        c = {"name": name, "id": secrets.token_hex(32), "image": "example/app:1", "labels": {}, "running": running,
             "ports": {}, "env": [], "mounts": [], "created": "2026-01-01T00:00:00+00:00", **kw}
        if networks is not None:
            c["networks"] = networks
        self.edit_state(lambda st: st.setdefault("containers", []).append(c))

    def set_networks(self, name, networks):
        def edit(st):
            next(c for c in st["containers"] if c["name"] == name)["networks"] = networks
        self.edit_state(edit)

    def companion_run(self):
        return next(a for a in self.runs() if "openjail.role=net" in values(a, "--label"))

    def stderr_of_start(self):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def refused(self, why):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("[network] containers in openjail.toml: ", r.stderr)
        self.assertIn(why, r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertEqual(self.runs(), [])  # nothing was started
        self.assertEqual(self.state_containers(), self.before)
        return r.stderr


class Resolution(ContCase):
    def setUp(self):
        super().setUp()
        self.add_network("appnet", "172.20.0.0/16")
        self.add_container("some-db", {"appnet": APP})
        self.before = self.state_containers()

    def test_the_container_is_looked_up_before_the_companion_starts(self):
        self.table('containers = ["some-db:5432"]')
        self.stderr_of_start()
        steps = [a for a in self.argvs() if a[0] in ("inspect", "run")]
        self.assertEqual(steps[0][:4], ["inspect", "--type", "container", "-f"])
        self.assertEqual(steps[0][-1], "some-db")
        self.assertEqual(steps[1][0], "run")

    def test_one_lookup_per_name_even_with_several_entries(self):
        self.table('containers = ["some-db:5432", "some-db:5433"]')
        self.stderr_of_start()
        self.assertEqual(len([a for a in self.argvs() if a[:2] == ["inspect", "--type"]]), 1)

    def test_the_container_is_never_modified(self):
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        touched = [a for a in self.argvs() if a[0] in ("stop", "kill", "rm", "start", "exec", "network") and "some-db" in a]
        self.assertEqual(touched, [])
        db = next(c for c in self.state_containers() if c["name"] == "some-db")
        self.assertEqual(db["networks"], {"appnet": APP})

    def test_no_containers_key_looks_nothing_up(self):
        self.table("internet = true")
        self.stderr_of_start()
        self.assertEqual([a for a in self.argvs() if a[:2] == ["inspect", "--type"]], [])

    def test_containers_true_looks_nothing_up(self):
        self.table("containers = true")
        self.stderr_of_start()
        self.assertEqual([a for a in self.argvs() if a[:2] == ["inspect", "--type"]], [])
        self.assertEqual([a for a in self.argvs() if a[0] == "network" and a[1] == "connect"], [])

    def test_dry_run_looks_nothing_up_and_says_so_in_the_rules(self):
        self.table('containers = ["some-db:5432"]')
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a for a in self.argvs() if a[0] != "info"], [])
        self.assertIn("# the named containers' addresses are read from the engine at start", r.stdout)
        self.assertNotIn('comment "container some-db"', r.stdout)


class Refusals(ContCase):
    def setUp(self):
        super().setUp()
        self.add_network("appnet", "172.20.0.0/16")
        self.before = self.state_containers()

    def test_a_container_that_does_not_exist(self):
        self.table('containers = ["some-db"]')
        msg = self.refused("some-db: container not found in docker; start it first")
        self.assertIn("the jail was not started", msg)

    def test_reload_refuses_before_it_stops_the_running_jail(self):
        """A name that cannot be reached must not cost the jail that runs: the table is checked first."""
        self.add_container("db")
        self.table('containers = ["db"]')
        self.assertEqual(self.oj("serve").returncode, 0)
        before = sorted(c["name"] for c in self.state_containers())
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('containers = ["db"]', 'containers = ["nope"]'))
        self.clear_log()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nope: container not found in docker", r.stderr)
        self.assertEqual([c for c in self.calls() if c.split()[1] in ("stop", "rm")], [])
        self.assertEqual(sorted(c["name"] for c in self.state_containers()), before)

    def test_a_container_that_exists_under_the_other_engine(self):
        (self.bindir / "podman").symlink_to(FAKE_DIR / "docker")
        other = Path(self.state.parent) / "podman-state.json"
        other.write_text(json.dumps({"containers": [{
            "name": "some-db", "id": "a" * 64, "image": "example/db:1", "labels": {}, "running": True, "ports": {},
            "env": [], "mounts": [], "created": "2026-01-01T00:00:00+00:00"}]}))
        self.env["FAKE_ENGINE_STATE_PODMAN"] = str(other)
        self.table('containers = ["some-db:5432"]')
        msg = self.refused("some-db: it runs under podman, and a jail under docker cannot reach it as a container")
        self.assertIn("host = [PORT]", msg)

    def test_a_container_that_is_not_running(self):
        self.add_container("some-db", {"appnet": APP}, running=False)
        self.before = self.state_containers()
        self.table('containers = ["some-db"]')
        self.refused("some-db: container is not running; start it first")

    def test_a_container_without_an_address(self):
        self.add_container("some-db", {})
        self.before = self.state_containers()
        self.table('containers = ["some-db"]')
        msg = self.refused("some-db: container has no network with an address, so it cannot be reached as a container")
        self.assertNotIn("llm restart", msg)

    def test_the_llm_server_without_a_network_says_how_to_fix_it(self):
        self.add_container("openjail-llm", {})
        self.before = self.state_containers()
        self.table('containers = ["openjail-llm:11435"]')
        self.refused("`openjail llm restart` with this version puts it on a network")

    def test_the_first_bad_name_stops_before_anything_else(self):
        self.add_container("some-db", {"appnet": APP})
        self.before = self.state_containers()
        self.table('containers = ["some-db", "cache"]')
        self.refused("cache: container not found")

    def test_an_image_of_that_name_is_not_a_container(self):
        self.edit_state(lambda st: st["images"].update({"some-db:latest": {"labels": {}}}))
        self.table('containers = ["some-db"]')
        self.refused("some-db: container not found")

    def test_the_other_engine_may_have_it_and_this_one_too(self):
        (self.bindir / "podman").symlink_to(FAKE_DIR / "docker")
        self.env["FAKE_ENGINE_STATE_PODMAN"] = str(self.state.parent / "podman-state.json")
        self.add_container("some-db", {"appnet": APP})
        self.table('containers = ["some-db"]')
        self.stderr_of_start()


class DockerNetworks(ContCase):
    def setUp(self):
        super().setUp()
        for n, sub in (("appnet", "172.20.0.0/16"), ("backend", "172.21.0.0/16")):
            self.add_network(n, sub)

    def connects(self):
        return [a for a in self.argvs() if a[:2] == ["network", "connect"]]

    def test_a_target_on_a_user_network_is_joined_after_the_start_and_before_the_facts(self):
        self.add_container("some-db", {"appnet": APP})
        self.table('containers = ["some-db:5432"]')
        self.stderr_of_start()
        steps = [a for a in self.argvs() if a[0] in ("run", "network", "inspect") and "--type" not in a]
        comp = values(self.companion_run(), "--name")[0]
        self.assertEqual(steps[0][0], "run")
        self.assertEqual(steps[1], ["inspect", "-f", "{{.State.Running}}", comp])  # the connection log's listener is up
        self.assertEqual(steps[2], ["network", "connect", "appnet", comp])
        self.assertEqual(steps[3], ["inspect", "-f", "{{json .NetworkSettings.Networks}}", comp])
        self.assertNotIn("--network", self.companion_run())  # created on the default bridge, as today

    def test_a_target_on_the_default_bridge_needs_no_connect(self):
        self.add_container("some-db", {"bridge": BRIDGE})
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        self.assertEqual(self.connects(), [])
        self.assertIn("some-db:172.17.0.9", values(self.companion_run(), "--add-host"))

    def test_a_target_on_the_bridge_and_another_network_uses_the_bridge(self):
        self.add_container("some-db", {"appnet": APP, "bridge": BRIDGE})
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        self.assertEqual(self.connects(), [])
        self.assertIn("some-db:172.17.0.9", values(self.companion_run(), "--add-host"))

    def test_a_target_on_two_user_networks_uses_the_first_by_name(self):
        self.add_container("some-db", {"backend": dict(APP, IPAddress="172.21.0.4"), "appnet": APP})
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        self.assertEqual([c[2] for c in self.connects()], ["appnet"])
        self.assertIn("some-db:172.20.0.3", values(self.companion_run(), "--add-host"))

    def test_each_distinct_network_is_joined_once(self):
        self.add_container("some-db", {"appnet": APP})
        self.add_container("cache", {"appnet": dict(APP, IPAddress="172.20.0.4")})
        self.add_container("queue", {"backend": dict(APP, IPAddress="172.21.0.7")})
        self.table('containers = ["some-db", "cache:6379", "queue:5672"]')
        self.stderr_of_start()
        self.assertEqual(sorted(c[2] for c in self.connects()), ["appnet", "backend"])

    def test_a_failed_connect_removes_the_companion_and_starts_no_jail(self):
        self.add_container("some-db", {"appnet": APP})
        self.edit_state(lambda st: st.setdefault("fail", []).append(
            {"match": "^docker network connect", "stderr": "Error response from daemon: boom\n", "rc": 1}))
        self.table('containers = ["some-db"]')
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("could not connect", r.stderr)
        self.assertIn("appnet", r.stderr)
        self.assertIn("boom", r.stderr)
        self.assertIn("the jail was not started", r.stderr)
        self.assertEqual(len(self.runs()), 1)  # the companion only
        self.assertEqual([c["name"] for c in self.state_containers()], ["some-db"])
        self.assertEqual([a for a in self.argvs() if "nft" in a], [])

    def test_the_companion_is_a_member_of_the_target_network_in_the_state(self):
        self.add_container("some-db", {"appnet": APP})
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        comp = next(c for c in self.state_containers() if c["labels"].get("openjail.role") == "net")
        self.assertEqual(sorted(comp["networks"]), ["appnet", "bridge"])


class PodmanNetworks(ContCase):
    engine = "podman"

    def setUp(self):
        super().setUp()
        for n, sub in (("appnet", "172.20.0.0/16"), ("backend", "172.21.0.0/16"), ("openjail-llm", "172.22.0.0/16")):
            self.add_network(n, sub)

    def test_the_companion_is_created_on_the_targets_networks_and_not_the_default_one(self):
        self.add_container("some-db", {"appnet": APP})
        self.add_container("queue", {"backend": dict(APP, IPAddress="172.21.0.7")})
        self.add_container("cache", {"appnet": dict(APP, IPAddress="172.20.0.4")})
        self.table('containers = ["some-db:5432", "queue", "cache"]')
        self.stderr_of_start()
        self.assertEqual(values(self.companion_run(), "--network"), ["appnet", "backend"])
        self.assertEqual([a for a in self.argvs() if a[:2] == ["network", "connect"]], [])
        jail = [a for a in self.runs() if "openjail.role=net" not in values(a, "--label")][0]
        self.assertEqual(values(jail, "--network"), [f"container:{values(self.companion_run(), '--name')[0]}"])

    def test_the_first_network_by_name_when_a_target_is_on_several(self):
        self.add_container("some-db", {"openjail-llm": dict(APP, IPAddress="172.22.0.2"), "appnet": APP})
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        self.assertEqual(values(self.companion_run(), "--network"), ["appnet"])
        self.assertIn("some-db:172.20.0.3", values(self.companion_run(), "--add-host"))

    def test_the_llm_server_on_its_own_network(self):
        self.add_container("openjail-llm", {"openjail-llm": dict(APP, IPAddress="172.22.0.2")})
        self.table('containers = ["openjail-llm:11435"]')
        self.stderr_of_start()
        self.assertEqual(values(self.companion_run(), "--network"), ["openjail-llm"])
        self.assertIn("openjail-llm:172.22.0.2", values(self.companion_run(), "--add-host"))

    def test_without_targets_nothing_changes(self):
        toml = self.jail / "config" / "openjail.toml"
        keep = toml.read_text()
        for table in ("internet = true", "containers = true", "containers = false"):
            with self.subTest(table=table):
                toml.write_text(keep)
                self.clear_log()
                self.table(table)
                if self.state_containers():
                    self.oj("stop")
                self.stderr_of_start()
                self.assertEqual(values(self.companion_run(), "--network"), [])
                (alias,) = values(self.companion_run(), "--add-host")  # the host alias only
                # its value depends on the machine the tests run on (a docker0 interface gives its address)
                self.assertTrue(alias.startswith("host.docker.internal:"), alias)
                self.assertEqual(values(self.companion_run(), "--label").count(LABEL), 0)
                self.oj("stop")

    def test_a_container_on_podmans_default_network_cannot_be_reached(self):
        self.add_container("some-db", {})
        self.table('containers = ["some-db"]')
        r = self.oj("serve")
        self.assertEqual(r.returncode, 1)
        self.assertIn("some-db: container has no network with an address", r.stderr)
        self.assertEqual(self.runs(), [])


class NamesAndLabel(ContCase):
    def setUp(self):
        super().setUp()
        self.add_network("appnet", "172.20.0.0/16")
        self.add_container("some-db", {"appnet": APP})
        self.add_container("cache", {"bridge": BRIDGE})

    def test_each_name_goes_into_the_companions_hosts_and_the_label_records_them(self):
        self.table('containers = ["some-db:5432,5433", "cache", "some-db:9000"]')
        self.stderr_of_start()
        run = self.companion_run()
        self.assertEqual(sorted(values(run, "--add-host")),
                         sorted(["host.docker.internal:host-gateway", "some-db:172.20.0.3", "cache:172.17.0.9"]))
        self.assertEqual([x for x in values(run, "--label") if x.startswith(LABEL)],
                         [f"{LABEL}=some-db=172.20.0.3,cache=172.17.0.9"])

    def test_the_jail_gets_neither(self):
        self.table('containers = ["some-db"]')
        self.stderr_of_start()
        jail = next(a for a in self.runs() if "openjail.role=server" in values(a, "--label"))
        self.assertEqual(values(jail, "--add-host"), [])
        self.assertFalse([x for x in values(jail, "--label") if x.startswith(LABEL)])

    def test_no_label_without_targets(self):
        self.table("internet = true")
        self.stderr_of_start()
        self.assertEqual([x for x in values(self.companion_run(), "--label") if x.startswith(LABEL)], [])

    def test_the_label_is_the_companions_only(self):
        self.table('containers = ["cache"]')
        self.stderr_of_start()
        labels = self.by_role()
        self.assertIn(LABEL, labels["net"]["labels"])
        self.assertNotIn(LABEL, labels["server"]["labels"])


class Stale(ContCase):
    def setUp(self):
        super().setUp()
        self.add_network("appnet", "172.20.0.0/16")
        self.add_container("some-db", {"appnet": APP})
        self.table('containers = ["some-db:5432"]')
        self.stderr_of_start()
        self.add_exec(LIST, stdout=RULES)

    def status(self):
        r = self.oj("net", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_status_says_the_rule_is_in_place(self):
        out = self.status()
        self.assertIn("outbound closed except: containers some-db:5432", out)
        self.assertIn("container some-db at 172.20.0.3: reachable rule in place", out)

    def test_status_says_the_address_changed(self):
        self.set_networks("some-db", {"appnet": dict(APP, IPAddress="172.20.0.8")})
        self.assertIn("container some-db now has address 172.20.0.8 (the rule and the name still point at 172.20.0.3): "
                      "`openjail reload`", self.status())

    def test_status_says_the_container_is_stopped(self):
        self.edit_state(lambda st: next(c for c in st["containers"] if c["name"] == "some-db").update(running=False))
        self.assertIn("container some-db is gone or stopped: `openjail reload` once it runs again", self.status())

    def test_status_says_the_container_is_gone(self):
        self.edit_state(lambda st: st.update(containers=[c for c in st["containers"] if c["name"] != "some-db"]))
        self.assertIn("container some-db is gone or stopped", self.status())

    def test_status_follows_the_container_to_another_network(self):
        self.set_networks("some-db", {"appnet": APP, "bridge": BRIDGE})  # still on the address the rule names
        self.assertIn("reachable rule in place", self.status())

    def test_a_second_start_warns_on_stderr_when_something_is_stale(self):
        self.set_networks("some-db", {"appnet": dict(APP, IPAddress="172.20.0.8")})
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("already running", r.stdout)
        self.assertIn("warning: container some-db now has address 172.20.0.8 (the rule and the name still point at "
                      "172.20.0.3): `openjail reload`", r.stderr)
        self.assertNotIn("warning", r.stdout)

    def test_a_second_start_says_nothing_when_nothing_moved(self):
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("warning", r.stderr)
        self.assertNotIn("some-db", r.stderr)

    def test_a_second_start_warns_when_the_container_stopped(self):
        self.edit_state(lambda st: next(c for c in st["containers"] if c["name"] == "some-db").update(running=False))
        r = self.oj("serve")
        self.assertIn("warning: container some-db is gone or stopped: `openjail reload` once it runs again", r.stderr)

    def test_reload_takes_the_new_address(self):
        self.set_networks("some-db", {"appnet": dict(APP, IPAddress="172.20.0.8")})
        self.clear_log()
        r = self.oj("reload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("some-db:172.20.0.8", values(self.companion_run(), "--add-host"))
        self.assertNotIn("warning", r.stderr)

    def test_no_label_no_extra_engine_call(self):
        self.oj("stop")
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('containers = ["some-db:5432"]', "internet = true"))
        self.stderr_of_start()
        self.clear_log()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a for a in self.argvs() if "--type" in a], [])
        self.clear_log()
        self.add_exec(LIST, stdout=RULES)
        self.oj("net", "status")
        self.assertEqual([a for a in self.argvs() if "--type" in a], [])

    def test_no_companion_nothing_is_checked(self):
        self.oj("stop")
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().split("\n[network]")[0] + "\n")
        self.stderr_of_start()
        self.clear_log()
        r = self.oj("serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a for a in self.argvs() if "--type" in a], [])


class InfoAndTemplate(ContCase):
    def info(self):
        return json.loads(self.oj("info", "--json").stdout)["network"]

    def text(self):
        return next(l for l in self.oj("info").stdout.splitlines() if l.startswith("network "))

    def test_json_keeps_the_entries_as_written(self):
        self.table('containers = ["openjail-llm:11435", "some-db:5432,5433", "cache"]')
        self.assertEqual(self.info(), {"filtered": True, "outbound": "filtered", "internet": False, "lan": False,
                                       "host": False,
                                       "containers": ["openjail-llm:11435", "some-db:5432,5433", "cache"],
                                       **self.log_keys()})

    def test_json_true_and_false(self):
        self.table("containers = true")
        self.assertIs(self.info()["containers"], True)
        self.assertEqual(self.info()["outbound"], "filtered")

    def test_text_names_the_containers(self):
        self.table('containers = ["openjail-llm:11435", "cache"]')
        self.assertIn("except: containers openjail-llm:11435, cache; other containers stay closed", self.text())

    def test_text_for_all_containers(self):
        self.table("containers = true")
        t = self.text()
        self.assertIn("except: containers (all)", t)
        self.assertNotIn("other containers stay closed", t)

    def test_a_table_with_only_a_false_stays_closed(self):
        self.table("containers = false")
        self.assertEqual(self.info()["outbound"], "closed")

    def test_the_template_shows_the_key(self):
        r = self.oj("init", str(self.jail.parent / "j2"))
        self.assertEqual(r.returncode, 0, r.stderr)
        text = (self.jail.parent / "j2" / "config" / "openjail.toml").read_text()
        self.assertIn('# containers = ["openjail-llm:11435"]', text)

    def test_audit_r3_names_the_containers(self):
        self.table('containers = ["some-db"]')
        self.add_network("appnet", "172.20.0.0/16")
        self.add_container("some-db", {"appnet": APP})
        self.oj("serve")
        self.add_exec(LIST, stdout=RULES)
        line = next(l for l in self.oj("audit").stdout.splitlines() if "R3" in l)
        self.assertIn("except: containers some-db", line)


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class LlmCase(ContCase):
    """`openjail llm up` against the fake engine, with a real little HTTP server for the gate's /healthz."""
    GATE = {"openjail.llm.gate": "4", "openjail.llm": "1"}

    def setUp(self):
        super().setUp()
        base = Path(self._tmp.name)
        self.models = base / "models"
        self.models.mkdir()
        self.control, self.port = free_ports(2)
        self.srv = HTTPServer(("127.0.0.1", self.control), Health)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        (base / "llmconf").mkdir()
        self.conf = base / "llmconf" / "llm.toml"
        self.write_conf()
        self.env["OPENJAIL_LLM_CONFIG"] = str(self.conf)
        self.edit_state(lambda st: st["images"].update({"example/llm:1": {"labels": self.GATE, "id": "sha256:" + "e" * 64}}))
        self.add_exec(r"list-devices", stdout="Available devices:\n  (none)\n")

    def write_conf(self, extra=""):
        self.conf.write_text(f'[container]\ngpu = "none"\nimage = "example/llm:1"\nmodels_dir = "{self.models}"\n'
                             f'bind = ["127.0.0.1"]\nport = {self.port}\ncontrol_port = {self.control}\n{extra}')

    def up(self, *extra):
        return self.oj(*extra, "llm", "up")

    def llm_run(self):
        return next(a for a in self.runs() if "openjail-llm" in values(a, "--name"))

    def network_calls(self):
        return [a for a in self.argvs() if a[0] == "network"]


class LlmDocker(LlmCase):
    def test_unchanged_and_the_summary_says_how_a_jail_reaches_it(self):
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stderr)
        run = self.llm_run()
        self.assertNotIn("--network", run)
        self.assertEqual(values(run, "-p")[0], f"127.0.0.1:{self.port}:11435")
        self.assertEqual(self.network_calls(), [])
        self.assertIn('by name:   http://openjail-llm:11435/v1  (jails with [network] containers = ["openjail-llm:11435"])',
                      r.stdout)

    def test_the_port_is_the_one_inside_the_container(self):
        self.write_conf(f'\n[instances.a]\nport = {self.port}\n')
        self.conf.write_text(self.conf.read_text().replace(f"port = {self.port}\ncontrol_port", "control_port", 1))
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"http://openjail-llm:{self.port}/v1", r.stdout)
        self.assertIn(f'containers = ["openjail-llm:{self.port}"]', r.stdout)
        self.assertIn("[a]", next(l for l in r.stdout.splitlines() if "by name" in l))

    def test_an_existing_server_is_left_as_it_is(self):
        self.up()
        self.clear_log()
        r = self.up()
        self.assertIn("is already running", r.stdout)
        self.assertEqual([a for a in self.argvs() if a[0] in ("run", "rm", "stop", "network")], [])


class LlmPodman(LlmCase):
    engine = "podman"

    def test_the_network_is_created_and_the_server_joins_it(self):
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.network_calls(), [["network", "exists", "openjail-llm"],
                                                ["network", "create", "--label", "openjail=1", "openjail-llm"]])
        run = self.llm_run()
        self.assertEqual(values(run, "--network"), ["openjail-llm"])
        self.assertEqual(values(run, "-p")[0], f"127.0.0.1:{self.port}:11435")  # published as before
        self.assertIn("openjail-llm", json.loads(self.state.read_text())["networks"])
        self.assertIn("by name:   http://openjail-llm:11435/v1", r.stdout)

    def test_an_existing_network_is_reused(self):
        self.add_network("openjail-llm", "172.22.0.0/16")
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.network_calls(), [["network", "exists", "openjail-llm"]])
        self.assertEqual(values(self.llm_run(), "--network"), ["openjail-llm"])

    def test_a_network_that_cannot_be_created_is_a_warning_and_the_start_goes_on(self):
        self.edit_state(lambda st: st.setdefault("fail", []).append(
            {"match": "network create", "stderr": "Error: netavark: boom\n", "rc": 125}))
        r = self.up()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning: could not create the network openjail-llm (Error: netavark: boom): jails will not be "
                      "able to reach the server by container name", r.stderr)
        run = self.llm_run()
        self.assertEqual(values(run, "--network"), [])
        self.assertEqual(values(run, "-p")[0], f"127.0.0.1:{self.port}:11435")
        self.assertNotIn("by name", r.stdout)

    def test_dry_run_prints_the_commands_and_creates_nothing(self):
        r = self.up("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("podman network exists openjail-llm || podman network create --label openjail=1 openjail-llm",
                      r.stdout.splitlines())
        run = next(l for l in r.stdout.splitlines() if l.startswith("podman run "))
        self.assertIn("--network openjail-llm", run)
        self.assertEqual([a for a in self.argvs() if a[0] != "info"], [])
        self.assertNotIn("networks", json.loads(self.state.read_text()) or {})

    def test_a_running_server_does_not_touch_the_network(self):
        self.up()
        self.clear_log()
        r = self.up()
        self.assertIn("is already running", r.stdout)
        self.assertEqual(self.network_calls(), [])


class Uninstall(ContCase):
    def setUp(self):
        super().setUp()
        self.edit_state(lambda st: st.setdefault("networks", {}).update(
            {"openjail-llm": {"labels": {"openjail": "1"}, "subnet": "172.22.0.0/16"},
             "mine": {"labels": {}, "subnet": "172.23.0.0/16"}}))

    def test_the_network_is_listed_and_removed_with_the_rest(self):
        r = self.oj("--dry-run", "uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("networks (1):\n  openjail-llm", r.stdout)
        self.assertNotIn("mine", r.stdout)
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("removed network openjail-llm", r.stdout)
        self.assertEqual(sorted(json.loads(self.state.read_text())["networks"]), ["mine"])

    def test_nothing_to_say_without_it(self):
        self.edit_state(lambda st: st["networks"].clear())
        r = self.oj("--dry-run", "uninstall")
        self.assertNotIn("networks (", r.stdout)

    def test_a_network_alone_is_something_to_remove(self):
        self.edit_state(lambda st: st.update(images={}))
        r = self.oj("--dry-run", "uninstall")
        self.assertNotIn("nothing to remove", r.stdout)

    def test_both_engines_are_asked(self):
        (self.bindir / "podman").symlink_to(FAKE_DIR / "docker")
        self.env["FAKE_ENGINE_STATE_PODMAN"] = str(self.state.parent / "podman-state.json")
        (self.state.parent / "podman-state.json").write_text(json.dumps(
            {"networks": {"openjail-llm": {"labels": {"openjail": "1"}, "subnet": "172.22.0.0/16"}}}))
        r = self.oj("uninstall", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.count("removed network openjail-llm"), 2)
        self.assertEqual(json.loads((self.state.parent / "podman-state.json").read_text())["networks"], {})


class FakeNetworks(FakeCase):
    """The fake engine's own network commands (what these scenarios rely on)."""

    def setUp(self):
        super().setUp()
        self.write_state({"images": {"x:1": {}}, "containers": [self.container("a", image="x:1"),
                                                                self.container("b", image="x:1", running=False)]})

    def inspect_nets(self, name, prog="docker"):
        return json.loads(self.eng("inspect", "-f", "{{json .NetworkSettings.Networks}}", name, prog=prog).stdout)

    def test_create_exists_ls_inspect_rm(self):
        self.assertEqual(self.eng("network", "create", "--label", "openjail=1", "n1").stdout, "n1\n")
        self.assertEqual(self.eng("network", "create", "n1").returncode, 1)
        self.assertEqual(self.eng("network", "exists", "n1", prog="podman").returncode, 0)
        self.assertEqual(self.eng("network", "exists", "nope", prog="podman").returncode, 1)
        self.assertEqual(self.eng("network", "exists", "n1").returncode, 2)  # docker has no such command
        self.assertEqual(self.eng("network", "ls", "-f", "label=openjail=1", "--format", "{{.Name}}").stdout, "n1\n")
        self.assertIn("bridge\n", self.eng("network", "ls", "--format", "{{.Name}}").stdout)
        self.assertEqual(self.eng("network", "inspect", "n1", "-f", "{{range .IPAM.Config}}{{.Subnet}}{{end}}").stdout,
                         "172.20.0.0/16\n")
        self.assertEqual(self.eng("network", "rm", "n1").stdout, "n1\n")
        self.assertEqual(self.eng("network", "rm", "n1").returncode, 1)

    def test_run_on_named_networks_and_connect(self):
        self.eng("network", "create", "n1")
        self.eng("network", "create", "n2")
        r = self.eng("run", "-d", "--name", "c", "--network", "n1", "--network", "n2", "x:1")
        self.assertEqual(r.returncode, 0, r.stderr)
        nets = self.inspect_nets("c")
        self.assertEqual({k: v["IPAddress"] for k, v in nets.items()}, {"n1": "172.20.0.2", "n2": "172.21.0.2"})
        self.assertEqual(nets["n1"]["IPPrefixLen"], 16)
        self.assertEqual(nets["n1"]["Gateway"], "172.20.0.1")
        self.assertEqual(self.eng("run", "-d", "--name", "d", "--network", "n1", "x:1").returncode, 0)
        self.assertEqual(self.inspect_nets("d")["n1"]["IPAddress"], "172.20.0.3")

    def test_connect_keeps_the_default_bridge_and_adds_the_network(self):
        self.eng("network", "create", "n1")
        self.assertEqual(self.eng("network", "connect", "n1", "a").returncode, 0)
        self.assertEqual(sorted(self.inspect_nets("a")), ["bridge", "n1"])
        self.assertEqual(self.eng("network", "connect", "n1", "a").returncode, 1)  # already there
        self.assertEqual(self.eng("network", "connect", "nope", "a").returncode, 1)
        self.assertEqual(self.eng("network", "rm", "n1").returncode, 1)  # in use

    def test_inspect_type_container_never_finds_an_image(self):
        self.assertEqual(self.eng("inspect", "--type", "container", "x:1").returncode, 1)
        self.assertEqual(self.eng("inspect", "--type", "image", "x:1", "-f", "{{.Id}}").returncode, 0)
        self.assertEqual(self.eng("inspect", "--type", "container", "a", "-f", "{{.State.Running}}").stdout, "true\n")
        self.assertEqual(self.eng("inspect", "--type", "volume", "a").returncode, 2)

    def test_an_unknown_network_is_an_error_and_the_default_is_unchanged(self):
        self.assertEqual(self.eng("run", "-d", "--name", "c", "--network", "nope", "x:1").returncode, 125)
        self.eng("run", "-d", "--name", "c", "x:1")
        self.assertEqual(list(self.inspect_nets("c")), ["bridge"])
        self.assertEqual(self.inspect_nets("c")["bridge"]["Gateway"], "172.17.0.1")

    def test_a_stopped_container_has_no_address_and_the_state_key_sets_the_networks(self):
        st = self.read_state()
        st["containers"][1]["networks"] = {"n1": {"IPAddress": "10.9.0.4"}}
        st["containers"][0]["networks"] = {"n1": {"IPAddress": "10.9.0.5", "IPPrefixLen": 24, "Gateway": "10.9.0.1"}}
        self.write_state(st)
        self.assertEqual(self.inspect_nets("b")["n1"]["IPAddress"], "")
        self.assertEqual(self.inspect_nets("a")["n1"], {"IPAddress": "10.9.0.5", "IPPrefixLen": 24, "Gateway": "10.9.0.1"})


if __name__ == "__main__":
    unittest.main()
