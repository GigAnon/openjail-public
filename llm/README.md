# openjail-llm

One inference container per host: llama.cpp's `llama-server` behind a gate that can pause inference and
free the GPUs on request. Jails reach it at `host.docker.internal:11435`, plain
opencode on the host at `127.0.0.1:11435`.

```
openjail llm init        # ~/.config/openjail/llm.toml from llm.example.toml: set gpu, models_dir, [models.*]
openjail llm build       # image from source: openjail/llm:<llama.cpp tag>-<backend><version> and :<backend>
openjail llm up          # container openjail-llm (restart policy unless-stopped); the model loads on first use
openjail llm status      # gate state, lease, loaded model
openjail llm pause --token me --unload    # stop inference and free the GPUs (waits for running requests)
openjail llm resume --token me --load default
openjail llm logs -f
openjail llm down
```

opencode provider (OpenAI-compatible): `baseURL` = `http://host.docker.internal:11435/v1` in a jail; the model id is the
`[models.<name>]` name.

## Layout

| Path | What |
|---|---|
| `Dockerfile` | `BACKEND=rocm` (default, ROCm 10.0 base, gfx1100), `cuda` (CUDA 12.8, sm_86 + sm_89; `--cuda-archs` for others), `cpu`. llama.cpp is cloned at a pinned tag and checked against its commit; built without web UI and without HTTPS client. Ships `llama-server` and `llama-bench`. |
| `gate/llm_gate.py` | The gate (aiohttp). Port of the previous gate: same `/gate/*` lease contract, plus llama-server supervision. Doc at the top of the file. |
| `gate/API.md` | The gate's API for clients: endpoints, lease rules, status fields, error codes, recipes, mapping from Ollama's API. |
| `gate/test_llm_gate.py` | Tests; `fake_llama_server.py` is the stand-in child process. `cd gate && python3 -m unittest test_llm_gate` |
| `llm.example.toml` | Config template, every key commented. |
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
- Differences from the previous gate: `/gate/resume-and-load` respects the lease (409 when another token holds it; a
  tokenless resume-and-load only ends a tokenless pause); `/gate/status` has `api_version: 2`, `backend`, `inflight`;
  the default state is `running`; no Ollama-native `/api/*`.

## NVIDIA without the container toolkit

`gpu = "nvidia-host"` is the recommended NVIDIA mode, toolkit installed or not: `up` passes `/dev/nvidia<N>`, `nvidiactl`, `nvidia-uvm(-tools)` and mounts the host's driver
libraries (`libcuda.so.1`, and `libnvidia-ptxjitcompiler`, `-nvvm`, `-gpucomp`, `-ml` when present, found with
`ldconfig -p`) plus `nvidia-smi` read-only into `/usr/local/nvidia`, on the CUDA image's library path. No root, no host
configuration; they always match the host's driver. Device nodes that are not world-writable get their group added.
`/dev/nvidia-uvm` only exists once the host has run a CUDA program since boot.

Measured on an RTX A1000 laptop (Qwen3-1.7B Q8_0, 32K context): `nvidia-host`, `nvidia` (toolkit runtime) and
`nvidia-cdi` gave the same speed (72 tok/s) and VRAM (3957 MiB). The toolkit routes mount the whole driver into the
container (Xorg modules, Vulkan/EGL, video, OptiX, firmware...) and a CDI spec names files by driver version, so it
must be regenerated (as root) after each driver update; `nvidia-host` mounts the compute subset and looks it up at
each `up`. `nvidia` and `nvidia-cdi` are refused up front when the host is not set up for them.

## Firewall

Host clients reach the container through its published ports, and jails reach it through the docker0 address
(`host.docker.internal`), so the host firewall must let traffic through between the host and docker0. A restrictive
default (OUTPUT policy DROP) blocks it: the gate runs but nobody can reach it. `openjail llm up` and `openjail doctor`
tell this apart from a gate that does not answer, and give the rule:

    sudo iptables -I OUTPUT -o docker0 -j ACCEPT      # host -> containers (published ports)
    sudo iptables -I INPUT  -i docker0 -j ACCEPT      # containers -> host (jails -> host.docker.internal)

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

## Offline (air-gapped) hosts

`openjail export --llm openjail/llm:cuda -o bundle.tar` adds the LLM image and `llm/` to the bundle; `openjail import`
loads it and says so; `openjail llm init` then works from the extracted bundle. Model files are not in the bundle.

## Measured (dev host, 2x RX 7900 XTX, no peer access, Qwen3.8-27B Q8_0, b12124, 2026-11-06)

