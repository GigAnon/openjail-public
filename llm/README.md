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
| `gate/test_llm_gate.py` | Tests; `fake_llama_server.py` is the stand-in child process. `cd gate && python3 -m unittest test_llm_gate` |
| `llm.example.toml` | Config template, every key commented. |

## Gate in short

- **Data port 11435**: `/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/messages` (+ token counting),
  `/v1/models` (answered by the gate, no load). Everything else is 404: llama-server's slots, props, metrics, UI and
  agent tools are not reachable. Requests while paused: 423. First request with nothing loaded: loads the default
  model (or the last one loaded through `/gate/load`).
- **Control port 11436** (published on 127.0.0.1 only): `/gate/status`, `/gate/pause`, `/gate/resume`, `/gate/load`,
  `/gate/unload`, `/gate/resume-and-load`. `control = "jail"` in the config also serves them on the data port.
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

## Not done yet

`export`/`import` of the LLM image, `doctor`/`audit` coverage, API keys for a LAN bind, a trimmed ROCm runtime image.
