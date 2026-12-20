# One container per project: audit and plan

**Status (2026-12-18): implemented on the branch `merge-harness-containers`**, sections 1 to 11, against the fake engine
only (nothing has run on a real Docker or Podman yet). Where the implementation differs from this plan: opencode's
deny rules use its `policies` in a system config (`/etc/opencode/opencode.json`), not per-path `permission` rules;
the generated Claude Code managed settings carry the image's own keys; `chamber stop` has no `--all`. The "Not
verified" list below still stands, to check on a real host.

Branch `merge-harness-containers`. Written against main `21392e6` (2026-12-10), refreshed against main `e79bbbe`
(2026-12-17): function names are those of the `openjail` script at that commit, and the four decisions that were
open are settled (section "Decisions").

## Goal

Today each harness (opencode, Claude Code, Pi) gets its own container and its own home for a project. Replace that
with one container per project, one home, every harness the image holds available in it.

Why (operator, 2026-12-10):

1. **Tools installed in `$HOME` break across harnesses.** A venv in `/workspace` that points at a uv-managed Python
   (`~/.local/share/uv`), or Playwright's browsers (`~/.cache/ms-playwright`), exist only in the home of the harness
   that installed them; the same paths are missing in the other containers.
2. **One harness cannot run another.** Claude Code is the way to use a Claude subscription without per-token billing;
   having it hand work to opencode or Pi (local model) is a reasonable workflow, impossible across containers.
3. **OpenChamber collides on its port.** An image with opencode and Pi: `openjail run` starts OpenChamber on
   `openchamber_port` for opencode, and `openjail pi` then cannot start Pi's (port in use) until the other container
   is stopped by hand.

## What it costs (accepted trade-offs, to document)

- **Credentials share a home.** Claude Code's login (`~/.claude.json`, `~/.claude/`), Pi's `auth.json` and opencode's
  provider keys become readable by any agent in the jail. Goal 2 requires it: a harness started by another runs as the
  same user in the same container. Section 10 adds deny rules in each harness against accidental reads; a determined
  agent still gets them (same uid). The egress allowlist is what limits where they could go.
- **One cgroup for all.** `[limits]` (memory, pids, cpus, shm) now bound the harnesses together; before, each container
  had its own. Several busy sessions hit the limit sooner.
- **`reload`/`stop` act on every harness of the project**: they recreate or stop the one container, ending running
  Pi tmux windows, Claude Code sessions and the opencode service together.

## Current design, where the harness decides

The harness travels on the parsed arguments: `a.tool` and `a.tool_flag`, set by `set_tool` from `--claude`/`--pi` or
the `claude`/`pi` subcommands (it was a module global until 2026-12-13). It is read in about 60 places and decides two
different things, which the change separates:

- **A. Container identity and home** (goes away): `TOOL_HOMES`, container name prefix and `openjail.tool` label
  (`run_args`), `project_containers`, `running_tools`, `follow_running`, `pick`, `other_engine_guard`, `state_dirs`,
  `cmd_reload` (which gives each harness its own copy of the arguments), `cmd_stop`, `project_running` (info),
  `cmd_list`.
- **B. Which harness a command runs or checks** (stays): `exec_opencode` (execs `TOOL`), `cmd_pi`/`cmd_claude`,
  `doctor` and `info` subject, image checks in `run_args` (`openjail.claude`/`openjail.pi` labels), `cmd_build`
  flags, `OPENCODE_ONLY`.

## Changes, by area

### 1. Container identity (`run_args`, `project_containers`, `pick`, `follow_running`, `running_tools`)

- One name prefix (`openjail-<project>-<hex>`); the `openjail.tool` label is replaced by `openjail.tools` listing the
  harnesses in the image (from its labels: opencode unless `openjail.opencode=0`, `openjail.claude=1`, `openjail.pi=1`).
- `project_containers` returns the project's container whatever the harness; `follow_running`, `running_tools` and
  the "also running: --pi for it" hints in `pick` disappear.
- `other_engine_guard`: per project, not per tool.
- Image checks in `run_args` move from "the container's harness" to "the harness this command runs": `openjail
  claude` on an image without Claude Code still refuses, with the same message.

### 2. Home and state (`TOOL_HOMES`, `state_dirs`, `prepare_home`, `STATE_NAMES`)

- One home: `<data>/<hash>/home`. `TOOL_HOMES` and `STATE_NAMES` go.
- `prepare_home` today cleans and creates the mount stubs of one config dir (`.config/opencode`, `.claude` or
  `.pi/agent`) and writes Pi's settings when the harness is Pi. Merged: it does this for every harness in the image,
  and `pi_settings` runs whenever the image has Pi.
