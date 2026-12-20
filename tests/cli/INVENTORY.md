# openjail test-coverage inventory (main @ 21392e6, `openjail` = 4,889 lines)

**A snapshot, kept for the record.** This is the checklist the CLI suite was first written against, on 2026-12-11.
Line numbers and several facts below are of that commit. Since then: one container and one home per project for
every agent (no `openjail-claude-`/`openjail-pi-` prefixes, no `claude-home`/`pi-home`, label `openjail.tools`, no
`follow_running`/`running_tools`, no throwaway TUI container), the agent on the parsed arguments (`a.tool`) instead
of the `TOOL` global, and new commands (`trust`, `gc --all`, `llm gc`, `--version`). The tests are the reference for
today's behaviour; `test_merged_container.py`, `test_chamber_instances.py` and `test_hardening.py` cover what changed.

Conventions. `L123` = line in `/home/claude/openjail/openjail`. `PC` = `project_containers()` (L990) = engine `ps -q --filter label=openjail.project=<hash>` then `inspect <ids>` (`labelled`, L969), filtered on label `openjail.tool` == TOOL (missing label = opencode). `RA` = `run_args()` (L1198). `DRY` = module flag set by `--dry-run`; `docker()` (L155) prints `<engine> <args>` and returns rc 0 with stdout=None; every direct `subprocess.run([engine(), ...])` ignores DRY.

Verified by running the script (docker absent, `OPENJAIL_ENGINE=docker`, scratch dirs): dry-run outputs below are real.

---------------------------------------------------------------------------------------------------------------

## 1. Commands

### 1.0 Global options (parser L4693-4704; applied in `main` L4851-4885)

| option | effect | read at |
|---|---|---|
| `-C/--project DIR` | start dir for `Project()` (default cwd); `~` expanded; must be a dir else exit | L4881-4884, `cmd_init` L3307, `cmd_export` L3187 |
| `--config-dir DIR` | tool config root (opencode/claude/pi alike, whichever TOOL is) | `config_root` L573, `claude_root` L599, `pi_root` L614, `pi_source` L629, `config_source` L1936, `cmd_opencode` warning L1314 |
| `--gpu amd` | overrides toml `gpu` | RA L1207, `doctor_project` L1986, `cmd_info` L2909, `cmd_opencode` L1314 |
| `-e/--env K[=V]` (repeatable) | extra `-e` args (HOME/USER dropped with a note) | RA L1237, `env_args` L845, `cmd_info` L2910, `cmd_opencode` L1314 |
| `--image IMG` | default `openjail/opencode:latest` | RA, `check_image`, `image_for`, `cmd_build` L463 (explicit image => only that tag), `cmd_export` L3182, `doctor_image`, `image_labels` |
| `--claude` / `--pi` | TOOL=claude/pi, TOOL_FLAG=True; both => exit | L4869-4879 |
| `--dry-run` | `DRY=True` | `docker()`, `go()` L1243, many early returns (see 1.2) |

`main` quirk (L4861-4864): argv is cut at the FIRST token equal to `opencode|claude|pi|exec` anywhere in argv; the remainder goes to `a.rest`. Verified: `openjail -C pi serve` fails ("the following arguments are required: cmd"); `-e pi`, `--image exec`, `llm bench pi -p 5` mis-split the same way.

### 1.1 Subcommands (28 top-level + 16 under `llm`; `needs_project=False` marked NP)

Legend DRY: **Y** = engine calls printed, no engine contact; **P** = partial; **N** = ignores `--dry-run` (real engine/FS). RUN = needs running-container state.

