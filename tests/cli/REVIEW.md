# Review of tests/cli (branch tests/cli, main @ 21392e6) -- independent review

Method: read INVENTORY.md, golden.py, 25+ golden expected files, ~60% of test_scen_a/b, test_unit_a, test_fake_smoke, test_unit_b 40%.
Mutation probes ran on a scratch copy (/tmp/mut); repo untouched. Severity: HIGH = a refactor regression would slip through.

## 1. Refactor-critical gaps (TOOL / TOOL_FLAG reads, identity, homes, start, stop, pick, chamber, reporting)

Pinned today (citations): name prefix + `openjail.tool` label: test_unit_a::TestC8::test_container_name_per_tool, test_fake_smoke::TestAgents, golden serve__{default,claude,pi}, run__*, reload__*, pi__*, audit__pi; `project_containers` filter and unlabelled=opencode: test_scen_a::TestC35MixedTools, TestC36; `pick` error text and hint: TestC34, TestC35::test_two_other_tools_running_are_named_in_the_hint; `follow_running`: TestC35::test_one_other_tool_is_followed (single test); stop all / --claude / NAME: TestC35::test_stop_*; reload (opencode+pi): TestC37; pi windows: TestC38; pi tmux: TestC39; fingerprint hint per tool: TestC32::test_moved_config_names_the_tool_in_the_reload_hint; home dir names in mounts and `info` state.dirs: golden serve__*, info__json, info__pi_json, info__claude_json; image label checks: TestC41; list tool column: test_scen_b::TestC49List; claude/pi OPENCODE_ONLY refusals: golden opencode__*_refused, web__*_refused (partial, see 3).

Gaps:
- HIGH `chamber_start` / `chamber_launch` / `connector_start` / `chamber_service_port` / `opencode_password` never run outside `--dry-run` (only `chamber stop|status|logs` in test_scen_b::TestC45Chamber; golden chamber__start/chamber__pi only print "would start"). Mutation OC_PI_PORT 4096->4097 passed all tests. Two OpenChamber instances on separate ports is the refactor's core: add TestC45ChamberStart: opencode and pi, assert exec sequence (`test -x`, `pgrep`, health curl on 4096 for pi, `exec -d ... --port 3000`, `OPENCODE_BINARY`/`OPENJAIL_OPENCODE_COMPAT` env only for pi, `-p bind:port:3000` and `-v ...:/opt/openchamber:ro` in the run line).
- HIGH `openchamber_autostart` in `start_server` (pi branch before `print(name)`, opencode branch after `service start`) not tested; mutation `if False:` on the pi branch passed everything. Add: serve with openchamber+autostart under the fake, per tool, assert `chamber_start` exec calls follow the `run`.
- HIGH Non-dry home creation per tool: `state_dirs`/`prepare_home` on disk after `serve` / `--claude serve` / `--pi serve` is asserted nowhere (no test mentions `claude-home`/`pi-home` outside golden dry-run text). Needed for the three-home migration: add scen test serving all three, assert `<data>/<hash>/{home,claude-home,pi-home,tmp}` exist, `tmp` shared, `path` file content, mode 0700 (mutation chmod 0o700->0o755 passed).
- HIGH `running_tools()` / `reload` for an unlabelled (pre-label) container: `or "opencode"` default is unpinned (mutation default->"claude" passed all non-dry tests). Add: strip the tool label (set_label None), `reload`, assert stop + run of an opencode container.
- HIGH `reload` with all three tools running and with a claude container never run non-dry (TestC37 has opencode+pi; claude only in golden dry). Add: start3, `reload`, assert per-tool stop->run and order opencode, claude, pi.
- HIGH doctor / audit / info / list with `--claude` / `--pi` against the fake: none. test_scen_b::TestC46Doctor and TestC47Audit are opencode only (`doctor_image` per-tool PASS/FAIL, `probe_container` seed per tool, `doctor_pi_providers`, audit fact `tool`, R5 only for opencode). golden doctor__claude/doctor__pi stop at "daemon not reachable". Add: `--pi doctor` with image lacking `openjail.pi` -> FAIL line; `--pi audit --json` -> container.tool=="pi" and no R5; `--claude doctor` image label INFO/FAIL.
- MED `project_running` computes `current_config` only for tool==TOOL (others null): mutation `if True` passed. Add: with opencode+pi running and an altered fp on pi, `info --json` -> pi current_config null under default tool, false under `--pi`.
- MED `info` / `info --json` with 2-3 running containers: only names asserted (test_scen_b::TestC48Info); per-container tool/role/started and the text lines for pi/claude containers unpinned.
- MED Cross-engine guard only for opencode (TestC40); `other_engine_guard`'s tool filter is caught only incidentally (docker/podman fakes share one state file). Add `--pi serve` / `--claude serve` with the project's container visible only via podman, and an opencode container visible via podman while starting pi (must NOT refuse).
- MED `chamber` follow semantics: `chamber status|stop|logs` without a flag while only a pi container runs (`follow_running` + `pick(follow=True)`) untested; `chamber logs` for pi (tails both `OC_LOG` and `OC_PI_LOG`) untested (mutation dropping `OC_PI_LOG` passed).
- MED `claude` / `join` for claude on a tty (`exec -it`), and `claude` with a running container: only the dry-run non-tty line (golden claude__default). Add a pty test like TestC39 for claude.
- MED Fingerprint per tool at run-line level: all golden cases show the same `fp` (3a75815277) for opencode/claude/pi (no tool-specific config); pi `settings.json` mixing and claude `CLAUDE_ENTRIES` only via unit tests. Add golden `serve`, `--claude serve`, `--pi serve` with `files` for claude-cfg and pi/settings.json so the label value differs per tool.
- MED Claude/pi config mounts in the run line (`-v host:/home/openjail/.claude/<n>:ro`, `.pi/agent/..`) are only visible through `info --json`; `--claude serve`/`--pi serve` goldens have no config. Add serve goldens with `claude_config_dir` and `pi/` folder (mutation of the `.claude` dest was caught only by info__claude_home_defaults).
- LOW `cmd_stop` (no flag) path calls `warn_pi_windows` per container: only `--pi stop` is tested (TestC38).
- LOW `probe_container` runs SEED for all tools (doctor/audit throwaway): not asserted.
- LOW fake docker and podman share one state file: engine-specific start sequences (podman keep-id, seccomp file) have no scenario test; only unit tests of helpers.