| Setup | Generation (free prose) | Prefill (23K prompt) | Context that fits |
|---|---|---|---|
| layer split, q8 KV | 22.8 tok/s | | 262K |
| layer split + MTP | 42 tok/s | 1243 tok/s | 262K (GPU1 ~1.4 GB free) |
| tensor split 1:1 + MTP, f16 KV | 58-65 tok/s (68-78 at 23K context, summarising) | 941 tok/s | 240K (GPU0 ~0.6 GB free), 224K recommended |

- MTP: `--spec-type draft-mtp` with a GGUF that keeps the MTP block (the "fused" files): ~2.5 tokens per step at 50%
  acceptance on prose.
- Tensor split needs `-fit off`. It was measured with an f16 KV cache only: quantized KV with tensor split has been
  supported since llama.cpp PR #23792 (merged 2026-06-01, in b12124; the refusal in upstream's docs/multi-gpu.md is
  stale). Measured at 224K + vision + MTP: q8_0 KV frees 3.0/2.5 GB (GPU0/GPU1) at the same speed as f16 within noise
  (534 vs 542 tok/s prefill on the image prompt, 57-63 vs 54-62 tok/s generation), short context only. With q8_0 KV,
  262K + vision + MTP fits (3.1/2.5 GB free): the reference config. At 214K tokens of context: exact recall of a fact
  hidden mid-prompt, 606 tok/s prefill on average, 28-29 tok/s generation; a repeated 214K prompt starts in 0.36 s
  (prompt cache). Qwen3.8 reasons before answering: leave `max_tokens` headroom. Tensor split costs ~25% of prefill without peer access,
  gains ~1.5x in generation: the better trade for agents (the prompt cache makes most prefills small; a repeated 23K
  prompt re-processed 4 tokens).
- `--tensor-split` other than 1:1 crashed with out-of-memory on device 1 even at 49.9/50.1. Cause (llama.cpp
  `llama_meta_device_get_split_state`): attention and its KV cache are split in whole KV heads (4 here), each boundary
  is rounded down and the remainder goes to the last device in that layer's rotation, so any ratio other than exactly
  1:1 gives one device 3 of the 4 KV heads on half the full-attention layers (+25% KV on that card, ~1.9 GB at 240K).
  For this model, rebalance by moving other buffers (e.g. the projector with `HIP_VISIBLE_DEVICES`), not with the ratio.
  262K in tensor split: q8_0 KV (to measure) or a smaller weight quantization.
- Vision (`--mmproj`, the model repo's F16 projector, 0.9 GB) works together with tensor split and MTP: a 1536x1024
  three-panel character sheet was described correctly; ~1500 image tokens, the whole 1553-token prompt (image encoding
  included) in 2.9 s, then 68 tok/s. The projector and its buffers (~1.4 GB) all go to the first device (GPU0: 0.4 GB
  free at 200K, GPU1 3.1 GB). `HIP_VISIBLE_DEVICES = "1,0"` in `[container] env` puts it on GPU1 instead (not the
  display card): 1.7 GB free on each card at 200K, 0.85-0.92 GB at 224K (the reference config), same speed. Image tokens are 32x32 px; `--image-min-tokens 1024`
  (recommended by llama-server for Qwen-VL grounding) raises a 512x512 image from 256 to 1024 tokens, no breakage.
- Parallel slots (`--parallel 4`, 128K, tensor split + MTP + mmproj): 4 concurrent requests at 31-39 tok/s each, ~115
  tok/s aggregate (one alone: 57); a 5th waits for a free slot; MTP stays active per slot; each slot keeps its prompt
  cache.
- Unload (process end) gives all the VRAM back under ROCm: GPU1 27 MB, GPU0 1.2 GB (the desktop).
- Load: 21 s from the page cache, 36 s from disk.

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
- **`openjail llm bench [MODEL]`**: pauses the gate and unloads (refused if someone else holds a pause), runs
  `llama-bench` in the container with the model's split, tensor split, KV type, devices and env (`-p`, `-n`, `-d`
  depths, `-r`, `--args '...'` for more), samples GPU temperatures, power and clocks every 2 s, resumes and reloads the
  model. Prints the table and the per-GPU thermal summary (hotspot max, power mean, clock mean and min while busy);
  saves results and provenance (image, args, env, samples) to `~/.local/share/openjail/llm-bench/`. llama-bench has no
  speculative decoding and no projector: MTP gains do not show there, compare like with like.

## Not done yet

Several instances per host, the config in a Docker volume, `audit` coverage, API keys for a LAN bind, `network =
"host"`.
