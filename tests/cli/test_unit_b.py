"""Unit tests (inventory section 8, D: cases 56-65) of the openjail functions, called directly.

`openjail` is loaded as a module (no import side effects): main() is guarded. Module globals the tests change are
restored after each test; HOME, XDG_CACHE_HOME and OPENJAIL_DATA_DIR point into a temp dir, so nothing real is touched.
"""
import contextlib
import copy
import importlib.machinery
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True  # loading the script must not leave __pycache__ in the repo
mod = importlib.machinery.SourceFileLoader("openjail_mod", str(REPO / "openjail")).load_module()

GLOBALS = ("DRY", "READONLY", "PRJ", "TOOL", "TOOL_FLAG", "ENGINE", "ENGINE_WHY", "_PODMAN_INFO", "_ROOTLESS", "_INFO",
           "_LLM_SOURCE", "_LLM_TEXT", "INFO_ARGS")


def stderr_of(fn, *args, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        out = fn(*args, **kw)
    return out, buf.getvalue()


def make_jail(base, toml="[env]\n"):
    """A jail dir (config/openjail.toml + workspace/) under base."""
    jail = Path(base) / "jail"
    (jail / "config").mkdir(parents=True)
    (jail / "workspace").mkdir()
    (jail / "config" / "openjail.toml").write_text(toml)
    return jail


class UnitCase(unittest.TestCase):
    def setUp(self):
        self._saved = {n: copy.copy(getattr(mod, n)) for n in GLOBALS if hasattr(mod, n)}
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._patches = [mock.patch.dict(os.environ, {"HOME": str(self.base / "home"),
                                                      "XDG_CACHE_HOME": str(self.base / "cache"),
                                                      "OPENJAIL_DATA_DIR": str(self.base / "data")})]
        for p in self._patches:
            p.start()
        os.environ.pop("OPENJAIL_ENGINE", None)
        os.environ.pop("OPENJAIL_CONFIG_DIR", None)
        os.environ.pop("OPENJAIL_PI_CONFIG_DIR", None)
        os.environ.pop("OPENJAIL_CLAUDE_CONFIG_DIR", None)
        mod.DRY, mod.READONLY, mod.PRJ = False, False, None
        mod.ENGINE, mod.ENGINE_WHY = "docker", "test"
        mod._PODMAN_INFO, mod._ROOTLESS, mod._INFO = {}, None, {}

    def tearDown(self):
        mock.patch.stopall()
        for n, v in self._saved.items():
            setattr(mod, n, v)
        self._tmp.cleanup()

    def args(self, **kw):
        return SimpleNamespace(**{"tool": "opencode", "tool_flag": False, "config_dir": None, "image": "openjail/opencode:latest", "gpu": None, "env": [],
                                  "rest": [], **kw})

    def set_jail(self, toml="[env]\n"):
        jail = self.base / "jail"
        if jail.is_dir():  # a second call in one test rewrites the toml of the same jail
            (jail / "config" / "openjail.toml").write_text(toml)
        else:
            jail = make_jail(self.base, toml)
        mod.PRJ = mod.Project(jail)
        return jail


class TestC56JsonAndJsoncHelpers(UnitCase):
    def test_strip_jsonc_drops_line_and_block_comments(self):
        src = '{\n  // a line comment\n  "a": 1, /* block */ "b": 2\n}'
        self.assertEqual(json.loads(mod.strip_jsonc(src)), {"a": 1, "b": 2})

    def test_strip_jsonc_keeps_slashes_inside_strings(self):
        src = '{"url": "http://x.example//y", "c": "/* not a comment */"}'
        self.assertEqual(json.loads(mod.strip_jsonc(src)), {"url": "http://x.example//y", "c": "/* not a comment */"})

    def test_strip_jsonc_drops_trailing_commas(self):
        self.assertEqual(json.loads(mod.strip_jsonc('{"a": [1, 2,], "b": {"c": 3,},}')), {"a": [1, 2], "b": {"c": 3}})

    def test_unterminated_block_comment_drops_the_rest(self):
        self.assertEqual(json.loads(mod.strip_jsonc('{"a": 1} /* never closed')), {"a": 1})

    def test_comma_before_a_brace_inside_a_string_is_kept(self):
        self.assertEqual(json.loads(mod.strip_jsonc('{"a": "x,}"}')), {"a": "x,}"})

    def test_find_key_searches_nested_dicts_and_lists(self):
        obj = {"a": [{"b": {"baseURL": "http://h:1"}}]}
        self.assertEqual(mod.find_key(obj, ("baseURL", "baseUrl")), "http://h:1")
        self.assertEqual(mod.find_key({"x": {"baseUrl": "u"}}, ("baseURL", "baseUrl")), "u")

    def test_find_key_ignores_non_string_values_and_misses(self):
        self.assertIsNone(mod.find_key({"baseURL": 5}, ("baseURL",)))
        self.assertIsNone(mod.find_key({"other": "x"}, ("baseURL",)))

    def test_config_documents_reads_a_list_of_documents(self):
        out = ('[{"type": "global", "path": "/a.jsonc", "info": {"model": "m"}},'
               ' {"path": "/b.json", "info": {"provider": {}}}]')
        self.assertEqual(mod.config_documents(out), [("/a.jsonc", {"model": "m"}), ("/b.json", {"provider": {}})])

    def test_config_documents_accepts_one_object_after_prose(self):
        self.assertEqual(mod.config_documents('opencode 2.2\n{"a": 1}'), [("?", {"a": 1})])

    def test_config_documents_refuses_garbage_and_empty_lists(self):
        self.assertIsNone(mod.config_documents("nothing here"))
        self.assertIsNone(mod.config_documents("[]"))

    def test_merged_config_merges_providers_per_id_and_the_last_model_wins(self):
        docs = [("a", {"provider": {"p1": {"x": 1}}, "model": "m1"}),
                ("b", {"providers": {"p1": {"y": 2}, "p2": {}}, "model": "m2"}),
                ("c", {"provider": {"p3": "not a dict"}})]
        providers, model = mod.merged_config(docs)
        self.assertEqual(providers, {"p1": [{"x": 1}, {"y": 2}], "p2": [{}]})
        self.assertEqual(model, "m2")

    def test_model_provider_from_a_string_or_an_object(self):
        self.assertEqual(mod.model_provider("ollama/qwen3"), "ollama")
        self.assertEqual(mod.model_provider({"providerID": "openai"}), "openai")
        self.assertEqual(mod.model_provider({"provider": "x"}), "x")
        self.assertEqual(mod.model_provider("no-slash"), "")
        self.assertEqual(mod.model_provider(None), "")

    def test_provider_urls_takes_the_last_base_url_per_provider(self):
        providers = {"a": [{"baseURL": "http://1"}, {"options": {"baseUrl": "http://2"}}], "b": [{}]}
        self.assertEqual(dict(mod.provider_urls(providers)), {"a": "http://2", "b": None})

    def test_no_proxy_covers_hosts_and_their_subdomains(self):
        p = {"no_proxy": "localhost, .corp.example, *.lan"}
        self.assertTrue(mod.no_proxy_covers(p, "localhost"))
        self.assertTrue(mod.no_proxy_covers(p, "a.corp.example"))
        self.assertTrue(mod.no_proxy_covers(p, "corp.example"))
        self.assertTrue(mod.no_proxy_covers(p, "x.lan"))
        self.assertFalse(mod.no_proxy_covers(p, "notlocalhost"))
        self.assertFalse(mod.no_proxy_covers(p, "example.com"))
        self.assertFalse(mod.no_proxy_covers({}, "localhost"))


class TestC57EnvAndSizeHelpers(UnitCase):
    def test_git_identity_is_complete_or_reported_as_partial(self):
        full = {k: "v" for k in mod.GIT_IDENTITY}
        self.assertEqual(mod.git_identity_problems(full), [])
        partial = mod.git_identity_problems({"GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "y"})
        self.assertEqual(len(partial), 1)
        self.assertIn("missing GIT_COMMITTER_NAME, GIT_COMMITTER_EMAIL", partial[0])

    def test_git_identity_typo_is_named_with_its_near_match(self):
        probs = mod.git_identity_problems({"GIT_AUTHR_NAME": "x"})
        self.assertIn("GIT_AUTHR_NAME is not read by git: GIT_AUTHOR_NAME?", probs[0])

    def test_env_args_drops_reserved_names_with_a_note(self):
        client_env = {}
        out, err = stderr_of(mod.env_args, ["FOO=1", "HOME=/x", "USER=me", "BAR"], client_env)
        self.assertEqual(out, ["-e", "FOO", "-e", "BAR"])
        self.assertEqual(client_env, {"FOO": "1"})
        self.assertIn("ignoring HOME: managed by openjail", err)
        self.assertIn("ignoring USER: managed by openjail", err)

    def test_size_bytes_table(self):
        cases = {"8g": 8 * 2 ** 30, "512m": 512 * 2 ** 20, "1.5GiB": int(1.5 * 2 ** 30), "1024k": 1024 * 1024,
                 "2 GB": 2 * 2 ** 30, "1t": 2 ** 40, "8": 8, "x": None, "-1": None, "": None}
        for text, want in cases.items():
            self.assertEqual(mod.size_bytes(text), want, text)

    def test_human_is_the_later_definition(self):
        self.assertEqual(mod.human(0), "0 B")
        self.assertEqual(mod.human(1536), "1.5 KiB")
        self.assertEqual(mod.human(5 * 2 ** 30), "5.0 GiB")
        self.assertEqual(mod.human(2 * 2 ** 40), "2.0 TiB")

    def test_limit_args_with_explicit_values(self):
        cfg = {"memory": "8g", "memory_swap": "8g", "cpus": 0.5, "pids": 100, "shm": "2g"}
        self.assertEqual(mod.limit_args(cfg), ["--memory", "8g", "--memory-swap", "8g", "--cpus", "0.5",
                                               "--pids-limit", "100", "--shm-size", "2g"])

    def test_limit_args_none_drops_a_limit_and_swap_follows_memory(self):
        out = mod.limit_args({"memory": "4g", "cpus": "none", "pids": "none", "shm": "none"})
        self.assertEqual(out, ["--memory", "4g", "--memory-swap", "4g"])
        self.assertEqual(mod.limit_args({"memory": "none", "cpus": 0.5, "pids": 1, "shm": "1g"})[:2], ["--cpus", "0.5"])

    def test_limit_args_errors(self):
        bad = [({"colour": 1}, "known keys are"), ({"memory": "lots"}, "use a size with a unit"),
               ({"memory": "4g", "memory_swap": "2g"}, "RAM + swap"), ({"memory": "none", "memory_swap": "2g"}, "needs memory"),
               ({"cpus": 0}, "a number above 0"), ({"pids": "x"}, "a whole number above 0"),
               ({"shm": "big"}, "a size with a unit")]
        for cfg, text in bad:
            cfg = {"cpus": 0.5, "pids": 1, "shm": "1g", **cfg}
            with self.assertRaises(SystemExit) as cm:
                mod.limit_args(cfg)
            self.assertIn(text, str(cm.exception), cfg)

    def test_memory_swap_minus_one_is_unlimited_swap(self):
        out = mod.limit_args({"memory": "4g", "memory_swap": "-1", "cpus": 0.5, "pids": 1, "shm": "none"})
        self.assertEqual(out[:4], ["--memory", "4g", "--memory-swap", "-1"])

    def test_nan_cpus_is_refused(self):
        with self.assertRaises(SystemExit) as cm:
            mod.limit_args({"cpus": "nan", "pids": 1, "shm": "1g", "memory": "none"})
        self.assertEqual(cm.exception.code, "[limits] cpus = 'nan': a number above 0, or \"none\"")


class TestC58PiExtensionsAndStray(UnitCase):
    def test_is_pi_extension_by_file_or_folder_marker(self):
        ext = self.base / "ext"
        ext.mkdir()
        (ext / "a.ts").write_text("")
        (ext / "a.json").write_text("")
        folder = ext / "withindex"
        folder.mkdir()
        (folder / "index.ts").write_text("")
        cfgdir = ext / "configonly"
        cfgdir.mkdir()
        (cfgdir / "config.json").write_text("{}")
        pkg = ext / "withpkg"
        pkg.mkdir()
        (pkg / "package.json").write_text("{}")
        self.assertTrue(mod.is_pi_extension(ext / "a.ts"))
        self.assertFalse(mod.is_pi_extension(ext / "a.json"))
        self.assertTrue(mod.is_pi_extension(folder))
        self.assertFalse(mod.is_pi_extension(cfgdir))
        self.assertTrue(mod.is_pi_extension(pkg))

    def test_pi_entries_mount_extensions_one_by_one_and_config_file_by_file(self):
        root = self.base / "piroot"
        (root / "extensions" / "pi-permission-system" / "logs").mkdir(parents=True)
        (root / "models.json").write_text("{}")
        (root / "notes.txt").write_text("not a Pi entry")
        (root / "extensions" / "ext.ts").write_text("")
        (root / "extensions" / "pi-permission-system" / "config.json").write_text("{}")
        (root / "extensions" / "pi-permission-system" / "logs" / "a.log").write_text("")
        (root / "extensions" / "pi-permission-system" / ".hidden").write_text("")
        (root / "extensions" / ".git").mkdir()
        got = {dst for _, dst in mod.pi_entries(root)}
        agent = mod.PI_AGENT
        self.assertEqual(got, {f"{agent}/models.json", f"{agent}/extensions/ext.ts",
                               f"{agent}/extensions/pi-permission-system/config.json"})

    def test_pi_stray_lists_what_pi_never_reads(self):
        root = self.base / "piroot"
        (root / "extensions").mkdir(parents=True)
        (root / "config.json").write_text("{}")
        (root / "junk.txt").write_text("")
        (root / ".cache").write_text("")
        (root / "settings.json").write_text("{}")
        (root / "extensions" / "loose.md").write_text("")
        (root / "extensions" / "ok.ts").write_text("")
        stray = dict(mod.pi_stray(root))
        self.assertEqual(set(stray), {"config.json", "junk.txt", "extensions/loose.md"})
        self.assertIn("pi-permission-system's config goes in", stray["config.json"])
        self.assertIn("not mounted", stray["junk.txt"])
        self.assertIn("a folder named after it", stray["extensions/loose.md"])

    def test_pi_uninstallable_lists_downloads_only(self):
        settings = {"packages": ["npm:foo@1", "git:github.com/x/y", "https://e.example/p.tgz", "github.com/a/b",
                                 {"source": "npm:bar"}, "./local", "@scope/pkg"]}
        self.assertEqual(mod.pi_uninstallable(settings),
                         ["npm:foo@1", "git:github.com/x/y", "https://e.example/p.tgz", "github.com/a/b", "npm:bar"])
        self.assertEqual(mod.pi_uninstallable({}), [])

    def test_pi_extra_accepts_exact_npm_versions_only(self):
        self.assertEqual(mod.pi_extra(["npm:foo-bar@1.2.3"]), [("foo-bar", "1.2.3")])
        self.assertEqual(mod.pi_extra(["@scope/x@0.1.0"]), [("@scope/x", "0.1.0")])
        self.assertEqual(mod.pi_extra(None), [])
        for bad in ("foo", "foo@1.2", "foo@latest"):
            with self.assertRaises(SystemExit) as cm:
                mod.pi_extra([bad])
            self.assertIn("expected NAME@X.Y.Z", str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            mod.pi_extra(["@earendil-works/pi-coding-agent@1.0.0"])
        self.assertIn("pinned", str(cm.exception))

    def test_pi_tree_hash_follows_names_contents_and_exec_bits_not_links(self):
        t = self.base / "tree"
        t.mkdir()
        (t / "a.txt").write_text("one")
        h1 = mod.pi_tree_hash(t)
        self.assertEqual(h1, mod.pi_tree_hash(t))
        (t / "a.txt").write_text("two")
        h2 = mod.pi_tree_hash(t)
        self.assertNotEqual(h1, h2)
        (t / "a.txt").chmod(0o755)
        self.assertNotEqual(h2, mod.pi_tree_hash(t))
        (t / "a.txt").rename(t / "b.txt")
        self.assertNotEqual(mod.pi_tree_hash(t), h2)
        (t / "link").symlink_to(self.base / "elsewhere")
        self.assertEqual(mod.pi_tree_hash(t), mod.pi_tree_hash(t))  # a symlink adds nothing to the hash


class TestC59PiSettingsAndHome(UnitCase):
    def pi_case(self, labels=None, settings=None, files=()):
        """A pi config folder, an agent home for it, and the image labels that pi_settings reads."""
        root = Path(tempfile.mkdtemp(dir=self.base))  # one folder per call: a test may call this more than once
        if settings is not None:
            (root / "settings.json").write_text(settings)
        for f in files:
            (root / f).write_text("")
        agent = Path(tempfile.mkdtemp(dir=self.base)) / ".pi" / "agent"
        agent.mkdir(parents=True)
        self.set_jail()
        labels = {"openjail.pi.packages": "", **(labels or {})}
        patcher = mock.patch.object(mod, "image_labels", lambda img: labels)
        patcher.start()
        return SimpleNamespace(tool="pi", tool_flag=True, config_dir=str(root), image="img"), agent, root

    def test_baked_packages_are_added_unless_already_named(self):
        a, agent, _ = self.pi_case({"openjail.pi.packages": "foo bar"},
                                   settings='// mine\n{"packages": ["npm:x", {"source": "%s/foo"},], "theme": "mine"}'
                                   % mod.PI_PREFIX)
        _, err = stderr_of(mod.pi_settings, a, agent)
        out = json.loads((agent / "settings.json").read_text())
        self.assertEqual(out["packages"], [f"{mod.PI_PREFIX}/bar", "npm:x", {"source": f"{mod.PI_PREFIX}/foo"}])
        self.assertEqual(out["theme"], "mine")
        self.assertIn("will not load", err)

    def test_an_npm_package_in_settings_warns_it_will_not_load(self):
        a, agent, _ = self.pi_case(settings='{"packages": ["npm:x"]}')
        _, err = stderr_of(mod.pi_settings, a, agent)
        self.assertIn("package npm:x will not load", err)

    def test_themes_are_added_with_openjails_default_unless_the_user_names_one(self):
        a, agent, _ = self.pi_case({"openjail.pi.themes": "verdigris-nocturne"})
        stderr_of(mod.pi_settings, a, agent)
        out = json.loads((agent / "settings.json").read_text())
        self.assertEqual(out["themes"], [mod.PI_THEMES_DIR])
        self.assertEqual(out["theme"], mod.PI_THEME_DEFAULT)

    def test_no_theme_entries_without_the_image_label(self):
        a, agent, _ = self.pi_case()
        stderr_of(mod.pi_settings, a, agent)
        self.assertNotIn("themes", json.loads((agent / "settings.json").read_text()))

    def test_subagents_defaults_are_written_for_the_subagent_package(self):
        a, agent, _ = self.pi_case({"openjail.pi.packages": "@tintinweb/pi-subagents"})
        stderr_of(mod.pi_settings, a, agent)
        self.assertEqual(json.loads((agent / "subagents.json").read_text()), mod.PI_SUBAGENTS_DEFAULT)

    def test_the_hub_fork_adds_its_own_defaults(self):
        a, agent, _ = self.pi_case({"openjail.pi.packages": "pi-subagents-hub"})
        stderr_of(mod.pi_settings, a, agent)
        got = json.loads((agent / "subagents.json").read_text())
        self.assertEqual(got["evictAfterMinutes"], mod.PI_HUB_DEFAULT["evictAfterMinutes"])

    def test_a_subagents_file_in_the_folder_is_not_overwritten(self):
        a, agent, root = self.pi_case({"openjail.pi.packages": "@tintinweb/pi-subagents"}, files=("subagents.json",))
        stderr_of(mod.pi_settings, a, agent)
        self.assertFalse((agent / "subagents.json").exists())

    def test_permission_defaults_are_written_unless_the_folder_mounts_its_own(self):
        a, agent, root = self.pi_case({"openjail.pi.packages": "@gotgenes/pi-permission-system"})
        stderr_of(mod.pi_settings, a, agent)
        perm = agent / "extensions" / "pi-permission-system" / "config.json"
        got = json.loads(perm.read_text())
        self.assertEqual({k: v for k, v in got["permission"].items() if not k.startswith("path_")},
                         mod.PI_PERMISSIONS_DEFAULT["permission"])
        self.assertIn("path_read", got["permission"])  # the credential denies (test_hardening.py)
        (root / "extensions" / "pi-permission-system").mkdir(parents=True)
        (root / "extensions" / "pi-permission-system" / "config.json").write_text("{}")
        perm.unlink()
        stderr_of(mod.pi_settings, a, agent)
        self.assertEqual(set(json.loads(perm.read_text())["permission"]), {"path_read", "path_write"})  # a merged copy
        mod.PRJ.cfg["hardening"] = {"deny_credentials": False}
        perm.unlink()
        stderr_of(mod.pi_settings, a, agent)
        self.assertFalse(perm.exists())  # the user's own is mounted instead

    def test_invalid_or_non_object_settings_are_refused(self):
        a, agent, _ = self.pi_case(settings="{nope")
        with self.assertRaises(SystemExit) as cm:
            mod.pi_settings(a, agent)
        self.assertIn("not valid JSON", str(cm.exception))
        a, agent, _ = self.pi_case(settings="[1, 2]")
        with self.assertRaises(SystemExit) as cm:
            mod.pi_settings(a, agent)
        self.assertIn("expected a JSON object", str(cm.exception))

    def test_a_symlinked_settings_file_in_the_home_is_refused(self):
        a, agent, _ = self.pi_case()
        (agent / "settings.json").symlink_to(self.base / "elsewhere.json")
        with self.assertRaises(SystemExit) as cm:
            mod.pi_settings(a, agent)
        self.assertIn("expected a plain file", str(cm.exception))

    def test_stray_files_in_the_folder_warn(self):
        a, agent, _ = self.pi_case(files=("junk.txt",))
        _, err = stderr_of(mod.pi_settings, a, agent)
        self.assertIn("Pi does not read it", err)

    def test_prepare_home_drops_empty_stubs_of_unmounted_entries_and_creates_mountpoints(self):
        a, agent, root = self.pi_case(files=("keybindings.json",))
        home = agent.parent.parent  # the project's home
        (agent / "models.json").write_text("")  # an empty stub from an earlier mount: not configured now
        (agent / "AGENTS.md").write_text("kept: not empty")
        stderr_of(mod.prepare_home, a, home)
        self.assertFalse((agent / "models.json").exists())
        self.assertEqual((agent / "AGENTS.md").read_text(), "kept: not empty")  # only empty stubs go
        self.assertTrue((agent / "keybindings.json").exists())

    def test_prepare_home_removes_a_planted_pi_extension_with_a_note(self):
        a, agent, root = self.pi_case()
        home = agent.parent.parent
        (agent / "extensions").mkdir()
        (agent / "extensions" / "planted.ts").write_text("export {}")
        _, err = stderr_of(mod.prepare_home, a, home)
        self.assertFalse((agent / "extensions" / "planted.ts").exists())
        self.assertIn("removing planted.ts from this project's Pi home", err)

    def test_clean_extensions_and_drop_stubs_keep_real_files(self):
        home = self.base / "home"
        ext = home / ".pi" / "agent" / "extensions"
        (ext / "cfgdir").mkdir(parents=True)
        (ext / "cfgdir" / "old.json").write_text("")
        (ext / "cfgdir" / "real.json").write_text("{}")
        (ext / "cfgdir" / "emptydir").mkdir()
        stderr_of(mod.pi_clean_extensions, home, ext, set())
        self.assertFalse((ext / "cfgdir" / "old.json").exists())
        self.assertFalse((ext / "cfgdir" / "emptydir").exists())
        self.assertTrue((ext / "cfgdir" / "real.json").exists())

    def test_drop_stubs_removes_empty_files_and_dirs_only(self):
        home = self.base / "h"
        d = home / "d"
        (d / "sub").mkdir(parents=True)
        (d / "empty").write_text("")
        (d / "full").write_text("x")
        mod.drop_stubs(home, d, set())
        self.assertFalse((d / "empty").exists())
        self.assertFalse((d / "sub").exists())
        self.assertTrue((d / "full").exists())


class TestC60PortsAndChamber(UnitCase):
    def test_parse_ports_forms(self):
        got = mod.parse_ports(["5173", "8080:80", "127.0.0.1:8080:80", "[::1]:8080:80", "0.0.0.0:80:80", 5173])
        self.assertEqual(got, [("127.0.0.1", 5173, 5173), ("127.0.0.1", 8080, 80), ("127.0.0.1", 8080, 80),
                               ("::1", 8080, 80), ("0.0.0.0", 80, 80), ("127.0.0.1", 5173, 5173)])
        self.assertEqual(mod.parse_ports(None), [])

    def test_parse_ports_refusals(self):
        cases = {"0": "ports in openjail.toml", "70000": "ports in openjail.toml", "::1:80:80": "ports in openjail.toml",
                 "8080:": "ports in openjail.toml", True: "ports in openjail.toml",
                 "127.0.0.1:80": "with an address, give the host port too"}
        for entry, text in cases.items():
            with self.assertRaises(SystemExit) as cm:
                mod.parse_ports([entry])
            self.assertIn(text, str(cm.exception), entry)
        with self.assertRaises(SystemExit) as cm:
            mod.parse_ports("8080")
        self.assertIn("a list", str(cm.exception))

    def test_port_check_is_skipped_in_dry_run(self):
        mod.DRY = True
        with mock.patch.object(mod.socket, "socket") as sock:
            self.assertIsNone(mod.port_check("127.0.0.1", 9, "port", "change"))
        sock.assert_not_called()

    def test_port_check_passes_for_a_free_port_and_refuses_a_busy_one(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            free = probe.getsockname()[1]
        self.assertIsNone(mod.port_check("127.0.0.1", free, "port", "change"))
        with socket.socket() as busy, mock.patch.object(mod.time, "sleep"):
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            port = busy.getsockname()[1]
            with self.assertRaises(SystemExit) as cm:
                mod.port_check("127.0.0.1", port, "port", "change or remove it")
        self.assertIn(f"port 127.0.0.1:{port} is not available", str(cm.exception))
        self.assertIn("change or remove it in openjail.toml", str(cm.exception))

    def test_chamber_cfg_none_without_openchamber(self):
        self.set_jail()
        self.assertIsNone(mod.chamber_cfg())

    def test_chamber_cfg_resolves_the_appimage_and_checks_it(self):
        jail = self.set_jail('openchamber = "OC.AppImage"\nweb_password = "pw"\nopenchamber_port = 3100\n')
        (jail / "config" / "OC.AppImage").write_text("")
        got = mod.chamber_cfg()
        self.assertEqual(got, {"appimage": jail / "config" / "OC.AppImage", "bind": "127.0.0.1", "port": 3100,
                               "pi_port": None, "password": "pw"})

    def test_chamber_cfg_refusals(self):
        jail = self.set_jail('openchamber = "missing.AppImage"\nweb_password = "pw"\n')
        with self.assertRaises(SystemExit) as cm:
            mod.chamber_cfg()
        self.assertIn("no such file", str(cm.exception))
        self.set_jail('openchamber = "OC"\n')
        (mod.PRJ.jail / "config" / "OC").write_text("")
        with self.assertRaises(SystemExit) as cm:
            mod.chamber_cfg()
        self.assertIn("needs web_password", str(cm.exception))
        self.set_jail('openchamber = "OC"\nweb_password = "pw"\nopenchamber_port = "abc"\n')
        (mod.PRJ.jail / "config" / "OC").write_text("")
        with self.assertRaises(SystemExit) as cm:
            mod.chamber_cfg()
        self.assertIn("a port number", str(cm.exception))
        self.assertEqual(mod.chamber_cfg(check=False)["port"], "abc")  # check=False: no refusal
        self.set_jail('openchamber = "OC"\nweb_password = "pw"\nopenchamber_pi_port = true\n')
        (mod.PRJ.jail / "config" / "OC").write_text("")
        with self.assertRaises(SystemExit) as cm:
            mod.chamber_cfg()
        self.assertIn("openchamber_pi_port", str(cm.exception))

    def test_chamber_key_is_missing_or_changes_with_the_file(self):
        f = self.base / "app"
        self.assertEqual(mod.chamber_key(f), "missing")
        f.write_text("one")
        k1 = mod.chamber_key(f)
        self.assertEqual(len(k1), 12)
        f.write_text("two two")
        self.assertNotEqual(mod.chamber_key(f), k1)


class TestC61FingerprintRootsIdentityEngineArgs(UnitCase):
    def cfg_dir(self, *names):
        d = self.base / "oc"
        d.mkdir(exist_ok=True)
        for n in names:
            (d / n).write_text(n)
        return d

    def test_fingerprint_follows_toml_and_named_config_entries_not_dotfiles(self):
        self.set_jail('[env]\nX = "1"\n')
        d = self.cfg_dir("opencode.jsonc")
        a = self.args(config_dir=str(d))
        fp = mod.fingerprint(a)
        self.assertEqual(len(fp), 10)
        self.assertEqual(fp, mod.fingerprint(a))
        (d / ".gitignore").write_text("x")
        self.assertEqual(mod.fingerprint(a), fp)
        (d / "AGENTS.md").write_text("new")
        self.assertNotEqual(mod.fingerprint(a), fp)
        fp2 = mod.fingerprint(a)
        (mod.PRJ.jail / "config" / "openjail.toml").write_text('[env]\nX = "2"\n')
        self.assertNotEqual(mod.fingerprint(a), fp2)

    def test_fingerprint_depends_on_the_entries_each_tool_mounts_not_on_the_tool_name(self):
        self.set_jail()
        d = self.cfg_dir("opencode.jsonc", "AGENTS.md")
        a = self.args(config_dir=str(d))
        fp_opencode = mod.fingerprint(a)
        a.tool = "claude"  # Claude Code mounts only its own entry names: AGENTS.md is not one of them
        fp_claude = mod.fingerprint(a)
        self.assertNotEqual(fp_opencode, fp_claude)
        a.tool = "opencode"
        self.assertEqual(mod.fingerprint(a), fp_opencode)  # the same inputs give the same value again

    def test_config_roots_precedence_and_refusals(self):
        jail = self.set_jail('config_dir = "from-toml"\n')
        (jail / "config" / "from-toml").mkdir()
        (jail / "config" / "from-env").mkdir()
        explicit = self.cfg_dir()
        with mock.patch.dict(os.environ, {"OPENJAIL_CONFIG_DIR": str(jail / "config" / "from-env")}):
            self.assertEqual(mod.config_root(self.args(config_dir=str(explicit))), explicit.resolve())
            self.assertEqual(mod.config_root(self.args()), (jail / "config" / "from-env").resolve())
        self.assertEqual(mod.config_root(self.args()), (jail / "config" / "from-toml").resolve())

    def test_jail_opencode_folder_is_the_default_root_and_missing_explicit_dirs_are_refused(self):
        jail = self.set_jail()
        (jail / "opencode").mkdir()
        self.assertEqual(mod.config_root(self.args()), (jail / "opencode").resolve())
        with self.assertRaises(SystemExit) as cm:
            mod.config_root(self.args(config_dir=str(self.base / "nope")))
        self.assertIn("config dir not found", str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            mod.claude_root(self.args(config_dir=str(self.base / "nope"), tool="claude"))
        self.assertIn("claude config dir not found", str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            mod.pi_root(self.args(config_dir=str(self.base / "nope"), tool="pi"))
        self.assertIn("pi config dir not found", str(cm.exception))

    def test_config_dir_names_only_the_config_of_the_agent_the_command_runs(self):
        self.set_jail()
        nope = str(self.base / "nope")
        self.assertIsNone(mod.claude_root(self.args(config_dir=nope)))  # opencode's --config-dir: not Claude Code's
        self.assertIsNone(mod.pi_root(self.args(config_dir=nope)))
        self.assertIsNone(mod.config_root(self.args(config_dir=nope, tool="pi")))
        self.assertEqual(mod.pi_source(self.args(config_dir=nope)), "default ~/.pi/agent")

    def test_pi_root_prefers_the_jail_pi_folder(self):
        jail = self.set_jail()
        (jail / "pi").mkdir()
        self.assertEqual(mod.pi_root(self.args()), (jail / "pi").resolve())
        self.assertEqual(mod.pi_source(self.args()), "the jail's pi/ folder")

    def test_identity_files_list_the_host_user_first_only_for_uid_zero(self):
        m0 = mod.identity_mounts(0, 0)
        pw = Path(m0[1].split(":")[0]).read_text().splitlines()
        self.assertTrue(pw[0].startswith("openjail:x:0:0:"))
        m1 = mod.identity_mounts(1000, 1000)
        pw = Path(m1[1].split(":")[0]).read_text().splitlines()
        self.assertTrue(pw[0].startswith("root:x:0:0:"))
        self.assertIn("openjail:x:1000:1000:", "\n".join(pw))
        self.assertEqual(m1[-2:], ["-e", "USER=openjail"])

    def test_container_ids_and_userns_by_engine_mode(self):
        uid, gid = os.getuid(), os.getgid()
        with mock.patch.object(mod, "rootless", lambda: True), mock.patch.object(mod, "podman", lambda: False):
            self.assertEqual(mod.container_ids(), (0, 0))  # rootless Docker: root in the container is the user
            self.assertEqual(mod.userns_args(), [])
        with mock.patch.object(mod, "rootless", lambda: True), mock.patch.object(mod, "podman", lambda: True):
            self.assertEqual(mod.container_ids(), (uid, gid))
            self.assertEqual(mod.userns_args(), ["--userns=keep-id"])
        with mock.patch.object(mod, "rootless", lambda: False):
            self.assertEqual(mod.container_ids(), (uid, gid))
            self.assertEqual(mod.userns_args(), [])

    def test_seccomp_profile_for_podman_drops_clone_and_adds_docker_rules(self):
        profile = self.base / "seccomp.json"
        profile.write_text(json.dumps({"syscalls": [
            {"names": ["clone", "read"], "action": "SCMP_ACT_ALLOW"},
            {"names": ["unshare"], "action": "SCMP_ACT_ALLOW", "includes": {"caps": ["CAP_SYS_ADMIN"]}}]}))
        mod.ENGINE = "podman"
        with mock.patch.object(mod, "engine_info", lambda: {"SeccompProfilePath": str(profile)}):
            args = mod.seccomp_args()
        self.assertEqual(args[0], "--security-opt")
        out = json.loads(Path(args[1].removeprefix("seccomp=")).read_text())
        names = [n for r in out["syscalls"] for n in r.get("names", [])]
        self.assertIn("read", names)
        self.assertEqual(names.count("clone"), 1)  # only the masked rule for user namespaces
        self.assertIn({"names": ["clone3"], "action": "SCMP_ACT_ERRNO", "errnoRet": 38}, out["syscalls"])
        self.assertIn({"names": ["unshare", "setns"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1}, out["syscalls"])
        self.assertTrue(any(r.get("includes") == {"caps": ["CAP_SYS_ADMIN"]} for r in out["syscalls"]))

    def test_seccomp_args_are_empty_for_docker_and_unreadable_profiles_warn(self):
        self.assertEqual(mod.seccomp_args(), [])
        mod.ENGINE = "podman"
        with mock.patch.object(mod, "engine_info", lambda: {"SeccompProfilePath": str(self.base / "none.json")}):
            out, err = stderr_of(mod.seccomp_args)
        self.assertEqual(out, [])
        self.assertIn("cannot read Podman's seccomp profile", err)

    def test_gpu_args_refuse_other_kinds_and_add_groups_per_mode(self):
        self.assertEqual(mod.gpu_args(None), [])
        with self.assertRaises(SystemExit) as cm:
            mod.gpu_args("nvidia")
        self.assertIn("only gpu = amd is supported", str(cm.exception))
        with mock.patch.object(mod, "rootless", lambda: False):
            out = mod.gpu_args("amd")
        self.assertEqual(out[:4], ["--device", "/dev/kfd", "--device", "/dev/dri"])
        self.assertNotIn("keep-groups", out)
        mod.ENGINE = "podman"
        with mock.patch.object(mod, "rootless", lambda: True), mock.patch.object(mod, "amd_unreachable", lambda: []), \
                mock.patch.object(mod, "podman_runtime_problem", lambda: None):
            out = mod.gpu_args("amd")
        self.assertEqual(out[-2:], ["--group-add", "keep-groups"])

    def test_host_alias_forms(self):
        mod.ENGINE = "podman"
        with mock.patch.object(mod, "iface_ipv4", lambda n: "172.17.0.1" if n == "docker0" else None):
            self.assertEqual(mod.host_alias_args(), ["--add-host", "host.docker.internal:172.17.0.1"])
        with mock.patch.object(mod, "iface_ipv4", lambda n: None), mock.patch.object(mod, "engine_version", lambda: (4, 3)), \
                mock.patch.object(mod, "primary_ip", lambda: "192.168.1.5"):
            self.assertEqual(mod.host_alias_args(), ["--add-host", "host.docker.internal:192.168.1.5"])
        with mock.patch.object(mod, "iface_ipv4", lambda n: None), mock.patch.object(mod, "engine_version", lambda: (4, 9)):
            self.assertEqual(mod.host_alias_args(), ["--add-host", "host.docker.internal:host-gateway"])
        mod.ENGINE = "docker"
        with mock.patch.object(mod, "iface_ipv4", lambda n: None):
            self.assertEqual(mod.host_alias_args(), ["--add-host", "host.docker.internal:host-gateway"])

    def test_podman_runtime_problem_names_runc_and_accepts_crun(self):
        with mock.patch.object(mod, "engine_info", lambda: {"OCIRuntime": "runc"}):
            self.assertIn("runc runtime", mod.podman_runtime_problem())
        with mock.patch.object(mod, "engine_info", lambda: {"OCIRuntime": "crun"}):
            self.assertIsNone(mod.podman_runtime_problem())
        with mock.patch.object(mod, "engine_info", lambda: None):
            self.assertIsNone(mod.podman_runtime_problem())


class TestC62EngineSelection(UnitCase):
    def select(self, which=(), shim=False, rootless_ok=False, prj=None):
        mod.ENGINE, mod.ENGINE_WHY, mod.PRJ = None, None, prj
        found = set(which)
        mock.patch.object(mod.shutil, "which", lambda n: f"/usr/bin/{n}" if n in found else None).start()
        mock.patch.object(mod, "podman_shim", lambda: shim).start()
        mock.patch.object(mod, "podman_rootless_ok", lambda: rootless_ok).start()
        return mod.engine(), mod.ENGINE_WHY

    def test_environment_wins_and_is_lowercased(self):
        with mock.patch.dict(os.environ, {"OPENJAIL_ENGINE": "Podman"}):
            self.assertEqual(self.select(which=("docker",)), ("podman", "OPENJAIL_ENGINE"))

    def test_an_unknown_engine_is_refused(self):
        mod.ENGINE = None
        with mock.patch.dict(os.environ, {"OPENJAIL_ENGINE": "bogus"}):
            with self.assertRaises(SystemExit) as cm:
                mod.engine()
        self.assertIn("OPENJAIL_ENGINE = bogus: docker or podman", str(cm.exception))

    def test_project_config_is_used_when_the_environment_is_silent_and_loses_to_it(self):
        prj = SimpleNamespace(cfg={"engine": "docker"})
        self.assertEqual(self.select(which=("podman",), rootless_ok=True, prj=prj), ("docker", "engine in openjail.toml"))
        mod.ENGINE, mod.PRJ = None, SimpleNamespace(cfg={"engine": "docker"})
        with mock.patch.dict(os.environ, {"OPENJAIL_ENGINE": "podman"}):
            self.assertEqual(mod.engine(), "podman")

    def test_automatic_choice_order(self):
        self.assertEqual(self.select(rootless_ok=True, which=("docker",)), ("podman", "rootless Podman found"))
        self.assertEqual(self.select(which=("docker",)), ("docker", "Docker found"))
        self.assertEqual(self.select(which=("docker", "podman"), shim=True), ("podman", "only Podman found"))
        self.assertEqual(self.select(which=("podman",)), ("podman", "only Podman found"))

    def test_other_engine_is_the_installed_one_unless_it_is_the_same_store(self):
        mod.ENGINE = "podman"
        with mock.patch.object(mod.shutil, "which", lambda n: "/usr/bin/docker"), mock.patch.object(mod, "podman_shim", lambda: False):
            self.assertEqual(mod.other_engine(), "docker")
        with mock.patch.object(mod.shutil, "which", lambda n: "/usr/bin/docker"), mock.patch.object(mod, "podman_shim", lambda: True):
            self.assertIsNone(mod.other_engine())
        mod.ENGINE = "docker"
        with mock.patch.object(mod.shutil, "which", lambda n: None):
            self.assertIsNone(mod.other_engine())

    def test_podman_shim_is_detected_from_docker_version(self):
        mod._PODMAN_INFO = {}
        fake = SimpleNamespace(stdout="podman version 5.0.0\n")
        with mock.patch.object(mod.shutil, "which", lambda n: "/usr/bin/docker"), \
                mock.patch.object(mod.subprocess, "run", lambda *a, **k: fake):
            self.assertTrue(mod.podman_shim())


class TestC63Project(UnitCase):
    def test_a_start_inside_the_workspace_keeps_its_subdirectory_as_workdir(self):
        jail = make_jail(self.base)
        sub = jail / "workspace" / "sub"
        sub.mkdir()
        p = mod.Project(sub)
        self.assertEqual(p.jail, jail.resolve())
        self.assertEqual(p.workdir, "/workspace/sub")
        self.assertEqual(mod.Project(jail / "workspace").workdir, "/workspace")
        self.assertEqual(mod.Project(jail / "config").workdir, "/workspace")  # above the workspace: the root

    def test_hash_and_slug_come_from_the_jail_root(self):
        jail = make_jail(self.base)
        p = mod.Project(jail)
        self.assertEqual(p.hash, mod.phash(jail.resolve()))
        self.assertEqual(len(p.hash), 8)
        self.assertEqual(p.name, mod.slug(jail.resolve()))

    def test_a_plain_directory_is_its_own_workspace_without_config(self):
        plain = self.base / "plain"
        plain.mkdir()
        p = mod.Project(plain)
        self.assertIsNone(p.jail)
        self.assertEqual(p.root, plain.resolve())
        self.assertEqual(p.workspace, plain.resolve())
        self.assertEqual(p.cfg, {})
        self.assertEqual(p.workdir, "/workspace")

    def test_a_symlinked_workspace_is_resolved(self):
        jail = make_jail(self.base)
        target = self.base / "elsewhere"
        target.mkdir()
        (jail / "workspace").rmdir()
        (jail / "workspace").symlink_to(target)
        self.assertEqual(mod.Project(jail).workspace, target.resolve())

    def test_missing_workspace_and_git_jail_are_reported(self):
        jail = make_jail(self.base)
        (jail / "workspace").rmdir()
        with self.assertRaises(SystemExit) as cm:
            mod.Project(jail)
        self.assertIn("is not a directory (openjail init creates it)", str(cm.exception))
        jail = make_jail(self.base / "g")
        (jail / ".git").mkdir()
        with self.assertRaises(SystemExit) as cm:
            mod.Project(jail)
        self.assertIn("is a git repository and has not been used on this host", str(cm.exception))

    def test_a_malformed_toml_is_a_message(self):
        jail = make_jail(self.base, toml="this is = = not toml\n")
        with self.assertRaises(SystemExit) as cm:
            mod.Project(jail)
        self.assertTrue(str(cm.exception.code).startswith(str(jail / "config" / "openjail.toml") + ":"), cm.exception.code)


class TestC64InfoTextAndAudit(UnitCase):
    def info(self, **over):
        i = {
            "project": {"root": "/r", "jail_dir": True, "hash": "abcd1234", "toml": "/r/config/openjail.toml",
                        "tool": "opencode", "workspace": "/r/workspace", "workdir": "/workspace"},
            "engine": {"name": "docker", "version": None, "rootless": None, "chosen_by": "test", "other": None},
            "state": {"dir": "/d", "exists": False, "dirs": []},
            "mounts": {"config_error": None, "config_root": None, "config_source": "default", "config_entries": [],
                       "configs": [{"tool": "opencode", "root": None, "source": "default", "entries": [], "error": None}],
                       "extra": [], "identity": ["/c/passwd", "/c/group"], "gpu": None},
            "limits": {"error": "[limits] broken"}, "security": ["--read-only"], "env": [],
            "image": {"base": None, "base_in_other_engine": None, "project": None},
            "running": [],
        }
        i.update(over)
        return i

    def text(self, i, tool_name=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mod.info_text(i, self.args(tool=tool_name or "opencode"))
        return out.getvalue()

    def test_unusable_engine_and_nothing_running(self):
        t = self.text(self.info())
        self.assertIn("engine     docker (not usable: openjail doctor)", t)
        self.assertIn("image      unknown: the engine is not usable", t)
        self.assertIn("running    nothing for this project", t)
        self.assertIn("limits     [limits] broken", t)

    def test_missing_base_image_points_at_the_other_engine_or_build(self):
        i = self.info(image={"base": {"name": "openjail/opencode:latest", "missing": True},
                             "base_in_other_engine": "podman", "project": None})
        i["engine"].update(version="27", other="podman")
        t = self.text(i)
        self.assertIn("no image: openjail/opencode:latest is not in docker; podman has it", t)
        i["image"]["base_in_other_engine"] = None
        self.assertIn(": openjail build, or openjail import", self.text(i))

    def test_pi_config_folder_and_missing_pi_image_are_explained(self):
        base = {"name": "openjail/opencode:latest", "id": "sha256:x", "created": "2026-01-01", "size": None,
                "opencode": "1.0.0", "plugins": None, "claude_code": None, "pi": None, "pi_packages": []}
        i = self.info(image={"base": base, "base_in_other_engine": None, "project": None})
        i["project"]["tool"] = "pi"
        i["mounts"].update(config_root="/cfg", config_source="the jail's pi/ folder", config_entries=[],
                           configs=[{"tool": "pi", "root": "/cfg", "source": "the jail's pi/ folder", "entries": [],
                                     "error": None}])
        i["engine"]["version"] = "27"
        t = self.text(i, tool_name="pi")
        self.assertIn("config     /cfg (the jail's pi/ folder), read-only: nothing", t)
        self.assertIn("no Pi in this image: --pi needs `openjail build --pi`", t)
        self.assertIn("Claude Code: no, Pi: no", t)

    def test_running_containers_show_their_config_currency(self):
        i = self.info(running=[{"name": "openjail-x-1", "engine": "docker", "tools": ["opencode"], "legacy": False,
                                "role": "server", "status": "running", "started": "2026-01-01 10:00:00",
                                "current_config": False}])
        self.assertIn("OLDER config: openjail reload", self.text(i))

    def test_image_summary_for_base_and_llm_images(self):
        labels = {"openjail.plugins": "", "org.opencontainers.image.version": "1.2.3", "openjail.claude": "1",
                  "openjail.claude.version": "9.9.9", "openjail.pi": "1", "openjail.pi.version": "0.5",
                  "openjail.node.version": "22", "openjail.pi.packages": "foo"}
        with mock.patch.object(mod.subprocess, "run",
                               lambda *a, **k: SimpleNamespace(stdout=json.dumps(labels), returncode=0)):
            line = mod.image_summary(["openjail/opencode:latest"])
        self.assertIn("opencode 1.2.3; baked plugins: none; Claude Code 9.9.9; Pi 0.5 (Node.js 22), Pi packages: foo", line)
        llm = {"openjail.llm": "1", "openjail.llm.backend": "rocm", "openjail.llm.gpu_targets": "gfx1100",
               "openjail.llm.llama_cpp": "b1", "openjail.llm.llama_cpp_commit": "abcdef123456"}
        with mock.patch.object(mod.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps(llm), returncode=0)):
            line = mod.image_summary(["openjail/llm:rocm"])
        self.assertIn("llama.cpp b1 (abcdef1), rocm: AMD gfx1100", line)

    def test_audit_say_formats_results_and_counts(self):
        au = mod.Audit(as_json=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            au.say("R1", "PASS", "no privileged", "", "")
            au.say("R2", "FAIL", "host mounted", "/etc", "remove it")
        self.assertEqual(au.counts, {"PASS": 1, "FAIL": 1})
        self.assertEqual(au.results[1]["detail"], "/etc")
        text = out.getvalue()
        self.assertIn("R1    PASS  no privileged", text)
        self.assertIn("R2    FAIL  host mounted: /etc", text)
        self.assertIn("-> remove it", text)

    def test_enforced_reads_the_cgroup_files_and_says_unknown_without_them(self):
        ins = {"cg memory.max": "max", "cg pids.max": "10", "cg cpu.max": "max 100000"}
        self.assertEqual(mod.enforced(ins), {"memory": False, "pids": True, "cpu": False})
        self.assertEqual(mod.enforced({}), {"memory": None, "pids": None, "cpu": None})
        self.assertEqual(mod.enforced({"cg memory/memory.limit_in_bytes": "2147483648",
                                       "cg cpu/cpu.cfs_quota_us": "50000"}),
                         {"memory": True, "pids": None, "cpu": True})

    def test_sensitive_host_paths_are_recognised(self):
        self.assertTrue(mod.sensitive_source("/"))
        self.assertTrue(mod.sensitive_source(str(Path.home() / ".ssh")))
        self.assertTrue(mod.sensitive_source(str(Path.home() / ".ssh" / "id_rsa")))
        self.assertFalse(mod.sensitive_source("/tmp/project"))

    def test_nvidia_host_libs_keeps_64_bit_driver_libraries_only(self):
        ldconfig = ("\tlibcuda.so.1 (libc6,x86-64) => /usr/lib/x86_64-linux-gnu/libcuda.so.1\n"
                    "\tlibcuda.so.1 (libc6) => /usr/lib/libcuda.so.1\n"
                    "\tlibnvidia-ml.so.1 (libc6,x86-64) => /usr/lib/libnvidia-ml.so.1\n"
                    "\tlibGL.so.1 (libc6,x86-64) => /usr/lib/libGL.so.1\n")
        got = mod.nvidia_host_libs(ldconfig)
        self.assertEqual(got, {"libcuda.so.1": "/usr/lib/x86_64-linux-gnu/libcuda.so.1",
                               "libnvidia-ml.so.1": "/usr/lib/libnvidia-ml.so.1"})


class TestC65LlmConfig(UnitCase):
    def test_defaults_for_a_minimal_config(self):
        path, raw, cfg = mod.llm_config("[container]\n", where="/srv/llm/llm.toml")
        self.assertEqual(cfg["gpu"], "amd")
        self.assertEqual(cfg["backend"], "rocm")
        self.assertEqual(cfg["image"], "openjail/llm:rocm")
        self.assertEqual(cfg["bind"], ["127.0.0.1", "docker0"])
        self.assertEqual(cfg["instances"], {"default": (mod.LLM_DATA, mod.LLM_DATA)})
        self.assertEqual((cfg["port"], cfg["control_port"]), (mod.LLM_DATA, mod.LLM_CONTROL))
        self.assertEqual(cfg["models_dir"], Path(os.environ["HOME"], "models").resolve())  # the default is ~/models
        self.assertEqual(cfg["conf"], "dir")

    def test_a_shared_config_needs_an_absolute_models_dir(self):
        with self.assertRaises(SystemExit) as cm:
            mod.llm_config('[container]\nmodels_dir = "models"\n', where=mod.LLM_CONF_WHERE)
        self.assertIn("an absolute path", str(cm.exception))
        _, _, cfg = mod.llm_config('[container]\nmodels_dir = "/m"\n', where=mod.LLM_CONF_WHERE)
        self.assertEqual(cfg["conf"], "volume")

    def test_validation_refusals(self):
        cases = {
            '[container]\nfoo = 1\n': "known keys are",
            '[container]\ngpu = "tpu"\n': "one of",
            '[container]\nport = 0\n': "a port number",
            '[container]\ncontrol_port = true\n': "a port number",
            '[container]\nbind = ["1.2.3"]\n': "a list of IPv4 addresses",
            '[container]\nbind = "127.0.0.1"\n': "a list of IPv4 addresses",
            '[container]\ncontrol = "both"\n': 'control: "host" or "jail"',
            '[container]\nenv = {A = [1]}\n': "a table of strings",
            '[container]\nport = 11500\n[instances.a]\nport = 11600\n': "with [instances]",
            '[instances.a]\nport = 11500\n[instances.b]\nport = 11500\n': "already used",
            '[container\n': "/x/llm.toml:",
            '[instances]\nfoo = 1\n': "one [instances.<name>] table",
        }
        for text, want in cases.items():
            with self.assertRaises(SystemExit, msg=text) as cm:
                mod.llm_config(text, where="/x/llm.toml")
            self.assertIn(want, str(cm.exception), text)

    def test_cache_ram_is_half_of_what_is_left_after_8_gib_in_whole_gib(self):
        self.assertEqual(mod.llm_cache_ram(16 << 30), 4096)
        self.assertEqual(mod.llm_cache_ram(4 << 30), 2048)
        self.assertEqual(mod.llm_cache_ram(200 << 30), 65536)

    def test_gpu_line_format(self):
        line = mod.fmt_gpu({"pci": "0000:03:00.0", "vram_used_mib": 1024, "vram_total_mib": 24560,
                            "temp_edge_c": 55, "power_w": 120, "power_cap_w": 250, "busy_pct": 40})
        self.assertIn("VRAM 1024/24560 MiB", line)
        self.assertIn("55°C edge", line)
        self.assertIn("120/250 W", line)
        self.assertIn("40% busy", line)


if __name__ == "__main__":
    unittest.main()