## 2. Weak tests / normalisation

- HIGH [ports, [[mounts]], `path`] run-line construction is not pinned anywhere: mutations (drop `[bind]` formatting -> `-p host:port`; flip `ro`/`rw`; reverse PATH order) passed unit, scen and all golden (info__ports_path, info__mounts, info__ports_path show only the info view, which reads the toml itself). run_args will be rewritten: add `serve` goldens for `ports`, `[[mounts]]` ro+rw, `path`, `gpu = "amd"`, `--gpu amd`.
- MED golden.normalise `\b\d{1,3}(\.\d{1,3}){3}\b -> <IP>` hides the bind address / host in run lines and messages: chamber__pi `-p <IP>:3000:3000`, chamber__start `-p <IP>:3100:3000`, web `service set hostname <IP>` (0.0.0.0 vs 127.0.0.1 is the security-relevant value). Fix: only replace the machine-dependent addresses (e.g. docker0), keep 127.0.0.1 and 0.0.0.0.
- MED golden.normalise replaces the login name and node name everywhere (`getpass.getuser()` / `os.uname().nodename`, length >= 3, not root/openjail): with LOGNAME=claude, `claude__default` and others fail because `claude`->`<USER>` in the output (verified; same with LOGNAME=jail on serve__default). Sessions running as user `claude` or on a host called `jail` get a red suite. Fix: normalise only in path context (`/home/<user>`), or skip words that are also harness names.
- LOW normalise `(memory(?:_swap)? )\d+[gm]` turns `--memory 8g` into `--memory <MEM>` (fixed [limits] already makes it deterministic; the value of the `--memory` flag is unpinned in every serve golden; `--memory-swap 8g` is kept).
- MED export__default, export__with_project (and any other golden containing `Traceback`) pin a Python traceback with script line numbers (4889/3180/...): any edit above those lines fails the snapshot for unrelated reasons, and the refactor will move them. Drop line numbers in normalise or replace by the scen export tests; doctor__* goldens pin only the daemon-not-reachable path.
- MED `<container>` placeholder in dry-run (`pick` returns it): goldens for stop/exec/bash/join/logs/web/plugin/reload-opencode pin nothing about which container is picked or the flag (`--pi exec` vs `--claude exec`). The scen tests cover exec/bash/stop but not `web`, `logs`, `join`, `plugin`, `reload-opencode` with two tools running.
- LOW test_scen_b::TestC52Import::test_a_missing_archive_is_refused_by_the_engine asserts only `returncode != 0`.
- LOW test_unit_a::TestC18Fingerprint::test_pi_settings_json_is_hashed_only_for_pi asserts the pi side only (name says "only for pi"): add the same change under TOOL=opencode and assert equality.
- LOW test_unit_b::test_nan_cpus_is_refused / test_a_malformed_toml_is_a_message assert `SystemExit` without checking the message.
- LOW test_scen_b::TestC48Info::test_info_text_names_each_running_container starts opencode only and checks one substring.
- LOW test_unit_a::test_every_top_level_subcommand_shows_help asserts a count (27) rather than the names; adding a subcommand with a wrong name is not seen.

