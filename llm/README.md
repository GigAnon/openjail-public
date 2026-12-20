# openjail-llm

One inference container per host: llama.cpp's `llama-server` behind a gate that can pause inference and
free the GPUs on request. Jails reach it at `host.docker.internal:11435`, plain
opencode on the host at `127.0.0.1:11435`.

```
openjail llm init        # ./llm.toml from llm.example.toml: set gpu, models_dir, [models.*]
openjail llm config push llm.toml   # validated, into the volume openjail-llm-config (every user of the engine reads it)
openjail llm build       # image from source: openjail/llm:<llama.cpp tag>-<backend><version> and :<backend>
openjail llm up          # container openjail-llm (restart policy unless-stopped); the model loads on first use
openjail llm status      # gate state, lease, loaded model
openjail llm pause --token me --unload    # stop inference and free the GPUs (waits for running requests)
openjail llm resume --token me --load default
openjail llm logs -f
openjail llm down
```

Config: `openjail llm config` (check: each model's command line), `config pull [FILE]`, `config push FILE` (checked by
the image's gate first; the previous version is kept), `config rollback`; then `openjail llm reload` (or `restart` for
`[container]`, `[limits]`, instance ports; `status` says which). Writes go through a short-lived container running as
the container's root with no capabilities (the volume's top directory belongs to it under Docker and rootless Podman);
the files are 0644. `$OPENJAIL_LLM_CONFIG=FILE` bypasses the volume. Before the volume: `~/.config/openjail/llm.toml`,
still read (with a note) until the first push. Under rootless Podman the volume is per user, like the container.

opencode provider (OpenAI-compatible): `baseURL` = `http://host.docker.internal:11435/v1` in a jail; the model id is the
`[models.<name>]` name.

A jail whose project has a `[network]` table (outbound closed, see the main README) reaches the server by container
name instead: `containers = ["openjail-llm:11435"]` in that table and `baseURL` = `http://openjail-llm:11435/v1`.
`openjail llm up` prints both lines (the port is the one inside the container; with `[instances]` there is one line
per instance). The server's published ports stay as they are. Under Docker the server is on the default bridge, where
a Docker jail's companion already is. Under rootless Podman, `up` puts the server on a network of its own,
`openjail-llm` (created when missing, removed by `uninstall`): a server started by an older version keeps running as it
is, without that network, until `openjail llm restart`. If the network cannot be created, `up` warns and starts the
server as before; jails then cannot reach it by name.

## Layout

| Path | What |
|---|---|
| `Dockerfile` | `BACKEND=rocm` (default, ROCm 10.0 base, gfx1100), `cuda` (CUDA 12.8, sm_86 + sm_89; `--cuda-archs` for others), `cpu`. llama.cpp is cloned at a pinned tag and checked against its commit; built without web UI and without HTTPS client. Ships `llama-server` and `llama-bench`. |
| `gate/llm_gate.py` | The gate (aiohttp): `/gate/*` lease contract and llama-server supervision. Doc at the top of the file. |
| `gate/API.md` | The gate's API for clients: endpoints, lease rules, status fields, error codes, recipes. |
| `gate/test_llm_gate.py` | Tests; `fake_llama_server.py` is the stand-in child process. `cd gate && python3 -m unittest test_llm_gate` |
| `llm.example.toml` | Config template, every key commented. |
| `BENCHMARKS.md` | Measurements per host (speeds, memory, context, vision, slots, thermals). |
| `check-deps.sh` | Run at the end of the image build: fails it when a llama.cpp binary or library has an unresolved shared library (libcuda excepted, it comes from the host). |
| `trim.sh` | `openjail llm build --rocm-runtime trim`: copies only what llama.cpp needs from the ROCm image (see below). |

## Gate in short

- **Data port 11435**: `/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/messages` (+ token counting),
  `/v1/models` (answered by the gate, no load). Everything else is 404: llama-server's slots, props, metrics, UI and
  agent tools are not reachable. Requests while paused: 423. First request with nothing loaded: loads the default
  model (or the last one loaded through `/gate/load`).