- The opencode seed (`SEED`: baked plugins copied into the home) runs once per home as today.

### 3. Config mounts and fingerprint (`config_entries`, `config_mounts`, `fingerprint`, `tool_root`, `tool_source`)

- Mounts become the union over the image's harnesses. Container paths do not collide (`~/.config/opencode/*`,
  `~/.claude/<CLAUDE_ENTRIES>`, `~/.pi/agent/<PI_ENTRIES>`).
- The fingerprint covers every mounted config root and Pi's `settings.json`, so a change to any harness's config
  says "reload".
- A harness whose config root is missing keeps today's behaviour (runs on its defaults; `doctor` warns).

### 4. Starting (`start_server`, `cmd_opencode`, `cmd_claude`, `cmd_pi`)

- `start_server`: one container (`sleep infinity`, as today for every harness); then, if the image has opencode, the
  seed and `opencode service start`; OpenChamber autostart per section 6.
- `cmd_opencode` (the throwaway `run --rm` TUI when nothing runs) becomes "start the project container, exec opencode",
  like `cmd_claude` (decided: the throwaway `role=tui` container goes). `-e`, `--gpu` and `--config-dir` given to it
  apply when it creates the container and are ignored with the existing note when one runs.
- `cmd_pi` (tmux) and `cmd_claude` unchanged apart from `start_server`.

### 5. Stop, reload and lifecycle (`cmd_stop`, `cmd_reload`, `warn_pi_windows`)

- `stop`/`reload` act on the one container. `--claude`/`--pi` on them are accepted and ignored with a note (no
  breakage of existing scripts).
- `reload` must say what it ends: Pi windows (`warn_pi_windows`, existing), and running Claude Code sessions
  (new: list `claude` processes in the container), opencode's running sessions (the service).

### 6. OpenChamber: one instance per harness (`chamber_cfg`, `chamber_run_args`, `chamber_start`, `chamber_launch`, `cmd_chamber`)

Two OpenChamber instances in the same container, one attached to the opencode service, one to the Pi connector:

| | opencode instance | Pi instance |
|---|---|---|
| started by | `openjail chamber` | `openjail --pi chamber` (as today) |
| host port | `openchamber_port` (default 3000) | new `openchamber_pi_port`: no default, required in `openjail.toml` when `openchamber` is set and the image holds opencode and Pi (an error at start names the key); checked like `openchamber_port` and different from it |
| port in the container | 3000 (`OC_PORT`) | new, e.g. 3001 |
| data dir | `~/.config/openchamber` (as today) | `~/.config/openchamber-pi` via `OPENCHAMBER_DATA_DIR` (read by OpenChamber 2.7.2, `server/index.js`) |
| log | `OC_LOG` | new `openchamber-pi-ui.log` (the connector keeps `OC_PI_LOG`) |
| process match | `OC_PGREP` | needs the port in the pattern: both run the same `cli.js serve` |

- Ports are published when the container is created: with Pi and opencode in the image, both ports are checked
  (`port_check`) and published at start, even if only one instance is used. A Pi-only image keeps using
  `openchamber_port` for Pi (no change for those configs).
- `CHAMBER_SEED` writes into the instance's data dir, not a fixed `~/.config/openchamber`.
- `openchamber_bind`, `web_password` and the AppImage mount stay shared.
- `openchamber_autostart` (decided): starts the instance of the harness the command runs (`openjail run`, `serve`,
  `opencode`: opencode's; `openjail pi`, `--pi serve`: Pi's; `openjail claude`: none), when the container is created
  and when a later command of the other harness finds its instance stopped.
- `status`/`stop`/`logs` take the instance from `--pi` (default: opencode's; Pi's on a Pi-only image).
- Claude Code: OpenChamber does not drive it; unchanged.

### 7. Migration of existing projects (new, runs once per project)

Existing projects have up to three homes. On the first start with the new version, containers of the project made by
an older openjail (label `openjail.tool`, or a name with the `openjail-claude-`/`openjail-pi-` prefix) are stopped
first (decided), after saying which ones and what ends with them (`warn_pi_windows`, as `reload` does). Then:

1. Keep `home/` as the base.
2. From `claude-home/` and `pi-home/`, move every entry that `home/` lacks (`.claude/`, `.claude.json`, `.pi/`...).
   Directories present in both (`.cache`, `.local/share`, `.config`) are merged file by file, never overwriting;
   files present in both stay where they are (examples: `.gitconfig`, `.bashrc`, `.local/state/openjail-seeded`).