## 3. Coverage of INVENTORY sections 1, 3, 6 (what is not exercised at all)

Section 1:
- MED OPENCODE_ONLY matrix incomplete: golden has opencode x {claude,pi}, web x {claude,pi}, logs x claude, plugin x pi, reload-opencode x pi, export x claude. Missing: `--pi logs`, `--claude plugin`, `--claude reload-opencode`, and that `--pi export` is allowed (mutation adding "logs" to the pi allow-set passed). Add 4 goldens.
- MED argv-split quirk (first token among opencode|claude|pi|exec cuts argv): `-C pi serve`, `-e pi ...`, `--image exec ...` not pinned (INVENTORY 1.0, A.7).
- MED `build` goldens exist (9) but only with the network stubbed through env; `--pi build --plugin` refusal and `build` label values (openjail.tool-less images) are in golden build__pi only in part; `export`/`import` per-tool (`--pi export`) untested.
- LOW `init` golden covers two cases; no test of the `init` template content (`[env]` keys, `openjail_*` comments) beyond golden text.
- LOW `gc` (non-dry), `uninstall` interactive y/n branch, `completion`, `llm` beyond config/help: covered in part; `llm up/status/bench` against the fake not done (INVENTORY C/E).
Section 3 (config keys) with no test: `pi_tmux_prefix` (only the default C-Space in TestC39), `openchamber_bind` run-line, `claude_config_dir` / `pi_config_dir` / `OPENJAIL_*CONFIG_DIR` in run lines, `gpu` in a run line, `ports`/`[[mounts]]`/`path` run lines (see 2), `engine = "podman"` run line (keep-id, seccomp), `[env]` ordering vs `path` and `-e`.
Section 6 (errors) with no test: python < 3.11, `exec` without args ("usage: openjail exec COMMAND"), `plugin` stage JSON missing (covered), claude image lacking label via `doctor`, `export --with-project` without Dockerfile (golden export__with_project hits the traceback instead), `uninstall` non-tty (covered), `llm` error family beyond init/status, `chamber_cfg` message on `openchamber_port` (covered in unit), `web` rootless warning (covered). Add `exec` no-args golden.

## 4. Hygiene

