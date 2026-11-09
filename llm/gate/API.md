# openjail-llm gate: API for clients

The gate sits in front of the llama-server processes in the `openjail-llm` container: one by default, or one per
**instance** (`[instances.*]` in the config, see [Instances](#instances)). Clients get inference (OpenAI- and
Anthropic-compatible) on a **data port** (one per instance), and lifecycle control (pause, unload, load, reload,
status) on the **control port**. This file is the contract for clients; `llm_gate.py`'s docstring is the
maintainer's view, and the code is the reference when they differ.

The lease semantics (`/gate/pause`, `/gate/resume`) are those of the previous gate, so a client of that
gate keeps working for pausing. Inference goes through `/v1/*`; Ollama's `/api/*` does not exist here (see the
migration table at the end).

## Where

| Listener | In the container | Published by `openjail llm up` | Reached from a jail as |
|---|---|---|---|
| data | `0.0.0.0:11435`; with instances, each instance's `port` | `127.0.0.1:<port>` and the docker0 address (`bind` in `[container]`); instances: the same port number | `http://host.docker.internal:<port>` |
| control | `0.0.0.0:11436` | `127.0.0.1:<control_port>` only | not reachable, unless `control = "jail"` |

With `control = "jail"` in `[container]`, every `/gate/*` endpoint is also served on the data port, for
clients that can only reach the data port (a GPU job running in a jail). Default ports: 11435 and 11436. There are no
API keys: an `Authorization` header is accepted and dropped, never forwarded.

`GET /healthz` answers on every listener: `{"ok": true, "state": "running"|"paused"|"mixed", "phase": "<backend
phase>"|"mixed"}`, plus `"phases": {instance: phase}` with several instances.

## Instances

With `[instances.<name>]` tables, the gate runs one llama-server per instance, each with its own data port, pause
lease, loaded model, statistics and history. An instance lists the `[models.*]` it may load (a model can be listed
by several), its default model, its `env` (e.g. `HIP_VISIBLE_DEVICES`) and extra llama-server `args`. Without
`[instances]`, there is one instance named `default` and the gate behaves as with api_version 2.

- **Inference:** each data port serves its own instance. `GET /v1/models` lists that instance's models.
- **Control:** every `/gate/*` endpoint takes `instance=<name>`.
  - `pause`, `resume`, `unload`, `resume-and-load` **without `instance=` apply to every instance**. Leases are
    all or nothing: if another token holds the pause of any one of them, nothing changes (`owned: false`, or
    409 for a resume).
  - `load` (and `resume?load=`, `resume-and-load`) needs to know where to load. Without `instance=`, it is the only
    instance serving that model; when several do, or no model is named and there are several instances: **400**
    `{"error": "instance_required", "message"}`.
  - Answers that cover several instances (or any, when instances are configured) add `"instances": {name: {...}}`
    with each one's details.
- Instances that share a GPU compete for its VRAM; the gate warns (`warnings` in `/gate/status`) but does not
  arbitrate: pause one before loading a large model in the other.

## Data plane (inference)

| Method, path | Behaviour |
|---|---|
| `POST /v1/chat/completions` | Proxied to llama-server, streaming or not, without buffering. |
| `POST /v1/completions` | Same. |
| `POST /v1/responses`, `POST /v1/responses/input_tokens` | Same (OpenAI Responses API as llama-server implements it). |
| `POST /v1/messages`, `POST /v1/messages/count_tokens` | Same (Anthropic Messages API). |
| `GET /v1/models`, `GET /models` | Answered by the gate from its config; loads nothing. See below for `meta`. |
| `GET /v1/models/<id>` | One entry, or 404. |
| anything else | 404 `{"error": "not_allowed", "path": ...}`. llama-server's `/slots`, `/props`, `/metrics`, UI and tools are not exposed. `[gate] extra_paths` can add `"METHOD /path"` entries. |

Request handling:

- **While paused**, inference is refused before it reaches llama-server: **423** `{"error": "llm_gate_paused", ...}`.
  Retry after the pause ends; don't treat it as a failure of the model.