- **Control port 11436** (published on 127.0.0.1 only): `/gate/status`, `/gate/pause`, `/gate/resume`, `/gate/load`,
  `/gate/unload`, `/gate/resume-and-load`, `/gate/reload`. `control = "jail"` in the config also serves them on the data
  port.
- **Unload = the llama-server process ends** (SIGTERM, then SIGKILL after `stop_timeout`): the only VRAM release that
  can be trusted under ROCm. llama.cpp's `--sleep-idle-seconds` is refused (known race: a request arriving as it falls
  asleep hangs or crashes it); `idle_unload` in `[gate]` does the same job from outside.
- **`pause?unload=1`** pauses, waits for running requests (`drain_timeout`), then unloads: one operation, so nothing
  reloads the model in between. Busy at the deadline: 409, still paused, model kept; `force=1` cuts running requests.
- **Instances** (`[instances.<name>]`): several llama-servers in the one container, each with its own data port,
  lease, loaded model and statistics, a subset of the `[models.*]`, its own `env` (GPU selection) and `args`, and optionally the typed model keys
  (`ctx`, `parallel`, `kv`, `split`, `tensor_split`...), which then apply to all its models and win over theirs.
  `/gate/*` take `instance=`; pause, resume and unload without it act on every instance (leases all or nothing), load
  finds the instance from the model. `openjail llm status/pause/resume/unload/load/history/bench` take `--instance`.
  Without `[instances]`: one instance, as before. Details: [gate/API.md](gate/API.md#instances).
- `/gate/resume-and-load` respects the lease (409 when another token holds it; a tokenless resume-and-load only ends a
  tokenless pause); `/gate/status` has `api_version: 3`, `instances`, `inflight`; the default state is `running`.

## NVIDIA without the container toolkit

`gpu = "nvidia-host"` is the recommended NVIDIA mode, toolkit installed or not: `up` passes `/dev/nvidia<N>`, `nvidiactl`, `nvidia-uvm(-tools)` and mounts the host's driver
libraries (`libcuda.so.1`, and `libnvidia-ptxjitcompiler`, `-nvvm`, `-gpucomp`, `-ml` when present, found with
`ldconfig -p`) plus `nvidia-smi` read-only into `/usr/local/nvidia`, on the CUDA image's library path. No root, no host
configuration; they always match the host's driver. Device nodes that are not world-writable get their group added.
`/dev/nvidia-uvm` only exists once the host has run a CUDA program since boot.

Measured on an RTX A1000 laptop GPU (Qwen3-1.7B Q8_0, 32K context): `nvidia-host`, `nvidia` (toolkit runtime) and
`nvidia-cdi` gave the same speed (72 tok/s) and VRAM (3957 MiB). The toolkit routes mount the whole driver into the
container (Xorg modules, Vulkan/EGL, video, OptiX, firmware...) and a CDI spec names files by driver version, so it
must be regenerated (as root) after each driver update; `nvidia-host` mounts the compute subset and looks it up at
each `up`. `nvidia` and `nvidia-cdi` are refused up front when the host is not set up for them.

## When a model does not load

A request that needs a model waits for its load and gets the answer; when the load fails it gets an error to act on,
and the gate tries again by itself at a later request. Every such answer has a `Retry-After` header (and
`retry_after` in the body), in seconds.

| Answer | When | What the gate does next |
|---|---|---|
| 502 `backend_exited`, `backend_start_failed` | llama-server failed to start or to load the model (its last error lines are in `message`) | the next requests get 503 `backend_failed` for `failure_backoff` seconds (`[gate]`, default 30), then the first one starts a new load |
| 503 `insufficient_vram` | the load ran out of GPU memory, or the model was not started because its last load took more memory than is free now (something else holds the GPU) | a request starts a new load as soon as it fits: at once when the model was not started; after a failed load, once at least 1 GiB was freed on a GPU or the backoff is over |
| 503 `backend_failed` | inside the backoff after another failure | as above |

`POST /gate/load` (or `openjail llm load`) tries at once, whatever the backoff or the memory check says. The memory
check uses what the model's own last load took on each GPU, as measured by the gate (nothing is known before a
model's first load since the gate started: it is then simply tried); `vram_check = false` in `[gate]` turns it off.
A client that shares the GPU with the server (an image generator that pauses the gate, uses the GPU and resumes)
should free its memory before it resumes, and treat 503 with `Retry-After` as "ask again": the gate does not load
by itself, only when a request comes.

## Web pages

The gate has no authentication, and a browser on the host can reach its ports. It refuses every request that carries
an `Origin` header (what a browser adds to a cross-site request), with 403 `origin_not_allowed`: a web page cannot
pause it, unload a model or run inference. Its own clients (openjail, the agents, curl) send none.

## Firewall

Host clients reach the container through its published ports, and jails reach it through the docker0 address
(`host.docker.internal`), so the host firewall must let traffic through between the host and docker0. A restrictive
default (OUTPUT policy DROP) blocks it: the gate runs but nobody can reach it. `openjail llm up` and `openjail doctor`
tell this apart from a gate that does not answer, and give the rule:

    sudo iptables -I OUTPUT -o docker0 -j ACCEPT      # host -> containers (published ports)
    sudo iptables -I INPUT  -i docker0 -j ACCEPT      # containers -> host (jails -> host.docker.internal)

## Podman

`openjail llm` follows openjail's engine choice (rootless Podman when it works, else Docker; `OPENJAIL_ENGINE`
forces one). Under rootless Podman the container runs with `--userns=keep-id`, `gpu = "amd"` needs the crun runtime and your own access to /dev/kfd (as for jails; `openjail doctor` checks),
and `gpu = "nvidia"` (Docker's runtime) is refused: use `nvidia-host` or `nvidia-cdi`. Podman jails reach the server
through the host's docker0 address, so `bind = ["docker0"]` needs Docker installed alongside for now; a Podman-only
host is an open item (a jail with a `[network]` table does not need it: `containers = ["openjail-llm:11435"]`
reaches the server on its own network, see above). The restart policy survives a reboot only with `systemctl --user enable
podman-restart.service`. Measured on 2x RX 7900 XTX: same `bench` results as under Docker.

## GPU checks

llama.cpp loads its GPU backend at run time and silently falls back to the CPU when it cannot (a missing library, no
usable device): a 27B model then "works" at 1 token/s. Three guards:
- the image build fails on an unresolved shared library (`check-deps.sh`); ROCm 7.14+ images keep their libraries in
  `/opt/rocm/core-<version>/lib`, which the build registers with the dynamic linker;
- `openjail llm up` lists the devices llama-server sees and fails when `gpu` is set and it sees none; `openjail doctor`
  checks the same;
- the gate (`OPENJAIL_LLM_EXPECT_GPU`, set by `up` unless `gpu = "none"`) refuses to load a model when llama-server
  sees no GPU (503 `no_gpu`) instead of running it on the CPU.

When llama-server fails (out of memory on a device, an assertion), its last error lines are in `openjail llm status`
(`last error`); the whole output is in `openjail llm logs`.

## Trimmed ROCm runtime

`openjail llm build --rocm-runtime trim [--gpu-targets gfx1100]` (tags `...-rocm10.0.0-trim`, `rocm-trim`): a plain
Ubuntu base with only what llama.cpp needs from the ROCm image: the libraries its binaries and backends link to,
recursively, the HIP runtime and the libraries HIP loads at run time (comgr, HSA), and in the libraries' kernel
directories (`rocblas/library`, `hipblaslt/library`...) only the files of the target architectures. The manifest with
sizes is `/opt/openjail-llm/trim-manifest.txt` in the image. A missing kernel file only shows when a matrix shape needs
it: compare the trimmed and the full image with `llama-bench` across prompt and batch sizes (same results, same speed)
before using it. Tested here on a fake ROCm tree only.

## Memory

The container's memory limit (`[limits] memory`, default 3/4 of the host's RAM) covers llama-server's host memory:
the prompt cache (`--cache-ram`, in MiB, in a model's `args`), the vision projector, its buffers, and the model file's
page cache (which the kernel can drop). When the prompt cache is sized close to the limit, saving one more slot (e.g.
an opencode subagent handing back to its parent: the slot is picked by LRU and the previous state is cached) pushes
the container over and the kernel kills llama-server (exit code -9). The gate then says so ("killed by the
out-of-memory killer", with the limit and the peak), and `openjail llm status` shows `memory: peak ... of limit ...;
N out-of-memory kill(s)`. Seen on a 32 GB host: limit 22 GiB, `--cache-ram 20480` -> 21 kills; size the cache well
below the limit (e.g. 8192 there).

## Offline (air-gapped) hosts

`openjail export --llm openjail/llm:cuda -o bundle.tar` adds the LLM image and `llm/` to the bundle; `openjail import`
loads it and says so; `openjail llm init` and `openjail llm config push` then work from the extracted bundle. Model files are not in the bundle.

## Performance notes (measurements: [BENCHMARKS.md](BENCHMARKS.md))

On two RX 7900 XTX, Qwen3.8-27B Q8_0 runs at 52-65 tok/s with tensor split 1:1 + MTP,
at the model's full 262K context with a q8_0 KV cache and vision. What that rests on:

- **MTP** (`mtp = true`) needs a GGUF that keeps the model's MTP block (the "fused" files); about 2.5 tokens per step.
- **Tensor split** (`split = "tensor"`) needs `-fit off` (the default here) and flash attention. Without peer access
  it costs about 25% of prefill and gains about 1.5x in generation. Keep `tensor_split` even: attention and its KV
  cache are split in whole KV heads, rounded down, so with few KV heads (4 for this model) an uneven ratio moves a whole
  head to one card on half the layers (out of memory on 49.9/50.1). Rebalance by moving other buffers instead.
- **Quantized KV with tensor split** works since llama.cpp PR #23792 (merged 2026-06-01, in b12124; the refusal still
  listed in upstream's docs/multi-gpu.md is stale). q8_0 halves the KV cache at the same speed; q4_1 asserted on ROCm
  upstream.
- **Vision**: the projector and its buffers (~1.4 GB) go to the first device. `HIP_VISIBLE_DEVICES = "1,0"` (in the
  model's `env`, or `[container] env` to also hide an iGPU) puts them on another card than the display one. Image
  tokens are about one per 32x32 pixels; `image_min_tokens = 1024` is what llama-server recommends for Qwen-VL grounding.
- **Unload** (the process ends) gives all VRAM back under ROCm and CUDA.
- **Reasoning models** spend `max_tokens` on thinking first: clients need headroom.
- **NVIDIA tensor split hanging at warmup** (both cards at 100%, no progress): seen with two cards on a 3x RTX 6000 Ada
  host. The CUDA image is built with NCCL, llama.cpp's default exchange between GPUs on Linux. In the model's or
  instance's `env`: `GGML_CUDA_ALLREDUCE = "none"` (generic exchange: works there), `"internal"` (llama.cpp's own,
  two cards only), or `NCCL_P2P_DISABLE = "1"` to keep NCCL without direct card-to-card transfers. Layer split is
  unaffected.
- Known llama.cpp issues seen while testing (none blocking): MTP output can differ slightly from a run without it on
  quantized models (#25618); a reported decode slowdown past ~80K tokens with Qwen3.8 on some CUDA drivers (#27623; not
  seen on ROCm, 28-29 tok/s at 214K); garbage at 66-94K on RDNA4 with the raw `/completion` endpoint only (#30884);
  tensor split asserting on a slot's second request on some setups (#29466, #22307; not seen here).

## Config, reload, statistics, bench

- **Typed model keys** (`ctx` per slot, `parallel`, `shared_kv`, `kv`, `split`, `tensor_split`, `gpu_layers`, `mtp`,
  `template`, `mmproj`, `image_min_tokens`, `fit`, `env`, `extends`) become llama-server flags; `args` takes anything
  else. A flag owned by a key that is set cannot also be in `args`. `-fit off` is added unless `fit = true` or `-fit`
  is in `args`: what the config says is what loads, or the load fails (auto-fit silently shrinks the context, and is not
  implemented for tensor split). Warnings (uneven tensor split, q4_1 KV with tensor split, slots and context...) are
  printed by `openjail llm config` and shown in `status`.
- **The config's directory is mounted** (not the file: an editor that replaces the file would leave a file mount on
  the old copy). The gate re-reads `[gate]`, `[server]` and `[models.*]` before each load; `openjail llm reload`
  re-reads them at once and restarts the loaded model if its command line or env changed (once idle; not while paused).
  `status` says when the file changed the loaded model's settings. `[container]` and `[limits]` still need `restart`.
- **Per-request statistics** from llama-server's `timings`: a log line per request (prompt and cached tokens, prefill
  and generation speed, MTP acceptance, time to first token), and in `status` the last request and medians of the
  recent ones.
- **`status`** also shows the effective context per slot, slots and modalities (llama-server's `/props` after each
  load) and per GPU: VRAM, temperatures (edge, hotspot, memory), power and cap, clock, load, fan (AMD from sysfs;
  NVIDIA from nvidia-smi when mounted). `openjail llm history`: loads, stops, failures, pauses, with VRAM per GPU after
  each load and stop.
- **`openjail llm bench [MODEL] [--instance NAME]`**: pauses every instance and unloads (refused if someone else
  holds a pause), runs
  `llama-bench` in the container with the model's split, tensor split, KV type, devices and env (`-p`, `-n`, `-d`
  depths, `-r`, `--args '...'` for more), samples GPU temperatures, power and clocks every 2 s, resumes and reloads each
  instance's model. Prints the table and the per-GPU thermal summary (hotspot max, power mean, clock mean and min while busy);
  saves results and provenance (image, args, env, samples) to `~/.local/share/openjail/llm-bench/`. llama-bench has no
  speculative decoding and no projector: MTP gains do not show there, compare like with like.
  `--batched 1,2,4` runs `llama-batched-bench` instead (same model setup, same GPU sampling): prefill and aggregate
  generation with 1, 2 and 4 concurrent sequences, the multi-session behaviour `llama-bench` cannot show.
- **`openjail llm bench --chat [MODEL] [--task code] [--fill 0,50%] [--max-tokens 1500]`**: a number a user of a
  coding agent can relate to, not a precise benchmark. It asks the running server (nothing is paused or unloaded) for
  one long answer, with the model as configured: its template, its sampling and speculative decoding (`mtp`), which
  `llama-bench` leaves out. `--task code` (default) asks for a Python module with its tests, from a context filled
  with Python-looking code; `--task lorem` asks for paragraphs of lorem ipsum, from prose (`code,lorem` for both).
  Each is asked once from an empty context, then from fuller ones: `--fill` takes prompt sizes in tokens or as a
  share of the context one slot has (default `0,50%`). The filler does not repeat itself and is sized with the
  model's own tokenizer through a short first request, which also loads the model. The table gives, per task and
  fill level, the prompt size the server counted, the prefill speed (the prompt cache is off: the whole prompt is
  processed), the generation speed, the share of drafted tokens accepted and the wall time; `-r N` repeats each
  level. Lorem ipsum is easy to predict, so its drafts are accepted more often than on real work; code is closer to
  what an agent writes. Requests from other clients during the run share the server and lower the numbers.

## Not done yet

The config in a Docker volume, `audit` coverage, API keys for a LAN bind, `network =
"host"`. A router (one port for every model, forwarding to other endpoints, metering, a handbrake): design in
[ROUTER.md](ROUTER.md).
