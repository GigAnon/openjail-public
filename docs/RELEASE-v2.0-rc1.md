# openjail v2.0-rc1

A release candidate. Since v1.1-rc2: Podman support (rootless by default), a host inference server
(`openjail llm`), a security audit against ANSSI's Docker recommendations, and OpenChamber inside the jail.

## Breaking changes

- **Rootless Podman is the default engine** when it works on the host; Docker otherwise. Pin one with
  `engine = "docker"` in `openjail.toml` or `OPENJAIL_ENGINE=docker`. Hosts with both: see Upgrading.
- **Every container start uses `--pull never`**: a missing image is an error, never a registry download.
- **Resource limits are on by default** (`[limits]`): 3/4 of the host's RAM (no swap) and CPUs, 4096 processes, and a
  1 GiB `/dev/shm`. Each can be set or turned off (`"none"`).
- **`openjail migrate` is removed.** A host still on v1.0's Docker volumes runs it with v1.1-rc2 first.

## New

### Engines
- **Podman**: rootless with `--userns=keep-id` (files written in the jail are yours on the host), a seccomp profile
  with Docker's namespace rules, GPU access (`render` group and crun needed), `list` across both engines, and a guard
  against running one project under both. `export`/`import` work across engines.
- **Rootless Docker** is detected and supported.

### Commands
- **`openjail info [--json] [--sizes]`**: where a project's state, config and mounts are, its limits, its image (or
  how to get one) and what is running. Read-only.
- **`openjail doctor`**: checks the engine, data dir, workspace, config root, GPU devices, image, and from inside a
  container: home and /tmp, `host.docker.internal`, proxies, and each model provider's address, telling "nothing
  listens" from "loopback only" from "firewall". Never builds or pulls.
- **`openjail audit [--json]`**: the project's container against ANSSI-FT-082 (R1 to R16 plus extra checks), with the
  evidence for each; exit code 1 on a failure.
- **`openjail chamber [stop|status|logs]`**: [OpenChamber](https://openchamber.dev) (a web UI for opencode, and the
  server its phone apps pair with) inside the jail, run from the host's AppImage: same `/workspace` as the agent, no
  Node in the image, update checks and the third-party relay off. `openchamber = "<AppImage>"`, `openchamber_bind`,
  `openchamber_port` in `openjail.toml`; needs `web_password`.
- **`openjail export`** shows its progress.
- **Tab completion** (optional, through argcomplete): commands, options, files, running containers, model names.
  `openjail completion` prints the setup.

### Configuration (`openjail.toml`)
- `engine = "docker" | "podman"`.
- `[limits]`: `memory`, `memory_swap`, `cpus`, `pids`, `shm`.
- `path = [...]`: folders put in front of the container's PATH, everywhere in the container.
- A per-project opencode config folder, `<jail>/opencode/`, used when no other config root is set (packed by
  `export --with-project`).

### Image
- `nano`, `xvfb`/`xauth` (`xvfb-run -a <program>` for programs that need a display), and the libraries Electron apps
  need (e.g. draw.io desktop: `xvfb-run -a drawio --no-sandbox --disable-gpu ...`). The image grows to about 1.46 GB.
- `openjail build --claude` records the Claude Code version (shown by `info` and `export`).

### `openjail llm`: a host inference server
llama.cpp's `llama-server` in a container (ROCm, CUDA or CPU image), behind a gate that loads models on demand and
can pause inference and free the GPUs for another job (`/gate/*` leases, see `llm/gate/API.md`). Jails reach it at
`host.docker.internal:11435`. Docs: `llm/README.md`.
- `openjail llm init | build | up | down | restart | status | logs | history | bench | pause | resume | load |
  unload | reload | config`.
- **Instances**: several llama-servers in one container, each with its own port, models (declared once, shared),
  environment (e.g. `HIP_VISIBLE_DEVICES`) and pause lease.
- **Shared config**: the config lives in a volume, so every user of the engine sees the same one:
  `openjail llm config pull | push FILE | rollback`, `openjail llm up --config FILE`.
- **Memory**: `llm init` sizes the prompt cache (`--cache-ram`) and the container's memory and swap for the host;
  `status` shows peak use, the limit, swap and out-of-memory kills, and warns when the prompt caches can outgrow
  them or instances share a GPU.
- `llm bench`: llama-bench with the model's own settings, GPU temperatures and clocks, results kept.
- NVIDIA without the container toolkit (`gpu = "nvidia-host"`); multi-GPU tensor split over NCCL.

## Upgrading

- **Hosts with Docker and Podman** move to rootless Podman unless pinned. Stop the projects' Docker containers, copy
  the image once (`docker save openjail/opencode:latest | podman load`; project images rebuild themselves), then
  `openjail reload` each project. GPU under rootless Podman: be in the `render` group and install `crun`;
  `openjail doctor` checks both.
- Existing `openjail.toml` files work unchanged; the new limits apply by default.
- `openjail llm` is new: `openjail llm init`, edit `llm.toml`, `openjail llm config push llm.toml`,
  `openjail llm build`, `openjail llm up`.

## Known issues

- A plugin baked into the image and also listed in your own `opencode.jsonc` loads twice; `doctor` warns. Keep it in
  one place.
- Offline, opencode cannot fetch its model catalog (harmless): configure your models.
- `openjail web` is not reachable from the host under rootless Podman (use `openjail chamber`).
- Podman-only hosts (no `docker0`): jails cannot reach `openjail llm` yet.
- `openjail opencode ARGS`: opencode takes its first argument as a project folder.

## Not verified on real hosts yet

Rootless Docker; Podman 4.3 (Debian 12) outside the test bench; rootless Podman limits on cgroup v2; AppArmor and
SELinux paths; `openjail llm` instances on real GPUs.