- MED Golden sandbox is the fixed path `/tmp/ojcli-golden` (WORK) and each case does `rmtree(WORK)`: two concurrent runs (CI matrix, an agent running -k while the full suite runs; my own mutation runs hit this) clobber each other. Use tempfile.mkdtemp. (hash8 `ee532272` and every `--label openjail.path` in the goldens depend on this fixed path, so the golden files need regenerating with the new path or a path-normalising rule.)
- MED The golden normaliser's user/host substitution (section 2) is an environment leak: results depend on the login name and host name.
- LOW One unexplained failure seen once in a full scen_b run under a mutation probe: test_scen_b::TestC53Uninstall::test_a_failed_removal_is_counted_and_exits_1 (not reproducible: 0 failures in 25 isolated and 12 class runs). Possibly timing/ordering; watch it.
- LOW test_scen_a.load_openjail uses `SourceFileLoader.load_module` (deprecated, removal announced for 3.15+): switch to `exec_module` like test_unit_a/b.
- LOW SmokeCase/Scen put the real PATH after the fake dir (host `git`, `ss`, `ip`, `ldconfig` reachable) and keep TERM/COLORTERM, proxies, system gitconfig; BCase and golden restrict PATH. TestC45Chamber picks a free port by binding and releasing (race). `init` in setUp reads the host's /etc/gitconfig (golden sets GIT_CONFIG_NOSYSTEM; Smoke does not).
- LOW Speed: no slow outlier (max ~3.3 s/test), the cost is volume: scen_a 52 tests ~65 s, scen_b 54 ~45 s, golden 140 cases x 2 python spawns (init + run). Per-case `openjail init` could be done once and copied (`shutil.copytree`) to cut golden by about half.
- LOW The golden/cases.toml header still lists "cfg__gpu_invalid, cfg__openchamber_autostart" as cases that do not exist, and states `export` crashes in dry run while expected files pin the traceback.
- Order dependence: none found (unit tests reset GLOBALS, scen tests use per-test temp dirs); unit_b `GLOBALS` omits nothing I could find among module-level mutables.

## Mutation probes (scratch copy; tests run: unit_a, unit_b, fake_smoke, scen_a, scen_b, relevant golden)

| # | Mutation | Result |
|---|---|---|
| 1 | run_args label key `openjail.tool` -> `openjail.harness` | CAUGHT: test_fake_smoke::TestAgents (3), test_scen_a (many, TestC31/C35), 12+ goldens |
| 2 | TOOL_HOMES pi `pi-home` -> `home` | CAUGHT only by goldens (serve__pi, run__pi, reload__pi, pi__*, chamber__pi, audit__pi); no unit/scen test |
| 3 | name prefix pi -> `openjail-claude` | CAUGHT: test_unit_a::TestC8::test_container_name_per_tool (pi), test_fake_smoke::test_pi_serve_labels_the_container_pi, goldens |
| 4 | `project_containers` tool filter removed | CAUGHT: test_scen_a TestC35 (5), TestC32 |
| 5 | claude config mount dest `.claude` -> `.claude2` | CAUGHT by one golden only: info__claude_home_defaults |
| 6 | `running_tools` unlabelled default `opencode` -> `claude` | NOT CAUGHT (all non-dry tests; running_tools is [] in DRY) |
| 7 | `follow_running` disabled (`if True: return`) | CAUGHT by one test: test_scen_a::TestC35::test_one_other_tool_is_followed |
| 8 | `stop` (no flag) -> only this tool's containers | CAUGHT: TestC35::test_stop_without_flag_stops_every_tool |
| 9 | pi `openchamber_autostart` start disabled | NOT CAUGHT |
| 10 | `OC_PI_PORT` 4096 -> 4097 | NOT CAUGHT |
| 11 | pi home config dir `.pi/agent` -> `.pi/agent2` in prepare_home | CAUGHT: test_unit_b (2 prepare_home tests) |
| 12 | `state_dirs` chmod 0700 -> 0755 | NOT CAUGHT |
| 13 | `other_engine_guard` tool filter removed | CAUGHT (incidentally, shared fake state): TestC35 (5), TestC32 |
| 14 | `running_tools` order reversed | CAUGHT: TestC35::test_two_other_tools_running_are_named_in_the_hint |
| 15 | config mounts lose `:ro` | CAUGHT by goldens serve__*, claude__default (no unit/scen) |
| 16 | `[[mounts]]` ro/rw flipped | NOT CAUGHT |
| 17 | `ports` -> `-p host:port` (bind dropped) | NOT CAUGHT |
| 18 | `path` entries after image PATH | NOT CAUGHT |
| 19 | chamber logs: drop `OC_PI_LOG` tail for pi | NOT CAUGHT |
| 20 | `project_running` current_config for all tools | NOT CAUGHT |
| 21 | `--claude --pi` conflict check disabled | CAUGHT: goldens claude__with_pi_conflict, serve__claude_and_pi |
| 22 | `logs` allowed under `--pi` | NOT CAUGHT (no `--pi logs` golden) |

Totals: 22 probes, 13 caught (4 by a single test or golden only: #2, #5, #7, #15), 9 not caught.