3. Pi's OpenChamber data (`pi-home/.config/openchamber`) goes to `home/.config/openchamber-pi`, so each instance keeps
   its settings and paired devices.
4. Rename the leftovers to `claude-home.merged/` and `pi-home.merged/`, print what was left there and why, and leave
   symlinks `claude-home -> home`, `pi-home -> home` so an older openjail started on this project afterwards still
   finds its state (it would otherwise create empty homes and look logged out). These links sit in the project's
   state folder, which is not mounted into the container; `home_path`'s refusal of symlinks is about what is under
   the home.
5. Write a marker (`<hash>/merged`) so it runs once.

Nothing is deleted. `uninstall` removes the `.merged` folders with the rest. The move happens on the host inside
folders an agent could write: it must not follow symlinks found in the old homes (move entries with `os.rename` or
copy them as links; never read through one), in the spirit of `home_path`.

### 8. Commands that report (`cmd_info`, `cmd_list`, `doctor_project`, `doctor_image`, `audit_container`)

- `info`: one home; state dirs list (`home`, `tmp`, the `.merged` leftovers if any); config roots of every harness;
  OpenChamber ports for each instance.
- `list`: column `TOOLS` (from `openjail.tools`) instead of `TOOL`.
- `doctor`: checks the config root of every harness in the image (today: the active one); providers per harness as
  today (`doctor_providers`, `doctor_pi_providers`).
- `audit`: a new INFO line that credentials of all harnesses share the home; `R5` service checks unchanged.
- `git_identity_problems`: its hint about "each agent's own home" becomes wrong; reword.

### 9. Cross-harness use (goal 2): what works after the merge, what is left to the user

- In the container: `opencode run "..."` (uses the running service), `pi -p "..."` (print mode, outside tmux), `claude
  -p "..."`. Each sees the same config, credentials and workspace.
- Not openjail's job, to document: Claude Code's permissions must allow those commands (its `settings.json`), and
  the calling agent's prompt must say when to use them. An agent setup converted for Claude Code could provide that later.

### 10. Hardening: each harness denies the credential files (new)

The jail is the boundary; this is a guardrail inside it. Since all harnesses share one home after the merge, openjail
writes deny rules into each harness's own permission config, so that an agent does not read or print a credential
file by accident (a `grep -r` over the home, "show me your config", a debug dump into a log or a commit). It does
not stop an agent that sets out to read them: every harness checks its own tools and the shell commands it can parse,
and none sees a Python or Node script that opens the file itself. Documented as such ("hygiene, not isolation").

Denied paths (default set, read and write; each harness reads its own credentials in its own process, not through its
tools, so denying them does not break sign-in; to check per harness):

| Harness | Credentials |
|---|---|
| Claude Code | `~/.claude/.credentials.json`, `~/.claude.json` |
| opencode | `~/.local/share/opencode/auth.json` |
| Pi | `~/.pi/agent/auth.json` |

Plus the files openjail itself places in the home that hold secrets, if any (to list during implementation).
Every harness gets the whole list, its own files included.

Where the rules go, per harness:

- **Claude Code**: the user's `settings.json` is mounted read-only from the host (`CLAUDE_ENTRIES`), so openjail
  cannot add to it. Use the managed settings file instead (Linux: `/etc/claude-code/managed-settings.json`, to
  verify), generated per container and bind-mounted read-only; managed deny rules merge with the user's and cannot be
  re-allowed by them. Rules: `Read(...)` and `Edit(...)` per path (absolute: `//home/...` syntax). Claude Code also
  applies Read denies to the file commands it recognises in Bash (`cat`, `head`, `tail`, `sed`, `tee`, redirections).
  Its OS sandbox (`sandbox.filesystem.denyRead`) would enforce this for every command, but it needs bubblewrap and
  unprivileged user namespaces, which the jail's seccomp profile blocks; without `failIfUnavailable` it silently runs
  unsandboxed. Not used; not worth opening namespaces for.
