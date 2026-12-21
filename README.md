# openjail

Run coding agents (opencode v2, Pi or Claude Code) in a hardened per-project container, on rootless Podman or
Docker, online or on an air-gapped host. One stdlib-only Python file; no daemon, no telemetry.

- **Jail:** the project at `/workspace`, your uid, read-only rootfs, no capabilities, resource limits, per-project
  home and `/tmp` under your own home directory. One container and one home per project, whatever agents the image
  holds: what one installs in its home the others find, and one can call another.
- **Offline:** `export` writes one bundle (script + images) for a machine with no network; nothing is ever pulled
  at run time.
- **Local LLM:** `openjail llm` runs llama.cpp in its own container behind a small gate (pause/unload leases,
  several instances per host, config shared by the host's users). See `llm/README.md`.
- **UIs:** the opencode TUI, its browser UI, or OpenChamber (desktop and phone) run inside the jail from your host's
  AppImage.
- **Checks:** `doctor` tests the host and the config, `audit` reviews the jail's hardening, `uninstall` removes
  everything openjail put on the host.

## Philosophy: sane defaults in a clearly insane world

Coding agents run commands they wrote themselves, from models nobody can audit, inside tools that change their
behaviour from one release to the next. openjail does not try to fix that. It assumes the agent will eventually
do something wrong and keeps the damage inside one project folder.

- **Safe by default, not by assumption.** Hardening, limits and offline operation are on out of the box. What
  depends on your workflow (models, context sizes, concurrency, which harness) is yours to set: openjail ships
  defaults, not opinions.
- **Pinned, not latest.** opencode, Pi, its extensions, Node.js and llama.cpp are pinned. An
  upstream change that breaks your workflow reaches you only when you choose to upgrade.
- **Local first.** Your models, your GPUs, your files. No account, no cloud service and no update check is needed
  to run.
- **Repeat after me: "WE DO NOT BREAK USER CODE!"** An update keeps your projects, configs and saved sessions
  working; when something has to change, the release notes say so and say how to upgrade.
- **Easy to remove.** Everything lives in known places (`openjail info`), and `openjail uninstall` takes it away.

## Quick start

Needs Python 3.11+, internet for the first build, and a container engine your user can run: rootless Podman (used
first when it works, see Podman below) or Docker.

```
git clone https://github.com/GigAnon/openjail-public openjail && cd openjail
./openjail build                                 # downloads opencode (pinned: 2.2.7), builds the image
ln -s "$PWD/openjail" ~/.local/bin/openjail      # optional: put it on your PATH
cd ~/some/project && openjail run                # starts the container and opens the TUI here
```

Other harnesses go into the same image (or a Pi-only one) at build time, then a flag picks one per command:

```
./openjail build --pi --claude          # opencode + Pi + Claude Code in one image (either flag alone works too)
./openjail --pi build                   # Pi only, no opencode (smaller image)
openjail pi                             # = openjail --pi run: Pi in tmux, reattaches (see Pi)
openjail claude                         # = openjail --claude run: Claude Code (see Claude Code)
openjail pi -p "Say hello."             # arguments go to the harness, obviously: a one-shot Pi prompt, no tmux
```

After editing the jail's config (`openjail.toml`, `opencode/`, `pi/`, `config/Dockerfile`):

```
openjail reload                         # recreates the project's running containers with the new config
```

opencode's config (providers, agents) comes read-only from the project's `opencode/` folder if it has one (see Jail
dir), else from your `~/.config/opencode`. `openjail stop` ends the project's containers. Then:

```
openjail doctor            # checks the host, the engine, the config and that the model providers answer
openjail completion        # how to turn on Tab completion (needs argcomplete)
```

## Quick start: inference server

`openjail llm` runs llama.cpp (`llama-server`) in one container per host, behind a gate that can pause inference and
free the GPUs on request. Your GGUF models stay on the host; jails reach the server at `host.docker.internal:11435`.

```
openjail llm init                       # ./llm.toml, sized for this host: set gpu, models_dir and [models.*]
openjail llm config push llm.toml       # checked, then stored where every user of the engine reads it
openjail llm build                      # llama.cpp from source at a pinned tag (ROCm, CUDA or CPU, from gpu)
openjail llm up                         # starts the container; the default model loads on the first request
openjail llm status                     # state, loaded model, GPUs, last request's speed
```

Then, in the project's opencode config, an OpenAI-compatible provider with `baseURL` =
`http://host.docker.internal:11435/v1`; the model id is the `[models.<name>]` name. `openjail doctor` checks that
the jail reaches it. A jail with a `[network]` table reaches the server by name instead: `containers =
["openjail-llm:11435"]` there and `http://openjail-llm:11435/v1` as the `baseURL` (`openjail llm up` prints both lines;
under Podman the server needs one `openjail llm restart` with this version, see Network). Pause/unload, several instances per host, NVIDIA modes and benchmarks: `llm/README.md`.

## Offline image

On a machine with internet:

```
./openjail build
./openjail export                           # add --with-project (and -C DIR): also the project's image and config/ as a template
```

`export` writes one file, `openjail-bundle.tar`: the `openjail` script, a short README and the image archive.
The README (and `export`'s output) lists each image with its opencode version and baked plugins: copy that
line into the release notes when the bundle is published.
Copy it to the offline machine (Python 3.11+ and Podman or Docker needed), then:

```
tar xf openjail-bundle.tar && cd openjail-bundle
./openjail import images.tar.gz
cd ~/some/project && /path/to/openjail-bundle/openjail run
```

With `--with-project` the bundle also holds `project/`: the project's `config/` (toml included), its `opencode/` and
`pi/` folders if it has them, and an empty `workspace/`, a ready-to-use jail dir. The toml is copied as it is: export
warns when it holds `web_password` or secret-looking `[env]` keys, and such a bundle is to be kept private. On the target: `cp -r project ~/myproject`, edit the host paths in its
`config/openjail.toml`, then `./openjail -C ~/myproject import images.tar.gz` (this also re-tags the project image for
that directory) and `./openjail -C ~/myproject run`. Keep the rest of `config/` unchanged: otherwise openjail would try
to rebuild the image, which needs the network.

## Commands

```
./openjail build [--version X.Y.Z|latest] [--plugin SPEC]   # default 2.2.7 (pinned, download SHA-256 checked); fetch opencode (x64 glibc), build openjail/opencode:<ver>
#   --opencode-sha256 HEX is the SHA-256 to check another --version against (without it that download is not verified: a warning prints the hash)
#   --claude also installs Claude Code (signed apt repo; --claude-channel stable|latest, --claude-version X.Y.Z)
#   --pi also installs Pi and its extensions (pi/package.json, locked), with a checksum-verified Node.js
#   --pi-package NAME@X.Y.Z (repeatable, implies --pi) bakes one more Pi package
#   openjail --pi build: Pi only, no opencode (openjail/opencode:pi-<Pi version>; opencode commands refuse it)
#   --plugin (repeatable) sets the plugins baked into the image; default opencode-cockpit@0.11.2, `--plugin ''` = none
cd /path/to/project
openjail init [DIR]           # create config/ and workspace/
openjail [opts] opencode [opencode args]   # start the project's container if needed, run opencode in it (the container stays up: openjail stop)
openjail serve               # detached container + opencode background service (no-op if running)
openjail join [container]    # TUI attached to that service
openjail run                 # serve + join
openjail reload              # stop + serve the project's container: applies config changes (it says what ends: Pi windows, Claude Code sessions, the opencode service)
openjail reload-opencode [name]  # `opencode reload` only: re-read config/agents/skills, container kept
openjail plugin add SPEC...   # install a plugin in the container, print the opencode.jsonc entry to merge
openjail web [name]            # browser UI on the container's IP: one-time link, or the fixed login if web_password is set
openjail chamber [stop|status|logs]   # OpenChamber web UI (and its phone apps' server) inside the jail, see OpenChamber
openjail claude [ARGS...]      # Claude Code instead of opencode (same image, built with --claude)
openjail pi [ARGS...]          # Pi instead of opencode (image built with --pi), in tmux: reattaches; see Pi
openjail logs [-f] [-n N] [name]  # opencode service log (startup errors, plugin load)
openjail doctor                # check host, Docker, data dir, project config and model providers; prints fixes
openjail info [--json] [--sizes]  # where this project's state, config, mounts and image are; read-only
openjail audit [--json]        # check the project's container against ANSSI's Docker recommendations (ANSSI-FT-082)
openjail gc [--days N]        # delete /tmp files older than N days (7), drop superseded project image tags
openjail gc --all [--orphans] # the same for every project of this host, on Docker and Podman (listed, then removed on confirmation)
openjail net status|log [-f] [-n N]   # [network]: what is open and the companion's rules; the connection log, see Network
openjail export [-o FILE] [--with-project]   # openjail + README + image(s) -> one .tar for an air-gapped host
openjail import images.tar.gz  # load into the engine in use (+ re-tag the project image for this jail dir)
openjail list [-a]
openjail exec COMMAND...      # run a command in the running container (scripts, no TTY needed)
openjail bash|stop [container]
openjail llm init|build|up|down|restart|status|logs   # the host's inference container (llama-server + gate), see llm/README.md
openjail llm config [pull|push FILE|rollback]          # its config, in a volume shared by the engine's users
openjail llm pause|resume|unload|load                 # its gate: pause inference, free the GPUs, (re)load a model
openjail llm config|reload|history                    # model command lines and warnings; apply config edits; lifecycle
openjail llm bench [MODEL] [-d 0,65536]               # llama-bench with the GPUs freed, temperatures/power sampled
openjail llm bench --chat [MODEL] [--fill 0,50%]      # code written by the running server (MTP included), from an empty and a half-full context
openjail llm gc                                       # remove the LLM images that are not current (older versions, untagged leftovers)
openjail export --llm IMAGE                           # add an LLM image (and llm/) to the offline bundle
openjail uninstall                                    # list what openjail put on this host (sizes; Docker and Podman when both are installed), remove it on confirmation
openjail trust [DIR]                                  # approve a jail dir openjail refuses (a clone, or one inside another project's workspace)
openjail --version                                    # which openjail this is (git describe, or the identity `export` stamped into a bundle's copy)
openjail completion                                   # how to turn on Tab completion (argcomplete)
```

Global options go before the subcommand: `-C DIR` (default: current directory), `--config-dir DIR`, `--gpu amd`,
`-e K[=V]`, `--image`, `--claude`, `--net RULE`, `--net-only RULE` (see Network), `--dry-run`. Values from `-e K=V` and `[env]` reach the engine through its
environment, not its command line (other users of the host cannot read them in the process list; `--dry-run` shows
the names only). The engine is chosen per command (see Podman); `OPENJAIL_ENGINE=docker`
or `podman` forces one.

Tab completion (optional) uses [argcomplete](https://github.com/kislyuk/argcomplete): `pip install --user argcomplete`
or `sudo apt install python3-argcomplete`, openjail on your PATH, then once:

```
echo 'eval "$(register-python-argcomplete openjail)"' >> ~/.bashrc              # bash
echo 'eval "$(register-python-argcomplete --shell zsh openjail)"' >> ~/.zshrc   # zsh, after compinit
```

It completes commands, options and their values, folders and files, running container names (`join`, `bash`, `stop`,
`web`, `logs`) and model names from `llm.toml` (`llm load`, `llm bench`). It runs openjail's own parser on each Tab,
so it never goes stale. Without argcomplete openjail works the same, without completion. `openjail completion`
prints these steps and whether argcomplete is installed.

## Plugins

The config dir is mounted read-only, so `opencode plugin add` cannot edit your `opencode.jsonc`. Instead:

- **Baked (offline-ready):** `openjail build` installs `opencode-cockpit` into the image (`--plugin SPEC` to change the set).
  `serve`/`run` copy the baked npm cache into the project's home when missing, and, once per project, an
  `opencode.json` in the writable config folder that enables them. Edit or delete that file in the container to disable
  (it is not restored). Nothing is downloaded at start; the bundle (`export`) carries them.
  Cockpit's "run subagents in the background" guidance is off by default
  (`~/.config/opencode-cockpit/config.json`, seeded the same way, once per project).
- **Ad hoc:** `openjail plugin add SPEC` installs into the running container's cache (needs network) and prints the
  `"plugins": [...]` line to merge into your `opencode.jsonc`, then `openjail reload-opencode`.

## Browser UI

`openjail web` serves opencode's web UI on the container's bridge IP (no port is published; Linux hosts with Docker or
rootful Podman: under rootless Podman the container's address is not reachable from the host, see Podman).
By default it prints a one-time login link (5 minutes). With `web_password = "..."` in `openjail.toml` it prints the
plain URL and the login (user `opencode`) instead, so the browser can remember it; the container IP changes whenever the
container is recreated. The first call per project sets the service hostname to `0.0.0.0` (and the password), kept on
the project's home, and restarts the service once (a running agent is interrupted). While it is set, any local process or
container on the bridge can reach the service: the token or password is what protects it, and the agent can read it.
Undo: `openjail exec opencode service set hostname 127.0.0.1`.

## OpenChamber

[OpenChamber](https://openchamber.dev) (a web UI for opencode, and the server its Android/iOS apps pair with) runs
inside the jail from the host's AppImage, so it sees the same `/workspace` as opencode (git panel, diffs, files) and the
image needs no Node:

```toml
web_password = "choose-one"                     # required: opencode's service and OpenChamber's UI log in with it
openchamber = "~/Apps/OpenChamber-2.7.0-linux-x86_64.AppImage"
openchamber_bind = "127.0.0.1"                  # default; the host's VPN address for the phone app
openchamber_port = 3000                         # default; one per jail
openchamber_pi_port = 3001                      # Pi's instance: required when the image holds opencode and Pi
openchamber_autostart = true                    # start the instance of the agent the command runs
```

With opencode and Pi in the same image, OpenChamber runs one instance per agent in the container: opencode's on
`openchamber_port` (`openjail chamber`), Pi's on `openchamber_pi_port` (`openjail --pi chamber`). Both can run at the
same time; each has its own data directory, log and port. `openchamber_pi_port` has no default there and must differ
from `openchamber_port`; on a Pi-only image Pi uses `openchamber_port`, and on an opencode-only image the key is
ignored. `openjail chamber status` shows both; `stop` and `logs` act on the one chosen by `--pi`.
`openchamber_autostart` starts the instance of the agent the command runs (none for Claude Code, which OpenChamber
does not drive), with a new container or when that instance is stopped in a running one.

Then `openjail reload` (the AppImage is mounted and the port published when the container is created) and
`openjail chamber`: it prints the URL; log in with `web_password`. `openjail chamber stop|status|logs`.
- The AppImage is extracted once per version into `~/.cache/openjail/openchamber/` (no FUSE needed) and mounted
  read-only at `/opt/openchamber`; its Electron binary runs as Node (`ELECTRON_RUN_AS_NODE=1`). Tested with 2.7.0.
- OpenChamber attaches to the jail's opencode service on the container's loopback (`OPENCODE_HOST`,
  `OPENCODE_SKIP_START`, `OPENCODE_SERVER_PASSWORD`); the first start sets the service's password to `web_password`
  (and restarts the service once: a running agent is interrupted).
- `/workspace` is registered as its project. Update checks are off (they would suggest updates the jail cannot apply):
  npm registry and OpenChamber's update API pointed at a closed local port, and the opencode update toast hidden. Its
  relay ("Anywhere" pairing, a third-party service) is not hosted: phones pair on the network, so set
  `openchamber_bind` to an address the phone reaches (OpenChamber requires its UI password there; plain HTTP: keep it
  on a VPN or LAN you trust).
- The agent can read OpenChamber's state (settings, paired-device tokens) and use it on the container's loopback: it
  runs in the jail, with the jail's limits.
- Pi jails: `openjail --pi chamber` runs the same OpenChamber against Pi, through a connector that answers it as
  opencode's service would (baked into the image with `--pi`; see Pi).

## Claude Code

`openjail build --claude` puts Claude Code (native binary from Anthropic's signed apt repo, no node) into the same
image as opencode. `--claude` then picks it for a command: `openjail --claude run` (or `openjail claude [ARGS]`)
starts a sleeping container and execs `claude` in it; `serve`, `join`, `exec`, `bash`, `stop`, `reload` work the same.
Claude Code runs in the project's one container, next to opencode and Pi if the image holds them, with the same home
and `/tmp`: `openjail claude` in one terminal and `openjail opencode` in another share the workspace, the tools
installed in the home and each other's commands (`opencode run "..."`, `pi -p "..."`, `claude -p "..."` from inside).
`--claude` on `stop` and `reload` is accepted and ignored: they act on the one container.

- Config: only `settings.json`, `CLAUDE.md`, `agents/`, `skills/`, `commands/`, `output-styles/` from the host's
  `~/.claude` (or `claude_config_dir` in the toml) are mounted, read-only. Credentials, history and sessions stay in
  that home: log in once inside with `/login` (paste the code back), or set `CLAUDE_CODE_OAUTH_TOKEN` (from
  `claude setup-token`) in `[env]`, where the agent can read it.
- The image bakes `/etc/claude-code/managed-settings.json`: Remote Control off, no self-update. The agent cannot change
  it (read-only rootfs) and a cloned repo cannot override it. Rebuild the image to update Claude Code.
- To try it next to the image in use, build under another tag: `openjail --image openjail/opencode:claude-test build
  --claude` tags only that image (without `--image`, `build` replaces `openjail/opencode:latest`). Run with the same
  `--image` in a separate jail dir (`openjail init ~/claude-test`), so no state is shared with your projects.
- opencode-only commands (`opencode`, `web`, `logs`, `plugin`, `reload-opencode`, `export`) refuse `--claude`
  (`--pi` refuses them too, except `export`).
  Claude Code needs Anthropic's servers, so it is no use in the air-gapped bundle.

## Pi

[Pi](https://pi.dev) is a minimal agent harness that relies on extensions. `openjail build --pi` adds Pi to the
opencode image; `openjail --pi build` makes a Pi-only image, without opencode and its plugins (1.33 GB instead of
1.71 GB; opencode commands then refuse to start, `openjail --pi ...` is the way in). Both add Pi and the
extensions listed in `pi/package.json` to the image, with versions fixed by `pi/package-lock.json`: subagents
([pi-subagents-hub](https://github.com/ahati/pi-subagents-hub), with nesting, built from a pinned commit of
[our fork](https://github.com/GigAnon/pi-subagents-hub/tree/openjail): upstream plus openjail's changes), permissions
([`@gotgenes/pi-permission-system`](https://github.com/gotgenes/pi-packages/tree/main/packages/pi-permission-system))
and `/context` ([`pi-context-inspector`](https://www.npmjs.com/package/pi-context-inspector)). Node.js (pinned, its
SHA-256 checked) comes from nodejs.org; `npm ci --ignore-scripts` runs in a build stage, so the image gets only `node`
and the packages, no npm. The hub's source is fetched like the OpenChamber connector (commit and file hash pinned in
`openjail`) and compiled in that stage. `pi/patches/<scope>+<name>+<version>.patch`, when there are any, are openjail's
changes to installed packages, applied in that stage (the build fails if the version no longer matches). Built-in MCP
stays on; nothing is installed at run time.

`openjail pi` runs Pi in a tmux session inside the container, so it keeps running when the terminal closes or SSH
drops, like opencode V2's server: one tmux session per jail, one window per Pi. A plain `openjail pi` reattaches
(or starts it); `openjail pi --new` opens another Pi window, and so do arguments (`openjail pi --continue`);
`openjail pi --list` shows them from the host. The prefix key is Ctrl+Space (`pi_tmux_prefix` in openjail.toml;
tmux's Ctrl+B is Pi's cursor-left): prefix `d` detaches, `w` lists, `n`/`p` switch, `c` opens a new Pi. Ctrl+C
and Ctrl+D reach Pi as usual (exiting a Pi closes its window). A status line shows while more than one Pi runs; a
Pi that exits with an error keeps its window, to read the message. Pi draws in 24-bit colour, passed on when your
`COLORTERM` is `truecolor`/`24bit`, else converted to 256 colours; extended keys (Shift+Enter) and the clipboard
over SSH (OSC 52) are set up. Print-mode options (`-p`, `--mode`, `--version`...) and runs without a terminal skip
tmux. `openjail stop`/`reload` end the running Pis (they say how many); their sessions are saved, `/resume`
brings them back.

`openjail --pi run` (or `openjail pi [ARGS]`) starts a sleeping container and runs `pi` in it; `serve`, `join`,
`exec`, `bash`, `stop`, `reload`, `info`, `doctor` work the same. Pi runs in the project's one container, with the same
home and `/tmp` as the other agents the image holds. Unlike Claude Code, Pi works offline: the image goes into `export` bundles.

- **Config:** `--config-dir`, `$OPENJAIL_PI_CONFIG_DIR`, `pi_config_dir` in the toml, else the jail's `pi/` folder,
  else the host's `~/.pi/agent`. Mounted read-only into `~/.pi/agent`: `models.json`, `mcp.json`, `keybindings.json`,
  `AGENTS.md` (and `.override`), `CLAUDE.md`, `SYSTEM.md`, `APPEND_SYSTEM.md`, `subagents.json`, `agents/`, `skills/`,
  `prompts/`, `themes/`, and each entry of `extensions/` on its own. An extension's config folder (e.g.
  `extensions/pi-permission-system/`) is mounted file by file, so the extension can still write its logs there.
  Credentials (`auth.json`) and sessions stay in the Pi home. Examples: `examples/pi/`.
- **`settings.json` is written by openjail** into the Pi home at each container start: your `pi/settings.json` (or
  nothing) plus the image's packages in `packages`. That is required: Pi's subagents only load packages listed there,
  not `pi -e` ones, so without it subagents would run without the permission checks. To filter or turn off a baked
  package, list it yourself (`{"source": "/opt/openjail/pi/node_modules/<name>", "extensions": []}`); openjail then
  leaves it alone. Settings changed inside Pi (`/settings`, `/model`) last until the container restarts: put the ones
  you keep in `pi/settings.json`.
- **More packages:** `pi install`, or `npm:`/`git:` entries in `settings.json`, cannot work in a jail: the image has
  no npm and nothing is installed at run time (Pi skips them; openjail warns at start and in `doctor`). Instead:
  `openjail build --pi --pi-package NAME@X.Y.Z` (repeatable, exact npm versions) installs them in the build stage after
  the locked set, checks each is a Pi package, records them in the image (`info`, export README) and they are then
  listed in `settings.json` like the others; or put an extension's folder (with its `node_modules`, if it needs more
  than Pi's own packages) in `pi/extensions/`.
- **Extensions in the home:** `~/.pi/agent/extensions` stays writable (see above), but Pi would load anything placed
  there, so at each start openjail removes extensions that do not come from the config folder (an agent cannot plant
  one that outlives the container).
- **Permissions:** without a config of yours, the permission extension would ask before every tool call; openjail then
  puts one in the home that allows everything (as opencode does), rewritten at each start. Restrict per agent with
  `permission:` frontmatter in `agents/<name>.md` (deny `edit`/`write`, bash patterns), or globally with your own
  `pi/extensions/pi-permission-system/config.json` (mounted read-only). Bash patterns are a guardrail for well-meaning
  models (a reviewer that "just fixes" something), not a security boundary: the container is.
- **Subagents** (`Agent` tool, Claude Code style). Without a `pi/subagents.json`, openjail writes one into the Pi
  home at each start: `backgroundByDefault: false` (a call that does not say runs in the foreground; the extension's
  own default is background) and `workflowToolExposure: "skill"` (the workflow tool's ~4k-token script reference stays
  in its skill until read), and the hub's `evictAfterMinutes` and `fleetLingerSeconds`: a finished agent stays in the Agent Hub and in the fleet bar under
  the prompt for 72 hours instead of 10 minutes and 4 seconds (0 = until `/new`); then it is evicted, its conversation
  still reopenable with `/agents revive` or `@handle`; and `generatedNames: false`: an agent the model does not name
  goes by its type (`reviewer`, `reviewer-2`) rather than a random Docker-style name. Put them in your own
  `pi/subagents.json` if you have one. Our fork also gives the subagents what Pi renders for them (skills list, cwd)
  and, for `prompt_mode: replace` agents (the default), the project's AGENTS.md; append-mode agents get it with the
  parent's prompt. Subagents compact on your `compaction` settings (`settings.json`), not pi-durable's defaults. A
  subagent's `read` shrinks an image over the model's limits (or converts a BMP) as the main agent's does. A nested
  agent can be resumed by a unique prefix of its id, and after a reload from its saved session. Concurrency and depth are the extension's (`maxConcurrent`, `maxSubagentDepth` 2); how many
  requests actually run at once is the LLM server's slot count. Nesting: an agent file with `allowed_subagents:
  reviewer, implementer` (or `all`) gets its own `Agent` tool for those types.
- **Subagents and permissions:** our fork of the hub announces its child sessions
  the way pi-permission-system expects (its subagent adapter convention), with the top-level session as the parent of
  nested ones. So `permission:` frontmatter applies at any depth, and an `ask` in a subagent, nested or not, is
  prompted in your session ("Permission Required (Subagent)") instead of being denied for lack of a UI.
- **Network:** the image sets `PI_OFFLINE=1` (no automatic network activity such as model catalog refreshes),
  and `PI_SKIP_VERSION_CHECK=1`; `PI_OFFLINE = "0"` in `[env]` turns the first back on (Pi has no install telemetry
  since 1.7.0). Rebuild the
  image to update Pi. `openjail doctor --pi` probes each `baseUrl` in `models.json` from the container and the host.
- **OpenChamber** (experimental): `openjail --pi chamber` runs the same OpenChamber, attached to
  [openchamber-pi-connector](https://github.com/GigAnon/openchamber-pi-connector/tree/openjail) (our fork of
  eliottness's, branch `openjail`) instead of opencode's service: it
  answers OpenChamber as opencode 2.2 would, on the container's loopback, and runs each session as `pi --mode rpc`
  (the image's Pi, packages and permissions). Same toml keys (`openchamber`, `web_password`, bind, port, autostart);
  `chamber logs` shows both logs. The connector is baked with `--pi` from a pinned commit (checked by the hash of its
  files; `OPENJAIL_PI_CONNECTOR_TARBALL` points at a local copy of that tarball). The fork's commits on top of
  eliottness's carry openjail's changes (OpenChamber 2.7 speaks opencode 2.2's API; Pi 1.5's events and
  pi-permission-system's prompts). Checked with OpenChamber 2.7.0 and `tests/pi/openchamber_check.py`: workspace, chat, tool calls, a
  `pi-permission-system` "ask" shown as OpenChamber's own permission card and answered from it, also when it comes from
  a nested subagent two levels down; `Agent` calls shown as task cards. Not there: revert and branch switching (Pi's RPC has no tree navigation), todos, sharing.
- Themes: the image carries the themes of [awesome-pi-themes](https://github.com/isashi/awesome-pi-themes) (MIT; its
  `themes/` folder at a pinned commit, minus those the image's Pi rejects), and openjail's settings make
  `verdigris-nocturne` the default. `"theme": "<name>"` in `pi/settings.json` picks another (any of them, Pi's own
  `dark`/`light`/`system`, or one of yours in `pi/themes/`); `/settings` in Pi lists them.
- Size: Pi, its packages and Node.js add about 430 MB (uncompressed) to the image; a Pi-only image (`openjail --pi
  build`) leaves out opencode's binary and plugin seed instead.
- Test: `tests/pi/run.sh` runs Pi in a throwaway jail against a scripted model (`tests/pi/fake_openai.py`): reviewer
  agent denied `sed -i`, `bash -c`, and `edit`; parent allowed; your read-only permission config; planted extension
  removed; settings rewritten.

## Where things are: `openjail info`

Facts about the project in the current directory, without creating, building or starting anything (the first `podman`
command of a new user still sets up Podman's own storage): the engine and why, the state folders (home, tmp, and what an older
openjail left: claude-home, pi-home) with their container paths and the opencode log, the config root and its read-only entries, `[[mounts]]`, the
identity files, env names (never values), the effective limits and security options, the image (base image with its
opencode version, baked plugins and Claude Code version, or "no image" and how to get it; the project image from
`config/Dockerfile`, built or due at the next start) and the project's running containers in both engines, with
whether they run the current config. `--sizes` measures the state folders; `--json` prints one document
(`"format": "openjail-info/1"`).

## Troubleshooting: `openjail doctor`

Run it from the project. It checks, and prints a fix for each problem (exit code 1 if anything failed):

- The engine: which one and why (Podman or Docker), installed and usable by you (Docker: the `docker` group), Docker
  20.10 / Podman 4.0 or later; rootless mode (and rootless on cgroup v1, which ignores `[limits]`) and SELinux
  enforcing are flagged.
- Python 3.11+ (checked by the script itself before anything else runs).
- The data dir and the workspace can run programs (a `noexec` mount breaks opencode); network filesystems are flagged.
- Project: which opencode config root is used and why, files misplaced in `config/`, the template's placeholder git
  identity, `gpu = "amd"` devices (under rootless Podman also your own access to them and the crun runtime), running
  containers started with an older config.
- The image: present, with its opencode version, baked plugins and Claude Code.
- In the project's container (the running one, else a throwaway one with the same mounts and environment): home and
  `/tmp` can run programs, `host.docker.internal` resolves, injected proxies, and each provider's `baseURL` from
  inside and from the host. For a server on this host, it reads the listening sockets to tell "nothing listens on
  that port" from "listens on 127.0.0.1 only" from "the host answers but the container times out" (firewall).
- The LLM server (`openjail llm`), when configured: its config, GPU devices, ports from the host and from a container,
  the GPUs it sees, the gate's state.

It never builds or pulls an image: when the project image is not built yet it checks with the base image and says so.

It only contacts the hosts named in your provider config.

## Security audit: `openjail audit`

Checks a container of this project (the running one, else a throwaway one started like `serve`) against ANSSI-FT-082,
"Recommandations de sécurité relatives aux déploiements de conteneur Docker" (v1.0, 2020), one line per
recommendation R1-R16, plus checks outside the note (marked `+`: user, no-new-privileges, seccomp, AppArmor/SELinux,
Docker access, process limit, host services reachable through `host.docker.internal`). Evidence comes from
`docker inspect`, `docker info` and the container's own `/proc` and cgroup files, so a limit the kernel does not apply
is reported as such. Levels: PASS, PART (partly met), FAIL (openjail or the project's config could meet it), HOST
(needs the host's admin: daemon or kernel setting), DEV (deliberate deviation, reason given), N/A, INFO. Exit code 1
on any FAIL. `--json` prints one JSON document instead (`"format": "openjail-audit/1"`: host and container facts,
`counts`, `levels`, and `results`, a list of `{id, level, what, detail, hint}`); errors still go to stderr as text.
Under Docker a default setup fails R3 (default bridge network: no per-project network, an operator decision); under
rootless Podman each container has its own user-mode network and R3/R5 pass.

## Podman

openjail runs on Podman as well as Docker, from the same script and image. Engine, first match:
`$OPENJAIL_ENGINE` (`docker` or `podman`), `engine = "..."` in the project's openjail.toml, rootless Podman if it
works (it does for a normal user with a subordinate id range), Docker if installed, else Podman. Podman's `docker` shim
(`podman-docker`) counts as Podman. `openjail doctor` says which engine is used and why.

With both installed, each engine sees only its own containers and images: openjail refuses to start a project that is
running under the other engine (both would share its home), `openjail list` shows both, and a missing image that the
other engine has comes with the copy command (`docker save openjail/opencode:latest | podman load`). Pin a project to
one engine with `engine` in its toml. Images are never pulled (`--pull never`): a missing one is an error.

Rootless Podman (the default for a normal user) is the main reason to use it: no daemon and no `docker` group, which is
root-equivalent on the host. With it, openjail adds `--userns=keep-id` (the container runs as your uid, files it writes
are yours) and a seccomp profile derived from Podman's default with Docker's rules for `clone`, `clone3`, `unshare`
and `setns`: Podman's own profile lets a process in the container create user namespaces, Docker's does not. The
derived profile is written to `~/.cache/openjail/`. `export` from Podman saves images under `docker.io/<name>`, so a
bundle made with either engine loads into the other under the names openjail expects.

Differences, rootless Podman:
- `openjail web` does not work: the container's address is not reachable from the host (the port would have to be
  published; not done).
- Resource limits need cgroup v2 with the controllers delegated to users; on cgroup v1 Podman drops them (doctor
  warns, audit reports HOST).
- `gpu = "amd"` uses `--group-add keep-groups`: the container gets your own access to /dev/kfd and /dev/dri
  (be in the `render` group), and only with the crun runtime (`sudo apt install crun`; runc ignores it). doctor checks both.
  Verified on a Debian 13 host (Podman 5.4.2, crun): ROCm torch in a jail and the LLM server (`openjail llm`) see the GPUs,
  at the same speed as under Docker.
- Containers do not share a bridge: each has its own user-mode network, so audit R3 and R5 pass.
- `host.docker.internal`: when the host also has Docker's `docker0` interface, its address (where the LLM server and
  services set up for Docker jails listen); else `--add-host ...:host-gateway` from Podman 4.7, and on older Podman
  (Debian 12's 4.3) the host's own address. On a host without docker0 the LLM server cannot be reached through the
  host from Podman jails yet (open item); a jail with a `[network]` table reaches it by container name (`containers`).
- `--restart unless-stopped` (the LLM server) does not survive a reboot unless `podman-restart.service` is enabled
  for your user (`systemctl --user enable podman-restart.service`).
- Proxies come from your environment (Podman passes `HTTP(S)_PROXY` on), not from `~/.docker/config.json`.

Test bench without installing Podman on the host: `tests/podman/run.sh [12] [13]` builds Debian 12 and 13 boxes with
rootless Podman inside a `--privileged` Docker container (a throwaway test box), loads the host's
`openjail/opencode:latest` into it and runs `tests/podman/check.sh` as a normal user: start, ownership, user namespaces
blocked, a host server reached through `host.docker.internal`, audit without FAIL, reload, stop, export. `KEEP=1` keeps
the boxes (`docker exec -it ojpt-13 bash`). Resource limits are not applied inside the box (no systemd there).
Completion has its own offline test: `tests/completion.sh` (skipped without argcomplete).

## What it does

- Project mounted at `/workspace`, run as the host uid:gid (image is user-agnostic). With rootless Docker (detected
  from `docker info`; `OPENJAIL_ROOTLESS=1|0` overrides), the container runs as its uid 0, which the daemon maps to
  you: files it writes are yours on the host. GPU access and `openjail web` are untested in that mode.
- The image: Debian 13 slim with bash, git, curl, ripgrep, fd, jq, zip/unzip, file, less, nano, Python 3 (pip, venv)
  `xvfb-run` (a virtual X display for programs that need one: `xvfb-run -a <program>`), the libraries Electron apps
  need and the Liberation fonts; add more per project with `config/Dockerfile`. Electron apps (e.g. draw.io desktop)
  run with `xvfb-run -a <app> --no-sandbox --disable-gpu`: Chromium's sandbox needs user namespaces or a setuid helper,
  both closed in the container (the container is the sandbox), and without `--disable-gpu` the first start in a
  project home can hang building Mesa's shader cache.
- Read-only rootfs, `--cap-drop ALL`, `no-new-privileges`, `--init`, `--pull never` (a missing image is an error, never
  a download). Network: Docker's default bridge; rootless Podman: a user-mode network per container. Under Podman also
  `--userns=keep-id` (rootless) and a seccomp profile that blocks new namespaces, like Docker's default.
- No telemetry and no update checks by default: Claude Code's nonessential traffic is off (it otherwise sends logs to
  Datadog), opencode's and Pi's update checks are off (Pi 1.7.0 has no install telemetry), `DO_NOT_TRACK=1` is set for the
  tools that honour it. opencode and OpenChamber have no analytics; opencode still fetches its model catalog (cloud
  providers need it). A variable in `[env]` overrides the image's (e.g. `DO_NOT_TRACK = ""`). The container user
  is `openjail`, home `/home/openjail` (`/home/opencode` points there, for paths saved by older versions).
- Resource limits (`[limits]`, below): memory, swap, CPUs and processes are capped by default. `/dev/shm` is 1 GiB
  (the engines' 64 MiB breaks Chromium/Electron, Python multiprocessing, PyTorch workers, NCCL).
- Per-project state in your home, not in Docker volumes: `~/.local/share/openjail/<hash>/` (or `$OPENJAIL_DATA_DIR`,
  else `$XDG_DATA_HOME/openjail`) holds `home/` (HOME of every agent: sessions, caches, logins) and `tmp/` (/tmp), plus a `path` file naming the jail
  dir and `hardening/` (generated permission files, see "Credential deny rules"). Projects used with an older openjail
  had `claude-home/` and `pi-home/` too: the first start merges them into `home/` once (nothing is overwritten or
  deleted; what `home/` already had stays in `claude-home.merged/`, `pi-home.merged/`), after stopping the old
  per-agent containers. The directory is yours (mode 700): Docker never creates
  anything in it. Volumes live under `/var/lib/docker` and inherit its mount flags, so a `noexec` `/var` (seen on
  hardened hosts) broke opencode.
- Config root (see Jail dir for how it is chosen): each top-level entry is bind-mounted read-only into
  `~/.config/opencode/`; the rest of that dir stays writable. Symlinks are resolved on the host before mounting.
- `--gpu amd`: `/dev/kfd`, `/dev/dri`, and `--group-add` for the numeric gids that own them (rootless Podman:
  `keep-groups`, your own groups).

One running container per project: sessions and the service's `service.json` live in the shared per-project
home, so a second container would clobber the first. `opencode`, `join` and `run` exec into the running
one; `opencode` otherwise starts an ephemeral container that lives as long as its TUI. `serve` starts a
persistent one (`sleep infinity` as PID 1, then `opencode service start`); stop it with `openjail stop`.
Before each start, empty entries in `~/.config/opencode` (stubs of earlier read-only mounts) are removed and the
mountpoints of the current ones are created, as you.

## Jail dir: per-project configuration

```
myproject/               # found by walking up from the current directory (or -C)
├── config/              # never mounted into the container
│   ├── openjail.toml
│   └── Dockerfile       # optional; build context is config/
├── opencode/            # optional: this project's opencode config root (opencode.jsonc, agents/, skills/...)
├── pi/                  # optional: this project's Pi config (models.json, settings.json, agents/...), see Pi
└── workspace/           # mounted at /workspace (a plain directory)
```

`openjail init [DIR]` creates it. Run openjail anywhere under the jail dir: the container is per jail dir, and
opencode starts in the matching subdirectory of `/workspace`. Without a `config/openjail.toml` above the current
directory, that directory itself is the workspace and only command-line flags apply.

opencode's config root, mounted read-only entry by entry: `--config-dir`, `$OPENJAIL_CONFIG_DIR`, `config_dir` in the
toml, else the jail's `opencode/` folder if it exists, else `~/.config/opencode`. Put a project's own opencode config
(providers, agents) in `opencode/`, not in `config/`, which is openjail's and never mounted.

```toml
gpu = "amd"
engine = "podman"                      # docker or podman (default: rootless Podman if it works, else Docker)
path = ["/tools/bin"]                  # folders put in front of the image's PATH (inside the container)
web_password = "choose-one"            # `openjail web`: fixed login instead of one-time links (the agent can read it)
openchamber = "~/Apps/OpenChamber.AppImage"   # `openjail chamber` (see OpenChamber); openchamber_bind, openchamber_port
ports = ["5173", "127.0.0.1:8080:80"]  # published from the container (Docker and rootless Podman), at its creation:
                                       # `openjail reload` applies a change; 127.0.0.1 unless "ADDR:HOST_PORT:PORT"
config_dir = "~/.config/opencode"      # opencode config root (default: ./opencode/ if present, else this); relative = under config/
[env]                                  # plain environment variables for the container
HIP_VISIBLE_DEVICES = "1"              # HOME and USER are managed by openjail
PYTHONUNBUFFERED = "1"                 # `openjail init` writes this, OPENCODE_DISABLE_FREE_MODELS and the git identity
OPENCODE_DISABLE_FREE_MODELS = "1"
GIT_AUTHOR_NAME = "Your Name"         # git identity (filled from the host's git config)
GIT_AUTHOR_EMAIL = "you@example.com"
GIT_COMMITTER_NAME = "Your Name"
GIT_COMMITTER_EMAIL = "you@example.com"
[limits]                               # resource caps; a missing key gets a default computed from the host
memory = "24g"                         # default: 3/4 of the host's RAM
memory_swap = "24g"                    # RAM + swap; default: same as memory (no swap); "-1" = unlimited swap
cpus = 12                              # default: 3/4 of the host's CPUs (more than the host has is lowered to it)
pids = 4096                            # processes and threads; default 4096
shm = "1g"                             # /dev/shm size (counts against memory once used); default 1g, "none" = 64m
[[mounts]]
src = "~/models"
dst = "/models"                        # read-only unless rw = true
```

`path` extends the container's PATH for everything in it (opencode, its shells, `openjail bash`, `exec`) without
repeating the image's own folders: openjail reads the image's PATH and puts these in front. Point it at where a
`[[mounts]]` entry lands. Setting PATH in `[env]` instead replaces it whole; openjail refuses both at once.

`"none"` removes a limit. The defaults are computed on each start from the host running the container, so a jail dir
moved to another machine adapts; `openjail init` writes them, commented, for the host it runs on. Rootless Docker
applies limits only on cgroup v2 with the controllers delegated to users (`openjail doctor` warns on cgroup v1).

The config root's `plugin/` and `plugins/` folders are created if missing, so they are always mounted. A running container keeps the config it started with: `run`, `join` and `opencode` only attach. Use
`openjail reload` after editing the toml, the Dockerfile or the opencode config root (openjail warns when
they changed). `openjail reload-opencode` is the lighter option when opencode itself is stale (agents, skills): it only
runs `opencode reload`, no new mounts, so it cannot pick up toml or Dockerfile changes. Single files such as `opencode.jsonc` are bind-mounted, and an editor that replaces the file
leaves the container on the old one until the next start. Full examples are in `examples/config/`.

Flags override the toml (`--gpu`, `--config-dir`, `-e`). `config/Dockerfile` builds the project's own image,
silently, whenever it or the base image changes: start it with `ARG BASE=openjail/opencode:latest` / `FROM ${BASE}` (the default only silences a Docker lint warning; openjail always passes `BASE`).

Trust: `config/` is as trusted as your shell. The agent cannot reach it, and a repository cloned into `workspace/`
cannot ship openjail config (it still can ship opencode's own project config: `opencode.json*`, `.opencode/`). A jail dir that is (or is in) a git
repository below your home and was never used on this host is refused until you approve it with `openjail trust DIR`,
and so is a jail dir inside another project's workspace: read its `config/` first (mounts, env, ports, Dockerfile).
`openjail init` approves the jail dir it makes. Env values are visible to the agent inside the container: no secrets.

## Credential deny rules

The agents share one home, so openjail adds deny rules for their credential files to each agent's own permissions:
`~/.claude/.credentials.json`, `~/.claude.json` and its backups, opencode's `auth.json`, database (`opencode*.db`) and
service files, Pi's `auth.json` and `mcp-auth.json`.

```toml
[hardening]
deny_credentials = true                      # default; false drops the built-in list
deny_paths = ["/home/openjail/.ssh"]         # your own additions: absolute paths in the container, for every agent
```

- This is a guardrail against reading or printing a credential by accident (a `grep -r` over the home, a debug dump
  into a log or a commit). It is not isolation: the agents run as the same user, and a script that opens the file
  itself is not stopped. The jail is the boundary.
- opencode and Claude Code get their rules from a generated read-only file (`/etc/opencode/opencode.json`,
  `/etc/claude-code/managed-settings.json`, kept under the project's state folder on the host) that their user config
  cannot lower. Claude Code's file also carries what the image sets there (no remote control, no self-update). It can
  be skipped when a Team/Enterprise login delivers server-managed settings.
- Pi's rules go into its permission extension's config (`@gotgenes/pi-permission-system`, in the image). A config of
  yours is merged into a copy; one that cannot be merged is left alone. A project's `.pi` config or an agent's
  frontmatter can override them.
- opencode: shell commands such as `cat` are not covered, and `deny_paths` inside `/workspace` are not matched.
- `openjail doctor` and `info --json` say which agents got the rules, and why one did not.

## Network: closing outbound traffic

By default a jail is on the engine's network: its agents can reach the internet, the local network and the services
of this host that listen beyond 127.0.0.1. A `[network]` table in `openjail.toml` closes all of it, then opens only
what you list:

What it is for: keeping an agent from reaching what it has no business with (a careless `curl`, a tool that phones
home, a scan of the local network), and recording what it tried. It is a guardrail against agents being careless, not
a wall against one that is trying to get out: a container is not a security boundary.

```toml
[network]                 # present, even empty: nothing leaves the jail
internet = true           # bool only
lan  = true               # bool, or a list (below)
host = [11435, "8000-8100", "53/udp"]   # bool, or a list of ports of services on this host
containers = ["openjail-llm:11435", "some-db:5432,5433", "cache"]   # bool, or a list of containers by name
log = "all"               # connection log: "all" (default), "refused" or "off"
log_max_mib = 16          # its size on disk, in MiB (1 to 1024)
```

An empty `[network]` closes everything: no internet, no local network, no host service, no other container, no DNS.
Connections made *to* the jail still work (`ports`, OpenChamber, `openjail web`).

- **`internet = true`** opens every address that is not private, link-local, loopback, multicast or reserved
  (0.0.0.0/8, 10/8, 100.64/10, 127/8, 169.254/16, 172.16/12, 192.168/16, 224/4, 240/4; `::1`, fc00::/7, fe80::/10,
  ff00::/8), on every port and protocol, and the DNS resolvers the engine gave the companion (port 53). Without it
  nothing resolves a name. A local network that uses public address ranges is opened by this key, not by `lan`.
- **`lan = true`** opens the private ranges: 10.0.0.0/8, 100.64.0.0/10 (so also VPN-style addresses such as
  Tailscale's), 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, fc00::/7 and fe80::/10. **`lan = [...]`** opens only
  what the entries say, one rule each:

  ```toml
  lan = ["192.168.1.0/24", "10.0.0.5", "10.0.0.5:443", "10.0.0.0/8:22,443", "10.0.0.7:8000-8100",
         "10.0.0.53:53/udp", "fd00::/8", "[fd00::1]:443"]
  ```

  An entry is an IPv4/IPv6 address or CIDR range (an IPv6 address followed by ports goes in brackets), then
  optionally `:` and ports: comma-separated numbers or `first-last` ranges, 1 to 65535, with `/udp` (or `/tcp`, the
  default) after them for the whole entry. No ports: every port and protocol.
- **`host = true`** opens every port of this host's addresses as the jail sees them; **`host = [...]`** opens
  those ports (numbers, or strings such as `"8000-8100"`, `"22,443"`, `"53/udp"`). The host's addresses are the
  engine networks' gateways, the engine's host aliases (`host.docker.internal`, `host.containers.internal`) and the
  addresses of this host's interfaces, read when the jail starts. A service listening on 127.0.0.1 only is never
  reachable. To reach the LLM server (`openjail llm up`) when it listens on the host's bridge address:
  `host = [11435]`.
- An empty list means `false`.
- **`containers = [...]`** opens other containers, by name: `"NAME"` (every port and protocol) or `"NAME:PORTS"` with
  the same ports syntax as `host` (`"some-db:5432,5433"`, `"name:8000-8100"`, `"dns:53/udp"`). **`containers = true`**
  opens every container on the networks openjail knows as container networks: the networks the companion is on
  and the host's container bridges (the subnets that are otherwise closed, see Order). The host stays closed.
  How a name is reached:
  - the container must run in this engine when the jail starts: it is looked up with `inspect` first, and the start is
    refused, before anything starts, when it does not exist, is stopped, or has no network with an address. A container
    of the **other** engine (Docker's, for a Podman jail, or the reverse) cannot be reached as a container: if it
    publishes a port on this host, use `host = [PORT]`;
  - openjail **never modifies** that container. The companion joins a network the container is already on (Docker:
    `docker network connect` on the companion; Podman: the companion is created on the targets' networks instead of its
    default one, since a rootless Podman container cannot mix the two and cannot join one later). When the container is
    on several networks, Docker takes `bridge` if it is on it, else the first by name; Podman the first by name;
  - the name resolves through the hosts file the jail shares with its companion (no DNS, so it works with nothing
    else open), and the rule names the address the container had at that moment;
  - **the address is taken when the jail starts.** A container that restarts can get another one: the rule and the name
    then point at the old address (at nothing, or at another container). openjail does not rewrite them while the
    jail runs. It says so: `openjail net status` prints one line per named container (`reachable`, `now has address X`,
    `gone or stopped`) and a command that finds the jail already running prints a `warning:` line on stderr. `openjail
    reload` takes the new address. A container started with a fixed address (`--ip`, on a network of its own) never
    has the problem.
- **Refused, not ignored.** A connection the rules do not allow is answered at once: the program gets "No route to
  host" ("Permission denied" over IPv6) instead of waiting for its own timeout, so a tool fails fast. That error is
  not the "Connection refused" of a closed port on a machine that was reached, which tells the two apart.
- **Order.** The rules are evaluated in this order: loopback and replies; IPv6 neighbour discovery on the link; DNS (only with `internet = true`); `host`
  ports; then this host's addresses are **closed**; the named `containers` are opened; the engine's networks and the host's container bridges are
  **closed** (opened instead with `containers = true`); then `lan`; then `internet`; the rest
  is refused and counted. So `lan` and `internet` never open this host or another container, whatever their ranges
  say: a `lan` entry that names this host or a container's address is closed, only `host` opens the host and only
  `containers` opens a container.
- **The LLM server by name.** `containers = ["openjail-llm:11435"]` (the port inside the server's container, which
  `openjail llm up` prints) and the provider URL `http://openjail-llm:11435/v1`. Under Docker the server is on the
  default bridge already; under Podman `openjail llm up` puts it on a network of its own (`openjail-llm`), so a server
  started by an earlier version needs `openjail llm restart` once.
- **`openjail net status`** prints what the table opens, the log's mode, file and size and, while the jail runs, the
  companion's rules with their packet counters (what each opening let through, how much was refused). Not running: it
  says so; a jail that started without the table: it says it is on the engine's network and that `openjail reload`
  applies the table. `info` (text and `--json`) and audit R3 name the openings and the log too.
- **Rules on the command line.** Two global options, repeatable, for the container the command creates:

  ```
  openjail --net internet --net lan=10.0.0.5:443 serve    # the table's openings, plus these
  openjail --net-only host=11435 serve                    # instead of the table's openings
  openjail --net-only none serve                          # nothing leaves the jail
  ```

  A rule is `internet`, `lan`, `host` or `containers` (the same as `KEY = true`), or `lan=ENTRY`, `host=ENTRY`,
  `containers=ENTRY`: one entry, in the syntax of the toml lists (`lan=10.0.0.5:443`, `host=8000-8100`,
  `containers=openjail-llm:11435`), with the same errors, naming the option. `none` goes with `--net-only` only, alone
  among the `--net-only` options (`--net none`, an unknown key and `internet=...` are errors).
  The effective rules are what the table opens (nothing when `--net-only` is given, or when there is no table), plus
  every `--net-only` rule, plus every `--net` rule: `internet` is on if any says so; for `lan`, `host` and `containers`
  `true` wins, else the lists are joined without duplicates. The table's `log` settings stay. A project **without** a
  `[network]` table is filtered by these rules alone (log on, defaults), and the "no table" warning is not printed.
  `info`, `net status`, audit, `claude` (`--net internet` lets it start) and the `reload` check of named containers
  all use the effective rules. They apply to the container the command **creates**: the companion records what it
  was started with (label `openjail.net.opens`), and the fingerprint covers the options when some are given, so a
  later command *without* them (or with others) says the configuration changed and that `openjail reload` applies it;
  `openjail --net internet reload` applies them. `net status` adds `in force since its start: ...` when the running
  companion's rules differ from what the table and the command line give now.
- **The connection log.** One line per connection attempt, no payload. The kernel's own retries of an unanswered
  attempt (the same packet again, for up to a minute) are not repeated; a program that tries again opens a new
  connection and gets a new line:

  ```
  2026-12-21T09:14:03+00:00 refuse tcp 192.168.1.20 22 lan
  2026-12-21T09:14:05+00:00 allow tcp 140.82.112.3 443 internet
  ```

  Time (UTC), `allow` or `refuse`, protocol, destination address, destination port (`-` when the protocol has none),
  and the rule that decided it (`lan`, `host`, `container NAME`, `dns`, `internet`, `engine resolver`, `containers`;
  `refused` when nothing opened it). Lines that start with `#` are the listener's own notes (start, rotation, stop).
  - `log = "all"` (the default when the table exists) records every new connection, allowed or refused; `"refused"`
    only what was dropped; `"off"` nothing, and the companion is the plain `sleep` of before. Loopback, replies and
    IPv6 neighbour discovery are never logged.
  - The file is `<data dir>/<project hash>/net/connections.log` on the host (`net status` and `info` print the path),
    next to `connections.log.1`. At half of `log_max_mib` the file is renamed to `.1`, replacing the previous one, so
    the two together stay under the cap and the oldest lines go first.
  - `openjail net log [-n N] [-f]` prints the last N lines (100; `-n 0`: all, the older file first); `-f` then follows
    the file until Ctrl-C, across rotations. It reads the files on the host: no jail has to run.
  - **No log, no network.** The listener (`openjail-netlog`, in the `openjail/net` image) is the companion's main
    process. If it cannot run or cannot write (a full disk, a folder that is not writable), it exits, the companion ends
    with it and the jail loses its network. At start the jail is not started and the message says why. `log = "off"`
    is the way out.
  - The folder is mounted into the companion only: the jail can neither read, change nor delete the log. The folder
    and the log files are writable by anyone (777, 666): under rootful Docker the companion's root has no right to
    override file permissions, and a project started under one engine and then the other is written by two different
    users. The folders above it are yours alone, so nobody else reaches them.
  - It cannot say **which agent** made a connection (opencode, Claude Code and Pi share the jail's namespace and user),
    nor the **domain name** (the firewall sees addresses).
  - `openjail gc` and `gc --all` leave the folder alone; `uninstall` removes it with the rest of the data dir.
  - A project with a table needs `openjail build` once: the log needs the new `openjail/net` image (label
    `openjail.net=2`); with the old one the start is refused, with the command to run (or `log = "off"`).
- **How.** A second container per jail, the companion (`<jail>-net`, image `openjail/net`), owns the network
  namespace and holds an nftables ruleset there, with `CAP_NET_ADMIN` as its only capability. The jail joins that
  namespace with no capability at all, so the agents can neither read nor change the rules. The companion holds no
  workspace, no home and no credentials; its only process is the connection log's listener (`sleep` with
  `log = "off"`), and its only mount is the log's folder.
- **Order of start.** The companion starts, openjail reads from it the host's addresses, the engine's subnets and the
  resolvers, the rules load, then the jail starts. If the rules do not load, the jail is not started.
- **Claude Code** needs the internet: `openjail claude` (and `--claude run` or `join`) is refused in a project whose
  table does not have `internet = true`, before any container starts. opencode and Pi are not refused.
- **Image.** `openjail build` also builds `openjail/net` (a few MiB on top of the same Debian base); `export` puts it
  in the bundle when it exists. Without it a project with the table refuses to start.
- **Commands.** `stop` and `reload` end both containers, `list` shows the companion with role `net`. Adding,
  removing or changing the table takes `openjail reload`.
- **Without the table** a start prints one warning line saying the jail's outbound traffic is open. A later version
  will close it by default.
- **Not there yet:** openings while the jail runs, rules by domain name.
- **What was checked.** The listener (netlink binding, parsing of real logged packets, rotation, clean stop) was run in
  a network namespace on a development machine, IPv4 only, outside any container; its parts are unit-tested. Nothing of
  the log was run in a container on a real engine: the companion's command, mount and folder mode, the image label and
  the start check were checked against the fake engine only, and the `log` statements were loaded with `nft -f` in a
  throwaway namespace (syntax only). The rule syntax and the mechanism (companion, jail joining its namespace, rules the jail
  cannot read or change, a rule added while it runs) on rootful Docker 29 and rootless Podman 5.4 (Debian 13) with
  `tests/net/probe.sh`. This code, the openings and the facts it reads were checked against a fake engine only, not
  yet on a real one; the generated rules were loaded in a throwaway network namespace. **`containers` in particular
  was checked against the fake engine only**: no real Docker or Podman has joined a companion to a target's network
  with this code yet. Not checked: Debian 12's Podman 4.3, Docker 20.10.

## Limits

- No user-level config file for privileged per-project settings.
- `gc` does not prune old base images (`podman rmi` / `docker rmi openjail/opencode:<ver>`).
- Rootless Podman: `openjail web` is not reachable from the host; without a `docker0` interface Podman jails cannot
  reach the LLM server through the host (by container name they can, with a `[network]` table).
- Docker: the default bridge network is shared by every container on it (audit R3/R5); the `docker` group is
  root-equivalent on the host (audit `+sock`): rootless Podman avoids both.
- Known issues: a baked plugin also listed in your own `opencode.jsonc` loads twice (keep it in one place); offline,
  opencode cannot fetch its model catalog (harmless: configure models explicitly); SELinux hosts may need `:z` on bind
  mounts (not handled); Claude Code cannot save `/model` or "always allow" into the read-only `settings.json`.

## Thanks

openjail is mostly glue. It stands on these open source projects (and their own dependencies):

- **Harnesses and UIs:** [opencode](https://opencode.ai); [Pi](https://pi.dev); [OpenChamber](https://openchamber.dev)
  and its phone apps; [opencode-cockpit](https://www.npmjs.com/package/opencode-cockpit), baked as the default plugin.
- **Pi packages:** [pi-subagents-hub](https://github.com/ahati/pi-subagents-hub) (ahati) and, before it,
  [pi-subagents](https://www.npmjs.com/package/@tintinweb/pi-subagents) (tintinweb);
  [pi-permission-system](https://github.com/gotgenes/pi-packages) (gotgenes);
  [pi-context-inspector](https://www.npmjs.com/package/pi-context-inspector);
  [openchamber-pi-connector](https://github.com/eliottness/openchamber-pi-connector) (eliottness), which makes
  OpenChamber talk to Pi; and the themes of [awesome-pi-themes](https://github.com/isashi/awesome-pi-themes) (isashi
  and its theme authors).
- **Inference:** [llama.cpp](https://github.com/ggml-org/llama.cpp) (ggml-org) and [ROCm](https://github.com/ROCm/ROCm);
  [aiohttp](https://github.com/aio-libs/aiohttp) under the gate.
- **Containers:** [Podman](https://podman.io) and [crun](https://github.com/containers/crun),
  [Docker](https://www.docker.com) (Moby), [Debian](https://www.debian.org) and [Ubuntu](https://ubuntu.com) base
  images, [Node.js](https://nodejs.org).
- **In the image:** git, [ripgrep](https://github.com/BurntSushi/ripgrep), [fd](https://github.com/sharkdp/fd),
  [jq](https://github.com/jqlang/jq), [tmux](https://github.com/tmux/tmux), Xvfb, Python, GCC and the Debian build tools, the Liberation fonts.
- **Around it:** [argcomplete](https://github.com/kislyuk/argcomplete) for shell completion.

Patched or forked copies (`pi/patches/`, the forks under GigAnon) carry changes we intend to offer upstream.

## License

[BSD 3-Clause](LICENSE). The projects above keep their own licenses; the images openjail builds contain them under
those terms.