- **Nothing loaded:** the request first loads a model (a "lazy load"): the last one loaded through
  `/gate/load`, `resume?load=` or `resume-and-load` if any, else the default model (of that instance). The request waits for the
  load, up to `[gate] load_timeout` (900 s by default). A 27B model takes 20-40 s.
- **The request's `model` field does not choose the model.** Whatever is loaded answers. To switch models, use
  `POST /gate/load`. `GET /v1/models` lists the names, with `meta.loaded` and `meta.default`.
- **No inference timeout in the gate:** long generations are not cut. Pick your client's timeout from the
  work: prefill of a 27B model on two consumer GPUs runs at roughly 600-1000 tokens/s, so a 200K-token prompt takes several minutes
  before the first byte.
- **Client disconnect:** the gate closes the upstream request, and llama-server stops generating.
- **Body limit:** `[gate] max_body_mib` (64 MiB): **413** above. Base64 images fit easily.
- **Upstream failure:** before any byte was sent, **502** with `{"error": "backend_unreachable" |
  "upstream_payload_error" | "proxy_error", ...}`. After bytes were sent, the gate closes the connection,
  so a truncated answer can never look complete: treat an unterminated stream as a failure.

`/v1/models` entries are OpenAI's shape plus a `meta` object, so a client can pick a model without loading one:

```json
{"id": "qwen38", "object": "model", "created": 0, "owned_by": "openjail-llm",
 "meta": {"default": true, "loaded": false, "ctx": 262144, "slots": 1, "vision": true, "mtp": true,
          "source": "config"}}
```

