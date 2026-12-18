"""Credential deny rules ([hardening]): what openjail writes into each agent's own permission configuration, against
the fake engine (tests/cli/fake). Hygiene, not isolation: nothing here claims the agent cannot open the files.

- Claude Code: a managed settings file (Read and Edit denies), generated on the host next to the home and mounted
  read-only at /etc/claude-code/managed-settings.json; only when the image holds Claude Code.
- opencode: `tool.use` policies in a system configuration, /etc/opencode/opencode.json, same way.
- Pi: path_read/path_write rules in the home's pi-permission-system config; a merged copy of the user's own config.
"""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fake_smoke import GOOD_LABELS, IMG  # noqa: E402
from test_gap_high import GapCase, argv_of, values  # noqa: E402

H = "/home/openjail"
CREDS = [f"{H}/.claude/.credentials.json", f"{H}/.claude.json", f"{H}/.claude/backups",
         f"{H}/.local/share/opencode/auth.json", f"{H}/.local/share/opencode/opencode*.db*",
         f"{H}/.config/opencode/service.json", f"{H}/.local/state/opencode/service.json",
         f"{H}/.pi/agent/auth.json", f"{H}/.pi/agent/mcp-auth.json"]
PKG = "@gotgenes/pi-permission-system"
PI_CFG = ".pi/agent/extensions/pi-permission-system/config.json"
CLAUDE_DST = "/etc/claude-code/managed-settings.json"
IMAGE_MANAGED = {"disableRemoteControl": True,
                 "env": {"DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}}
OPENCODE_DST = "/etc/opencode/opencode.json"
DEFAULT = {"permission": {"*": "allow", "bash": {"*": "allow"}}}


def claude_denies(paths):
    return [f"{t}(/{p})" for p in paths for t in ("Read", "Edit")]


def opencode_policies(patterns):
    return [{"action": "tool.use", "resource": f"{a}:{q}", "effect": "deny"} for a in ("read", "edit") for q in patterns]


def with_folders(paths, folders):
    """Patterns of paths for opencode and Pi: a folder also gets `/*`."""
    return [q for p in paths for q in ([p, p + "/*"] if p in folders else [p])]


DEFAULT_PATTERNS = with_folders(CREDS, {f"{H}/.claude/backups"})


class HardCase(GapCase):
    labels = dict(GOOD_LABELS, **{"openjail.pi.packages": PKG})

    def hard(self, text):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text() + "\n[hardening]\n" + text + "\n")

    def set_labels(self, labels):
        self.edit_state(lambda st: st["images"][IMG].update(labels=labels))

    def base(self):
        return self.project_base()

    def start(self, *args):
        r = self.oj(*args, "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.run_argv()

    def mounts_of(self, argv):
        return values(argv, "-v")

    def generated(self, name):
        return json.loads((self.base() / "hardening" / name).read_text())

    def pi_cfg(self):
        return json.loads((self.base() / "home" / PI_CFG).read_text())


class TestDefaults(HardCase):
    def test_claude_managed_settings_are_exact_and_mounted_read_only(self):
        argv = self.start()
        src = self.base() / "hardening" / "claude-managed-settings.json"
        self.assertIn(f"{src}:{CLAUDE_DST}:ro", self.mounts_of(argv))
        self.assertEqual(self.generated("claude-managed-settings.json"),
                         {**IMAGE_MANAGED, "permissions": {"deny": claude_denies(CREDS)}})
        self.assertIn("Read(//home/openjail/.claude.json)", self.generated("claude-managed-settings.json")["permissions"]["deny"])

    def test_the_generated_file_keeps_what_the_image_bakes_into_managed_settings(self):
        """It is mounted over the image's own file (no remote control, no self-update, no non-essential traffic)."""
        import re
        from test_fake_smoke import REPO
        m = re.search(r"printf '(\{.*?\})\\n' \\\n\s*> /etc/claude-code/managed-settings.json", (REPO / "Dockerfile").read_text(), re.S)
        self.assertIsNotNone(m, "the Dockerfile no longer writes managed-settings.json the way this test reads it")
        baked = json.loads(m.group(1).replace("\\n", "\n"))
        self.assertEqual(baked, IMAGE_MANAGED)
        self.start()
        got = self.generated("claude-managed-settings.json")
        self.assertEqual({k: got[k] for k in baked}, baked)

    def test_opencode_policies_are_exact_and_mounted_read_only(self):
        argv = self.start()
        src = self.base() / "hardening" / "opencode.json"
        self.assertIn(f"{src}:{OPENCODE_DST}:ro", self.mounts_of(argv))
        self.assertEqual(self.generated("opencode.json"), {"policies": opencode_policies(DEFAULT_PATTERNS)})

    def test_pi_config_has_the_denies_in_both_directions_after_the_defaults(self):
        self.start()
        deny = {p: "deny" for p in DEFAULT_PATTERNS}
        self.assertEqual(self.pi_cfg(), {"permission": {"*": "allow", "bash": {"*": "allow"},
                                                        "path_read": deny, "path_write": deny}})

    def test_generated_files_are_outside_the_home_and_not_secret_free_of_paths_only(self):
        self.start()
        home = self.base() / "home"
        self.assertFalse(any("managed-settings" in str(p) or p.name == "opencode.json" and "etc" in str(p)
                             for p in home.rglob("*")))
        text = (self.base() / "hardening" / "claude-managed-settings.json").read_text()
        self.assertNotIn("password", text.lower())

    def test_nothing_secret_on_the_command_line(self):
        argv = self.start()
        self.assertNotIn("deny_paths", " ".join(argv))


class TestUserPaths(HardCase):
    def test_deny_paths_reach_every_agent(self):
        self.hard('deny_paths = ["/home/openjail/.ssh", "/mnt/keys/id_ed25519", "/data//x/"]')
        self.start()
        ssh, key, x = f"{H}/.ssh", "/mnt/keys/id_ed25519", "/data/x"
        paths = CREDS + [ssh, key, x]
        self.assertEqual(self.generated("claude-managed-settings.json")["permissions"]["deny"], claude_denies(paths))
        folders = {f"{H}/.claude/backups", ssh, key, x}
        patterns = with_folders(paths, folders)
        self.assertEqual(self.generated("opencode.json")["policies"], opencode_policies(patterns))
        cfg = self.pi_cfg()["permission"]
        self.assertEqual(cfg["path_read"], {p: "deny" for p in patterns})
        self.assertEqual(cfg["path_write"], {p: "deny" for p in patterns})
        self.assertIn(f"{ssh}/*", cfg["path_read"])

    def test_deny_credentials_false_keeps_the_users_own_paths_only(self):
        self.hard('deny_credentials = false\ndeny_paths = ["/mnt/keys"]')
        self.start()
        self.assertEqual(self.generated("claude-managed-settings.json")["permissions"]["deny"],
                         claude_denies(["/mnt/keys"]))
        self.assertEqual(self.generated("opencode.json")["policies"], opencode_policies(["/mnt/keys", "/mnt/keys/*"]))


class TestOff(HardCase):
    def test_deny_credentials_false_writes_nothing_and_mounts_nothing(self):
        self.hard("deny_credentials = false")
        argv = self.start()
        self.assertFalse((self.base() / "hardening").exists())
        self.assertFalse([m for m in self.mounts_of(argv) if "/etc/claude-code" in m or "/etc/opencode" in m])
        self.assertEqual(self.pi_cfg(), DEFAULT)

    def test_status_says_off(self):
        self.hard("deny_credentials = false")
        info = json.loads(self.oj("info", "--json").stdout)["hardening"]
        self.assertFalse(info["enabled"])
        self.assertEqual(info["paths"], [])
        self.assertTrue(all(not v["covered"] and v["detail"].startswith("off") for v in info["harnesses"].values()))
        out = self.oj("doctor").stdout
        self.assertIn("INFO  credential denies (Claude Code): not added: off", out)


class TestImages(HardCase):
    def test_an_image_without_claude_gets_no_managed_file(self):
        self.set_labels({"openjail.pi": "1", "openjail.pi.packages": PKG, "org.opencontainers.image.version": "1"})
        argv = self.start()
        self.assertFalse((self.base() / "hardening" / "claude-managed-settings.json").exists())
        self.assertFalse([m for m in self.mounts_of(argv) if "/etc/claude-code" in m])
        self.assertTrue((self.base() / "hardening" / "opencode.json").is_file())
        info = json.loads(self.oj("info", "--json").stdout)["hardening"]
        self.assertEqual(sorted(info["harnesses"]), ["opencode", "pi"])

    def test_a_pi_only_image_gets_no_opencode_file_and_no_claude_file(self):
        self.set_labels({"openjail.opencode": "0", "openjail.pi": "1", "openjail.pi.packages": PKG})
        argv = self.start("--pi")
        self.assertFalse((self.base() / "hardening").exists())
        self.assertFalse([m for m in self.mounts_of(argv) if "/etc/claude-code" in m or "/etc/opencode" in m])
        self.assertIn("path_read", self.pi_cfg()["permission"])

    def test_an_opencode_only_image_has_one_file(self):
        self.set_labels({"org.opencontainers.image.version": "1"})
        self.start()
        self.assertEqual(sorted(p.name for p in (self.base() / "hardening").iterdir()), ["opencode.json"])
        self.assertFalse((self.base() / "home" / ".pi").exists())

    def test_pi_without_the_permission_extension_is_not_covered(self):
        self.set_labels(dict(GOOD_LABELS))
        self.start()
        self.assertFalse((self.base() / "home" / PI_CFG).exists())
        pi = json.loads(self.oj("info", "--json").stdout)["hardening"]["harnesses"]["pi"]
        self.assertFalse(pi["covered"])
        self.assertIn(PKG, pi["detail"])
        self.assertIn("WARN  credential denies (Pi): not added", self.oj("doctor").stdout)

    def test_a_mount_of_the_users_on_the_same_destination_is_left_alone(self):
        toml = self.jail / "config" / "openjail.toml"
        mine = self.jail / "config" / "mine"
        mine.mkdir()
        toml.write_text(toml.read_text() + f'\n[[mounts]]\nsrc = "{mine}"\ndst = "/etc/opencode"\n')
        argv = self.start()
        self.assertEqual(len([m for m in self.mounts_of(argv) if m.endswith(":/etc/opencode:ro")]), 1)
        self.assertFalse((self.base() / "hardening" / "opencode.json").exists())
        oc = json.loads(self.oj("info", "--json").stdout)["hardening"]["harnesses"]["opencode"]
        self.assertFalse(oc["covered"])
        self.assertIn("/etc/opencode", oc["detail"])


class TestPiUserConfig(HardCase):
    def own(self, text):
        d = self.jail / "pi" / "extensions" / "pi-permission-system"
        d.mkdir(parents=True)
        (d / "config.json").write_text(text)
        return d / "config.json"

    def mounted_cfg(self, argv):
        return [m for m in self.mounts_of(argv) if m.endswith("pi-permission-system/config.json:ro")]

    def test_the_users_config_is_merged_not_mounted(self):
        self.own('{\n // keep\n "permission": {"*": "ask", "path": {"*": "ask", "*.env": "deny"},'
                 ' "path_read": {"~/x": "allow"}, "path_write": "allow", "bash": {"rm *": "deny"}},\n "debugLog": true}\n')
        argv = self.start()
        self.assertEqual(self.mounted_cfg(argv), [])
        deny = {p: "deny" for p in DEFAULT_PATTERNS}
        cfg = self.pi_cfg()
        self.assertEqual(cfg["debugLog"], True)
        self.assertEqual(cfg["permission"]["*"], "ask")
        self.assertEqual(cfg["permission"]["path"], {"*": "ask", "*.env": "deny"})
        self.assertEqual(cfg["permission"]["bash"], {"rm *": "deny"})
        self.assertEqual(cfg["permission"]["path_read"], {"~/x": "allow", **deny})
        self.assertEqual(cfg["permission"]["path_write"], {"*": "allow", **deny})
        self.assertEqual(list(cfg["permission"]["path_read"])[-len(deny):], list(deny), "ours come last")
        pi = json.loads(self.oj("info", "--json").stdout)["hardening"]["harnesses"]["pi"]
        self.assertTrue(pi["covered"])
        self.assertIn("merged copy", pi["detail"])

    def test_the_users_own_allow_of_a_path_is_overridden_by_ours(self):
        self.own(json.dumps({"permission": {"path_read": {f"{H}/.pi/agent/auth.json": "allow"}}}))
        self.start()
        m = self.pi_cfg()["permission"]["path_read"]
        self.assertEqual(m[f"{H}/.pi/agent/auth.json"], "deny")
        self.assertEqual(list(m)[-1], DEFAULT_PATTERNS[-1])

    def test_an_unreadable_config_is_left_mounted_and_doctor_says_so(self):
        self.own("{ not json")
        argv = self.start()
        self.assertEqual(len(self.mounted_cfg(argv)), 1)
        pi = json.loads(self.oj("info", "--json").stdout)["hardening"]["harnesses"]["pi"]
        self.assertFalse(pi["covered"])
        self.assertIn("credential denies not added", pi["detail"])
        self.assertIn(f'"{H}/.pi/agent/auth.json"', pi["detail"])
        self.assertIn("WARN  credential denies (Pi): not added", self.oj("doctor").stdout)

    def test_a_shape_that_cannot_take_the_rules_is_left_mounted(self):
        self.own('{"permission": "allow"}')
        argv = self.start()
        self.assertEqual(len(self.mounted_cfg(argv)), 1)

    def test_off_mounts_the_users_config_untouched(self):
        self.own('{"permission": {"*": "ask"}}')
        self.hard("deny_credentials = false")
        argv = self.start()
        self.assertEqual(len(self.mounted_cfg(argv)), 1)

    def test_changing_the_users_config_changes_the_fingerprint(self):
        f = self.own('{"permission": {"*": "ask"}}')

        def fp():
            r = self.oj("--dry-run", "--pi", "serve")
            self.assertEqual(r.returncode, 0, r.stderr)
            line = next(x for x in r.stdout.splitlines() if x.startswith("docker run"))
            return next(x for x in values(argv_of(line), "--label") if x.startswith("openjail.fp="))
        before = fp()
        f.write_text('{"permission": {"*": "allow"}}')
        self.assertNotEqual(before, fp())


class TestFingerprint(HardCase):
    def fp(self):
        r = self.oj("--dry-run", "serve")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = next(x for x in r.stdout.splitlines() if x.startswith("docker run"))
        return next(x for x in values(argv_of(line), "--label") if x.startswith("openjail.fp="))

    def test_hardening_changes_say_reload(self):
        a = self.fp()
        self.hard('deny_paths = ["/mnt/keys"]')
        b = self.fp()
        self.assertNotEqual(a, b)
        self.assertEqual(self.oj("serve").returncode, 0)
        self.assertEqual(self.oj("serve").returncode, 0)
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text(toml.read_text().replace('"/mnt/keys"', '"/mnt/keys", "/mnt/other"'))
        r = self.oj("serve")
        self.assertIn("openjail reload", r.stderr)


class TestChecks(HardCase):
    def refuse(self, text, expect):
        self.hard(text)
        r = self.oj("info")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn(expect, r.stderr)

    def test_deny_credentials_must_be_a_boolean(self):
        self.refuse('deny_credentials = "yes"', "deny_credentials")

    def test_deny_paths_must_be_a_list_of_strings(self):
        self.refuse('deny_paths = "/a"', "deny_paths")

    def test_a_list_of_numbers_is_refused(self):
        self.refuse("deny_paths = [1]", "deny_paths")

    def test_relative_and_home_relative_paths_are_refused(self):
        self.refuse('deny_paths = ["~/.ssh"]', "absolute path inside the container")

    def test_the_root_is_refused(self):
        self.refuse('deny_paths = ["/"]', "absolute path inside the container")

    def test_dotdot_is_refused(self):
        self.refuse('deny_paths = ["/a/../b"]', "absolute path inside the container")

    def test_hardening_must_be_a_table(self):
        toml = self.jail / "config" / "openjail.toml"
        toml.write_text("hardening = 3\n" + toml.read_text())
        r = self.oj("info")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hardening in openjail.toml: a table", r.stderr)

    def test_an_unknown_key_is_a_warning(self):
        self.hard("deny_credential = true")
        r = self.oj("info")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("unknown key 'hardening.deny_credential'", r.stderr)

    def test_the_table_itself_is_known(self):
        self.hard("deny_credentials = true")
        self.assertNotIn("unknown key", self.oj("info").stderr)


class TestReports(HardCase):
    def test_info_json_hardening_object(self):
        self.hard('deny_paths = ["/mnt/keys"]')
        h = json.loads(self.oj("info", "--json").stdout)["hardening"]
        self.assertEqual(sorted(h), ["deny_credentials", "enabled", "files", "harnesses", "note", "paths"])
        self.assertTrue(h["enabled"] and h["deny_credentials"])
        self.assertEqual(h["paths"], CREDS + ["/mnt/keys"])
        self.assertEqual(sorted(h["harnesses"]), ["claude", "opencode", "pi"])
        self.assertTrue(all(v["covered"] and sorted(v) == ["covered", "detail"] for v in h["harnesses"].values()))
        self.assertEqual(sorted(h["files"]), ["claude", "opencode"])
        self.assertIn("not a boundary", h["note"])

    def test_info_reads_and_writes_nothing(self):
        self.oj("info", "--json")
        self.assertFalse(self.data.exists() and any(self.data.rglob("hardening")))

    def test_info_text_line(self):
        out = self.oj("info").stdout
        self.assertIn("hardening  credential deny rules (a guardrail, not a boundary): opencode yes, Claude Code yes, Pi yes", out)

    def test_doctor_has_a_line_per_agent_in_the_image(self):
        out = self.oj("doctor").stdout
        for name in ("opencode", "Claude Code", "Pi"):
            self.assertIn(f"PASS  credential denies ({name})", out)
        self.assertIn("not a boundary", out)
        self.set_labels({"org.opencontainers.image.version": "1"})
        out = self.oj("doctor").stdout
        self.assertIn("credential denies (opencode)", out)
        self.assertNotIn("credential denies (Claude Code)", out)

    def test_audit_has_one_info_line(self):
        self.assertEqual(self.oj("serve").returncode, 0)
        data = json.loads(self.oj("audit", "--json").stdout)
        lines = [r for r in data["results"] if "credential deny rules" in r["what"]]
        self.assertEqual(len(lines), 1)
        (line,) = lines
        self.assertEqual(line["level"], "INFO")
        self.assertIn("guardrail", line["what"])
        self.assertIn("not a boundary", line["what"])
        self.assertEqual(line["detail"], "opencode: yes; Claude Code: yes; Pi: yes")


class TestHomeSymlinks(HardCase):
    """The rules file of Pi sits in the home, which the agent can write: a link planted there is never written through."""

    def test_a_symlink_at_the_pi_rules_file_is_replaced_not_followed(self):
        self.start("--pi")
        self.assertEqual(self.oj("stop").returncode, 0)
        target = Path(self._tmp.name) / "target.json"
        target.write_text("keep\n")
        cfg = self.base() / "home" / PI_CFG
        cfg.unlink()
        cfg.symlink_to(target)
        self.start("--pi")
        self.assertEqual(target.read_text(), "keep\n")
        self.assertFalse(cfg.is_symlink())
        self.assertIn("path_read", self.pi_cfg()["permission"])

    def test_a_symlinked_folder_above_it_is_refused(self):
        self.start("--pi")
        self.assertEqual(self.oj("stop").returncode, 0)
        target = Path(self._tmp.name) / "target"
        target.mkdir()
        ext = self.base() / "home" / ".pi/agent/extensions"
        import shutil
        shutil.rmtree(ext)
        ext.symlink_to(target)
        r = self.oj("--pi", "serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("symlink", r.stderr)
        self.assertEqual(os.listdir(target), [])

    def test_a_symlinked_hardening_folder_is_refused(self):
        self.start()
        self.assertEqual(self.oj("stop").returncode, 0)
        target = Path(self._tmp.name) / "elsewhere"
        target.mkdir()
        d = self.base() / "hardening"
        import shutil
        shutil.rmtree(d)
        d.symlink_to(target)
        r = self.oj("serve")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("is a symlink", r.stderr)
        self.assertEqual(os.listdir(target), [])


class TestDryRun(HardCase):
    def test_dry_run_prints_the_mounts_and_writes_nothing(self):
        r = self.oj("--dry-run", "--claude", "serve")  # a dry run knows only the agent the command runs
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"/hardening/claude-managed-settings.json:{CLAUDE_DST}:ro", r.stdout)
        self.assertNotIn(OPENCODE_DST, r.stdout)
        r = self.oj("--dry-run", "serve")
        self.assertIn(f"/hardening/opencode.json:{OPENCODE_DST}:ro", r.stdout)
        self.assertFalse(self.data.exists())


if __name__ == "__main__":
    unittest.main()