- **Pi**: `pi-permission-system`'s cross-cutting `path` rules (all tools and bash tokens, symlink-resolved).
  `pi_settings` already writes `extensions/pi-permission-system/config.json` when the user has none
  (`PI_PERMISSIONS_DEFAULT`); add the `path` denies there. When the user mounts their own config, write a merged copy
  (theirs plus the denies, ours last) instead of mounting theirs, as for `settings.json`. Check how `path` composes
  with per-agent frontmatter `permission:` (most-restrictive-wins per the extension's docs: a deny should hold).
- **opencode**: `permission` in the config. `external_directory` covers file tools only; bash patterns match the
  command text. Not verified on 2.2.0: per-path `read`/`edit` rules, and how to add rules without touching the user's
  mounted `opencode.jsonc` (an extra config file through `OPENCODE_CONFIG` or similar, merged with theirs; check that
  a later user rule cannot re-allow, since opencode's last matching rule wins).

Config key: `[hardening] deny_credentials = true` (default on), plus `deny_paths = [...]` for the user's own
additions (e.g. a mounted `~/.ssh`), applied to every harness the same way. `doctor` reports which harnesses got the
rules (and why one did not: user config not mergeable, harness not in the image). `audit` gets an INFO line.

Tests: generated configs per harness (unit level, no model); in the Podman bench, each harness's own read tool is
refused on `auth.json` (scripted: Pi with the fake model, Claude Code and opencode only if stub-able), and each
harness still signs in.

### 11. Tests and docs

- Tests:
  - `tests/podman/run.sh`: start a project, run opencode, Claude Code (needs the image flag; stub-able) and Pi in the same
    container; `stop`/`reload` once for all.
  - `tests/pi/run.sh`: reads `pi-home` from `info --json` (lines 128, 166): becomes `home`.
  - `tests/pi/openchamber_check.py`: both instances on their ports, at the same time.
  - New: migration test with three prepared homes (conflicting `.gitconfig`, disjoint `.claude`/`.pi`, Pi OpenChamber
    data), checked file by file, plus the symlinks.
  - `tests/completion.sh`: flags unchanged; re-run.
- Docs: README sections "Claude Code", "Pi", "OpenChamber", "Where things are", "What it does" (homes), "Jail dir"
  (`openchamber_pi_port`), "Podman" if it names homes; release notes (migration, the shared-credentials and shared-limits
  trade-offs, the new port key).

## Decisions (operator, 2026-12-17)

1. **`openchamber_autostart`**: the instance of the harness the command runs.
2. **Legacy containers at first start**: stopped automatically (their sessions end; said before stopping).
3. **`openchamber_pi_port`**: required when the image has opencode and Pi; no default.
4. **`cmd_opencode`'s throwaway container** (`role=tui`): dropped; `openjail opencode` uses the project container.

## What changed on main since the audit was written (2026-12-10 to 2026-12-17)

To take into account in every section:

- `TOOL` is no longer a global: functions take the arguments `a` (`a.tool`); `cmd_reload` builds a copy of `a` per
  harness, which the merge replaces by one pass.
- `home_path(home, rel)` guards every host-side write under the project home (no symlinked component): the merged
  `prepare_home` keeps going through it for all three config dirs.
- `check_trust`/`known_projects` use `<data>/<hash>/path`; the migration must leave that file alone.
- Values of `[env]`, `-e` and the passwords reach the engine through its environment (`env_args`, `CLIENT_ENV`,
  `exec_env`): new `exec`/`run` calls (two OpenChamber instances, the Claude Code session listing) use the same
  helpers, never `-e NAME=value` for a secret.
- `chamber_cfg` validates `openchamber_bind` (an IP address, IPv6 in brackets for `-p`): the second port follows
  the same rule.
- `gc --all` walks `<data>/*/tmp` and removes project images by project hash; `uninstall` covers both engines.
  Neither depends on the per-harness homes, but `info`'s and `uninstall`'s directory lists name them.
- `check_toml_types` holds the list of string keys: `openchamber_pi_port` and the `[hardening]` table are added
  there and to `check_toml_keys`.
- The CLI suite (`tests/cli`, about 490 tests with golden `--dry-run` snapshots) pins today's container names,
  labels and homes: many goldens and tests change with section 1 and 2, on purpose. CI runs it on Python 3.11
  and 3.13.

## Not verified

- That OpenChamber 2.7.2 keeps `preferences.json` (not only `settings.json`) under `OPENCHAMBER_DATA_DIR`.
- That two OpenChamber processes from the same extracted AppImage run side by side (shared `/opt/openchamber`,
  read-only: expected fine).
- Section 10: the credential paths of each harness in the image's versions; Claude Code's managed settings path on
  Linux and that its denies merge with the user's; opencode per-path rules and an extra config file on 2.2.0; that
  denying a harness's own credential file leaves its sign-in working.
- What Claude Code writes outside `~/.claude` and `~/.claude.json` in its home (the migration moves whatever is there
  anyway, so this only matters for the conflict report).

## Size

Roughly: section 1-5 a few hundred lines changed in `openjail` (mostly removals), section 6 about a hundred, section 7
a new function of about a hundred plus its test, section 10 about a hundred plus per-harness checks, sections 8, 9
and 11 docs and tests. On this branch; merged on the operator's go.
