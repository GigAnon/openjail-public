# openjail v3.0

Since v2.0-rc1: one container and one home per project for every agent, Pi as a third
agent (with tmux, subagents, permissions and OpenChamber support), outbound network filtering per jail with a
connection log (`[network]`), opencode pinned to 2.2.7 with a checked download, telemetry off for every agent, the
container user renamed to `openjail`, llama.cpp v1.1.1 for `openjail llm`, and a test suite for the CLI that found
and fixed a number of bugs.

## Since v3.0-rc1

- **`openjail gc` keeps sockets and named pipes** in a jail's `/tmp`, whatever their age. A socket keeps the date
  its server started, so `gc` deleted the socket of a tmux server that had been running for more than a week: the Pi
  windows of `openjail pi` kept running but could no longer be reached. (If that happened to you:
  `openjail exec pkill -USR1 tmux` makes tmux create its socket again.)

## Breaking changes

- **One container and one home per project.** opencode, Claude Code and Pi no longer get a container and a home
  each: a project has one container (`openjail-<project>-<hex>`) and one home, with every agent the image holds in
  it. Tools installed in the home (a uv-managed Python, Playwright's browsers) work for all of them, and one agent
  can run another. The first start stops the per-agent containers of an older openjail (it says which, and what ends
  with them) and merges `claude-home/` and `pi-home/` into `home/`, once, without overwriting or deleting anything.
  What it costs: the agents' credentials share a home (see the credential deny rules below), `[limits]` bound them
  together, and `stop`/`reload` end the sessions of all of them (`--claude`/`--pi` on these two are ignored with a
  note).
- **`openjail opencode` no longer makes a throwaway container**: it starts the project's container and runs opencode
  in it, like `openjail claude`; the container stays up until `openjail stop`.
- **`openchamber_pi_port` is required** when `openchamber` is set and the image holds opencode and Pi: each agent has
  its own OpenChamber instance, on its own port.
- **`openjail info --json`**: `running[].tool` is now `running[].tools` (a list); `state.dirs` has one `home`
  (`claude-home`, `pi-home` only if an older openjail left them); new `project.tools`, `mounts.configs`,
  `openchamber.instances`, `hardening`.
- **`openjail build` installs opencode 2.2.7 by default**, not the newest release: from 2.3.0 on, subagents run in the
  background and later versions compact in the background, which a single local GPU server serves badly.
  `--version latest` (or `X.Y.Z`) still picks another one.
- **The container user is `openjail`**, home `/home/openjail` (it was `opencode`, `/home/opencode`): every agent
  runs there, not only opencode. Images have `/home/opencode` pointing at the new home, so paths saved before still
  resolve; see Upgrading.
- **Telemetry and update checks are off by default for every agent** (Claude Code's nonessential traffic, opencode's
  auto-update, Pi's install telemetry; `DO_NOT_TRACK=1`). To turn one back on, set its variable in `[env]`.
- **`openjail stop` and `reload` act on every running container of the project** (opencode, Pi, Claude Code), each
  restarted with its own agent. `--pi`/`--claude`, or a container name, still pick one. Before, a plain `reload` only
  looked at opencode containers.
- **The base image is about 250 MB larger**: a C/C++ toolchain (`build-essential`, `pkg-config`, `python3-dev`), for
  pip packages without wheels, node-gyp, cgo, cargo's linker and `make`.

- **A cloned jail dir must be approved once**: a jail dir that is, or is inside, a git repository (below your home)
  and was never used on this host is refused until `openjail trust DIR`; so is a jail dir inside the workspace of
  another project (where an agent can write). Jail dirs you already use keep working; `openjail init` approves the
  one it makes. Before, openjail printed a warning and used the jail's `config/` anyway.
- **`[env]` values and `-e K=V` no longer appear on the engine's command line**: they reach it through its
  environment (`-e NAME`), so other users of the host cannot read them in the process list. `--dry-run` shows the
  names only. `web_password` and OpenChamber's passwords travel the same way.
- **`openjail.toml` is type-checked**: a `[[mounts]]` entry without `src`/`dst`, a boolean in `[env]` or a
  non-string where a string is expected is now an error with a one-line message.

## New

### Pi, a third agent
- **`openjail build --pi`** adds [Pi](https://pi.dev) 1.7.0 and its extensions (`pi/package.json`, locked) to the
  image: subagents with nesting (pi-subagents-hub, built from a pinned commit of our fork), opencode-like per-agent
  permissions (pi-permission-system) and `/context`. Node.js is pinned and its SHA-256 checked; the image gets `node`
  and the packages, no npm.
- **`openjail --pi build`** makes a Pi-only image, without opencode (about 1.33 GB instead of 1.71 GB, tagged
  `openjail/opencode:pi-<Pi version>`). opencode commands refuse to start on it.
- **`openjail pi`** (or `--pi` on any command). Pi runs in tmux inside the
  container, so it keeps running when the terminal closes: `openjail pi` reattaches, `--new` opens another window,
  `--list` shows them; prefix Ctrl+Space (`pi_tmux_prefix`).
- **Configuration** in the jail's `pi/` folder (or `--config-dir`, `$OPENJAIL_PI_CONFIG_DIR`, `pi_config_dir`, else
  `~/.pi/agent`), mounted read-only; permissions by `permission:` frontmatter in agent files; examples in `examples/pi/`.
  `openjail` warns about files in that folder that Pi never reads and about `npm:`/`git:` packages it would skip.
- **`--pi-package NAME@X.Y.Z`** (repeatable, implies `--pi`) bakes more Pi packages into the image.
- **Themes**: the themes of awesome-pi-themes (pinned, hash-checked), `verdigris-nocturne` by default.
- **OpenChamber drives Pi** with `openjail --pi chamber`, through a connector (our fork of openchamber-pi-connector,
  pinned and tree-hashed): chat, tool calls, permission prompts (also from nested subagents) and subagent task cards.
- `bash`, `exec` and `chamber` reach the agent that runs when none is named (Pi alone, for instance).

### Commands and configuration
- **`ports = [...]`** in `openjail.toml` publishes container ports (`PORT`, `HOST_PORT:PORT` or
  `ADDR:HOST_PORT:PORT`; 127.0.0.1 unless an address is given), on Docker and rootless Podman. Applied when the
  container is created (`openjail reload`); each port is checked free first; shown by `info`.
- **Git identity check**: `doctor` and every start warn when `[env]` sets only some of the four `GIT_AUTHOR_*` /
  `GIT_COMMITTER_*` variables, or a name one letter away from one (each agent has its own home, so a missing one broke
  commits in one agent and not another).
- `doctor` treats a Pi-only image as informational, not a failure, unless opencode was asked for.
- `openjail build` checks the opencode download against a pinned SHA-256; for another `--version`,
  `--opencode-sha256 HEX` supplies the hash, and without it the build warns and prints the hash it computed.
- `openjail build --dry-run` prints the URLs it would download and downloads nothing.

- **`openjail --version`**: `git describe` and the commit date from a checkout; `export` stamps that identity into
  the bundled script and the bundle's README, so an offline host can say which openjail it runs.
- **`openjail gc --all`**: every project of the host, on Docker and Podman: old `/tmp` files, project images that
  are not their project's newest (a project that moved to the other engine leaves its old ones behind) or whose
  project is gone, `/tmp` volumes of older versions. Listed, then removed on confirmation (`--yes`, `--dry-run`).
  On Docker, projects you have no state for may be another user's: they are left unless `--orphans`.
- **`openjail llm gc`** removes the LLM images that are not current: kept are the ones a container uses, the one the
  config names and those behind the moving tags (`openjail/llm:rocm`, `:cuda`).
- **`openjail uninstall` covers Docker and Podman** when both are installed, and finds Podman's `localhost/` images.
- **Offline bundles**: the README describes Docker or Podman and all three agents; `--with-project` also packs the
  jail's `pi/` folder and warns when `openjail.toml` holds `web_password` or secret-looking `[env]` keys.
- **The project home is never followed out of**: a symlink planted there from inside the jail stops the start
  instead of having the host create files at its target.
- **`openchamber_bind`** accepts IPv6 addresses and is checked to be an IP address.

- **Credential deny rules** (`[hardening]`, on by default): each agent's own permission config denies the credential
  files of all of them, so that one is not read or printed by accident. A guardrail inside the jail, not a boundary:
  see the README for what each agent's rules cover and do not. `deny_paths` adds your own.
- **OpenChamber, one instance per agent** in the one container: opencode's on `openchamber_port`, Pi's on
  `openchamber_pi_port`, side by side; `openchamber_autostart` starts the one of the agent the command runs.

### Network
- **`[network]` table: outbound traffic closed, then opened as listed.** With the table in `openjail.toml` nothing
  leaves the jail except what it opens:
  - `internet = true`: every address that is not private, and DNS;
  - `lan`: `true`, or a list of addresses, ranges and ports;
  - `host`: `true`, or a list of ports of this host's services (`host = [11435]` for an LLM server);
  - `containers`: `true`, or container names with optional ports (`["openjail-llm:11435"]`). A named container must
    run in the same engine and is never modified; its address is taken at start, and `net status` says when it moved.
  This host and other containers are closed ahead of `lan` and `internet`, whatever their ranges say.
- **Refused connections fail at once** ("No route to host") instead of timing out, so tools do not hang.
- **Connection log**, on by default with the table: one line per attempt (time, allow or refuse, protocol,
  destination, port, rule) in a file on the host that the jail cannot reach, capped by `log_max_mib` (16).
  `log = "refused"` or `"off"` change it; `openjail net log [-f] [-n N]` prints it. No log, no network: if the
  listener cannot write, the jail loses its network.
- **On the command line**: `--net RULE` adds to the table's openings, `--net-only RULE` replaces them
  (`--net-only none`: nothing), for the container the command creates. A project without a table is filtered by
  them alone.
- **`openjail net status`**: what is open, the log, and the live rules with their packet counters.
- **How**: a second container per jail (`<jail>-net`, new image `openjail/net`, built by `openjail build`) holds
  nftables rules in the network namespace the jail joins; the agents can neither read nor change them. It is a
  guardrail against careless agents, not a security boundary.
- `openjail claude` needs `internet = true` (or `--net internet`) in a project with the table.
- `openjail llm up` under Podman puts the server on a network of its own (`openjail-llm`) so that jails can reach it
  by name; its published ports are unchanged.
- **Without the table** nothing changes, except one warning line at each start saying that outbound traffic is open;
  a later version closes it by default.
- Run on rootful Docker 29 and rootless Podman 5.4 (Debian 13). Not run: Debian 12's Podman 4.3, Docker 20.10.
  README, "Network: closing outbound traffic".
- `tests/net/probe.sh` checks, without openjail, that a host's engine supports the mechanism; `tests/net/jail-check.sh`
  reports, from inside a jail, what it can reach.

### Image
- C/C++ toolchain: see Breaking changes.

### `openjail llm`
- **llama.cpp v1.1.1** (was a nightly, b12124): Qwen4 support and CUDA/HIP fixes. `openjail llm build` accepts release
  tags (`vX.Y.Z`) and gives them their nightly build number.
- `llm status` shows the running image and its llama.cpp ref and commit; `status` and `bench` say when the image tag
  was rebuilt after the container started (`openjail llm restart` applies it).
- `llm bench --batched 1,2,4` runs `llama-batched-bench` (now in every image): prefill and aggregate generation with
  concurrent sequences, which `llama-bench` cannot show.
- Instances accept typed model keys (`ctx`, `parallel`, `kv`, `split`, `tensor_split`...) in `[instances.*]` tables:
  the instance's values win, so one model can run with different slots or split on each instance.
- NVIDIA tensor split: the CUDA image uses NCCL (llama.cpp's default on Linux); a hang on some two-card hosts is
  documented with workarounds (`GGML_CUDA_ALLREDUCE = "none"`, `NCCL_P2P_DISABLE = "1"`) in `llm/README.md`.
- Benchmarks (`llm/BENCHMARKS.md`) for tensor split on two and three cards and for a single card; a design note for a
  router in front of several endpoints (`llm/ROUTER.md`, nothing implemented).

- **A model that does not fit in the GPU memory** is answered with 503 `insufficient_vram` and a `Retry-After`
  header, instead of a failed start and a 30 s wait: the gate remembers what each model's load took, does not start
  one that cannot fit while something else holds the GPU, and loads it at the first request once the memory is free.
  After a load that did run out of memory, it retries as soon as memory was freed. The backoff answer
  (503 `backend_failed`) now carries `Retry-After` too. `vram_check = false` in `[gate]` turns the check off.
- **The gate refuses requests from web pages** (any request with an `Origin` header): its ports have no
  authentication, and a page open in a browser on the host could otherwise pause or unload it.
- **`openjail llm bench --chat`**: one long answer asked from the running server, with the model as configured
  (speculative decoding included), from an empty context and from fuller ones (`--fill 0,50%`): prefill and
  generation speed as a harness sees them.
- **`openjail llm bench`** passes the model's environment through the engine's environment, like `[env]`.

### Project
- **Licence: BSD 3-Clause.**
- **CLI test suite** (`python3 -m unittest discover -s tests/cli -q`, no container engine or network needed): a fake
  Docker/Podman, `--dry-run` snapshots of every command, and scenario and unit tests; see `tests/cli/README.md`.
  Writing it found and fixed bugs: engine failures and a malformed `openjail.toml` now exit with one line instead of a
  traceback; JSONC trailing commas inside strings were stripped; `[limits] cpus = nan` is refused; a harness word
  (`opencode`, `claude`, `pi`) is only taken as the command in command position (`-C pi serve` no longer stops at `pi`);
  `--dry-run` no longer probes the engine in `doctor` or writes anything in `export`; `openjail.toml` keys that openjail does not know are warned
  about once.
- README: philosophy, quick start for Pi, Claude Code and the inference server, thanks.

## Upgrading

- Rebuild the image: `openjail build` (add `--pi` for Pi; `--version latest` to keep the newest opencode instead of
  2.2.7). Then `openjail reload` each project.
- Nothing to do for the container user rename: projects keep their home folder on the host, mounted at the new path,
  and images built before keep working with this openjail. Change paths you wrote yourself in project Dockerfiles or
  configs when convenient. opencode's web login is still user `opencode` (its server's user).
- To keep a telemetry or update check you relied on, set its variable in `[env]` (for example `DO_NOT_TRACK = ""`);
  Claude Code's switch is also in its managed settings, so it stays off there.
- `openjail llm`: `openjail llm build` (or import a new image), then `openjail llm restart`. Podman users also run
  `openjail llm restart` once to put the server on the `openjail-llm` network, which is what makes it reachable by name
  (`containers = ["openjail-llm:11435"]`) from a jail with a `[network]` table.
- A project with a `[network]` table: `openjail build` once (new `openjail/net` image, with the connection log's
  listener), because the log is on by default; an old image is refused with that hint. Or `log = "off"`.
- One container per project: nothing to prepare. The first start of each project stops its old containers and merges
  its homes; logins are kept. If the image holds opencode and Pi and you use OpenChamber, add `openchamber_pi_port`
  to `openjail.toml` first. A Pi OpenChamber instance left running from before needs `openjail reload`.
- Scripts that read `openjail info --json`: see the key changes above. Scripts that passed `--pi`/`--claude` to
  `stop` or `reload` keep working (the flag is ignored).

## Known issues

- Podman-only hosts (no `docker0`): jails cannot reach `openjail llm` through the host yet; a jail with a `[network]`
  table reaches it by container name.
- The `[network]` table was run on rootful Docker 29 and rootless Podman 5.4 (Debian 13) only: not on Debian 12's
  Podman 4.3 nor on Docker 20.10. `tests/net/probe.sh` tells what a host's engine supports before relying on it.
- A project whose container ran before starts about five seconds slower than a new one: `openjail stop` ends
  opencode's service without letting it remove its registration from the home, and the next start waits for the
  dead one before taking over. Nothing is lost.
- `openjail claude`: Ctrl+Z leaves the terminal unusable (Claude Code suspends itself to a shell that a jail does
  not have). Do not use it; to recover, `openjail exec pkill -CONT claude` from another terminal, or close the
  terminal (the conversation is kept, `openjail claude --continue`).
- Pi with pi-subagents-hub: the workflow tool's script reference (about 4,000 tokens) is in every prompt. openjail's
  default `subagents.json` sets `workflowToolExposure`, a key the hub does not read; add `"workflowReference": "skill"`
  to a `subagents.json` in your Pi config folder to move it to its skill.
- Pi is 1.7.0 and the subagents fork is based on upstream 2026.11.212; newer versions of both are prepared for the
  next release.