| cmd (parser L) | impl (L) | engine calls (in order) | DRY | RUN |
|---|---|---|---|---|
| `build` NP (4711) `--version --plugin* --claude --claude-channel{stable,latest} --claude-version --pi-package* --pi` | `cmd_build` 429 | none before: HTTP `fetch` of opencode tarball (L446; latest: L311), Node tarball (L406) + pinned trees (L350, env `OPENJAIL_PI_{CONNECTOR,HUB,THEMES}_TARBALL`) **not DRY-guarded**; `build [--build-arg PLUGINS=..] [CLAUDE=1 CLAUDE_CHANNEL=.. --label openjail.claude=1] [--label openjail.pi*..] [CLAUDE_VERSION] -t TAG.. --label org.opencontainers.image.version=V --label openjail.tmux=1 CTX` (L467); claude: `run --rm --pull never TAG claude --version` (L477) then 2nd `build ... --label openjail.claude.version=V` (L480); finally `run --rm --pull never TAG opencode\|pi --version` (L482) | P: engine calls printed, network and tempdir context still real | no |
| `init [dir]` NP (4722) | `cmd_init` 3306 | none (host `git config --get user.name/user.email` L535) | **N**: writes `config/openjail.toml`, `workspace/` even with --dry-run | no |
| `opencode [args]` (4723) | `cmd_opencode` 1311 | PC; running: `inspect -f '{{index .Config.Labels "openjail.fp"}}' NAME` (L961) then `exec -it\|-i -w WORKDIR NAME opencode REST` via `go()` (execvp); not running: RA then `run ... -it\|-i IMG sh -c SEED 'exec opencode "$@"' opencode REST` via `go()` | Y (PC=[] so the running branch is never shown) | branches on it |
| `claude [args]` (4724) | `cmd_claude` 1346 | `start_server` then `exec -it\|-i -w WORKDIR NAME claude REST` | Y | branches (via start_server) |
| `pi [args]` (4725) | `cmd_pi` 1367 | `--list`: `pick(None)` + `exec NAME tmux -L openjail-pi -f /etc/openjail/tmux.conf list-windows -t pi -F ...` (L1361). Non-tty stdin/stdout or `-p/--print/--mode/--help/-h/--version/-v/--list-models/--export` in REST: `start_server` + `exec ... pi REST`. tty: `start_server`; `inspect -f {{json .Config.Labels}}` (L1162, label `openjail.tmux`); `tmux has-session -t pi`; no session: `new-session -d -s pi -n pi -c WORKDIR pi REST` + `set -g prefix P ; bind P send-prefix`; session + (`--new` or args): `new-window`; if COLORTERM truecolor: `set -as terminal-features`; `go(exec -it -e TERM=.. -w WORKDIR NAME tmux ... attach -t pi)` | P: non-tty path fully printed; tty path prints one synthetic line `<eng> exec -w WD NAME tmux.. new-session -A -s pi pi REST` (L1391) that is not what a real run does | branches |
| `serve` (4726) | `cmd_serve` 1405 -> `start_server` 1321 | PC; running: print `already running: NAME`, fingerprint check (L961); else RA, `run -d ... IMG sleep infinity` (stdout->DEVNULL, rc!=0 => exit L1332); opencode: `exec NAME sh -c SEED true`, `exec NAME opencode service start` (check=True); pi/claude: print NAME and stop there (pi+`openchamber_autostart` -> `chamber_start`); opencode + autostart -> `chamber_start` (not in DRY) | Y | branches |
| `join [NAME]` (4727) | `cmd_join` 1409 | `pick(NAME)` (PC), fingerprint check, `go(exec -i\|-it -w WD NAME TOOL)` | Y (`pick` returns `<container>`) | yes (needs exactly 1 or NAME) |
| `run` (4728) | `cmd_run` 1415 | `start_server` + `exec_opencode(name, [])` | Y | branches |
| `exec CMD...` (4729) | `cmd_exec` 3291 | `pick(None, follow=True)` (PC, maybe `running_tools` = `labelled` again), fingerprint check, `go(exec -it\|-i -w WD NAME CMD..)` (-it only if stdin&stdout ttys) | Y | yes (follows the one other agent's container) |
| `bash [NAME]` (4730) | `cmd_bash` 3300 | `pick(NAME, follow=True)`, fingerprint, `go(exec -it -w WD NAME bash)` (always -it) | Y | yes |
| `reload` (4731) | `cmd_reload` 1449 | tools = [TOOL] if --claude/--pi else `running_tools()` (ps+inspect, all tools) or [TOOL]; per tool: PC, `stop NAME` (check=True; after `pi_windows` warning L1357), `start_server` | Y (running_tools=[] -> one start of the default tool) | yes |
| `reload-opencode [NAME]` (4732) | `cmd_restart` 1463 | `pick(NAME)`; `exec NAME opencode reload` (check) | Y | yes |
| `plugin add SPEC..` (4733) | `cmd_plugin` 1477 | `pick(None)`; `exec NAME rm -rf /tmp/openjail-stage`; per spec `exec -e XDG_CONFIG_HOME=/tmp/openjail-stage NAME opencode plugin add SPEC`; then `exec NAME cat /tmp/openjail-stage/opencode/opencode.json` (parsed, `["plugins"]`) | Y up to the installs (returns before `cat`) | yes |
| `chamber [start\|stop\|status\|logs] -f -n` (4736) | `cmd_chamber` 1730 | `follow_running()`; config check (`chamber_cfg`); stop/status/logs: `pick(None, follow=True)`; stop: `exec NAME sh -c "pkill -f <pi connector>"` (pi) + `exec NAME sh -c "pkill -f <OC_PGREP> && echo stopped \|\| echo 'not running'"`; logs: `exec [-t] NAME tail -n N [-f] OC_LOG [OC_PI_LOG]`; status: `pgrep -f` via `sh -c`; start: `start_server` then `chamber_start` (see 1.3) | start: prints `would start OpenChamber in NAME: URL` after `start_server`; stop/status/logs: only `pick` is dry | yes (stop/status/logs; start via start_server) |
| `web [NAME]` (4741) | `cmd_web` 1508 | `pick(NAME)`; real: `exec NAME opencode service status`, `inspect -f IPFMT NAME`, optional `exec .. opencode service set hostname 0.0.0.0` / `set password PW` / `service restart`, `exec .. opencode pair` (polled 10x), HTTP to container IP | Y: prints `service status`, `service set hostname 0.0.0.0`, [`service set password PW`], `pair`, `inspect -f IPFMT` (no restart line) | yes |
| `logs [NAME] -f -n` (4743) | `cmd_logs` 1467 | `pick(NAME)`; `exec [-t] NAME tail -n N [-f] /home/openjail/.local/share/opencode/log/opencode.log` (-t only if -f and stdout tty) | Y | yes |
| `gc [--days N]` (4747) | `cmd_gc` 3057 | DRY: prints `would delete files older than N days under <data>/<hash>/tmp` only. Real: FS walk, then `image ls openjail-proj-<hash> --format {{.Repository}}:{{.Tag}}` (check=True), `rmi TAG` for all but the first | Y (but skips the image half) | no |
| `export [-o F] [--with-project] [--llm IMG]*` NP (4749) | `cmd_export` 3177 | `image ls openjail/opencode --format ..`, `image inspect -f {{.Id}} IMG` (check=True), [--with-project: `image_for` -> maybe `build`], [--llm: `image inspect -f {{index .Config.Labels "openjail.llm"}}`], per image `image inspect -f {{.Id}}`, `image inspect -f {{json .Config.Labels}}` (+ `run --rm --pull never IMG claude --version` if label without version), podman: `tag T docker.io/..`, `save -m ...` (docker: `save ...`) streamed + gzip, podman `untag` | **N** (traceback without an engine; runs for real with one) | no |
| `import FILE` (4754) | `cmd_import` 3270 | `load -i FILE` (check=True); then `image ls openjail/llm --format ..`; `image ls --format ..`; per foreign `openjail-proj-*` repo: `tag T openjail-proj-<hash>:<tag>` | Y: only `load -i` printed (returns right after) | no |
| `stop [NAME]` (4755) | `cmd_stop` 1427 | NAME or --claude/--pi: `pick`, `pi_windows` warning, `stop NAME` (check); else all: `labelled(openjail.project=<hash>)` (every tool) -> per name `pi_windows` + `stop`; none => exit | Y (`docker stop <container>` once) | yes |
| `doctor` (4756) | `cmd_doctor` 2442 | `version -f {{.Client.Version}}\|{{.Server.Version}}`, [rootless: `info`], PC, `inspect -f ..openjail.fp..`, `image inspect -f {{json .Config.Labels}}`, `probe_container` (PC; else `run -d .. sleep 300` + `exec sh -c SEED true` + `rm -f`), `exec sh -c <noexec probe>` x2, `exec getent hosts host.docker.internal`, `exec env`, opencode: `exec opencode debug config`, per provider `exec curl ...`; pi: models.json probes; then `doctor_llm` (volume/image/inspect/exec probes) | **N** (verified: real `version` call, FAIL line, exit 1) | optional (runs a throwaway container if none) |
| `info [--json] [--sizes]` (4757) | `cmd_info` 2867 | READONLY=True. `info --format {{json .}}` (+podman info), `image inspect IMG` (facts), project image `image inspect -f {{.Id}}` + `image inspect TAG`, `labelled` + `inspect -f {{.State.StartedAt}}` per container, same on other engine | **N** (reads engine; DRY only affects `image_path`/`project_image`) | reports it |
| `audit [--json]` (4760) | `cmd_audit` 2786 | DRY: prints `<eng> run ...(RA, role=audit, -d)` only (no image/cmd). Real: `info --format {{json .}}`, `probe_container` (PC else throwaway `run -d .. sleep 300` + `exec sh -c SEED true`), `inspect NAME` (full JSON), `exec NAME sh -c <proc script>`, `network inspect NET -f {{json .}}`, `exec NAME opencode service status` (opencode, not throwaway), `exec NAME getent` (podman only, via gateway_ip), `rm -f NAME` | Y (single line) | optional |
| `list [-a]` NP (4762) | `cmd_list` 3414 | `labelled("openjail=1", all)` on engine and on `other_engine()` | Y: prints `<eng> ps [-a] --filter label=openjail=1` | reports it |
| `uninstall [--yes --keep-config --keep-data]` NP (4763) | `cmd_uninstall` 3332 | `ps -a --filter label=openjail=1 --format {{.Names}}\t{{.Image}}\t{{.Status}}`, `image ls --format {{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Size}}`, `image ls --filter label=openjail.llm=1 --format (same)`, `volume ls --format {{.Name}}`, `volume ls --filter label=openjail=1 --format {{.Name}}`; then (non-DRY, confirmed) `rm -f`, `rmi REFS`, `volume rm`, `rmtree` of data dir / cache / llm config dir | P: listing is real (read-only subprocess), removal skipped, prints `(dry run: nothing removed)`; `nothing to remove` branch first | no |
| `llm ...` NP (4768) | see 1.4 | | | |
| `completion` NP (4769) | `cmd_completion` 4832 | none | n/a | no |

`doctor`/`info`/`audit`/`uninstall` print pure host facts (python version, data dir, uid-dependent limits): golden tests must pin env (`OPENJAIL_ENGINE`, `OPENJAIL_ROOTLESS`, `OPENJAIL_DATA_DIR`, `XDG_*`, explicit `[limits]`).

### 1.2 What `--dry-run` prints for a start (RA output, verified)

`<eng> run --rm --init --pull never --name openjail[-claude|-pi]-<slug>-<4hex> --label openjail=1 --label openjail.project=<hash8> --label openjail.role=<server|tui|audit|doctor> --label openjail.path=<root> --label openjail.tool=<TOOL> --label openjail.fp=<hash10> --user UID:GID --read-only --cap-drop ALL --security-opt no-new-privileges:true [seccomp/userns] [--memory M --memory-swap S --cpus C --pids-limit P --shm-size H] --add-host host.docker.internal:... -e HOME=/home/openjail -w WORKDIR -v WS:/workspace -v <data>/<hash>/<home|claude-home|pi-home>:/home/openjail -v <data>/<hash>/tmp:/tmp -v <cache>/passwd-U-G:/etc/passwd:ro -v <cache>/group-U-G:/etc/group:ro -e USER=openjail [config -v ..:ro] [extra mounts] [gpu] [chamber -v/-p] [-p ports] [-e PATH=..] -e K=V.. (-d | -i | -it) IMG ...`

Random/host-dependent parts to normalise in goldens: container name 4-hex (L1202), `fp`, `hash8` (sha1 of root path), uid/gid, limits default (3/4 RAM, 3/4 CPUs: `host_limits` L783), `--add-host` form (podman/docker0/version), image tag of project image.
DRY side effects that still touch the FS: `identity_mounts` writes `<cache>/openjail/passwd-U-G` and `group-U-G` (L925-934; verified created in a dry run); podman `seccomp_args` writes `<cache>/openjail/seccomp-podman-<sha>.json` unless READONLY (L277-293); `prepare_plugin_dirs` is guarded; `state_dirs`/`prepare_home` are guarded.

### 1.3 Chamber (OpenChamber) sub-flow, engine calls (`chamber_start` L1756)
`exec NAME sh -c 'test -x /opt/openchamber/openchamber'`; `chamber_running` = `exec NAME sh -c "pgrep -f '[/]opt/openchamber/resources/app.asar/.../cli.js serve' >/dev/null"`; opencode: `exec NAME opencode service status` (port regex), `exec -e P=PW NAME sh -c 'curl -s -o /dev/null -w "%{http_code}" -u "opencode:$P" http://127.0.0.1:PORT/api/info'` (+ `service set password PW`, `service restart`, 20x poll); pi: `exec .. sh -c 'test -f /opt/openjail/pi/openchamber-pi/dist/cli.js'`, health `curl -sf -o /dev/null http://127.0.0.1:4096/global/health`, `exec -d -w /workspace -e OCPI_OPENCODE_COMPAT_VERSION=2.2.7 NAME sh -c 'mkdir -p ..; exec node <cli.js> serve --hostname 127.0.0.1 --port 4096 --directory /workspace >>LOG 2>&1'`; then `chamber_launch`: `exec -e S=<CHAMBER_SEED> -e OJ_NAME=<slug> NAME sh -c 'exec python3 -c "$S"'`, `exec -d -e ELECTRON_RUN_AS_NODE=1 -e OPENCHAMBER_DIST_DIR.. -e OPENCODE_HOST.. -e OPENCODE_SKIP_START=true -e OPENCODE_SERVER_PASSWORD -e OPENCHAMBER_UI_PASSWORD -e npm_config_registry=http://127.0.0.1:9 -e OPENCHAMBER_UPDATE_API_URL -e OPENCHAMBER_RELAY_HOST=off -e OPENCHAMBER_RELAY_URL [-e OPENCHAMBER_LAN_URL (non-127 bind)] [pi: -e OPENCODE_BINARY=<stub> -e OPENJAIL_OPENCODE_COMPAT=2.2.7] NAME sh -c 'mkdir -p ..; exec /opt/openchamber/openchamber <cli> serve --foreground --port 3000 --host 0.0.0.0 >>LOG 2>&1'`, health poll `curl -sf -o /dev/null http://127.0.0.1:3000/health` (60x), on failure `tail -n 20 LOG`. All non-DRY (guarded by `not DRY` or by early `would start` return).

### 1.4 `llm` subcommands (`add_llm_parser` L4617; all NP; container name fixed `openjail-llm`, volume `openjail-llm-config`)

| action | impl | engine calls | DRY |
|---|---|---|---|
| `init [FILE] --force` | `cmd_llm_init` 3723 | none (reads `llm/llm.example.toml`, `/proc/meminfo`) | `would write PATH` (before any write) |
| `build --backend{rocm,cuda,cpu} --llama-ref --llama-commit --rocm-image --gpu-targets --cuda-version --cuda-archs --rocm-runtime{full,trim}` | 3779 | `build --build-arg BACKEND= LLAMA_CPP_REF= GATE_VERSION= LLAMA_CPP_COMMIT= [ROCM_IMAGE GPU_TARGETS ROCM_RUNTIME=trim \| CUDA_VERSION CUDA_ARCHS] -t T1 -t T2 --label org.opencontainers.image.version=REF llm/`; `run --rm --pull never --entrypoint /opt/llama/llama-server T1 --version` | Y (verified; reads `llm/gate/llm_gate.py` GATE_VERSION) |
| `up [--config FILE]` | 3979 | [config push]; `inspect -f {{.State.Running}} openjail-llm`; `inspect openjail-llm`; `rm openjail-llm`; `image inspect IMG`; `image inspect -f {{index .Config.Labels "openjail.llm.gate"}} IMG`; `run -d --init --pull never --name openjail-llm --restart unless-stopped --stop-timeout 45 --label .. --user --read-only --tmpfs /tmp:rw,nosuid,nodev,size=1g --cap-drop ALL --security-opt no-new-privileges:true [seccomp] [--log-opt max-size=20m --log-opt max-file=5] [limits] [gpu] -p ADDR:PORT:PORT.. -p 127.0.0.1:CTRL:11436 -v MODELS:/models:ro -v VOL:/etc/openjail-llm/conf:ro -e OPENJAIL_LLM_CONFIG=.. [-e ..] IMG`; HTTP `/healthz` poll 20 s; `exec openjail-llm /opt/llama/llama-server --list-devices`; failure: `logs --tail 30` | P (needs a config first; run line printed; no polling) |
| `down` | 4027 | `inspect openjail-llm` (existence), `stop`, `rm` | Y |
| `restart` | 4037 | gate check (`image inspect -f {{index .Config.Labels "openjail.llm.gate"}}`), then down + up | Y once a config exists |
| `status [--json] [--instance]` | 4080 | `inspect -f {{.State.Running}}`; HTTP GET :control/gate/status; `inspect -f {{.Image}}\|{{.Config.Image}}\|{{index .Config.Labels "openjail.llm.llama_cpp"}}\|{{index .Config.Labels "openjail.llm.llama_cpp_commit"}} openjail-llm`; `image inspect -f {{.Id}} TAG`; `exec openjail-llm sh -c <cgroup cat script>`; `inspect -f {{index .Config.Labels "openjail.fp"}}` | N (llm_running()=False in DRY -> "not running") |
| `logs\|log [-f] [-n N]` | 4358 | `logs [-f] --tail N openjail-llm` | Y |
| `pause/resume/unload/load/reload/history` | 4362-4386, 4208, 4189 | HTTP to the control port only (+ `inspect` labels for reload) | N/A (no engine calls; needs a config) |
| `config [check\|pull\|push\|rollback] [FILE] --json --force` | 4266 | check: `image inspect`/`inspect` labels + `exec openjail-llm python3 /opt/openjail-llm/llm_gate.py --check` or throwaway `run --rm --pull never --userns.. --entrypoint python3 -v CONF IMG llm_gate.py --check`; pull: volume reader `run --rm -i --pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --user U:G -v openjail-llm-config:/c:ro --entrypoint sh IMG -c "cat /c/llm.toml"`; push: `image inspect`, gate check, `volume inspect`, `volume create --label openjail=1 --label openjail.role=llm-config`, writer `run ... -v ..:/c --user 0:0 ... PUSH_SCRIPT`; rollback: `volume inspect`, `images --filter label=openjail.llm.gate --format ..`, writer with ROLLBACK_SCRIPT | push: DRY prints `would push` after validation |
| `bench [MODEL] -p -n -d -r --no-restore --args --instance --batched` | 4446 | gate exec `--bench-args`, HTTP pause/load/resume, `exec [-e K=V..] openjail-llm sh -c 'echo $$ > /tmp/openjail-bench.pid; exec /opt/llama/llama-bench\|llama-batched-bench "$@"' sh ARGS`, `inspect -f {{.Image}} openjail-llm` | N |

Engine-visible `llm` helpers also reached by `doctor`/`uninstall`/`import`/`export`: `llm_source` (L3464, env/volume/legacy), `llm_config` (3541), `llm_probe` (3952), `llm_devices` (4605), `nvidia_*` (3823-3900), `gateway_ip`.

---------------------------------------------------------------------------------------------------------------

## 2. Harness branches: every read of `TOOL` / `TOOL_FLAG` (48 TOOL loads + 3 TOOL_FLAG loads in 29 functions; stores: L1262, L1456, L4869-4877)

Tables `TOOL_HOMES` (L43: home / claude-home / pi-home) and `TOOL_NAMES` (L44, order opencode, claude, pi) are read at L1010, L2881-2883, L1446, L2960. `OPENCODE_ONLY` (L81) gates in `main`.

**Container identity (what the refactor changes)**
| function (L) | read | opencode / claude / pi |
|---|---|---|
| `run_args` 1201 | name prefix | `openjail-<slug>-xxxx` / `openjail-claude-..` / `openjail-pi-..` |
| `run_args` 1229 | label `openjail.tool=TOOL` | opencode / claude / pi |
| `project_containers` 994 | filter label tool==TOOL (absent label = opencode) | one set per tool |
| `other_engine_guard` 1173 | same filter on the other engine | |
| `running_tools` 1445 | collects labels; returns in TOOL_NAMES order | |
| `state_dirs` 1010 | home dir `<data>/<hash>/{home,claude-home,pi-home}` (tmp shared) | |
| `cmd_stop` 1429, `cmd_reload` 1453/1456 | `--claude/--pi` selects one tool's container; none => all tools' | |
| `fingerprint` 951 + `config_entries` | fp differs per tool (verified: opencode `fba34efd78` vs claude `846d63667f`); pi adds `settings.json` bytes | |
| `project_running` 2857 | `current_config` computed only for tool==TOOL | |
| `cmd_list` 3420 | prints label tool | |
| `cmd_info` 2874, 2881-2883, 2888 | `project.tool`, `state` lists all homes, log path only for opencode | |
| `info_text` 2960, 2981, 2986-2988, 3029, 3031 | "tool:" suffix, pi settings.json note, per-tool "no config" text, image capability notes | |

**Selection / resolution**
| function (L) | read | notes |
|---|---|---|
| `main` 4868-4879 | sets TOOL, TOOL_FLAG (`--claude/--pi` or subcommand claude/pi); both => exit "--claude and --pi: choose one"; `OPENCODE_ONLY` = {opencode, web, logs, plugin, reload-opencode, export}: claude blocks all, pi blocks all except `export` | message "`X` is opencode-only (not available with --claude\|--pi)" |
| `follow_running` 1258/1262 | no TOOL_FLAG, not DRY, nothing for TOOL: if exactly one other tool runs, TOOL := it | mutates global |
| `pick` 1298-1300 | `follow` -> follow_running; error text lists TOOL, others, `--<other>` hint unless TOOL_FLAG | |
| `exec_opencode` 1251 | the binary executed in the container is `TOOL` (`opencode`/`claude`/`pi`) | used by join, run, claude, pi, opencode |
| `cmd_reload` 1453 | tools list | |
| `check_fingerprint` 964 | warning text flag `--claude `/`--pi ` | |

**Config roots and mounts**
| function (L) | opencode | claude | pi |
|---|---|---|---|
| `config_entries` 689/692 | every entry of `config_root` -> `/home/openjail/.config/opencode/<name>:ro` | `CLAUDE_ENTRIES` that exist in `claude_root` -> `/home/openjail/.claude/<n>:ro` | `pi_entries(root)` (PI_ENTRIES, extensions mounted one by one, config folders file by file) -> `/home/openjail/.pi/agent/..` |
| `tool_root`/`tool_source` 1928/1932 | `config_root`/`config_source` | `claude_root` / literal "claude_config_dir / ~/.claude" | `pi_root`/`pi_source` |
| `prepare_home` 1026, 1030, 1033, 1047 | cfg dir `.config/opencode` | `.claude`, only CLAUDE_ENTRIES stubs are "managed" | `.pi/agent`; `pi_clean_extensions` (removes planted extensions, prints note); `pi_settings` (writes settings.json, subagents.json, pi-permission-system/config.json) |
| `fingerprint` 951 | | | pi `settings.json` bytes mixed in |

**Image capability / build**
| function (L) | |
|---|---|
| `cmd_build` 431 `with_opencode = TOOL != "pi"`; 455 `claude = TOOL=="claude" or --claude`; 456 `pi = TOOL=="pi" or --pi or --pi-package` | Pi-only image: version tag `pi-<ver>`, label `openjail.opencode=0`, smoke test `pi --version`; `--plugin/--version` rejected for pi (exit L433) |
| `run_args` 1215 claude: image label `openjail.claude` must be `1` else exit; 1219 pi: label `openjail.pi` == `1`; 1221 opencode: `opencode_version(labels)` must not be None (Pi-only image refused) | all skipped in DRY |
| `doctor_image` 2014, 2016, 2017 (TOOL_FLAG), 2023 | per-tool image FAIL/INFO |
| `start_server` 1334 | non-opencode: skips `exec SEED` and `opencode service start`; just prints NAME |
| `start_server` 1335 | pi only: `openchamber_autostart` -> chamber_start (opencode autostart at L1341 is under the same function after the opencode-only early return) |

**OpenChamber**
`chamber_run_args` 1678 (claude: no mount/port), `cmd_chamber` 1733 (claude: exit), 1742 (`stop`: pi also pkills connector `OC_PI_PGREP`), 1747 (`logs`: pi also tails `OC_PI_LOG`), `chamber_start` 1761 (pi: `connector_start` port 4096; others `chamber_service_port` + `opencode_password`), `chamber_launch` 1817 (pi: `OPENCODE_BINARY` stub + compat version env).

**Doctor / audit**
`doctor_project` 1961 (config-root hint text), 1963 and 1965 (pi stray files, pi settings.json validity), `doctor_in` 2370 (`doctor_providers` for opencode via `opencode debug config`) / 2372 (`doctor_pi_providers` via models.json); claude: no provider probe; `audit_container` 2559 (fact `tool`), 2608 (R5 "opencode service listens on all addresses" only if opencode and not throwaway).

**Harness knowledge not through TOOL** (must be preserved or consciously dropped): `SEED` shell (L1306; seeded baked plugins, executed for opencode only in start_server/cmd_opencode, for all tools in `probe_container` L2335), hard-coded `opencode` in `cmd_restart`, `cmd_logs` (log path), `cmd_web`, `cmd_plugin`, chamber opencode branch; `PI_TMUX*` constants (L1351-1354) and `pi_windows` (called from stop/reload for every container); `OC_*` constants.

---------------------------------------------------------------------------------------------------------------

## 3. Config keys

### 3.1 `<jail>/config/openjail.toml` (read once in `Project.__init__` L556 into `PRJ.cfg`; jail dir = nearest ancestor holding `config/openjail.toml`, else plain dir with `cfg={}`). Unknown keys are silently ignored (only `[limits]` is validated); a TOML syntax error is an uncaught `tomllib.TOMLDecodeError` traceback (no `sys.exit`).

| key | default | read by (L) | effect on engine args / behaviour |
|---|---|---|---|
| `engine` | auto (rootless podman > docker > podman) | `engine` 126 | which binary; invalid => exit `engine in openjail.toml = X: docker or podman` |
| `gpu` | none | RA 1207, `doctor_project` 1986, `cmd_info` 2909; `gpu_args` 747 | `--device /dev/kfd --device /dev/dri` + `--group-add keep-groups` (rootless podman) or `--group-add <gid>` per node gid != 0; only `amd` accepted |
| `path` | unset | `path_env` 873, `cmd_info` 2911 | `-e PATH=<dirs>:<image PATH>` (image PATH from `image inspect -f {{json .Config.Env}}`; DRY: Debian default) |
| `config_dir` | jail `opencode/` if present else `~/.config/opencode` | `config_root` 573, `config_source` 1940 | opencode config mounts |
| `claude_config_dir` | `~/.claude` | `claude_root` 599 | claude config mounts |
| `pi_config_dir` | jail `pi/` if present else `~/.pi/agent` | `pi_root` 614, `pi_source` 633 | pi mounts |
| `pi_tmux_prefix` | `C-Space` | `cmd_pi` 1389 | tmux `set -g prefix` / `bind` |
| `web_password` | unset | `cmd_web` 1511, `chamber_cfg` 1578, `audit_container` 2739 | `opencode service set password`; required for chamber |
| `openchamber` | unset | `chamber_cfg` 1572 (also `fingerprint` 942 via `chamber_key`, `cmd_info` 2941) | `-v <extracted>:/opt/openchamber:ro -p BIND:PORT:3000`; AppImage extracted to `<cache>/openjail/openchamber/<key>` |
| `openchamber_bind` | `127.0.0.1` | `chamber_cfg` 1588 | published address |
| `openchamber_port` | 3000 | 1579 | host port; int 1..65535 else exit |
| `openchamber_autostart` | false | `start_server` 1335, 1341 | start chamber after the container (never in DRY) |
| `ports` | unset | `port_args` 1667, `parse_ports` 1644, `cmd_info` 2940 | `-p [ADDR:]HOST:PORT` (default addr 127.0.0.1; IPv6 bracketed); `port_check` binds a real socket (skipped in DRY) |
| `[env]` table | template: PYTHONUNBUFFERED, OPENCODE_DISABLE_FREE_MODELS, GIT_AUTHOR/COMMITTER_NAME/EMAIL | RA 1237, `start_server` 1327, `doctor_project` 1980, `cmd_info` 2910 | `-e K=V` (appended after `path`'s `-e PATH`; `--env` CLI items after toml items; HOME/USER dropped); `git_identity_problems` warnings |
| `[limits]` `memory` `memory_swap` `cpus` `pids` `shm` | host-derived: memory 3/4 RAM, swap = memory, cpus 3/4 host, pids 4096, shm 1g; `"none"` drops | `limit_args` 799 (also used for llm `[limits]`), `cmd_info` 2914, `audit` 2675, `cmd_info` text 3006 | `--memory --memory-swap --cpus --pids-limit --shm-size`; errors L804-840 |
| `[[mounts]]` `src` `dst` `rw` | rw false | `extra_mounts` 708, `cmd_info` 2902 | `-v <resolved src>:dst[:ro]`; missing src => exit |
| (whole file text) | | `fingerprint` 941 | label `openjail.fp` (any byte change of the toml, even a comment, changes fp) |

Other jail inputs: `config/Dockerfile` (+ every other file under `config/` except openjail.toml) => `project_image` L885 / `image_for` L905: tag `openjail-proj-<hash>:<sha1[:10]>`, `build [--pull=never if podman] --build-arg BASE=IMG -t TAG <jail>/config` when not built; `<jail>/opencode/`, `<jail>/pi/`; `<jail>/.git` => warning (L560).

### 3.2 LLM config (`llm.toml`; read only by `llm *`, `doctor_llm` L2376, `uninstall` L3370, completion L4787, `export --llm` via labels)
`[container]` keys (`LLM_CONTAINER_KEYS` L3441): `gpu` amd (amd|nvidia|nvidia-cdi|nvidia-host|none), `models_dir` `~/models` (absolute required for the volume source), `image` `openjail/llm:<backend>`, `port` 11435, `bind` `["127.0.0.1","docker0"]`, `control_port` 11436, `control` `host`|`jail`, `env` table. `[limits]` (same 5 keys, `limit_args(raw["limits"])`). `[instances.<name>] port` (conflicts with `[container] port`). `[models.*]` read only by the gate and by `complete_models`. Engine arguments: `-p ADDR:PORT:PORT`, `-v MODELS:/models:ro`, `--gpus all`/`--device nvidia.com/gpu=all`/nvidia-host devices+libs, env `OPENJAIL_LLM_CONTROL_ON_DATA=1`, `OPENJAIL_LLM_EXPECT_GPU=1`. Fingerprint `llm_fp` L3608 -> label `openjail.fp`.

---------------------------------------------------------------------------------------------------------------

## 4. Environment variables and host paths read

**Env vars**: `OPENJAIL_ENGINE` (L125), `OPENJAIL_ROOTLESS` 0|1 (L171), `OPENJAIL_CONFIG_DIR` (L573, 1938), `OPENJAIL_CLAUDE_CONFIG_DIR` (L599), `OPENJAIL_PI_CONFIG_DIR` (L614, 631), `OPENJAIL_DATA_DIR` (L1000), `OPENJAIL_LLM_CONFIG` (L3451, 3470, 4310, 4791), `OPENJAIL_PI_CONNECTOR_TARBALL` / `OPENJAIL_PI_HUB_TARBALL` / `OPENJAIL_PI_THEMES_TARBALL` (L349 via 369/374/388), `XDG_CACHE_HOME` (L277, 921, 1601, 2728, 3352, 3509), `XDG_DATA_HOME` (L1000, 4550), `XDG_CONFIG_HOME` (L3454), `HOME` via `Path.home()` (every default path), `TERM`, `COLORTERM` (L1399-1400, `cmd_pi` tty path), `_ARGCOMPLETE` (L4854; plus argcomplete's own `COMP_LINE` etc.), `PATH` (`shutil.which` docker, podman, ldconfig, nvidia-smi, openjail). Precedence for tool roots: `--config-dir` > env > toml > jail folder > `~` default.

**Host paths read/written**
- Data: `<data>/<hash>/{home,claude-home,pi-home,tmp,path}` (data = `$OPENJAIL_DATA_DIR` or `$XDG_DATA_HOME/openjail` or `~/.local/share/openjail`; `base.chmod(0o700)`); inside home: `.local/share|state`, `.cache`, `.config/opencode`|`.claude`|`.pi/agent` (prepare_home), `settings.json`, `subagents.json`, `extensions/pi-permission-system/config.json`, `.local/share/opencode/log/opencode.log`.
- Cache: `<cache>/openjail/{passwd-U-G,group-U-G,seccomp-podman-<sha10>.json,llm.toml,openchamber/<key>/}` (cache = `$XDG_CACHE_HOME` or `~/.cache`).
- Config: `~/.config/opencode` (default opencode root; its plugin/plugins subdirs are created, L587), `~/.claude/{settings.json,CLAUDE.md,agents,skills,commands,output-styles}` (CLAUDE_ENTRIES L46), `~/.pi/agent/{models.json,mcp.json,keybindings.json,AGENTS.md,AGENTS.override.md,CLAUDE.md,SYSTEM.md,APPEND_SYSTEM.md,agents,skills,prompts,themes,extensions/,subagents.json}` (PI_ENTRIES L49) + `settings.json` (read, rewritten into home), `~/.config/openjail/llm.toml`, `~/.local/share/openjail/llm-bench/`, host `git config`.
- System: `/proc/meminfo`, `/proc/self/mounts`, `/proc/net/fib_trie`, `/proc/net/tcp{,6}`, `/sys/fs/selinux/enforce`, `/proc/sys/kernel/unprivileged_userns_clone`, `/proc/sys/user/max_user_namespaces`, `/dev/kfd`, `/dev/dri/{renderD*,card*}`, `/dev/nvidia*`, `/etc/cdi`, `/var/run/cdi`, `/usr/share/containers/seccomp.json` (or engine-reported `SeccompProfilePath`), `os.sched_getaffinity`, `/bin/true` (doctor), `ldconfig -p`, `ss -Hltnp`, `SIOCGIFADDR docker0`.
- Repo-relative (`HERE`): `Dockerfile`, `pi/{package.json,package-lock.json,tmux.conf,patches/,check-themes.mjs}`, `llm/{llm.example.toml,gate/llm_gate.py,Dockerfile...}`, `Path(__file__)` (packed by `export`).

---------------------------------------------------------------------------------------------------------------

## 5. Engine output that is parsed (what a fake engine must answer)

Strings below are the literal argv elements. `E` = engine binary. "rc" = return code only.

| # | call (L) | template/filter | parse |
|---|---|---|---|
| 1 | `docker --version` (97) | | substring "podman" (shim detect) |
| 2 | `podman info --format {{json .}}` (110) | | JSON `.host.security.rootless`; kept for 5 |
| 3 | `podman info -f {{.Host.Security.Rootless}}` (177) | | `== "true"` |
| 4 | `docker info -f {{json .SecurityOptions}}` (180) | | substring `name=rootless` |
| 5 | `E info --format {{json .}}` (244) | | docker: used raw (`ServerVersion`, `CgroupVersion`, `LoggingDriver`, `SecurityOptions[]`, `Warnings[]`); podman: `.host.{security.{seccompEnabled,apparmorEnabled,selinuxEnabled,rootless,seccompProfilePath},cgroupVersion,logDriver,ociRuntime.name}`, `.version.Version` |
| 6 | `E version -f {{.Client.Version}}` (podman) / `{{.Server.Version}}` (1855) | | first two ints; rc!=0 => stderr last line, "permission denied" |
| 7 | `E info --format {{json .Runtimes}}` (3893) | | JSON keys, "nvidia" |
| 8 | `E image inspect -f {{json .Config.Env}} IMG` (862) | | JSON list, `PATH=` |
| 9 | `E image inspect -f {{.Id}} IMG` (894, 3182, 3199, 3673) | | string (hashed into project tag; compared) |
| 10 | `E image inspect -f {{json .Config.Labels}} IMG` (1156, 2004, 3148) | | JSON dict; keys `openjail.pi`, `openjail.pi.packages`, `.pi.themes`, `.pi.version`, `.pi.extra`, `openjail.claude`, `.claude.version`, `openjail.opencode`, `openjail.plugins`, `openjail.tmux`, `org.opencontainers.image.version`, `openjail.node.version`, `openjail.llm*` |
| 11 | `E image inspect -f {{index .Config.Labels "openjail.claude"}} IMG` (1216) | | `== "1"` |
| 12 | `E image inspect IMG` (1181, 1184, 902, 2386, 3987...) | | rc; (2831) full JSON `[0]`: `Id`, `Created`, `Size`, `Config.Labels` |
| 13 | `E image inspect -f {{index .Config.Labels "openjail.llm.gate"}} IMG` (3652) | | digit >= 4 |
| 14 | `E image inspect -f {{index .Config.Labels "openjail.llm"}} IMG` (3192) | | `== "1"` |
| 15 | `E ps -q [-a] --filter label=L` (974); L = `openjail.project=<hash>` or `openjail=1` | | ids split on whitespace |
| 16 | `E inspect ID...` (981) | | JSON list; `.Name` (lstrip `/`), `.Config.Labels`, `.State.Status` |
| 17 | `E inspect -f {{index .Config.Labels "openjail.fp"}} NAME` (961, 1997) | | string == fingerprint |
| 18 | `E inspect -f {{json .Config.Labels}} NAME` (1162) | | JSON; `openjail.tmux` |
| 19 | `E inspect -f {{.State.StartedAt}} NAME` (2854) | | `[:19]`, T->space |
| 20 | `E inspect -f {{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}} NAME` (`IPFMT` L1494, used 1525, 1519) | | string |
| 21 | `E inspect NAME` (2552) | | full JSON `[0]`: `Id`, `Config.{Image,User,Env,Labels}`, `HostConfig.{Privileged,Devices[PathOnHost,CgroupPermissions],GroupAdd,NetworkMode,PortBindings,PidMode,IpcMode,UTSMode,UsernsMode,CapAdd,CapDrop,CgroupParent,Memory,MemorySwap,NanoCpus,CpuQuota,CpuPeriod,PidsLimit,ShmSize,ReadonlyRootfs,Tmpfs,LogConfig.Type,SecurityOpt,ExtraHosts}`, `Mounts[Source,Destination,RW,Type]`, `NetworkSettings.Networks`, `AppArmorProfile`, `ProcessLabel` |
| 22 | `E network inspect N -f {{json .}}` (2597) | | `.Containers{id:{Name}}`, `.Options["com.docker.network.bridge.enable_icc"]` |
| 23 | `docker network inspect bridge -f {{range .IPAM.Config}}{{.Gateway}}{{end}}` (2141) | | string |
| 24 | `E image ls openjail-proj-<hash> --format {{.Repository}}:{{.Tag}}` (3080) | | whitespace-split, newest first; `rmi` all but first |
| 25 | `E image ls openjail/opencode --format {{.Repository}}:{{.Tag}} {{.ID}}` (3180) | | lines `ref id` |
| 26 | `E image ls openjail/llm --format {{.Repository}}:{{.Tag}}` (3275); `E image ls --format {{.Repository}}:{{.Tag}}` (3281) | | split; `rsplit(":",1)`; strip `localhost/`, `docker.io/`; `openjail-proj-*` retag |
| 27 | `E ps -a --filter label=openjail=1 --format {{.Names}}\t{{.Image}}\t{{.Status}}` (3338) | tab-separated | 3 fields |
| 28 | `E image ls --format {{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Size}}` (3341) and `... --filter label=openjail.llm=1 --format (same)` (3345) | tab | `ref, id, size`; regex `(openjail/opencode\|openjail/llm\|openjail-proj-[0-9a-f]+):` |
| 29 | `E volume ls --format {{.Name}}` and `E volume ls --filter label=openjail=1 --format {{.Name}}` (3350-3351) | | names starting `openjail-` |
| 30 | `E volume inspect openjail-llm-config` (3458) | | rc |
| 31 | `E images --filter label=openjail.llm.gate --format {{.Repository}}:{{.Tag}}` (3489) | | split, drop `<none>` |
| 32 | `E inspect -f {{.State.Running}} openjail-llm` (3691) | | `== "true"` |
| 33 | `E inspect -f {{index .Config.Labels "<name>"}} openjail-llm` (3639; names `openjail.llm.conf`, `openjail.fp`, `openjail.llm.gate`) | | string |
| 34 | `E inspect -f {{.Image}}\|{{.Config.Image}}\|{{index .Config.Labels "openjail.llm.llama_cpp"}}\|{{index .Config.Labels "openjail.llm.llama_cpp_commit"}} openjail-llm` (3665) | pipe-separated | exactly 4 parts |
| 35 | `E inspect -f {{.Image}} openjail-llm` (4553) | | string |
| 36 | `E exec NAME opencode service status` (1524, 1716, 2609) | stdout+stderr | regex `0\.0\.0\.0:(\d+)` then `:(\d{4,5})\b`, default 49374; substring `0.0.0.0` |
| 37 | `E exec NAME opencode pair` (1543) | | regex `http://\S+/auth/connect/\S+` (10x poll) |
| 38 | `E exec NAME cat /tmp/openjail-stage/opencode/opencode.json` (1485) | | JSON `["plugins"]` |
| 39 | `E exec NAME opencode debug config` (2206) | | `config_documents`: first `[` or `{` raw-decoded; list of `{type,path,info}` or one dict |
| 40 | `E exec NAME tmux -L openjail-pi -f /etc/openjail/tmux.conf list-windows -t pi -F #{window_index}\|#{window_name}\|#{pane_current_command}\|#{?pane_dead,dead,running}` (1361) | | lines split `\|` max 3 -> (index,name,cmd,state); rc!=0 => [] |
| 41 | `E exec NAME curl -sS -m 5 -o /dev/null -w %{http_code} URL/models` (2275) | | stdout code, rc -> CURL_ERRORS |
| 42 | `E exec NAME getent hosts host.docker.internal` (2136, 2358) | | first token |
| 43 | `E exec NAME env` (2361) | | `K=V` lines: http_proxy, https_proxy, no_proxy, all_proxy (case-insensitive) |
| 44 | `E exec NAME sh -c 't=$HOME/.openjail-doctor-$$; cp /bin/true $t && $t; ...'` (2353) | | rc |
| 45 | `E exec NAME sh -c <audit script>` (2524) | | lines `k: v` split on first `:`: `CapEff`, `NoNewPrivs`, `Seccomp`, `lsm`, `userns: allowed\|blocked`, `cg <file>` |
| 46 | `E exec openjail-llm sh -c <cgroup script>` (4166); `/opt/llama/llama-server --list-devices` (4609) | `== file` sections; "Available devices:" | |
| 47 | `E exec -e P=PW NAME sh -c 'curl -s -o /dev/null -w "%{http_code}" -u "opencode:$P" http://127.0.0.1:PORT/api/info'` (1792) | | `== "200"` |
| 48 | `E exec NAME sh -c 'pgrep -f ..'`, `'test -x ..'`, `'test -f ..'`, health curls (1712, 1757, 1772-1774, 1823) | | rc |
| 49 | `E exec NAME tmux ... has-session -t pi` (1392) | | rc |
| 50 | `E exec openjail-llm python3 -c 'import urllib.request ...'` (3956) / `llm_gate.py --check/--bench-args` (4259) | | rc / stdout JSON |
| 51 | `E run --rm --pull never TAG claude --version` (477, 3167) | | first whitespace token of stdout |
| 52 | `E save [-m] IMGS` (3213) | | stdout stream (gzip'd to file) |
| 53 | `E run -d ... IMG sleep infinity` / `sleep 300` (1331, 2330) | | rc; stderr last meaningful line (doctor/audit ProbeError) |
| 54 | `E run ... llm` (3990) | | rc, stderr text; "address already in use" hint |

Host-side parsed commands: `ss -Hltnp sport = :PORT` (regex `\(\("([^"]+)"`), `ldconfig -p` (`nvidia_host_libs`), `git config --get K`.
Fake-engine harness notes: `rootless()` calls #3/#4 unless `OPENJAIL_ROOTLESS` set; `engine()` calls #2 (+ #1 for the shim check) unless `OPENJAIL_ENGINE` set; `other_engine()` only returns an engine when its binary is on PATH (restrict PATH to one fake binary to disable the cross-engine paths).

---------------------------------------------------------------------------------------------------------------

## 6. Error / refusal paths (`sys.exit` with message, reachable from container commands)

Format: condition -> message start (L).

Parse / dispatch: `--claude`+`--pi` -> "--claude and --pi: choose one" (4871); claude + {opencode,web,logs,plugin,reload-opencode,export} -> "`X` is opencode-only (not available with --claude)" (4875); pi + same minus export -> "... --pi)" (4879); `-C` not a dir -> "project directory not found: " (4883); `exec` without args -> "usage: openjail exec COMMAND" (3293); python < 3.11 -> "openjail needs Python 3.11" (26, not testable here).
Project/config: `<jail>/workspace` not a dir -> "<jail>/workspace is not a directory (openjail init creates it)" (559); `OPENJAIL_ENGINE`/toml `engine` invalid -> "<why> = X: docker or podman" (130); `config_dir` explicit missing -> "config dir not found: " (582); claude -> "claude config dir not found: " (606); pi -> "pi config dir not found: " (623); mount src missing -> "mount source not found: " (711); `gpu` != amd -> "only gpu = amd is supported" (751); `path` not list of absolute strs -> "path in openjail.toml: a list of absolute folders" (879); `path` + PATH in env -> "openjail.toml sets both `path` and PATH" (881); `ports` not a list -> "ports in openjail.toml: a list" (1650); bad entry -> `ports in openjail.toml: <e>: "PORT", "HOST_PORT:PORT" or ...` (1657); ADDR without host port -> "... with an address, give the host port too" (1659); port busy -> "port <bind>:<port> is not available (...)" / "OpenChamber port ..." (1641); pi settings.json invalid -> "<file>: not valid JSON" (1121); not an object -> "<file>: expected a JSON object" (1123); `settings.json` or `subagents.json` in home is symlink/dir -> "<file>: expected a plain file" (1136, 1141).
`[limits]`: unknown key / not a table -> "[limits] in openjail.toml: known keys are cpus, memory, memory_swap, pids, shm" (804); memory/swap not a size -> "[limits] memory = X: use a size with a unit" (814); swap < memory -> "[limits] memory_swap (..) is RAM + swap: it cannot be below memory" (819); swap without memory -> "[limits] memory_swap needs memory" (822); cpus <= 0 / NaN -> "[limits] cpus = X: a number above 0" (829); pids -> "[limits] pids = X: a whole number above 0" (836); shm -> "[limits] shm = X: a size with a unit" (840). (Warning only: cpus > host -> stderr "warning: [limits] cpus = ..", clamped, L831.)
Images / engine: image missing -> "<img> not found in <eng>: openjail build, or openjail import" (1190); image only in other engine -> "<img> is in <o>, not in <eng> (separate image stores ..." (1188); claude image lacks label -> "<img> has no Claude Code: rebuild with `openjail build --claude`" (1218); pi -> "<img> has no Pi: rebuild with `openjail build --pi`" (1220); opencode + Pi-only image -> "<img> has no opencode (a Pi-only image ..." (1222); project runs under other engine -> "this project runs under <o> (names): stop it with `OPENJAIL_ENGINE=..." (1175); `run -d` rc!=0 -> "<eng> could not start the container (error above); a missing image is never pulled" (1332).
Container selection: `pick` with != 1 running and no NAME -> "name needed; running for this project (<TOOL>): <names|none>[ (also running: x; --x for it)]" (1300); `stop` (no name/flag) with none -> "nothing running for this project" (1435); `plugin` no stage json -> "no plugin entry found in /tmp/openjail-stage/opencode/opencode.json" (1489); `web` pw rejected -> "service at IP:PORT does not accept web_password; see: openjail logs" (1541); no link -> "could not build the link (ip=..); pair said:" (1549).
Chamber: claude -> "OpenChamber drives opencode (or Pi, through the connector), not Claude Code" (1734); no `openchamber` -> `no openchamber in openjail.toml: openchamber = "/path/to/OpenChamber.AppImage"` (1737); file missing -> "openchamber = '..' in openjail.toml: no such file" (1582); no password -> "openchamber needs web_password in openjail.toml" (1584); bad port -> "openchamber_port = X: a port number" (1587); AppImage not executable -> "<app> is not executable: chmod +x it" (1606); extraction failed -> "<app>: extraction failed or not an OpenChamber AppImage" (1616); container started without chamber -> "<name> was started without OpenChamber (openchamber set or changed since): openjail reload" (1758); pi image lacks connector -> "this image has no openchamber-pi-connector" (1773); connector timeout -> "openchamber-pi-connector did not come up (log above)" (1787); opencode password not accepted -> "the opencode service does not accept web_password: openjail logs" (1803); UI timeout -> "OpenChamber did not come up (log above; openjail chamber logs)" (1832).
Build/export/import: `--pi build` + `--plugin/--version` -> "--plugin/--version are opencode's: `openjail --pi build` makes a Pi-only image" (433); bad `--pi-package` -> "--pi-package X: expected NAME@X.Y.Z" (330) / "Pi itself is pinned" (332); tarball problems (355, 359, 362, 409, 450); `export --with-project` without config/Dockerfile -> "--project: no config/Dockerfile in this project" (3189); `--llm` not an llm image -> "--llm X: not an openjail LLM image" (3195); `save` fails -> "<eng> save failed" (3232).
doctor/audit: engine unusable -> "<eng> is not usable: run `openjail doctor`" (2794); no container -> "no container to audit: cannot prepare one: .." / "cannot start one: .." (2800, via ProbeError 2328/2333); exits 1 on any doctor FAIL (2460) / audit FAIL (2808); `uninstall` non-tty without `--yes` -> "not a terminal: run again with --yes to remove the above" (3387); exit 1 if removals fail (3411).
llm (all NP): no config -> "no LLM config: `openjail llm init` writes a template" (3525); config problems (3552-3596, 3633); older gate (3656); gate unreachable (3714); `init` exists -> "<path> exists (--force to overwrite)" (3727); template missing (3730); nvidia-host/CDI/toolkit checks (3843-3898); `models_dir not found` (3911); bind docker0 on podman w/o docker0 (3924); image missing (3988, 4318); run failed (3994); gate not answering (4007-4023); unknown instance (4091, 4196); reload/config/push/rollback/bench errors (4214-4286, 4309-4340, 4441-4530).
Uncaught (no message, traceback): malformed `openjail.toml` (TOMLDecodeError, L556); engine daemon down when `labelled()` runs `ps` with check=True (L974, e.g. every `serve`/`stop`/`join`); `export` without engine (L3180).

---------------------------------------------------------------------------------------------------------------

## 7. Existing coverage

**tests/podman/check.sh** (via `tests/podman/run.sh`: Debian 12/13 box, rootless Podman, real image, real engine; ~21 checks). Exercises: `init`; `doctor` (output lines, "engine: rootless Podman found" => `engine()` auto choice, `podman_rootless_ok`); `serve` (RA on podman: keep-id, seccomp profile, limits, host alias, identity mounts); `list`; `info --json` (engine.name, running[0].current_config True); `exec` (uid mapping, workspace file ownership, home exec, userns blocked, threads+git, getent host.docker.internal, reach of a host server on 0.0.0.0 / 127.0.0.1); `exec opencode service status`; `logs -n 1`; `audit --json` (no FAIL); `reload`; `stop`; `export` (images.tar.gz present, names docker-style, no leftover tags). Never touches: docker engine, claude, pi, build, import, gc, bash, join, run, opencode, web, plugin, chamber, reload-opencode, uninstall, llm, --dry-run, toml keys (default toml only), `--config-dir`, GPU, ports, mounts, limits overrides.

**tests/pi/run.sh** (34 assertions; real engine through `docker image inspect` in the script itself, a Pi image, scripted fake model `fake_openai.py`). Exercises, all with `--pi`: `init`; `pi -p` (non-tty direct path, `start_server`, `exec_opencode`); `info --json` (state.dirs `pi-home`); `stop --pi`; `serve --pi`; `exec` under `--pi` (node probe); `doctor --pi` stray-file warning (`pi_stray`); jail `pi/` folder as config root (models.json, settings.json, agents/, skills/, extensions/pi-permission-system/config.json ro mount); `pi_settings` (packages added, themes default `verdigris-nocturne`, user theme wins, `subagents.json` defaults incl. hub), `pi_clean_extensions` (planted extension removed), settings rewrite per start; `pi` under a pty via `script` (tmux session survives, plain `pi` reattaches, `--new`, `--continue` new window, `--list`, `--version` bypass, `stop` warns "ending 3 Pi window"). Not covered: `claude`, `opencode`, `reload` (any tool), `bash`, `join`, `run`, `web`, `plugin`, `chamber` (`tests/pi/openchamber_check.py` is a manual Playwright script, not CI), `build` (any), `export/import/gc/uninstall`, dry-run, mixed-tool coexistence (`follow_running`, `running_tools`, `other_engine_guard`).

**tests/completion.sh** (offline, needs argcomplete; 14 `t` cases + 2 fallback): subcommand prefixes (`ser`, `re`, `llm u`), choices (`llm build --backend`, `build --claude-channel`), `--gpu amd ser`, `-C` dir completion, `plugin ` -> add, `info --s`, `import` file completion, llm model/instance names from `OPENJAIL_LLM_CONFIG`, container names from `list` (if any running), no-argcomplete fallback. Covers `build_parser` + `set_completers` + `complete_*` only. Not covered: any command behaviour.

**Gaps vs sections 1-6** (what the new tests must add): every command except those listed above; all `--dry-run` output; all TOOL branches for opencode and claude and the opencode-only gating; every toml key; all `[limits]`/`ports`/`path`/`mounts` errors; fingerprint warning; `pick`/`follow_running`/`running_tools` with several tools; other-engine guard; `import`/`gc`/`uninstall` parsers; chamber.

---------------------------------------------------------------------------------------------------------------

## 8. Suggested test matrix

Tags: **[golden]** = `--dry-run` output alone checks it (normalise container name, hash, fp, uid, host limits by setting explicit `[limits]`, `OPENJAIL_ENGINE`, `OPENJAIL_ROOTLESS=0`, `OPENJAIL_DATA_DIR`, `XDG_CACHE_HOME`); **[fake]** = scripted engine: an executable named `docker` first (only) on PATH, logs argv to a file, answers `--version`, `info`, `ps`, `inspect`, `image inspect/ls`, `exec` from a JSON state (formats in section 5), `OPENJAIL_ENGINE=docker OPENJAIL_ROOTLESS=0`; **[unit]** = import (below) and call; **[real]** = real engine only.

Import recipe (no import-time side effects: only constants/defs; `main()` is guarded; `tomllib` import is the only check):
```python
import importlib.util as u, importlib.machinery as m
l = m.SourceFileLoader("openjail", ".../openjail"); mod = u.module_from_spec(u.spec_from_loader("openjail", l)); l.exec_module(mod)
```
(use `python -B`: the loader would otherwise write `__pycache__` next to the script; `spec_from_file_location` returns None without a `.py` suffix.) Globals to reset per test: `DRY, READONLY, PRJ, TOOL, TOOL_FLAG, ENGINE, ENGINE_WHY, _PODMAN_INFO, _ROOTLESS, _INFO, _LLM_SOURCE, _LLM_TEXT, INFO_ARGS`. `PRJ` can be built with `mod.Project(Path(jail))`.

### A. Parsing, dispatch, harness selection
1. [unit] `build_parser()` accepts every subcommand/option in 1.0-1.4 (`--help` exits 0 for each of the 27 + 15).
2. [golden] `--claude --pi serve` -> exit "choose one" (4871).
3. [golden] `--claude <c>` for c in opencode, web, logs, plugin add x, reload-opencode, export -> exit "opencode-only (not available with --claude)".
4. [golden] `--pi <c>` same 6; `--pi export` is NOT refused.
5. [golden] `-C /nonexistent serve` -> "project directory not found".
6. [golden] `-C <jail>` vs cwd inside `workspace/sub` -> `-w /workspace/sub` (Project.workdir L564); plain dir (no toml) -> workspace = the dir, no cfg; jail with `.git` -> warning on stderr.
7. [golden] argv split: `opencode --help`, `exec ls -la`, `pi -p hi`, `claude --version` pass REST through; **pin the current bug** `-C pi serve`, `-e exec=1 ...` (or fix first).
8. [unit] `slug`, `phash` (stable sha1[:8] of path), name = `openjail[-claude|-pi]-<slug>-<4hex>` pattern.
9. [golden] workspace dir missing (`<jail>/workspace` removed) -> exit (559).
10. [golden] `OPENJAIL_ENGINE=bogus` -> exit (130); toml `engine = "podman"` honoured when env unset; env wins over toml.

### B. Container start (RA) per tool, golden
11. [golden] `serve` opencode, default toml: full line of 1.2 (label tool=opencode, role=server, `-d IMG sleep infinity`, followed by `exec .. sh -c SEED true` and `exec .. opencode service start`).
12. [golden] `--claude serve` / `claude`: name prefix `openjail-claude-`, label tool=claude, home `.../claude-home`, no SEED exec, no `service start`, prints NAME (stdout) then (claude) `exec -i -w /workspace NAME claude`.
13. [golden] `--pi serve` / `pi -p x` / `pi --version`: prefix `openjail-pi-`, `.../pi-home`, `exec ... pi ...`; non-tty path.
14. [golden] `opencode a b` (role tui, `-i`, `sh -c SEED 'exec opencode "$@"' opencode a b`); with `OPENJAIL_...` tty absent.
15. [golden] `run`, `join`, `join NAME`, `bash`, `bash NAME`, `exec ls -la` (`-i` vs `-it`), `logs -n 5 -f`, `reload-opencode`, `web`, `web` + `web_password`, `plugin add a b`, `stop`, `stop NAME`, `--pi stop`, `--claude stop`, `list`, `list -a`, `gc --days 3`, `import f.tar.gz`.
16. [golden] reload with no running tools -> one `run` + exec lines; `--pi reload`.
17. [golden] fingerprint (`openjail.fp`) changes with: toml text, config-root entry names and small-file contents, chamber AppImage key, pi `settings.json`; unchanged by dotfiles in the config root. Also differs per tool (opencode vs claude vs pi) with the same inputs. (pins identity decisions for the refactor)
18. [unit] `fingerprint(a)` same assertions without the CLI.
19. [golden] `-e FOO=1 -e HOME=x` -> `-e FOO=1`, note "ignoring HOME: managed by openjail" on stderr; toml `[env]` first, CLI after; `-e PATH=..` plus toml `path` -> exit 881.
20. [golden] `[[mounts]]` ro and `rw = true`, missing src -> exit; `~` expansion.
21. [golden] `ports` forms: `"5173"`, `"8080:80"`, `"127.0.0.1:8080:80"`, `"[::1]:8080:80"`, `0.0.0.0:80:80` (stderr note "beyond this host"), int entry, invalid forms (each exit text in section 6). [unit] `parse_ports` table.
22. [golden] `path = ["/tools/bin"]` -> `-e PATH=/tools/bin:<default PATH>`; string form; invalid forms.
23. [golden] `[limits]`: defaults vs explicit memory/swap/cpus/pids/shm, `"none"` for each, `-1` swap, cpus > host (warning), all error texts. [unit] `limit_args(cfg)`, `size_bytes`, `host_limits` (with `/proc/meminfo` stubbed).
24. [golden] `--gpu amd` and toml `gpu = "amd"` (needs `/dev/kfd` etc.: unit with patched `Path`/`rootless`); `gpu = "x"` -> exit 751.
25. [golden] `config/Dockerfile` present: dry-run prints `build [--pull=never] --build-arg BASE=IMG -t openjail-proj-<hash>:<tag> <jail>/config` before `run`, run uses the project tag; tag changes with any file under `config/` but not with openjail.toml.
26. [golden] config roots: jail `opencode/` folder, `--config-dir`, `OPENJAIL_CONFIG_DIR`, toml `config_dir` (relative to `config/`), precedence order; same for claude (`OPENJAIL_CLAUDE_CONFIG_DIR`, `claude_config_dir`) and pi; ro mount lines per entry; claude only mounts `CLAUDE_ENTRIES` that exist; pi extension folders mount file by file (logs/ excluded).
27. [golden] podman engine variants (`OPENJAIL_ENGINE=podman`, `OPENJAIL_ROOTLESS=1|0`): `--userns=keep-id`, seccomp profile arg (reads `/usr/share/containers/seccomp.json` or stubbed), uid mapping (rootless docker -> 0:0), `--add-host` forms (docker0 present / podman < 4.7 / default) via stubs of `iface_ipv4`, `engine_version`.
28. [golden] chamber: `openchamber`+`web_password`+`openchamber_port`+`openchamber_bind` (0.0.0.0 prints note), `-v <extracted AppImage>:/opt/openchamber:ro -p ..:3000`; claude gets none; `chamber` start prints "would start OpenChamber in NAME: URL"; `chamber stop|status|logs` with pi/opencode; errors (no key, no password, bad port, missing file).
29. [golden] `audit --dry-run` single line role=audit; `uninstall` with empty fake state (`nothing to remove` / `(dry run: nothing removed)`); `llm build/down/logs` lines; `llm up/status` without config -> "no LLM config".
30. [golden] `build` argument matrices once network is stubbed (patch `fetch`, set `OPENJAIL_PI_*_TARBALL`): default, `--version`, `--plugin a --plugin b`, `--plugin ''`, `--claude --claude-channel latest --claude-version 1.2.3`, `--pi`, `--pi-package n@1.0.0` (implies pi), `--pi build` (Pi-only: tags `pi-<ver>`, label `openjail.opencode=0`, `--plugin` refused), `--image X` single tag.

### C. Fake-engine scenarios (running-container state)
31. [fake] `serve` with nothing running: sequence `ps -q`, [other engine absent], `image inspect IMG`, `run -d ...`, `exec SEED`, `service start`.
32. [fake] `serve` with one opencode container running (labels tool absent, fp equal): prints `already running: NAME`, no `run`; fp different -> stderr warning with `openjail reload` / `--claude reload` / `--pi reload`.
33. [fake] `opencode` with running container: `exec -w WD NAME opencode REST`; with `-e/--gpu/--config-dir` -> stderr "container already running; ... ignored".
34. [fake] `join`/`bash`/`logs`/`web`/`plugin`/`reload-opencode`/`exec`: zero running -> exit "name needed; running for this project (opencode): none"; two running -> lists both; one running + NAME arg.
35. [fake] mixed tools: claude + pi running, no flag: `exec`/`bash` follow? (exactly one other tool: yes; two others: error with hint "(also running: claude, pi; --claude for it)" — note hint uses `other[0]`); `--pi exec`; `opencode` unaffected by other tools' containers; `stop` (no flag) stops all three, `--claude stop` only claude, `stop NAME`.
36. [fake] containers without `openjail.tool` label count as opencode (project_containers, other_engine_guard, running_tools, list).
37. [fake] `reload`: running opencode+pi -> per tool `stop` then new `run`, image arg not leaked (`a.image` restored); `--pi reload`; stop failure propagates (check=True).
38. [fake] pi windows: `list-windows` output (1 and 3 lines, dead pane) -> stop/reload stderr "ending N Pi window(s)"; `pi --list` formatting (`0  pi  running`, `(cmd)` suffix rule).
39. [fake] `pi` tty path (needs pty): has-session rc 0/1 -> `new-session -d` + `set -g prefix` + attach; `--new`/args -> `new-window`; `openjail.tmux` label missing -> note + direct exec; COLORTERM truecolor -> `set -as terminal-features`.
40. [fake] other-engine guard: second fake engine binary (`podman`) with a running project container -> exit "this project runs under podman"; image only in other engine -> exit "is in podman, not in docker".
41. [fake] image checks: missing image -> exit 1190; claude image label != 1 -> 1218; pi label -> 1220; Pi-only image with opencode -> 1222; `image inspect` Id/labels templates exactly as in 5.
42. [fake] `serve` where `run -d` returns rc 1 -> exit 1332.
43. [fake] `web`: status with/without `0.0.0.0`, password flow (`service set password`, `restart`), 200/!200 on the probe (patch `web_accepts`), pair output regex, failure exits; rootless warning.
44. [fake] `plugin add`: stage json present/absent; exit 1489; output text.
45. [fake] `chamber start/stop/status/logs` full exec sequences for opencode and pi (`connector_start` health ok/never, `opencode_password` 200 vs not, `chamber_launch` env list); `openchamber_autostart` in `serve` for opencode and pi.
46. [fake] `doctor`: engine versions (docker 20.10 / 19 / podman 4.9 / 3), permission denied, rootless INFO, selinux, `doctor_project` warnings (config files in `config/`, placeholder git identity, gpu), running container fp mismatch, image labels per tool (PASS/FAIL/INFO lines), throwaway container creation/removal (`run -d .. sleep 300`, `rm -f`), providers (`debug config` JSON list vs single doc, localhost baseURL FAIL, ollama without baseURL, curl rc mapping, proxy hints), pi models.json probes, exit code 1/0.
47. [fake] `audit`/`audit --json`: feed an `inspect NAME` JSON for a good container (all PASS) and one per FAIL/HOST/PART rule R1-R16 (+pids, shm, seccomp, lsm, user); exit code; JSON schema `openjail-audit/1`.
48. [fake] `info` / `info --json` / `--sizes`: states with none/some running, other-engine listing, missing image, project image built/not built, pi/claude text variants; schema `openjail-info/1`; READONLY guarantees (no file created: assert data dir and cache untouched, no `plugin` dir created).
49. [fake] `list` / `list -a`: rows from both engines, table alignment, missing tool/role labels.
50. [fake] `gc`: tmp tree with old/new files and dirs (real FS), `image ls` returning 3 tags -> `rmi` of tags[1:], in-use failure message.
51. [fake] `export`: `image ls` + `inspect` answers; docker vs podman (`tag docker.io/..`, `save -m`, `untag`); `--with-project`, `--llm IMG` (label check, error); fake `save` emitting bytes -> tar members (`README.md`, `openjail`, `images.tar.gz`, `llm/`, `project/...`) and README text (Image contents line per `image_summary` variant: opencode+claude+pi labels, llm image, project image); `save` rc != 0 -> exit and output removed.
52. [fake] `import`: `load -i`, llm image note, no-jail message, retag of foreign `openjail-proj-*` (names with `localhost/`, `docker.io/`).
53. [fake] `uninstall`: all five listing templates (tab-separated), `--yes`, `--keep-data/--keep-config`, non-tty refusal, failure count exit 1, interactive y/n (patch `input`/isatty); real `rmtree` only on temp dirs.
54. [fake] `labelled` robustness: `ps` rc!=0, vanished container (inspect partial JSON), invalid JSON; document the daemon-down traceback (pin or fix).
55. [fake] `info`/`doctor` with `OPENJAIL_ROOTLESS` unset: answers to #3/#4 decide `rootless()`.

### D. Pure functions [unit]
56. `strip_jsonc` (comments in strings, trailing commas, unterminated), `find_key`, `config_documents` (list / dict / garbage / prefix text), `merged_config`, `model_provider`, `provider_urls`, `no_proxy_covers`.
57. `git_identity_problems` (typo key, partial set); `env_args`; `size_bytes` table ("8g", "512m", "1.5GiB", "x"); `human` (the later definition, L3325, is the live one).
58. `is_pi_extension`, `pi_entries` (ts file, folder with index.ts, config folder with logs/ and dotfiles), `pi_stray` (config.json hint, dotfiles skipped, loose extensions files), `pi_uninstallable` (npm:, git:, https, github.com, dict form), `pi_extra`/`PI_SPEC`, `pi_tree_hash`, `pinned_tree` (local tarball via env; symlink/.. entries; wrong hash; two tops).
59. `pi_settings` (tmp home: packages merged without duplicates, user `{"source":..}` entries, themes default only when image label present, subagents.json defaults vs hub defaults vs user file present, permission default written/not written when mounted, symlink/dir refusal, invalid JSON exit); `prepare_home` stale-stub removal, `pi_clean_extensions`, `drop_stubs`.
60. `parse_ports`, `port_check` (bind a real socket; DRY returns), `chamber_cfg` (check=True/False), `chamber_key`, `chamber_url` (wildcard bind uses `primary_ip`), `chamber_extract` (fake AppImage script that creates `squashfs-root/openchamber`, `resources/app.asar`).
61. `fingerprint`, `config_entries` per TOOL, `config_root`/`claude_root`/`pi_root` precedence and exit texts, `config_source`/`pi_source`, `prepare_plugin_dirs` (not in DRY/READONLY), `identity_mounts`/`identity_paths` (uid 0 ordering), `seccomp_args` (podman profile transform into temp cache; docker => []), `userns_args`, `container_ids`, `host_alias_args` variants, `gpu_args`, `amd_access_hint`, `podman_runtime_problem`.
62. `engine()` selection order (env, toml, rootless podman, docker, podman) with stubbed `shutil.which`/`subprocess.run`; `podman_shim`; `other_engine`.
63. `Project` (jail discovery by walking up, workdir for nested start dirs, symlinked workspace, malformed toml -> TOMLDecodeError pinned).
64. `info_text` over crafted info dicts (all branches); `image_summary`; `enforced`; `sensitive_source`; `fs_type`; `tcp_listeners`/`local_ips`/`nvidia_host_libs` with fixture text; `Report`/`Audit.say` output format.
65. LLM: `llm_config(text, where)` every validation branch (3552-3596) and defaults; `llm_fp`; `llm_cache_ram`, `llm_init_host`; `llm_run_args` (patched engine/gateway/FS; per gpu mode; binds; instances; control=jail env); `batched_bench_args`; `bench_gpu_summary`; `fmt_gpu`/`fmt_request`; `llm_source` (env file / volume / legacy + notes); `nvidia_toolkit_check`; completion helpers (`complete_*`, `llm_completion_text`).

### E. Real engine only
66. [real] Docker rootless/rootful `serve` + `exec id -u` uid mapping (check.sh covers podman only).
67. [real] `claude` and `pi` interactive sessions: tty allocation, tmux attach, signals (pi suite partially covers).
68. [real] `build` (network, Dockerfile content, labels), `export`->`import` round trip across engines, `uninstall --yes` on a scratch engine.
69. [real] `web` reachability, `chamber` end to end (Playwright script), GPU passthrough, `port_check` against a really bound port, `ss` output parsing, noexec data dir (`doctor`), `audit` on both engines (check.sh covers podman audit only), `llm up/status/bench`.

Count: 69 numbered cases (many are families of 5-40 assertions; ~25 golden, ~25 fake, ~10 unit families, 4 real).

### Existing-bug / dead-code notes to pin or fix before the refactor
- `dir_size` (L2814 and L3316) and `human` (L2500 and L3325) are each defined twice; the later definition wins at call time (audit's `human()` therefore prints "5.0 GiB", `info --sizes` gets 0 instead of None for unreadable dirs). The first pair is dead.
- `STATE_NAMES` (L1004) is never read.
- `main` argv split on any `opencode|claude|pi|exec` token (see 1.0).
- `--dry-run` is not honoured by `init`, `export`, `doctor`, `info`; `build` still downloads; dry runs write `passwd-U-G`/`group-U-G` (and, on podman, the seccomp JSON) into the cache.
- `pinned_tree` always uses `PI_CONNECTOR_URL` (a generic codeload template) for the hub and themes too (works, misleading name).
- `cmd_chamber` calls `follow_running()` and later `pick(None, follow=True)` (redundant).
- `shutil.rmtree(onerror=...)` in `cmd_uninstall` (L3407) is deprecated since Python 3.12.
- malformed `openjail.toml`, or an unreachable engine daemon in `labelled()`, produce tracebacks rather than messages.
- `pick()` hint names only `other[0]` even when several other tools run.