| Field | Meaning |
|---|---|
| `default` | The model a lazy load brings up when no other was loaded explicitly. |
| `loaded` | Running and ready now. |
| `ctx` | Context per slot, in tokens (`null`: not set, llama-server uses the model's training context). |
| `slots` | Concurrent requests served at once (`null`: llama-server's default, 4 slots sharing one pool). |
| `vision` | Accepts images (a projector is configured). |
| `mtp` | Speculative decoding with the model's MTP block: faster generation, nothing for the client to do. |
| `source` | `config` (what the config asks for) or `loaded` (what llama-server reports for the running model). |

Answers are llama-server's, unchanged. Things worth knowing about them:

- `timings` (prompt and generated token counts and speeds, `cache_n` = prompt tokens reused from the cache,
  `draft_n` / `draft_n_accepted` with MTP) comes in non-streamed answers and in the last SSE event. The gate
  logs one line per request from it and keeps statistics (see `/gate/status`).
- **Reasoning models** (Qwen3.8) put their thinking in `message.reasoning_content` (streamed as
  `delta.reasoning_content`), separate from `content`. Thinking counts against `max_tokens`: with a tight
  `max_tokens`, `content` can come back empty with `finish_reason: "length"`. Leave headroom.
- **Vision:** when the model has `mmproj` configured, send images as OpenAI content parts:
  `{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}`. On Qwen3.8, image cost is
  about one token per 32x32 pixels (a 1536x1024 image is 1536 tokens), with at least `image_min_tokens`.
- **Structured output:** `response_format` (`{"type": "json_object"}` or a `json_schema`) as in OpenAI's
  API, implemented by llama-server.
- **Prompt cache:** a request that repeats an earlier prompt's prefix in the same slot re-processes only the
  new tokens (`cache_n` in `timings`). Keep stable content at the start of prompts.

## Control plane

All parameters are query-string parameters, except the model name for `load` and `resume-and-load` (JSON
body). Every answer is JSON. Validation:

- `token`: 1 to 256 characters.
- `ttl`, `drain_timeout`: a positive number of seconds.
- Flags (`unload`, `force`, `apply`): `1`, `true`, `yes` or empty for on; `0`, `false`, `no` for off.
- `instance`: one of the configured instances (see [Instances](#instances)).
- Anything else: 400 `{"error": "<message>"}`.

### Leases: who may pause

- A pause is held by a **token** (any string you choose: a client name plus a process id is a good one), or
  by no token.
- **Owner only.** While someone holds the pause, another token's pause is a no-op that answers **200 with
  `"owned": false`**. Always check `owned`.
- **Renewal.** Pausing again with the same token renews the lease with the new `ttl`.
- **Expiry.** A lease expires after `ttl` seconds (default `[gate] default_ttl`, 3600) and the gate resumes by
  itself. A crashed client cannot leave the LLM paused forever. Renew well before expiry during long jobs.
- **Resume with a token** succeeds only if that token holds the pause, or if the gate isn't paused; otherwise
  **409** `{"error": "gate_held_by_other", "holder": ..., "expires_in": ...}`.
- **Resume without a token** ends any pause. This is the manual override for an operator; clients should
  always pass their token.
- **While paused, no model loads**, whether lazily or through `/gate/load` by another token. That is what
  makes a pause safe for GPU work.

### `GET /gate/status`

With a single instance, the per-instance fields (`backend`, `requests`, `history`, `idle_for`, `upstream`,
`gate`, and the lease) are also at the top level, as in api_version 2. With several, they are only under
`instances`; the top-level `state` is `mixed` when the instances differ, and `holder`/`expires_in` appear when
one token holds the pause of every instance.

```jsonc
{
  "api_version": 3,
  "state": "running",                 // or "paused", then also "holder" and "expires_in" (seconds, null = no expiry)
  "default_ttl": 3600.0,
  "inflight": 0,                      // inference requests in progress (all instances)
  "idle_for": 12.3,                   // seconds since the last inference activity
  "idle_unload": 600.0,               // null = never
  "instances": {"default": {"state": "running", "inflight": 0, "idle_for": 12.3, "port": 11435,
                            "models": ["qwen38"], "default": "qwen38", "env": {},
                            "backend": {...}, "requests": {...}, "history": [...], "upstream": ..., "gate": ...}},
  "warnings": [],                     // config-wide: instances sharing a device, prompt caches above the memory limit
  "memory": {"max": 23622320128, "peak": 20401094656, "oom_kill": 0},   // the container's cgroup
  "backend": {
    "kind": "llama-server",
    "phase": "ready",                 // stopped | starting | ready | stopping | failed
    "model": "qwen38",                // while starting/ready/stopping
    "loading": null,                  // model being loaded, while starting
    "pid": 1234, "ready_for": 812.4, "load_seconds": 21.3, "loads": 3,
    "last_error": null,               // llama-server's last error lines after a failure, or a config error
    "devices": ["ROCm0: AMD Radeon RX 7900 XTX (24560 MiB, 24524 MiB free)", "..."],
    "props": {"ctx_per_slot": 262144, "slots": 1, "modalities": ["vision"], "build": "b12124-8bed7cf"},
    "config_changed": false,          // the config file now asks for other settings than the running ones
    "url": "http://127.0.0.1:8000"
  },
  "models": [{"id": "qwen38", "default": true, "instances": ["default"], "warnings": []}],
  "requests": {
    "total": 42,
    "last": {"at": 1762500000.0, "model": "qwen38", "prompt_n": 1553, "cache_n": 0, "prompt_tps": 534.1,
             "gen_n": 400, "gen_tps": 58.9, "draft_n": 468, "draft_accepted": 243, "ttft_s": 2.91, "total_s": 9.7},
    "recent": {"requests": 42, "gen_tps_median": 57.2, "prompt_tps_median": 610.0, "ttft_s_median": 0.4,
               "cache_hit_pct": 88.1, "draft_accept_pct": 51.3, "tokens_generated": 15233}
  },
  "gpus": [{"pci": "0000:03:00.0", "vram_total_mib": 24560, "vram_used_mib": 21486, "busy_pct": 97,
            "temp_edge_c": 77, "temp_junction_c": 106, "temp_mem_c": 84, "power_w": 277, "power_cap_w": 303,
            "sclk_mhz": 2474, "fan_rpm": 2727}],
  "history": [{"at": "2026-11-07T07:16:59+0000", "event": "ready", "model": "qwen38", "seconds": 21.3,
               "vram_used_mib": [21486, 22015]}],
  "control_on_data": false,
  "upstream": "http://127.0.0.1:8000", "gate": "http://0.0.0.0:11435",
  "paused_blocks_model_loading": true,
  "http": {"server": "aiohttp", "persistent_connections": true, "handler_cancellation": true},
  "apis": {"openai_compatible": "/v1/*", "anthropic": "/v1/messages"}
}
```

- **Missing readings:** GPU fields a host cannot report are omitted. AMD readings come from sysfs and NVIDIA
  readings from nvidia-smi; `gpus` is empty when neither is available. The iGPU, if visible, appears as a card
  too.
- **History events:** `load`, `ready`, `stopped` (with `reason`), `failed`, `crashed`, `config_error`,
  `paused`, `resumed`, `reloaded`. Only the last 20 are listed, oldest first.
- **Stability:** `api_version` changes when a field changes meaning or disappears. New fields can appear at any
  time: ignore the ones you don't know.

### `POST /gate/pause?token=&ttl=&unload=1&force=1&drain_timeout=&instance=`

Pauses, or renews a pause held by the same token (every instance, or `instance=`). Answer **200**:
`{"state": "paused", "previous": "running"|"paused", "holder", "expires_in", "owned": true|false}`.

With `unload=1`, and only if `owned`, the gate then waits for running inference to finish (`drain_timeout`,
default `[gate] drain_timeout` = 120 s) and stops llama-server. All of its VRAM and RAM is released: the process
ends. Pause and unload are one operation, so nothing can reload the model in between.

- **Unloaded:** **200** with `"unloaded": true, "model": "<name>"|null, "unloaded_models": [...]`. The model is
  `null` if nothing was loaded (or if the pause covered several instances: see `unloaded_models`).
- **Requests still running at the deadline:** **409** `{"error": "busy", "inflight": N, "unloaded": false, ...}`.
  The gate stays paused (you own the pause) and the model stays loaded. Retry, or use `force=1`.
- **`force=1`:** stops at once; running streams are cut.

### `POST /gate/resume?token=&load=&instance=`

Ends the pause (lease rules above), of every instance or of `instance=`. Answer **200** `{"state": "running", "previous": ...}`.

With `load=<model>` (or `load=default`), the gate also loads that model and answers once it is ready. The
answer is then that of `/gate/load` below, with `previous`. Loading here is how a client gets the model warm
again after its GPU work.

### `POST /gate/load?token=&drain_timeout=&instance=` (body `{"model": "<name>"}`, optional)

Loads a model, or switches to it; no body or `"default"` means the default model. With instances, `instance=` or
the model says where (see [Instances](#instances)); the answer names it in `"instance"`. The gate drains running
requests before a switch.

- **While someone else holds a pause:** **409** `gate_held_by_other`. The holder itself may load while paused.
- **Success:** **200** `{"state", "model", "backend": {...}}` once the model is ready.
- **Requests still running when a switch drains:** **409** `busy`.
- **Unknown model:** **400**.

The loaded model becomes the one later lazy loads bring back.

### `POST /gate/unload?force=1&drain_timeout=&instance=`

Stops llama-server (every instance's, or `instance=`) once idle. Answer **200** `{"unloaded": true|false, "model", "state", "unloaded_models": [...]}`,
or **409** `busy`. The gate's state doesn't change: if it's running, the next inference request loads the model
again. There is no lease check, so to keep the GPUs free use `pause?unload=1` instead.

### `POST /gate/resume-and-load?token=&instance=` (body `{"model": "<name>"}`, required)

Resume, then load, in one call; the same as `resume?load=`. Without `instance=` it resumes every instance and loads
on the one serving the model. Refused with **409** when the pause is held by another
token; a tokenless call only ends a tokenless pause. This is stricter than the previous gate, which resumed
unconditionally.

### `POST /gate/reload?apply=1&force=1&drain_timeout=`

Re-reads the config file now. The gate also re-reads it before every load, so this is only needed to apply a
change to the model that is already loaded.

- **Success:** **200** `{"reloaded": true, "changed", "models", "default", "warnings": {model: [...]}, "loaded",
  "loaded_config_changed", "restarted", "state"}`.
- **`apply=1`:** a loaded model whose command line or environment changed is restarted once idle. The answer
  then has `"restarted": true, "model", "backend"`. While the gate is paused, it is not restarted: it picks up
  the new config at its next load, and `message` says so.
- **Instances:** each one's `loaded`, `loaded_config_changed`, `restarted`... are under `instances`. Adding or
  removing an instance, or changing a port, needs a restart of the container (`openjail llm restart`): `reload`
  answers 400 `config_error` and keeps the running settings.
- **Invalid file:** **400** `{"error": "config_error", "message"}`. The previous settings stay in force.

## Load errors

A request or control call that needs a model load can fail with
`{"error": "<code>", "message", "state", "backend": {...}}`:

| Status | `error` | Meaning |
|---|---|---|
| 400 | `unknown_model` | Not in the config (or not served by that instance). |
| 400 | `instance_required` | Several instances serve the model (or no model was named): pass `instance=`. |
| 500 | `config_error` | The config file does not parse or validate. Nothing was started. Fix the file; the next request retries at once. |
| 502 | `backend_start_failed` | llama-server could not be started. |
| 502 | `backend_exited` | llama-server exited during the load. `message` quotes its last error lines (e.g. out of memory). |
| 503 | `backend_failed` | A load of this model failed less than `[gate] failure_backoff` seconds ago (30 s). The gate refuses to retry in a loop; `POST /gate/load` retries now. |
| 503 | `load_cancelled` | An unload or pause cancelled the load this request was waiting for. |
| 503 | `no_gpu` | The container was started for a GPU, but llama-server sees none. The gate refuses to run on the CPU. Operator issue: `openjail doctor`. |
| 504 | `load_timeout` | Not ready within `[gate] load_timeout`. |

## Recipes

**Free the GPUs for other work** (image generation, a benchmark):

```
POST /gate/pause?token=gpujob-<pid>&ttl=900&unload=1
    -> check owned == true and unloaded == true
    -> on 409 busy: retry (or force=1 if cutting a running request is acceptable)
    -> owned == false: someone else holds the GPUs; wait or give up, do not resume
during the job, every few minutes:
POST /gate/pause?token=gpujob-<pid>&ttl=900          (renewal)
after the job (also on failure):
POST /gate/resume?token=gpujob-<pid>                 (or &load=default to warm the model back up)
```

Pausing first and unloading in the same call matters. A plain `/gate/unload` followed by a pause leaves a window
in which any request reloads the model. Choose the TTL as the longest the job may take between renewals: if the
client dies, the gate resumes by itself after it.

**Make sure the model is warm before a latency-sensitive call:** `POST /gate/load`. It answers once ready, and
at once if the model is already loaded.

**Wait for the gate after `openjail llm up`:** poll `GET /healthz` until 200. Then either send the first request
(a lazy load) or `POST /gate/load`.

**Know what you are talking to:** `GET /gate/status` → `backend.props`: context per slot, number of slots, and
whether `vision` is available.

## From Ollama's API

| Ollama (through the previous gate) | Here |
|---|---|
| `GET /api/ps` (what is loaded) | `GET /gate/status` → `backend.phase`, `backend.model` |
| `POST /api/generate` with `keep_alive: 0` (unload) | `POST /gate/pause?unload=1&token=...` (or `/gate/unload` without the lease) |
| loading by sending a request with `model` | `POST /gate/load` with `{"model": ...}`; the request's `model` field selects nothing |
| `POST /api/chat` | `POST /v1/chat/completions` |
| `messages[].images: [base64]` | content parts `{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}` |
| `format: "json"` or a JSON schema | `response_format: {"type": "json_object"}` or `{"type": "json_schema", ...}` |
| `options.num_ctx`, `num_predict`, `temperature` | `num_ctx` is set in the gate's config (`ctx`); `max_tokens`, `temperature` per request |
| `GET /api/show` (model details) | `GET /v1/models` → `meta` (context, slots, vision); `GET /gate/status` → `backend.props` |
| `/gate/resume-and-load` resuming anyone's pause | only your own pause, or a tokenless one |
