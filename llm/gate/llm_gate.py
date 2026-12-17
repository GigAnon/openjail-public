#!/usr/bin/env python3
"""
openjail-llm gate: lease-based pause/resume and model (un)loading in front of llama-server.

Client-facing API description: API.md next to this file (keep it in step with changes here).

The gate owns one llama-server process per instance and starts or stops it. Unloading a model means ending its process,
the only release of VRAM that can be trusted under ROCm.

Listeners (inside the container; `openjail llm up` decides what gets published):

    data     0.0.0.0:11435   inference: an allowlist of OpenAI/Anthropic-compatible endpoints
    control  0.0.0.0:11436   /gate/* (pause, resume, load, unload, status)

With OPENJAIL_LLM_CONTROL_ON_DATA=1 the /gate/* endpoints are also served on the data port
(for clients that must pause the LLM and can only reach the data port, e.g. a GPU job in a jail).

Data plane:

    GET  /v1/models, /v1/models/<id>    answered by the gate from its config (no model load)
    POST /v1/chat/completions, /v1/completions, /v1/responses, /v1/responses/input_tokens,
         /v1/messages, /v1/messages/count_tokens       proxied (streaming, no buffering)
    GET  /healthz                       gate liveness (both listeners)

    Anything else is 404: llama-server's other endpoints (slots, props, tools, UI...) are not
    reachable from outside. [gate] extra_paths adds "METHOD /path" entries.

    A request that arrives while no model is loaded loads the default model first ("lazy load"),
    within [gate] load_timeout. While paused, inference is refused with 423 before it reaches
    llama-server.

Control plane (all parameters are query-string parameters unless noted):

    GET  /gate/status
    POST /gate/pause?token=&ttl=&unload=1&force=1&drain_timeout=
        With unload=1 and an owned lease, the gate
        then waits for in-flight requests to finish (drain_timeout, default [gate] drain_timeout)
        and stops llama-server: pause and unload are one operation, so nothing can reload the
        model in between. If requests are still running at the deadline: 409 "busy" (the gate
        stays paused, the model stays loaded). force=1 skips the wait (in-flight streams are cut).
    POST /gate/resume?token=&load=<model|default>
        Unchanged; load= also loads that model and answers once it is ready.
    POST /gate/unload?force=1&drain_timeout=
        Stop llama-server once idle. If the gate is running, the next request loads it again.
    POST /gate/load?token=          JSON body {"model": "<name>"} (optional: default model)
        Load (or switch to) a model; keeps the gate's state. Refused with 409 while someone
        else holds a pause.
    POST /gate/resume-and-load?token=   JSON body {"model": "<name>"}
        Resume, then load. Refused with 409 when the pause is held by
        another token (a tokenless call only resumes a tokenless pause).
    POST /gate/reload?apply=1&force=1&drain_timeout=
        Re-read the config file now (it is also re-read before each load). With apply=1, a loaded model
        whose command line or env changed is restarted once idle (409 "busy" at the deadline; not while
        paused). 400 "config_error" leaves the previous config in force.

    /gate/status also reports: llama-server's effective context per slot, slots and modalities (/props, after
    each load); whether the config file changed the loaded model's settings; per-request statistics from
    llama-server's timings (last request, medians of the recent ones); GPU readings (AMD: sysfs VRAM,
    temperatures, power, clocks; NVIDIA: nvidia-smi); recent lifecycle events (loads, stops, failures,
    pauses, with VRAM per GPU after loads and stops).

Instances: with [instances.<name>] tables, one llama-server per instance, each with its own data port (its `port`),
pause lease and loaded model, from a subset of the [models.*] (`models`), with its own `env` and `args` (after the
model's: the instance wins). /gate/* take instance=; pause/resume/unload without it apply to every instance. Without
[instances], one implicit instance "default" on the data port: the api_version 2 gate. See API.md, Instances.

Configuration: TOML file (OPENJAIL_LLM_CONFIG, default /etc/openjail-llm/llm.toml) with [gate],
[server], [models.<name>] and [instances.<name>] tables; see llm.example.toml. Models have typed keys (ctx, parallel, kv,
split, tensor_split, mtp, mmproj, env, extends...) turned into llama-server flags, plus raw args;
`llm_gate.py --check` prints the resulting command lines and warnings, `--bench-args MODEL` the
equivalent llama-bench arguments. Environment overrides:
OPENJAIL_LLM_LISTEN, OPENJAIL_LLM_DATA_PORT, OPENJAIL_LLM_CONTROL_PORT, OPENJAIL_LLM_BACKEND_PORT,
OPENJAIL_LLM_MODELS_DIR, OPENJAIL_LLM_CONTROL_ON_DATA, OPENJAIL_LLM_LOG_LEVEL, OPENJAIL_LLM_EXPECT_GPU (set by
`openjail llm up` when the container has a GPU: a load is refused when llama-server sees none, instead of silently
running on the CPU).

llama-server's output goes through the gate to the container log; its last error lines are quoted in
/gate/status backend.last_error when it fails.

A load that fails is retried by the next request after [gate] failure_backoff seconds (503 backend_failed with
Retry-After until then). Out of GPU memory is its own case, 503 insufficient_vram: after such a failure the retry
comes as soon as memory was freed, and a model whose last load took more memory than is free now is not started
at all (vram_check, on by default; POST /gate/load starts it regardless).

Requires Python 3.11+ and aiohttp.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections import deque
import json
import logging
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from aiohttp import (
    ClientConnectionError,
    ClientPayloadError,
    ClientSession,
    ClientTimeout,
    TCPConnector,
    web,
)
from aiohttp.abc import AbstractAccessLogger

API_VERSION = 3
# What the openjail script can expect from this gate (config keys, endpoints): bumped with each such change and
# stamped on the image (label openjail.llm.gate); `openjail llm up` refuses an image older than it needs.
GATE_VERSION = 4

# The container's own cgroup (cgroup namespace): memory limit, peak and out-of-memory kills.
CGROUP = Path(os.environ.get("OPENJAIL_LLM_CGROUP", "/sys/fs/cgroup"))


def cgroup_memory(root: Path = None) -> dict:
    """{"max", "swap_max" (bytes or None), "peak", "oom_kill"} from cgroup v2, else v1."""
    root = root or CGROUP

    def read(*names):
        for n in names:
            try:
                return (root / n).read_text().strip()
            except OSError:
                continue
        return None

    def num(v):
        return int(v) if v and v.isdigit() and int(v) < 1 << 62 else None
    out = {"max": num(read("memory.max", "memory/memory.limit_in_bytes")),
           "peak": num(read("memory.peak", "memory/memory.max_usage_in_bytes")), "oom_kill": None,
           "swap_max": num(read("memory.swap.max"))}
    v1 = num(read("memory/memory.memsw.limit_in_bytes"))
    if out["swap_max"] is None and v1 is not None and out["max"] is not None:
        out["swap_max"] = max(0, v1 - out["max"])
    ev = read("memory.events", "memory/memory.oom_control") or ""
    m = re.search(r"^oom_kill (\d+)", ev, re.M)
    if m:
        out["oom_kill"] = int(m[1])
    return out


def gib(n) -> str:
    return f"{n / 2**30:.1f} GiB" if n is not None else "unknown"


def oom_message(code, before) -> Optional[str]:
    """When llama-server died of SIGKILL and the cgroup counted a new out-of-memory kill: say so, with the numbers."""
    if code != -9:
        return None
    now = cgroup_memory()
    if now["oom_kill"] is None or (before is not None and now["oom_kill"] <= before):
        return None
    return (f"llama-server was killed by the out-of-memory killer: the container's memory limit is {gib(now['max'])} "
            f"(peak {gib(now['peak'])}, {now['oom_kill']} kill(s) since the container started). Lower --cache-ram (or "
            "ctx/parallel) in the model's args, or raise [limits] memory in llm.toml if the host has the RAM")
MAX_TOKEN_LENGTH = 256

log = logging.getLogger("openjail-llm")


# ============================================================================
# Configuration
# ============================================================================

DEFAULT_ALLOWED = (
    ("POST", "/v1/chat/completions"),
    ("POST", "/v1/completions"),
    ("POST", "/v1/responses"),
    ("POST", "/v1/responses/input_tokens"),
    ("POST", "/v1/messages"),
    ("POST", "/v1/messages/count_tokens"),
)

# Arguments the gate sets itself, or that would expose more than inference (llama-server's agent
# tools can read/write files and run shell commands), or download things at run time.
FORBIDDEN_ARGS = {
    "-m", "--model", "--host", "--port", "-a", "--alias", "--api-key", "--api-key-file",
    "--tools", "--tools-runtime", "-ag", "--agent", "--mcp-servers-config", "--mcp-servers-json",
    "--ui-mcp-proxy", "--webui-mcp-proxy", "--ui", "--webui", "--models-dir", "--models-preset",
    "--models-max", "--models-autoload", "-hf", "-hfr", "--hf-repo", "-hff", "--hf-file", "-hft",
    "--hf-token", "-mu", "--model-url", "-dr", "--docker-repo", "--sleep-idle-seconds",
    "--slot-save-path", "--path",
}

GATE_KEYS = {
    "default_state", "default_ttl", "idle_unload", "load_timeout", "drain_timeout", "stop_timeout",
    "stall_log", "max_body_mib", "connect_timeout", "failure_backoff", "extra_paths", "vram_check",
}


class ConfigError(Exception):
    pass


# Typed model keys and the llama-server flags each one owns: a flag owned by a key that is set may not appear in
# args too (two sources for one setting). "fit" is special: -fit off unless fit = true.
MODEL_KEYS = {
    "file": (), "default": (), "args": (), "extends": (), "env": (),
    "ctx": ("-c", "--ctx-size"), "parallel": ("-np", "--parallel"),
    "shared_kv": ("-kvu", "--kv-unified", "-no-kvu", "--no-kv-unified"),
    "kv": ("-ctk", "--cache-type-k", "-ctv", "--cache-type-v"),
    "split": ("-sm", "--split-mode"), "tensor_split": ("-ts", "--tensor-split"),
    "gpu_layers": ("-ngl", "--n-gpu-layers", "--gpu-layers"),
    "mtp": ("--spec-type",), "template": ("--chat-template-file", "--chat-template"),
    "mmproj": ("-mm", "--mmproj"), "image_min_tokens": ("--image-min-tokens",),
    "fit": ("-fit", "--fit"),
}
KV_TYPES = ("f32", "f16", "bf16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1")
SPLIT_MODES = ("none", "layer", "row", "tensor")


@dataclass
class ModelConfig:
    name: str
    file: str
    args: list[str]
    default: bool = False
    ctx: Optional[int] = None            # context per slot (tokens)
    parallel: Optional[int] = None       # slots; llama-server's own default is 4 slots sharing one pool
    shared_kv: Optional[bool] = None     # slots share one KV pool (each may grow to the whole pool)
    kv: Optional[str] = None             # KV cache type, K and V
    split: Optional[str] = None
    tensor_split: Optional[list[float]] = None
    gpu_layers: Optional[int] = None     # -1: all
    mtp: Optional[bool] = None
    template: Optional[str] = None       # chat template file, relative to the models dir
    mmproj: Optional[str] = None         # vision projector file, relative to the models dir
    image_min_tokens: Optional[int] = None
    fit: bool = False                    # llama.cpp's auto-fit (off: the config says what it wants, or it fails)
    env: dict = field(default_factory=dict)  # extra environment for llama-server (e.g. HIP_VISIBLE_DEVICES)
    warnings: list = field(default_factory=list)


# Typed model keys an instance may set for all its models (its value wins over the model's)
INSTANCE_TYPED_KEYS = ("ctx", "parallel", "shared_kv", "kv", "split", "tensor_split", "gpu_layers", "mtp", "template",
                       "mmproj", "image_min_tokens", "fit")
INSTANCE_KEYS = {"models", "default", "port", "env", "args", *INSTANCE_TYPED_KEYS}
# Device-selection variables: two instances that select the same device (or none) share its VRAM.
DEVICE_VARS = ("HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "GGML_VK_VISIBLE_DEVICES")


@dataclass
class InstanceConfig:
    """One llama-server process with its own data port, lease and models (a subset of [models.*])."""
    name: str
    models: list[str]
    default_model: str
    port: int                            # data port, inside the container (and published as is)
    backend_port: int
    env: dict = field(default_factory=dict)   # wins over the model's env
    args: list[str] = field(default_factory=list)  # after the model's args (wins for repeated flags)
    overrides: dict = field(default_factory=dict)  # typed model keys set on the instance (INSTANCE_TYPED_KEYS)
    model_configs: dict = field(default_factory=dict)  # its models with the overrides applied (name -> ModelConfig)


@dataclass
class Settings:
    models: dict[str, ModelConfig]
    default_model: str
    instances: dict[str, InstanceConfig] = field(default_factory=dict)
    explicit_instances: bool = False     # [instances.*] tables (else one implicit "default" instance)
    warnings: list = field(default_factory=list)  # config-wide (instances sharing a device...)
    command: list[str] = field(default_factory=lambda: ["/opt/llama/llama-server"])
    server_args: list[str] = field(default_factory=list)
    default_state: str = "running"
    default_ttl: Optional[float] = 3600.0
    idle_unload: float = 0.0
    load_timeout: float = 900.0
    drain_timeout: float = 120.0
    stop_timeout: float = 30.0
    stall_log: float = 30.0
    max_body: int = 64 * 1024 * 1024
    connect_timeout: float = 10.0
    failure_backoff: float = 30.0
    vram_check: bool = True
    allowed: frozenset = frozenset(DEFAULT_ALLOWED)
    listen: str = "0.0.0.0"
    data_port: int = 11435
    control_port: int = 11436
    backend_port: int = 8000
    models_dir: str = "/models"
    control_on_data: bool = False
    expect_gpu: bool = False
    config_path: Optional[str] = None    # re-read at each load and on /gate/reload
    env_source: Optional[dict] = None

    def model_path(self, m: ModelConfig) -> str:
        return self.data_path(m.file)

    def data_path(self, f: str) -> str:
        return f if f.startswith("/") else str(Path(self.models_dir) / f)

    def instance(self, inst: Optional[InstanceConfig]) -> InstanceConfig:
        return inst or next(iter(self.instances.values()))

    def model(self, name: str, inst: Optional[InstanceConfig] = None) -> ModelConfig:
        """The model as an instance runs it: with the instance's typed keys applied, if it sets any."""
        inst = self.instance(inst) if self.instances else None
        return (inst.model_configs.get(name) if inst else None) or self.models[name]

    def env_for(self, m: ModelConfig, inst: Optional[InstanceConfig] = None) -> dict:
        """llama-server's extra environment: the model's, then the instance's (the container's [container] env is
        the process environment underneath)."""
        return {**m.env, **self.instance(inst).env}

    def typed_args(self, m: ModelConfig, extra: tuple = ()) -> list[str]:
        out: list[str] = []
        if m.ctx is not None:
            out += ["--ctx-size", str(m.ctx * (m.parallel or 1))]
        if m.parallel is not None:
            out += ["--parallel", str(m.parallel)]
        if m.shared_kv is not None:
            out.append("--kv-unified" if m.shared_kv else "--no-kv-unified")
        if m.kv:
            out += ["--cache-type-k", m.kv, "--cache-type-v", m.kv]
        if m.split:
            out += ["--split-mode", m.split]
        if m.tensor_split:
            out += ["--tensor-split", ",".join(f"{x:g}" for x in m.tensor_split)]
        if m.gpu_layers is not None:
            out += ["--n-gpu-layers", "999" if m.gpu_layers < 0 else str(m.gpu_layers)]
        if m.mtp:
            out += ["--spec-type", "draft-mtp"]
        if m.template:
            out += ["--chat-template-file", self.data_path(m.template)]
        if m.mmproj:
            out += ["--mmproj", self.data_path(m.mmproj)]
        if m.image_min_tokens is not None:
            out += ["--image-min-tokens", str(m.image_min_tokens)]
        if not m.fit and not _has_flag(self.server_args + m.args + list(extra), MODEL_KEYS["fit"]):
            out += ["-fit", "off"]
        return out

    def command_for(self, m: ModelConfig, inst: Optional[InstanceConfig] = None) -> list[str]:
        inst = self.instance(inst)
        return [
            *self.command,
            "--model", self.model_path(m),
            "--host", "127.0.0.1",
            "--port", str(inst.backend_port),
            "--alias", m.name,
            "--no-webui",
            *self.server_args,
            *self.typed_args(m, tuple(inst.args)),
            *m.args,
            *inst.args,
        ]

    def primary_models(self) -> list[str]:
        return self.instance(None).models

    def instances_of(self, model: str) -> list[str]:
        return [i.name for i in self.instances.values() if model in i.models]

    def resolve(self, model: Optional[str], instance: Optional[str]) -> tuple[InstanceConfig, str]:
        """The instance and model a request names: the instance given, else the only one serving the model, else the
        only instance. Raises ConfigError (an unknown name, or an ambiguous request)."""
        if instance is not None and instance not in self.instances:
            raise ConfigError(f"unknown instance {instance!r}; known: {', '.join(self.instances)}")
        if model is not None and model != "default" and model not in self.models:
            raise ConfigError(f"unknown model {model!r}; known: {', '.join(self.models)}")
        if instance is None:
            owners = self.instances_of(model) if model not in (None, "default") else list(self.instances)
            if len(owners) != 1:
                raise AmbiguousInstance(f"several instances serve {model!r}: name one (instance=, one of {', '.join(owners)})"
                                  if model not in (None, "default") else
                                  f"several instances: name one (instance=, one of {', '.join(owners)})")
            instance = owners[0]
        inst = self.instances[instance]
        if model in (None, "default"):
            model = inst.default_model
        if model not in inst.models:
            raise ConfigError(f"instance {instance!r} does not serve {model!r}; it serves {', '.join(inst.models)}")
        return inst, model

    def bench_args(self, m: ModelConfig, inst: Optional[InstanceConfig] = None) -> tuple[list[str], list[str]]:
        """llama-bench arguments equivalent to the model's llama-server setup, and what cannot be carried over."""
        all_args = self.server_args + m.args + self.instance(inst).args
        out = ["-m", self.model_path(m)]
        skipped = []
        ngl = m.gpu_layers if m.gpu_layers is not None else _flag_value(all_args, MODEL_KEYS["gpu_layers"])
        out += ["-ngl", "999" if ngl is None or int(ngl) < 0 else str(ngl)]
        split = m.split or _flag_value(all_args, MODEL_KEYS["split"])
        if split:
            out += ["-sm", split]
        ts = ",".join(f"{x:g}" for x in m.tensor_split) if m.tensor_split else _flag_value(all_args, MODEL_KEYS["tensor_split"])
        if ts:
            out += ["-ts", ts.replace(",", "/")]
        kv_k = m.kv or _flag_value(all_args, ("-ctk", "--cache-type-k"))
        kv_v = m.kv or _flag_value(all_args, ("-ctv", "--cache-type-v"))
        if kv_k:
            out += ["-ctk", kv_k]
        if kv_v:
            out += ["-ctv", kv_v]
        fa = _flag_value(all_args, ("-fa", "--flash-attn"))
        out += ["-fa", fa or ("on" if split == "tensor" else "auto")]
        for flags, bflag in ((("-dev", "--device"), "-dev"), (("-mg", "--main-gpu"), "-mg"),
                             (("-ub", "--ubatch-size"), "-ub"), (("-b", "--batch-size"), "-b")):
            v = _flag_value(all_args, flags)
            if v:
                out += [bflag, v.replace(",", "/") if bflag == "-dev" else v]
        if m.mtp or _flag_value(all_args, MODEL_KEYS["mtp"]):
            skipped.append("MTP (llama-bench has no speculative decoding)")
        if m.mmproj:
            skipped.append("mmproj")
        if m.ctx or m.parallel:
            skipped.append("ctx/parallel (llama-bench sizes the context from -p/-n/-d)")
        return out, skipped


def _has_flag(args: list[str], flags) -> bool:
    return any(a.split("=", 1)[0] in flags for a in args)


def _int_or_none(v: Optional[str]) -> Optional[int]:
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


def _flag_value(args: list[str], flags) -> Optional[str]:
    """Value of the last occurrence of one of `flags` in args ("--x v" or "--x=v")."""
    value = None
    for i, a in enumerate(args):
        name, eq, v = a.partition("=")
        if name in flags:
            value = v if eq else (args[i + 1] if i + 1 < len(args) else None)
    return value


def _str_list(value, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(x, (str, int, float)) for x in value):
        raise ConfigError(f"{where}: a list of strings")
    return [str(x) for x in value]


def _number(value, where: str, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < minimum:
        raise ConfigError(f"{where}: a number >= {minimum:g}")
    return float(value)


def check_args(args: list[str], where: str) -> None:
    for a in args:
        name = a.split("=", 1)[0]
        if name in FORBIDDEN_ARGS:
            raise ConfigError(f"{where}: {name} is set by the gate or not allowed (see FORBIDDEN_ARGS)")


def _truthy(v: Optional[str]) -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes", "on")


def resolve_extends(name: str, models_raw: dict) -> dict:
    """The model's table with its `extends` chain applied: keys of the model override its parent's (shallow; args
    replaces, it is not appended). `default` is never inherited."""
    chain, seen, cur = [], set(), name
    while True:
        table = models_raw.get(cur)
        where = f"[models.{name}]" + (f" (via {cur})" if cur != name else "")
        if not isinstance(table, dict):
            raise ConfigError(f"{where}: extends {cur!r}, which is not a [models.*] table")
        if cur in seen:
            raise ConfigError(f"[models.{name}]: extends loops back to {cur!r}")
        seen.add(cur)
        chain.append(table)
        parent = table.get("extends")
        if parent is None:
            break
        if not isinstance(parent, str):
            raise ConfigError(f"{where}: extends is a model name")
        cur = parent
    merged: dict = {}
    for i, table in enumerate(reversed(chain)):
        for k, v in table.items():
            if k == "default" and i < len(chain) - 1:
                continue
            merged[k] = v
    merged.pop("extends", None)
    return merged


def _int(value, where: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{where}: an integer >= {minimum}")
    return value


def parse_model(name: str, m: dict, server_args: list[str]) -> ModelConfig:
    where = f"[models.{name}]"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", name):
        raise ConfigError(f"{where}: model names use letters, digits and . _ : -")
    unknown = set(m) - set(MODEL_KEYS)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}; known: {', '.join(MODEL_KEYS)}")
    if not isinstance(m.get("file"), str) or not m["file"]:
        raise ConfigError(f"{where}: file is required (GGUF path, relative to the models dir)")
    args = _str_list(m.get("args", []), f"{where} args")
    check_args(args, f"{where} args")
    mc = ModelConfig(name, m["file"], args, bool(m.get("default", False)))
    for key, flags in MODEL_KEYS.items():
        if flags and key in m and key != "fit":
            clash = [a.split("=", 1)[0] for a in server_args + args if a.split("=", 1)[0] in flags]
            if clash:
                raise ConfigError(f"{where}: {key} is set, so {clash[0]} cannot be in args too (one source per setting)")
    if "ctx" in m:
        mc.ctx = _int(m["ctx"], f"{where} ctx", 256)
    if "parallel" in m:
        mc.parallel = _int(m["parallel"], f"{where} parallel", 1)
    if "shared_kv" in m:
        if not isinstance(m["shared_kv"], bool):
            raise ConfigError(f"{where} shared_kv: true or false")
        mc.shared_kv = m["shared_kv"]
    if "kv" in m:
        if m["kv"] not in KV_TYPES:
            raise ConfigError(f"{where} kv: one of {', '.join(KV_TYPES)}")
        mc.kv = m["kv"]
    if "split" in m:
        if m["split"] not in SPLIT_MODES:
            raise ConfigError(f"{where} split: one of {', '.join(SPLIT_MODES)}")
        mc.split = m["split"]
    if "tensor_split" in m:
        ts = m["tensor_split"]
        if (not isinstance(ts, list) or len(ts) < 2
                or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 for x in ts)
                or not any(ts)):
            raise ConfigError(f"{where} tensor_split: a list of shares, one per device, e.g. [1, 1]")
        mc.tensor_split = [float(x) for x in ts]
    if "gpu_layers" in m:
        v = m["gpu_layers"]
        mc.gpu_layers = -1 if v == "all" else _int(v, f'{where} gpu_layers ("all" or a number)', 0)
    if "mtp" in m:
        if not isinstance(m["mtp"], bool):
            raise ConfigError(f"{where} mtp: true or false")
        mc.mtp = m["mtp"]
    for key in ("template", "mmproj"):
        if key in m:
            if not isinstance(m[key], str) or not m[key]:
                raise ConfigError(f"{where} {key}: a file name (relative to the models dir) or an absolute path")
            setattr(mc, key, m[key])
    if "image_min_tokens" in m:
        mc.image_min_tokens = _int(m["image_min_tokens"], f"{where} image_min_tokens", 1)
        if not mc.mmproj and not _has_flag(server_args + args, MODEL_KEYS["mmproj"]):
            raise ConfigError(f"{where}: image_min_tokens without mmproj")
    if "fit" in m:
        if not isinstance(m["fit"], bool):
            raise ConfigError(f"{where} fit: true or false")
        if m["fit"] and _has_flag(server_args + args, MODEL_KEYS["fit"]):
            raise ConfigError(f"{where}: fit is set, so -fit cannot be in args too")
        mc.fit = m["fit"]
    if "env" in m:
        mc.env = _env_table(m["env"], where)
    mc.warnings = model_warnings(mc, server_args)
    return mc


def model_warnings(m: ModelConfig, server_args: list[str]) -> list[str]:
    """Things that load but are likely wrong; shown by `openjail llm config` and in /gate/status."""
    all_args = server_args + m.args
    split = m.split or _flag_value(all_args, MODEL_KEYS["split"])
    w = []
    fa = _flag_value(all_args, ("-fa", "--flash-attn"))
    if split == "tensor":
        if fa in ("off", "0", "false"):
            w.append("split = tensor needs flash attention: llama-server will refuse --flash-attn off")
        shares = m.tensor_split
        if shares and len(set(shares)) > 1:
            w.append("tensor_split is not even: in tensor mode attention and its KV cache are split in whole KV heads, "
                     "rounded down, so an uneven ratio can move a whole head (e.g. 3 of 4) to one device on half the "
                     "layers; an even split is the safe choice for models with few KV heads")
        if m.fit:
            w.append("fit = true: llama.cpp's auto-fit is not implemented for split = tensor (it aborts)")
        if m.kv == "q4_1":
            w.append("kv = q4_1 with split = tensor asserted on ROCm upstream (llama.cpp #23792); q8_0 and q4_0 work")
    elif m.tensor_split and split not in ("layer", "row"):
        w.append("tensor_split without split = layer/row/tensor: llama.cpp splits by layer by default")
    if m.kv and m.kv not in ("f16", "f32", "bf16") and fa in ("off", "0", "false"):
        w.append(f"kv = {m.kv} needs flash attention (quantized V cache); llama-server will refuse --flash-attn off")
    if m.parallel and m.parallel > 1 and m.ctx and m.shared_kv is None:
        w.append(f"parallel = {m.parallel}: each slot gets ctx = {m.ctx} tokens (pool of {m.ctx * m.parallel}); "
                 "shared_kv = true lets one slot use the whole pool")
    if m.parallel is None and not _has_flag(all_args, MODEL_KEYS["parallel"]):
        w.append("parallel not set: llama-server defaults to 4 slots sharing one KV pool (set parallel = 1 for a "
                 "single user)")
    if m.ctx is None and not _has_flag(all_args, MODEL_KEYS["ctx"]):
        w.append("ctx not set: llama-server uses the model's training context, which may not fit")
    return w


def load_settings(path: str | os.PathLike, env=None) -> Settings:
    env = os.environ if env is None else env
    try:
        raw = tomllib.loads(Path(path).read_text())
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")

    unknown = set(raw) - {"gate", "server", "models", "container", "limits", "instances"}
    if unknown:
        raise ConfigError(f"unknown table(s): {', '.join(sorted(unknown))}")

    models_raw = raw.get("models") or {}
    if not isinstance(models_raw, dict) or not models_raw:
        raise ConfigError("at least one [models.<name>] table is needed")
    server = raw.get("server") or {}
    if not isinstance(server, dict) or set(server) - {"command", "args"}:
        raise ConfigError("[server]: known keys are command, args")
    server_args = _str_list(server.get("args", []), "[server] args")
    check_args(server_args, "[server] args")
    models: dict[str, ModelConfig] = {}
    resolved_raw = {name: resolve_extends(name, models_raw) for name in models_raw}
    for name in models_raw:
        models[name] = parse_model(name, resolved_raw[name], server_args)
    defaults = [m.name for m in models.values() if m.default]
    instances_raw = raw.get("instances")
    if instances_raw is not None and (not isinstance(instances_raw, dict) or not instances_raw):
        raise ConfigError("[instances]: one [instances.<name>] table per llama-server")
    if len(models) == 1:
        default_model = next(iter(models))
    elif len(defaults) == 1:
        default_model = defaults[0]
    elif instances_raw:
        default_model = ""  # set below: the first instance's default
    else:
        raise ConfigError("with several models, exactly one needs default = true")

    s = Settings(models=models, default_model=default_model, config_path=str(path), env_source=dict(env))
    if "command" in server:
        s.command = _str_list(server["command"], "[server] command")
        if not s.command:
            raise ConfigError("[server] command: not empty")
    s.server_args = server_args

    gate = raw.get("gate") or {}
    if not isinstance(gate, dict) or set(gate) - GATE_KEYS:
        raise ConfigError(f"[gate]: known keys are {', '.join(sorted(GATE_KEYS))}")
    if "default_state" in gate:
        if gate["default_state"] not in ("running", "paused"):
            raise ConfigError("[gate] default_state: running or paused")
        s.default_state = gate["default_state"]
    if "default_ttl" in gate:
        ttl = _number(gate["default_ttl"], "[gate] default_ttl")
        s.default_ttl = ttl if ttl > 0 else None
    for key in ("idle_unload", "stall_log"):
        if key in gate:
            setattr(s, key, _number(gate[key], f"[gate] {key}"))
    for key in ("load_timeout", "drain_timeout", "stop_timeout", "connect_timeout", "failure_backoff"):
        if key in gate:
            setattr(s, key, _number(gate[key], f"[gate] {key}", minimum=0.1 if key != "failure_backoff" else 0.0))
    if "vram_check" in gate:
        if not isinstance(gate["vram_check"], bool):
            raise ConfigError("[gate] vram_check must be true or false")
        s.vram_check = gate["vram_check"]
    if "max_body_mib" in gate:
        s.max_body = int(_number(gate["max_body_mib"], "[gate] max_body_mib", 1) * 1024 * 1024)
    if "extra_paths" in gate:
        extra = set()
        for item in _str_list(gate["extra_paths"], "[gate] extra_paths"):
            parts = item.split()
            if len(parts) != 2 or parts[0] not in ("GET", "POST") or not parts[1].startswith("/"):
                raise ConfigError(f'[gate] extra_paths: "METHOD /path" entries, got {item!r}')
            extra.add((parts[0], parts[1]))
        s.allowed = frozenset(DEFAULT_ALLOWED) | extra

    s.listen = env.get("OPENJAIL_LLM_LISTEN", s.listen)
    for attr, var in (("data_port", "OPENJAIL_LLM_DATA_PORT"), ("control_port", "OPENJAIL_LLM_CONTROL_PORT"),
                      ("backend_port", "OPENJAIL_LLM_BACKEND_PORT")):
        if env.get(var):
            try:
                setattr(s, attr, int(env[var]))
            except ValueError:
                raise ConfigError(f"{var}: a port number")
    s.models_dir = env.get("OPENJAIL_LLM_MODELS_DIR", s.models_dir)
    s.control_on_data = _truthy(env.get("OPENJAIL_LLM_CONTROL_ON_DATA"))
    s.expect_gpu = _truthy(env.get("OPENJAIL_LLM_EXPECT_GPU"))
    if instances_raw:
        s.explicit_instances = True
        s.instances = parse_instances(instances_raw, s, resolved_raw)
        if not s.default_model:
            s.default_model = next(iter(s.instances.values())).default_model
    else:
        s.instances = {"default": InstanceConfig("default", list(models), default_model, s.data_port, s.backend_port)}
    s.warnings = instance_warnings(s, env)
    return s


def _env_table(env, where: str) -> dict:
    if not isinstance(env, dict) or not all(isinstance(v, (str, int, float)) and not isinstance(v, bool)
                                            for v in env.values()):
        raise ConfigError(f"{where} env: a table of strings")
    for k in env:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) or k.startswith("OPENJAIL_LLM_") or k == "LD_PRELOAD":
            raise ConfigError(f"{where} env: {k!r} is not allowed")
    return {k: str(v) for k, v in env.items()}


def parse_instances(raw: dict, s: Settings, models_raw: Optional[dict] = None) -> dict[str, InstanceConfig]:
    out: dict[str, InstanceConfig] = {}
    ports: dict[int, str] = {}
    n = len(raw)
    for i, (name, t) in enumerate(raw.items()):
        where = f"[instances.{name}]"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name):
            raise ConfigError(f"{where}: instance names use letters, digits and . _ -")
        if not isinstance(t, dict):
            raise ConfigError(f"{where}: a table")
        unknown = set(t) - INSTANCE_KEYS
        if unknown:
            raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}; known: "
                              f"{', '.join(sorted(INSTANCE_KEYS))}")
        names = _str_list(t.get("models", []), f"{where} models")
        if not names:
            raise ConfigError(f"{where} models: the [models.*] names this instance can load")
        for m in names:
            if m not in s.models:
                raise ConfigError(f"{where} models: unknown model {m!r}; known: {', '.join(s.models)}")
        if len(set(names)) != len(names):
            raise ConfigError(f"{where} models: listed twice")
        if "default" in t:
            default = t["default"]
            if default not in names:
                raise ConfigError(f"{where} default: one of its models ({', '.join(names)})")
        elif len(names) == 1:
            default = names[0]
        else:
            flagged = [m for m in names if s.models[m].default]
            if len(flagged) != 1:
                raise ConfigError(f"{where}: several models, so default = \"<one of them>\" is needed")
            default = flagged[0]
        if "port" not in t:
            raise ConfigError(f"{where}: port is required (its inference port, e.g. 11435)")
        port = _int(t["port"], f"{where} port", 1)
        if port > 65535:
            raise ConfigError(f"{where} port: a port number")
        if port in ports:
            raise ConfigError(f"{where} port {port}: already used by [instances.{ports[port]}]")
        if port == s.control_port:
            raise ConfigError(f"{where} port {port}: that is the control port")
        if s.backend_port <= port < s.backend_port + n:
            raise ConfigError(f"{where} port {port}: reserved for llama-server ({s.backend_port}-{s.backend_port + n - 1})")
        ports[port] = name
        args = _str_list(t.get("args", []), f"{where} args")
        check_args(args, f"{where} args")
        overrides = {k: t[k] for k in INSTANCE_TYPED_KEYS if k in t}
        model_configs = {}
        if overrides:
            for m in names:
                base = dict((models_raw or {}).get(m) or {"file": s.models[m].file, "args": s.models[m].args})
                base.pop("default", None)
                try:
                    model_configs[m] = parse_model(m, {**base, **overrides}, s.server_args)
                except ConfigError as e:
                    raise ConfigError(f"{where} with model {m}: {e}")
        for m in names:
            mc = model_configs.get(m) or s.models[m]
            for key, flags in MODEL_KEYS.items():
                v = getattr(mc, key, None)
                if not flags or v is None or (key == "fit" and not v):
                    continue
                clash = [a.split("=", 1)[0] for a in args if a.split("=", 1)[0] in flags]
                if clash:
                    raise ConfigError(f"{where}: model {m} sets {key}, so {clash[0]} cannot be in the instance's args")
        env = _env_table(t["env"], where) if "env" in t else {}
        out[name] = InstanceConfig(name, names, default, port, s.backend_port + i, env, args, overrides, model_configs)
    return out


def instance_warnings(s: Settings, env) -> list[str]:
    """Instances that will compete for the same GPU memory (same device, or no device selection at all)."""
    if len(s.instances) < 2:
        return []
    w = []
    picks: dict[str, list[str]] = {}
    for inst in s.instances.values():
        sel = next(((v, inst.env[v]) for v in DEVICE_VARS if v in inst.env), None)
        if sel is None:
            sel = next(((v, env[v]) for v in DEVICE_VARS if env.get(v)), None)
        if sel is None:
            w.append(f"instance {inst.name}: no device selection (env {DEVICE_VARS[0]} or {DEVICE_VARS[2]}...): "
                     "it sees every GPU, shared with the other instances")
            continue
        for dev in sel[1].split(","):
            picks.setdefault(f"{sel[0]}={dev.strip()}", []).append(inst.name)
    for dev, names in picks.items():
        if len(names) > 1:
            w.append(f"instances {', '.join(names)} share {dev}: their models must fit in its VRAM together")
    return w


RELOADABLE = ("models", "default_model", "command", "server_args", "default_ttl", "idle_unload", "load_timeout",
              "drain_timeout", "stop_timeout", "stall_log", "connect_timeout", "failure_backoff", "vram_check",
              "allowed", "instances", "warnings")


def refresh_settings(s: Settings) -> bool:
    """Re-read the config file into `s` (models, [server], most [gate] keys; not the listeners, ports, body limit
    or default_state, which only apply at start). Returns True if something changed. Raises ConfigError."""
    if not s.config_path:
        return False
    new = load_settings(s.config_path, s.env_source)
    layout = lambda x: [(i.name, i.port, i.backend_port) for i in x.instances.values()]  # noqa: E731
    if layout(new) != layout(s):
        raise ConfigError("the instances or their ports changed: those apply at start (`openjail llm restart`)")
    changed = False
    for attr in RELOADABLE:
        if getattr(new, attr) != getattr(s, attr):
            setattr(s, attr, getattr(new, attr))
            changed = True
    return changed


# ============================================================================
# GPU readings (VRAM, temperatures, power): AMD from sysfs, NVIDIA from nvidia-smi
# ============================================================================

def _read(path: Path) -> Optional[str]:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _num(path: Path, scale: float = 1.0) -> Optional[float]:
    v = _read(path)
    try:
        return round(float(v) / scale, 1) if v is not None else None
    except ValueError:
        return None


def amd_gpus(root: str = "/sys") -> list[dict]:
    out = []
    for card in sorted(Path(root, "class/drm").glob("card*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        dev = card / "device"
        total = _num(dev / "mem_info_vram_total", 1024 * 1024)
        if total is None:
            continue
        g = {"pci": (dev.resolve().name if dev.exists() else card.name), "vram_total_mib": total,
             "vram_used_mib": _num(dev / "mem_info_vram_used", 1024 * 1024),
             "busy_pct": _num(dev / "gpu_busy_percent")}
        for hw in sorted((dev / "hwmon").glob("hwmon*")):
            for t in sorted(hw.glob("temp*_input")):
                label = _read(hw / t.name.replace("_input", "_label")) or t.name.split("_")[0]
                g[f"temp_{label}_c"] = _num(t, 1000)
            for name in ("power1_average", "power1_input"):
                if (hw / name).exists() and "power_w" not in g:
                    g["power_w"] = _num(hw / name, 1e6)
            g["power_cap_w"] = _num(hw / "power1_cap", 1e6)
            g["fan_rpm"] = _num(hw / "fan1_input")
            for f in sorted(hw.glob("freq*_input")):
                if _read(hw / f.name.replace("_input", "_label")) == "sclk":
                    g["sclk_mhz"] = _num(f, 1e6)
        out.append({k: v for k, v in g.items() if v is not None})
    return out


def nvidia_gpus() -> list[dict]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    fields = ("index", "pci.bus_id", "memory.total", "memory.used", "utilization.gpu", "temperature.gpu",
              "power.draw", "power.limit", "clocks.sm", "fan.speed")
    try:
        r = subprocess.run([exe, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for line in r.stdout.splitlines():
        v = [x.strip() for x in line.split(",")]
        if len(v) != len(fields):
            continue

        def f(i):
            try:
                return float(v[i])
            except ValueError:
                return None
        g = {"pci": v[1].lower(), "vram_total_mib": f(2), "vram_used_mib": f(3), "busy_pct": f(4),
             "temp_edge_c": f(5), "power_w": f(6), "power_cap_w": f(7), "sclk_mhz": f(8), "fan_pct": f(9)}
        out.append({k: x for k, x in g.items() if x is not None})
    return out


def gpu_readings() -> list[dict]:
    return amd_gpus(os.environ.get("OPENJAIL_LLM_SYSFS", "/sys")) or nvidia_gpus()


def describe_free(free: dict) -> str:
    return ("free now: " + ", ".join(f"{mib / 1024:.1f} GiB on GPU {g}" for g, mib in free.items())
            if free else "the GPU memory cannot be read here")


# ============================================================================
# Gate state (pause leases)
# ============================================================================

@dataclass
class GateState:
    """Mutable gate state. All methods are synchronous, so each call is atomic on the event loop."""

    state: str = "paused"
    holder: Optional[str] = None
    deadline: Optional[float] = None
    _timer: Optional[asyncio.TimerHandle] = field(default=None, repr=False)

    def pause(self, token: Optional[str], ttl: Optional[float]) -> tuple[str, bool]:
        """Pause (or renew) for `token`. Returns (previous_state, owned); owned is False when another
        holder has the pause, in which case nothing changes."""
        previous = self.state
        if self.paused and token != self.holder:
            return previous, False
        self.state = "paused"
        self.holder = token
        self._arm(ttl)
        return previous, True

    def resume(self) -> str:
        previous = self.state
        self._cancel_timer()
        self.state = "running"
        self.holder = None
        self.deadline = None
        return previous

    def remaining(self) -> Optional[float]:
        if not self.paused or self.deadline is None:
            return None
        return max(0.0, self.deadline - time.monotonic())

    def close(self) -> None:
        self._cancel_timer()

    def _arm(self, ttl: Optional[float]) -> None:
        self._cancel_timer()
        if ttl is None:
            self.deadline = None
            return
        self.deadline = time.monotonic() + ttl
        self._timer = asyncio.get_running_loop().call_later(ttl, self._expire, self.holder, ttl)

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _expire(self, holder: Optional[str], ttl: float) -> None:
        self._timer = None
        if not self.paused or self.holder != holder:
            return
        self.resume()
        log.warning("pause lease expired after %.1fs without renewal (holder=%r); gate resumed automatically",
                    ttl, holder)

    @property
    def paused(self) -> bool:
        return self.state == "paused"

    @property
    def running(self) -> bool:
        return self.state == "running"


# ============================================================================
# Backend: one llama-server process
# ============================================================================

class BackendError(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after  # seconds after which the same request is worth sending again


# llama-server's words for a GPU allocation that did not fit (CUDA, HIP/ROCm, Vulkan)
VRAM_ERROR = re.compile(r"out of memory|OutOfDeviceMemory|OutOfMemory|cudaMalloc failed|failed to allocate\b.*\bbuffer", re.I)
VRAM_RETRY = 5.0          # what a client is told to wait when the GPU memory is held by something else
VRAM_FREED_MIB = 1024     # free memory gained on a GPU since a failed load that makes an early retry worth it


def vram_free() -> dict:
    """{GPU (PCI address): free MiB}, for the GPUs whose memory can be read."""
    out = {}
    for g in gpu_readings():
        total, used = g.get("vram_total_mib"), g.get("vram_used_mib")
        if g.get("pci") and total is not None and used is not None:
            out[g["pci"]] = total - used
    return out


class Backend:
    """Starts and stops llama-server. Phases: stopped, starting, ready, stopping, failed.

    Loads run as their own task: a client that disconnects while waiting does not cancel the load
    (the next request would otherwise start it again). Every process operation holds _op_lock."""

    def __init__(self, settings: Settings, name: Optional[str] = None):
        self.s = settings
        self.name = name or next(iter(settings.instances))
        self.phase = "stopped"
        self.model: Optional[str] = None         # model of the current (or last failed) process
        self.preferred: Optional[str] = None     # last model loaded through /gate/load or resume
        self.proc: Optional[asyncio.subprocess.Process] = None
        self.started_at: Optional[float] = None
        self.ready_at: Optional[float] = None
        self.load_seconds: Optional[float] = None
        self.last_error: Optional[str] = None
        self.failed_at: Optional[float] = None
        self.failed_vram: Optional[dict] = None   # after a load that ran out of GPU memory: the free MiB per GPU then
        self.vram_need: dict = {}                 # model -> {GPU: MiB its load took}, the smallest seen
        self.loads = 0
        self._op_lock = asyncio.Lock()
        self._load_task: Optional[asyncio.Task] = None
        self._load_target: Optional[str] = None
        self._out: deque = deque(maxlen=300)       # llama-server's last output lines
        self._reader: Optional[asyncio.Task] = None
        self.devices: Optional[list[str]] = None  # from llama-server --list-devices, once a GPU was expected
        self._watch_task: Optional[asyncio.Task] = None
        self._expected_exit = False
        self.session: Optional[ClientSession] = None
        self.cmd: Optional[list[str]] = None     # command line and extra env of the current process
        self.cmd_env: dict = {}
        self.props: Optional[dict] = None        # what llama-server reports after a load (/props)
        self.history: deque = deque(maxlen=50)   # lifecycle events, newest last

    @property
    def inst(self) -> InstanceConfig:
        return self.s.instances[self.name]  # names and ports are fixed at start; the rest follows reloads

    @property
    def models(self) -> dict[str, ModelConfig]:
        return {n: self.s.model(n, self.inst) for n in self.inst.models}

    @property
    def tag(self) -> str:
        """Log prefix: the instance name, when there are several."""
        return f"[{self.name}] " if len(self.s.instances) > 1 else ""

    def event(self, kind: str, **fields) -> None:
        """Record a lifecycle event (with VRAM per GPU for loads and stops)."""
        e = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": kind, **fields}
        if kind in ("ready", "stopped"):
            with contextlib.suppress(Exception):
                e["vram_used_mib"] = [g.get("vram_used_mib") for g in gpu_readings()]
        self.history.append(e)

    def config_changed(self) -> bool:
        """The running process was started from other settings than the config file now holds (read, not applied:
        the file is applied at the next load or /gate/reload). A file that does not parse counts as a change."""
        if not self.alive() or self.cmd is None:
            return False
        s = self.s
        if s.config_path:
            try:
                s = load_settings(s.config_path, s.env_source)
            except ConfigError:
                return True
        inst = s.instances.get(self.name)
        if inst is None or (self.model or "") not in inst.models or self.model not in s.models:
            return True
        m = s.model(self.model, inst)
        return s.command_for(m, inst) != self.cmd or s.env_for(m, inst) != self.cmd_env

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.inst.backend_port}"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def ready(self, name: Optional[str] = None) -> bool:
        return self.phase == "ready" and self.alive() and (name is None or name == self.model)

    async def startup(self) -> None:
        self.session = ClientSession(timeout=ClientTimeout(total=5, connect=2))

    async def close(self) -> None:
        await self.stop()
        if self.session is not None:
            await self.session.close()
            self.session = None

    def status(self) -> dict:
        proc = self.proc if self.alive() else None
        return {
            "kind": "llama-server",
            "phase": self.phase,
            "model": self.model if self.phase in ("starting", "ready", "stopping") else None,
            "loading": self._load_target if self.phase == "starting" else None,
            "pid": proc.pid if proc else None,
            "ready_for": round(time.monotonic() - self.ready_at, 1) if self.phase == "ready" and self.ready_at else None,
            "load_seconds": round(self.load_seconds, 1) if self.load_seconds is not None else None,
            "loads": self.loads,
            "last_error": self.last_error,
            "last_error_kind": ("insufficient_vram" if self.failed_vram is not None else "other") if self.phase == "failed" else None,
            "vram_need_mib": self.vram_need.get(self.model) if self.model else None,
            "devices": self.devices,
            "props": self.props if self.phase == "ready" else None,
            "config_changed": self.config_changed(),
            "url": self.url,
        }

    async def ensure(self, name: Optional[str] = None, explicit: bool = False) -> str:
        """Make `name` (default: the loaded model, else the default model) the running model and
        return its name. Raises BackendError when it cannot be loaded."""
        if name is not None and name not in self.models:
            raise BackendError(400, "unknown_model", f"unknown model {name!r}; known: {', '.join(self.models)}")
        if explicit and name is not None:
            self.preferred = name  # what a lazy load brings back after an unload or a crash
        while True:
            if self.ready(name):
                return self.model
            if self._load_task is None or self._load_task.done():
                try:
                    refresh_settings(self.s)  # the config is re-read at each load
                except ConfigError as e:
                    # no failure backoff: nothing was started, and the next request should see the fixed file
                    self.last_error = f"config error: {e}"
                    self.event("config_error", detail=str(e))
                    raise BackendError(500, "config_error", f"{self.s.config_path}: {e}")
                if name is not None and name not in self.models:
                    raise BackendError(400, "unknown_model", f"unknown model {name!r}; known: {', '.join(self.models)}")
                if self.preferred not in self.models:
                    self.preferred = None
                target = name or self.preferred or self.inst.default_model
                left = (self.s.failure_backoff - (time.monotonic() - self.failed_at)
                        if self.phase == "failed" and self.failed_at is not None and target == self.model else 0)
                if not explicit and left > 0:
                    if self.failed_vram is None:
                        raise BackendError(503, "backend_failed",
                                           f"llama-server failed recently ({self.last_error}); retried at the first "
                                           f"request in {left:.0f} s, or POST /gate/load to retry now", retry_after=left)
                    # out of GPU memory: wait out the backoff, unless memory was freed since
                    now = vram_free()
                    if not any(now.get(g, 0) - was >= VRAM_FREED_MIB for g, was in self.failed_vram.items()):
                        raise BackendError(503, "insufficient_vram",
                                           f"{target} did not fit in the GPU memory that was free ({self.last_error}); "
                                           f"{describe_free(now)}. Retried at the first request in {left:.0f} s, or "
                                           "sooner once memory is freed; POST /gate/load retries now",
                                           retry_after=min(left, VRAM_RETRY))
                if not explicit and self.s.vram_check and not self.alive():
                    short = self.vram_short(target)
                    if short:
                        raise BackendError(503, "insufficient_vram", short, retry_after=VRAM_RETRY)
                self._load_target = target
                self._load_task = asyncio.create_task(self._load(target))
                self._load_task.add_done_callback(_retrieve)
            task = self._load_task
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if task.cancelled() and not (me and me.cancelling()):
                    # the load was cancelled by an unload, not this waiter
                    raise BackendError(503, "load_cancelled", "the model load was cancelled by an unload")
                raise

    def vram_short(self, target: str) -> Optional[str]:
        """Why loading `target` now would run out of GPU memory, from what its last load took; None when it should
        fit or nothing is known (never loaded since the gate started, or no readable GPU memory). Nothing is started
        and nothing is marked failed: the next request checks again."""
        need, free = self.vram_need.get(target), vram_free()
        if not need or not free:
            return None
        for gpu, mib in need.items():
            if mib >= 512 and gpu in free and free[gpu] < 0.9 * mib:
                msg = (f"{target} needs about {mib / 1024:.1f} GiB on GPU {gpu} (what its last load took) and "
                       f"{free[gpu] / 1024:.1f} GiB are free there: something else holds the rest. Not loaded; "
                       "checked again at the next request (POST /gate/load loads regardless)")
                if not self.history or self.history[-1].get("event") != "vram_wait":
                    self.event("vram_wait", model=target, detail=msg)
                    log.warning("%s%s", self.tag, msg)
                return msg
        return None

    async def stop(self, reason: str = "requested") -> Optional[str]:
        """Stop llama-server (SIGTERM, then SIGKILL after stop_timeout). Returns the model that was
        running, or None. The part before the first await runs atomically: once it returns control,
        ensure() no longer hands out the old process."""
        task = self._load_task
        loading = task is not None and not task.done()
        if not loading and not self.alive():
            if self.phase != "failed":
                self.phase = "stopped"
            return None
        previous = self._load_target if loading else self.model
        self.phase = "stopping"
        if loading:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, BackendError):
                await task
        async with self._op_lock:
            await self._kill(reason)
        return previous

    # -- internals -----------------------------------------------------------

    async def _load(self, target: str) -> None:
        async with self._op_lock:
            if self.alive():
                await self._kill(f"switching to {target}")
            m = self.s.model(target, self.inst)
            cmd = self.s.command_for(m, self.inst)
            env = self.s.env_for(m, self.inst)
            log.info("%sstarting llama-server for %s: %s%s", self.tag, target,
                     "".join(f"{k}={v} " for k, v in env.items()), " ".join(cmd))
            for w in m.warnings:
                log.warning("%sconfig, model %s: %s", self.tag, target, w)
            self.event("load", model=target)
            self.phase = "starting"
            self.model = target
            self.started_at = time.monotonic()
            self.ready_at = None
            self._expected_exit = False
            try:
                await self._check_devices(env)
            except BackendError as e:
                self._failed(e.message)
                raise
            self._out.clear()
            self._oom_before = cgroup_memory()["oom_kill"]
            free_before = vram_free()
            try:
                # output through the gate (to the container log, line by line), so that the last error lines can be
                # quoted in last_error
                self.proc = await asyncio.create_subprocess_exec(
                    *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, start_new_session=True,
                    env={**os.environ, **env} if env else None)
            except OSError as e:
                self._failed(f"cannot start {cmd[0]}: {e}")
                raise BackendError(502, "backend_start_failed", self.last_error)
            self.loads += 1
            self.cmd, self.cmd_env, self.props = cmd, dict(env), None
            self._reader = asyncio.create_task(self._pump(self.proc))
            self._watch_task = asyncio.create_task(self._watch(self.proc))
            try:
                await self._wait_healthy(self.proc)
            except asyncio.CancelledError:
                await self._kill("load cancelled")
                raise
            except BackendError as e:
                await self._kill("load failed")
                if VRAM_ERROR.search(e.message):
                    free = vram_free() or free_before
                    self._failed(e.message, vram=free_before)
                    raise BackendError(503, "insufficient_vram",
                                       f"{target} did not fit in the GPU memory that was free: {e.message}. "
                                       f"{describe_free(free)}. Retried at the first request in "
                                       f"{self.s.failure_backoff:.0f} s, or sooner once memory is freed",
                                       retry_after=min(self.s.failure_backoff, VRAM_RETRY))
                self._failed(e.message)
                raise
            took = {g: round(was - vram_free().get(g, was)) for g, was in free_before.items()}
            took = {g: max(0, n) for g, n in took.items()}
            known = self.vram_need.get(target)
            self.vram_need[target] = {g: min(n, known.get(g, n)) for g, n in took.items()} if known else took
            self.ready_at = time.monotonic()
            self.load_seconds = self.ready_at - self.started_at
            self.phase = "ready"
            self.last_error = None
            self.props = await self._props()
            log.info("%smodel %s ready after %.1fs (pid %d)%s", self.tag, target, self.load_seconds, self.proc.pid,
                     "; " + describe_props(self.props) if self.props else "")
            self.event("ready", model=target, seconds=round(self.load_seconds, 1))

    async def _wait_healthy(self, proc) -> None:
        deadline = time.monotonic() + self.s.load_timeout
        delay = 0.1
        while True:
            if proc.returncode is not None:
                raise BackendError(502, "backend_exited",
                                   oom_message(proc.returncode, getattr(self, "_oom_before", None))
                                   or f"llama-server exited during load with code {proc.returncode}"
                                   + await self._error_tail())
            try:
                async with self.session.get(self.url + "/health") as r:
                    if r.status == 200:
                        return
            except (ClientConnectionError, asyncio.TimeoutError):
                pass
            if time.monotonic() >= deadline:
                raise BackendError(504, "load_timeout",
                                   f"model not ready after {self.s.load_timeout:g}s ([gate] load_timeout)")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 1.0)

    async def _props(self) -> Optional[dict]:
        """The effective context per slot, slots and modalities, as llama-server reports them."""
        try:
            async with self.session.get(self.url + "/props") as r:
                if r.status != 200:
                    return None
                p = await r.json(content_type=None)
        except (ClientConnectionError, asyncio.TimeoutError, ValueError):
            return None
        if not isinstance(p, dict):
            return None
        gen = p.get("default_generation_settings") or {}
        mods = p.get("modalities") or {}
        return {"ctx_per_slot": gen.get("n_ctx"), "slots": p.get("total_slots"),
                "modalities": sorted(k for k, v in mods.items() if v) if isinstance(mods, dict) else [],
                "build": p.get("build_info")}

    async def _watch(self, proc) -> None:
        code = await proc.wait()
        if proc is not self.proc or self._expected_exit:
            return
        msg = oom_message(code, getattr(self, "_oom_before", None)) or (
            f"llama-server exited unexpectedly with code {code}" + await self._error_tail())
        log.error("%s%s (model %s)", self.tag, msg, self.model)
        self._failed(msg)
        self.event("crashed", model=self.model, detail=msg)

    async def _pump(self, proc) -> None:
        """Copy llama-server's output to the gate's stdout as it comes, keeping the last lines."""
        partial = b""
        out = sys.stdout.buffer
        prefix = self.tag.encode()
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            *lines, rest = (partial + chunk).split(b"\n")
            if prefix:  # several instances: whole lines, each with its instance's name
                out.write(b"".join(prefix + line + b"\n" for line in lines))
            else:
                out.write(chunk)
            out.flush()
            partial = rest
            self._out.extend(line.decode("utf-8", "replace").rstrip() for line in lines)
        if partial:
            if prefix:
                out.write(prefix + partial + b"\n")
                out.flush()
            self._out.append(partial.decode("utf-8", "replace").rstrip())

    async def _error_tail(self) -> str:
        """': <last error lines of llama-server>', or '' (after an exit, once its output is read to the end)."""
        if self._reader is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._reader), 2)
        found = [l.strip() for l in self._out if _ERROR_LINE.search(l)]
        tail = list(dict.fromkeys(found))[-3:]  # last three distinct
        return (": " + " | ".join(l[:240] for l in tail)) if tail else " (see the container log)"

    async def _check_devices(self, env: Optional[dict] = None) -> None:
        """When the container was started for a GPU, refuse to load on the CPU: llama.cpp silently falls back to it
        when its GPU backend cannot load (missing libraries) or sees no device. Checked once, until it succeeds."""
        if not self.s.expect_gpu or self.devices:
            return
        try:
            p = await asyncio.create_subprocess_exec(
                *self.s.command, "--list-devices", stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, **env} if env else None)
            raw, _ = await asyncio.wait_for(p.communicate(), 120)
        except (OSError, asyncio.TimeoutError) as e:
            raise BackendError(502, "backend_start_failed", f"llama-server --list-devices failed: {e}")
        text = raw.decode("utf-8", "replace")
        listed = text.split("Available devices:", 1)[1] if "Available devices:" in text else ""
        devices = [l.strip() for l in listed.splitlines() if l.strip() and l.strip() != "(none)"]
        if not devices:
            hints = [l.strip() for l in text.splitlines() if _ERROR_LINE.search(l) or "warning" in l.lower()][-3:]
            raise BackendError(503, "no_gpu",
                               "llama-server sees no GPU although this container was started for one: its GPU "
                               "backend did not load or found no usable device. Check with `openjail doctor`, and "
                               "in the container `llama-server --list-devices`"
                               + ("; it said: " + " | ".join(hints) if hints else ""))
        self.devices = devices
        log.info("%sdevices seen by llama-server: %s", self.tag, "; ".join(devices))

    def _failed(self, msg: str, vram: Optional[dict] = None) -> None:
        self.failed_vram = vram
        if self.phase != "failed" or self.last_error != msg:
            self.history.append({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": "failed", "model": self.model,
                                 "detail": msg})
        self.phase = "failed"
        self.last_error = msg
        self.failed_at = time.monotonic()

    async def _kill(self, reason: str) -> None:
        proc = self.proc
        if proc is None or proc.returncode is not None:
            self.phase = "stopped" if self.phase != "failed" else self.phase
            return
        self._expected_exit = True
        started = time.monotonic()
        log.info("%sstopping llama-server pid %d (%s)", self.tag, proc.pid, reason)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), self.s.stop_timeout)
        except asyncio.TimeoutError:
            log.warning("%sllama-server pid %d still running after %.0fs: SIGKILL", self.tag, proc.pid, self.s.stop_timeout)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
        log.info("%sllama-server pid %d stopped in %.1fs (exit %s)", self.tag, proc.pid, time.monotonic() - started,
                 proc.returncode)
        self.phase = "stopped"
        self.ready_at = None
        self.props = None
        self.event("stopped", model=self.model, reason=reason)


_ERROR_LINE = re.compile(r"( E |error|failed|GGML_ASSERT|out of memory|abort|cannot|unable)", re.I)


def describe_props(p: Optional[dict]) -> str:
    if not p:
        return ""
    slots = p.get("slots")
    return (f"context {p.get('ctx_per_slot')} per slot x {slots} slot{'s' if slots != 1 else ''}"
            + (", " + "+".join(p["modalities"]) if p.get("modalities") else ""))


def _retrieve(task: asyncio.Task) -> None:
    # Avoid "exception was never retrieved" when every waiter went away.
    if not task.cancelled():
        task.exception()


# ============================================================================
# Gate
# ============================================================================

class GateHTTPError(Exception):
    def __init__(self, status: int, message: str, code: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


class ClientDisconnected(Exception):
    """Writing to the downstream client failed: the problem is on the client side of the gate."""


_CHUNK_MARKERS = (
    ("tool_calls", re.compile(rb'"tool_calls"')),
    ("reasoning", re.compile(rb'"(?:reasoning|reasoning_content|thinking)"\s*:\s*"(?!")')),
    ("content", re.compile(rb'"content"\s*:\s*"(?!")')),
    ("done", re.compile(rb'\[DONE\]|"done"\s*:\s*true')),
)
_FINISH_REASON = re.compile(rb'"(?:finish_reason|done_reason|stop_reason)"\s*:\s*"([a-z_]+)"')


_TIMINGS = b'"timings"'


def extract_timings(tail: bytes) -> Optional[dict]:
    """llama-server's `timings` object from the end of a response (JSON or the last SSE events)."""
    i = tail.rfind(_TIMINGS)
    if i < 0:
        return None
    j = tail.find(b":", i + len(_TIMINGS))
    if j < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(tail[j + 1:].decode("utf-8", "replace").lstrip())
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def request_stats(t: dict, ttft: Optional[float], total: float, model: Optional[str]) -> dict:
    def num(k):
        v = t.get(k)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    st = {"at": time.time(), "model": model, "prompt_n": num("prompt_n"), "cache_n": num("cache_n"),
          "prompt_tps": num("prompt_per_second"), "gen_n": num("predicted_n"), "gen_tps": num("predicted_per_second"),
          "draft_n": num("draft_n"), "draft_accepted": num("draft_n_accepted"),
          "ttft_s": round(ttft, 2) if ttft is not None else None, "total_s": round(total, 2)}
    return st


def describe_stats(st: dict) -> str:
    parts = []
    if st.get("prompt_n") is not None:
        p = f"prompt {st['prompt_n']}"
        if st.get("cache_n"):
            p += f" (+{st['cache_n']} cached)"
        if st.get("prompt_tps") and st["prompt_n"] >= 32:
            p += f" at {st['prompt_tps']:.0f} t/s"
        parts.append(p)
    if st.get("gen_n") is not None:
        parts.append(f"generated {st['gen_n']}" + (f" at {st['gen_tps']:.1f} t/s" if st.get("gen_tps") else ""))
    if st.get("draft_n"):
        parts.append(f"draft {st['draft_accepted']}/{st['draft_n']} ({100 * st['draft_accepted'] / st['draft_n']:.0f}%)")
    if st.get("ttft_s") is not None:
        parts.append(f"first token {st['ttft_s']:.1f}s")
    return ", ".join(parts)


def summarize_stats(items) -> Optional[dict]:
    items = list(items)
    if not items:
        return None

    def median(vals):
        vals = sorted(v for v in vals if v)
        return round(vals[len(vals) // 2], 1) if vals else None
    prompt = sum(i.get("prompt_n") or 0 for i in items)
    cached = sum(i.get("cache_n") or 0 for i in items)
    drafted = sum(i.get("draft_n") or 0 for i in items)
    return {"requests": len(items),
            "gen_tps_median": median(i.get("gen_tps") for i in items if (i.get("gen_n") or 0) >= 16),
            "prompt_tps_median": median(i.get("prompt_tps") for i in items if (i.get("prompt_n") or 0) >= 256),
            "ttft_s_median": median(i.get("ttft_s") for i in items),
            "cache_hit_pct": round(100 * cached / (prompt + cached), 1) if prompt + cached else None,
            "draft_accept_pct": round(100 * sum(i.get("draft_accepted") or 0 for i in items) / drafted, 1)
            if drafted else None,
            "tokens_generated": sum(i.get("gen_n") or 0 for i in items)}


def json_response(status: int, obj) -> web.Response:
    return web.json_response(obj, status=status, dumps=lambda v: json.dumps(v, separators=(",", ":")),
                             headers={"Cache-Control": "no-store"})


@web.middleware
async def refuse_browser_origin(request: web.Request, handler):
    """The gate has no authentication, and its ports are reachable from a browser on the host: a web page there
    could pause, unload or run inference with a cross-site request. Browsers put an Origin header on those (and on
    every preflight); the gate's own clients are not browsers and send none, so a request carrying one is refused."""
    if "Origin" in request.headers:
        return json_response(403, {"error": "origin_not_allowed",
                                   "message": "the openjail-llm gate does not serve requests from web pages"})
    return await handler(request)


class AmbiguousInstance(ConfigError):
    """A control request that applies to one instance, without saying which, while there are several."""


def aggregate(states) -> str:
    states = set(states)
    return states.pop() if len(states) == 1 else "mixed"


def cache_ram_mib(s: Settings, inst: InstanceConfig) -> Optional[int]:
    """The most host RAM llama-server's prompt cache may take in this instance (MiB, the largest of its models;
    llama.cpp's default is 8192), or None when one of them is unlimited (-1)."""
    most = 0
    for name in inst.models:
        v = _int_or_none(_flag_value(s.server_args + s.models[name].args + inst.args, ("-cram", "--cache-ram")))
        v = 8192 if v is None else v
        if v < 0:
            return None
        most = max(most, v)
    return most


def memory_warnings(s: Settings, limit: Optional[int], swap: Optional[int] = None) -> list[str]:
    """Prompt caches against the container's RAM limit plus the swap it may use (cold cache entries swap out)."""
    if not limit:
        return []
    ram = limit
    limit += swap or 0
    per = {i.name: cache_ram_mib(s, i) for i in s.instances.values()}
    if any(v is None for v in per.values()):
        return [f"--cache-ram -1 (unlimited) under a container memory limit of {gib(limit)}: the prompt cache can grow "
                "until the container is OOM-killed"]
    total = sum(per.values()) * 2**20
    if total < limit * 0.75:
        return []
    what = ", ".join(f"{n} {v} MiB" for n, v in per.items()) if len(per) > 1 else f"{total // 2**20} MiB"
    return [f"prompt caches (--cache-ram: {what}) can take {gib(total)} of host RAM, against a container limit of "
            f"{gib(ram)}" + (f" + {gib(swap)} of swap" if swap else "") + ", on top of each llama-server's own "
            "memory: lower --cache-ram or raise [limits] memory (or memory_swap)"]


class Instance:
    """One llama-server behind its own data port: lease, process, in-flight accounting, statistics."""

    def __init__(self, gate: "Gate", name: str):
        self.gate = gate
        self.s = gate.s
        self.name = name
        self.state = GateState(self.s.default_state)
        self.backend = Backend(self.s, name)
        self.inflight = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self.last_activity = time.monotonic()
        self.stats: deque = deque(maxlen=200)    # per-request statistics from llama-server's timings
        self.requests_total = 0

    @property
    def cfg(self) -> InstanceConfig:
        return self.s.instances[self.name]

    def _enter(self) -> None:
        self.inflight += 1
        self._idle.clear()
        self.last_activity = time.monotonic()

    def _leave(self) -> None:
        self.inflight -= 1
        self.last_activity = time.monotonic()
        if self.inflight == 0:
            self._idle.set()

    async def drain_and_stop(self, timeout: float, force: bool, reason: str) -> tuple[bool, Optional[str]]:
        """Wait until nothing is in flight, then stop llama-server. The idle check and the start of
        the stop run without yielding, so a request cannot slip in between. Returns (stopped, model)."""
        deadline = time.monotonic() + timeout
        while not force and self.inflight > 0:
            left = deadline - time.monotonic()
            if left <= 0:
                return False, None
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._idle.wait(), left)
        return True, await self.backend.stop(reason)

    def lease_fields(self) -> dict:
        remaining = self.state.remaining()
        return {"holder": self.state.holder, "expires_in": None if remaining is None else round(remaining, 3)}

    def mark(self, event: str, **fields) -> None:
        self.backend.history.append({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event, **fields})

    def status(self) -> dict:
        return {
            "state": self.state.state,
            **(self.lease_fields() if self.state.paused else {}),
            "inflight": self.inflight,
            "idle_for": round(time.monotonic() - self.last_activity, 1) if self.inflight == 0 else 0.0,
            "port": self.cfg.port,
            "models": list(self.cfg.models),
            "default": self.cfg.default_model,
            "env": self.cfg.env,
            "backend": self.backend.status(),
            "requests": {"total": self.requests_total, "last": self.stats[-1] if self.stats else None,
                         "recent": summarize_stats(list(self.stats)[-50:])},
            "history": list(self.backend.history)[-20:],
            "upstream": self.backend.url,
            "gate": f"http://{self.s.listen}:{self.cfg.port}",
        }

    def model_meta(self, m: ModelConfig) -> dict:
        """What a client may want before choosing (and loading) a model: from the config, or once the model is loaded,
        what llama-server reports (`source`)."""
        args = self.s.server_args + m.args + self.cfg.args
        ctx = m.ctx or _int_or_none(_flag_value(args, MODEL_KEYS["ctx"]))
        slots = m.parallel or _int_or_none(_flag_value(args, MODEL_KEYS["parallel"]))
        if ctx and not m.ctx and slots:
            ctx //= slots  # --ctx-size in args is the whole pool
        meta = {"default": m.name == self.cfg.default_model, "loaded": self.backend.ready(m.name),
                "ctx": ctx, "slots": slots,
                "vision": bool(m.mmproj or _has_flag(args, MODEL_KEYS["mmproj"])),
                "mtp": bool(m.mtp or _flag_value(args, MODEL_KEYS["mtp"]) == "draft-mtp"),
                "source": "config"}
        p = self.backend.props if meta["loaded"] else None
        if p:
            meta.update(ctx=p.get("ctx_per_slot") or ctx, slots=p.get("slots") or slots,
                        vision="vision" in (p.get("modalities") or []), source="loaded")
        return meta

    def models_list(self) -> list[dict]:
        return [{"id": m.name, "object": "model", "created": 0, "owned_by": "openjail-llm", "meta": self.model_meta(m)}
                for m in self.backend.models.values()]

    def held_by_other(self, token: Optional[str]) -> bool:
        return self.state.paused and self.state.holder != token


class Gate:
    def __init__(self, settings: Settings):
        self.s = settings
        self.instances: dict[str, Instance] = {n: Instance(self, n) for n in settings.instances}
        self.session: Optional[ClientSession] = None
        self._request_ids = itertools.count(1)
        self._idle_task: Optional[asyncio.Task] = None

    # A single instance (no [instances] tables) is the v2 gate: these name it.
    @property
    def primary(self) -> Instance:
        return next(iter(self.instances.values()))

    @property
    def state(self) -> GateState:
        return self.primary.state

    @property
    def backend(self) -> Backend:
        return self.primary.backend

    @property
    def inflight(self) -> int:
        return sum(i.inflight for i in self.instances.values())

    @property
    def single(self) -> bool:
        return len(self.instances) == 1

    # -- lifecycle -----------------------------------------------------------

    async def startup(self) -> None:
        self.session = ClientSession(
            connector=TCPConnector(limit=100, limit_per_host=100, keepalive_timeout=30),
            timeout=ClientTimeout(total=None, connect=self.s.connect_timeout,
                                  sock_connect=self.s.connect_timeout, sock_read=None),
            auto_decompress=False,
        )
        for i in self.instances.values():
            await i.backend.startup()
        self._idle_task = asyncio.create_task(self._idle_loop())

    async def shutdown(self) -> None:
        for i in self.instances.values():
            i.state.close()
        if self._idle_task:
            self._idle_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._idle_task
        await asyncio.gather(*(i.backend.close() for i in self.instances.values()))
        if self.session is not None:
            await self.session.close()
            self.session = None

    def apps(self) -> tuple[dict[str, web.Application], web.Application]:
        """One data application per instance (served on its port), and the control application."""
        control = web.Application(client_max_size=1024 * 1024, middlewares=[refuse_browser_origin])
        datas = {}
        for inst in self.instances.values():
            data = web.Application(client_max_size=self.s.max_body, middlewares=[refuse_browser_origin])
            data.router.add_get("/healthz", self.healthz)
            datas[inst.name] = data
        for app in (control, *datas.values()) if self.s.control_on_data else (control,):
            app.router.add_get("/gate/status", self.gate_status)
            app.router.add_post("/gate/pause", self.gate_pause)
            app.router.add_post("/gate/resume", self.gate_resume)
            app.router.add_post("/gate/unload", self.gate_unload)
            app.router.add_post("/gate/load", self.gate_load)
            app.router.add_post("/gate/resume-and-load", self.gate_resume_and_load)
            app.router.add_post("/gate/reload", self.gate_reload)
        control.router.add_get("/healthz", self.healthz)
        for inst in self.instances.values():
            async def handle(request, inst=inst):
                return await self.handle_data(inst, request)
            datas[inst.name].router.add_route("*", "/{path:.*}", handle)
        return datas, control

    async def _idle_loop(self) -> None:
        while True:
            await asyncio.sleep(max(0.25, min(5.0, (self.s.idle_unload or 20) / 4)))
            for i in list(self.instances.values()):
                if (self.s.idle_unload > 0 and i.backend.ready() and i.inflight == 0
                        and time.monotonic() - i.last_activity >= self.s.idle_unload):
                    log.info("%sno inference for %.0fs ([gate] idle_unload): unloading %s", i.backend.tag,
                             time.monotonic() - i.last_activity, i.backend.model)
                    await i.backend.stop("idle")

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def parse_token(request: web.Request) -> Optional[str]:
        token = request.query.get("token")
        if token is None:
            return None
        if not token or len(token) > MAX_TOKEN_LENGTH:
            raise GateHTTPError(400, f"token must be 1-{MAX_TOKEN_LENGTH} characters")
        return token

    @staticmethod
    def parse_seconds(request: web.Request, name: str, default: Optional[float]) -> Optional[float]:
        raw = request.query.get(name)
        if raw is None:
            return default
        try:
            value = float(raw)
        except ValueError:
            value = math.nan
        if not math.isfinite(value) or value <= 0:
            raise GateHTTPError(400, f"{name} must be a positive number of seconds")
        return value

    @staticmethod
    def parse_flag(request: web.Request, name: str) -> bool:
        raw = request.query.get(name)
        if raw is None:
            return False
        if raw in ("", "1", "true", "yes"):
            return True
        if raw in ("0", "false", "no"):
            return False
        raise GateHTTPError(400, f"{name} must be 1 or 0")

    def targets(self, request: web.Request) -> list[Instance]:
        """The instances a pause, resume or unload applies to: instance=<name>, else all of them."""
        name = request.query.get("instance")
        if name is None or name == "":
            return list(self.instances.values())
        if name not in self.instances:
            raise GateHTTPError(400, f"unknown instance {name!r}; known: {', '.join(self.instances)}")
        return [self.instances[name]]

    def resolve(self, request: web.Request, model: Optional[str]) -> tuple[Instance, str]:
        """The instance and model a load names (instance=<name>, else the only instance serving the model)."""
        try:
            inst, model = self.s.resolve(model, request.query.get("instance") or None)
        except AmbiguousInstance as e:
            raise GateHTTPError(400, str(e), "instance_required")
        except ConfigError as e:
            raise GateHTTPError(400, str(e))
        return self.instances[inst.name], model

    async def read_model(self, request: web.Request, required: bool) -> Optional[str]:
        body = await request.read()
        try:
            obj = json.loads(body or b"{}")
        except json.JSONDecodeError:
            raise GateHTTPError(400, "invalid_json")
        model = obj.get("model") if isinstance(obj, dict) else None
        if model is None and not required:
            return None
        if not isinstance(model, str) or not model:
            raise GateHTTPError(400, "JSON body must contain a non-empty 'model'")
        return model

    @staticmethod
    def error(e: GateHTTPError) -> web.Response:
        return json_response(e.status, {"error": e.code or e.message, **({"message": e.message} if e.code else {})})

    def scope(self, insts: list[Instance], fields) -> dict:
        """Per-instance details of a response that covered several instances (or any, with [instances] tables)."""
        if len(insts) == 1 and not self.s.explicit_instances:
            return {}
        return {"instances": {i.name: fields(i) for i in insts}}

    @staticmethod
    def held_response(blocked: list[Instance]) -> web.Response:
        i = blocked[0]
        return json_response(409, {"error": "gate_held_by_other", "state": "paused", **i.lease_fields(),
                                   "instance": i.name})

    @staticmethod
    def backend_error(inst: Instance, e: BackendError) -> web.Response:
        body = {"error": e.code, "message": e.message, "state": inst.state.state,
                "instance": inst.name, "backend": inst.backend.status()}
        if e.retry_after is None:
            return json_response(e.status, body)
        wait = max(1, math.ceil(e.retry_after))
        r = json_response(e.status, {**body, "retry_after": wait})
        r.headers["Retry-After"] = str(wait)
        return r

    async def load_response(self, inst: Instance, target: str, previous: Optional[str] = None,
                            drain_timeout: Optional[float] = None) -> web.Response:
        b = inst.backend
        if b.alive() and b.model != target:
            stopped, _ = await inst.drain_and_stop(drain_timeout or self.s.drain_timeout, False,
                                                   f"switching to {target}")
            if not stopped:
                return json_response(409, {"error": "busy", "inflight": inst.inflight, "state": inst.state.state,
                                           "instance": inst.name,
                                           "message": "requests still running; retry, or unload with force=1"})
        try:
            loaded = await b.ensure(target, explicit=True)
        except BackendError as e:
            return self.backend_error(inst, e)
        body = {"state": inst.state.state, "model": loaded, "instance": inst.name, "backend": b.status()}
        if previous is not None:
            body["previous"] = previous
        return json_response(200, body)

    # -- control endpoints ---------------------------------------------------

    async def healthz(self, request: web.Request) -> web.Response:
        insts = self.instances.values()
        return json_response(200, {"ok": True, "state": aggregate(i.state.state for i in insts),
                                   "phase": aggregate(i.backend.phase for i in insts),
                                   **({} if self.single else {"phases": {i.name: i.backend.phase for i in insts}})})

    async def gate_status(self, request: web.Request) -> web.Response:
        insts = list(self.instances.values())
        mem = await asyncio.to_thread(cgroup_memory)
        body = {
            "api_version": API_VERSION,
            "state": aggregate(i.state.state for i in insts),
            "default_ttl": self.s.default_ttl,
            "inflight": self.inflight,
            "idle_unload": self.s.idle_unload or None,
            "instances": {i.name: i.status() for i in insts},
            "models": [{"id": m.name, "default": any(m.name == i.cfg.default_model for i in insts),
                        "instances": self.s.instances_of(m.name), "warnings": m.warnings}
                       for m in self.s.models.values()],
            "warnings": self.s.warnings + memory_warnings(self.s, mem.get("max"), mem.get("swap_max")),
            "memory": mem,
            "gpus": await asyncio.to_thread(gpu_readings),
            "control_on_data": self.s.control_on_data,
            "paused_blocks_model_loading": True,
            "http": {"server": "aiohttp", "persistent_connections": True, "handler_cancellation": True},
            "apis": {"openai_compatible": "/v1/*", "anthropic": "/v1/messages"},
        }
        if self.single:  # api_version 2 fields, for clients written against one instance
            one = body["instances"][insts[0].name]
            body.update({k: one[k] for k in ("backend", "requests", "history", "upstream", "gate", "idle_for")})
            body.update({k: one[k] for k in ("holder", "expires_in") if k in one})
        elif all(i.state.paused for i in insts) and len({i.state.holder for i in insts}) == 1:
            body.update(min((i.lease_fields() for i in insts),  # one lease holder on every instance
                            key=lambda f: math.inf if f["expires_in"] is None else f["expires_in"]))
        return json_response(200, body)

    async def gate_pause(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            ttl = self.parse_seconds(request, "ttl", self.s.default_ttl)
            unload = self.parse_flag(request, "unload")
            force = self.parse_flag(request, "force")
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
            insts = self.targets(request)
        except GateHTTPError as e:
            return self.error(e)

        # all or nothing: a pause held by another token on any of the instances leaves them all as they are
        blocked = [i for i in insts if i.held_by_other(token)]
        owned = not blocked
        previous = {}
        if not owned:
            log.info("pause by %r ignored: %s already paused by %r", token, blocked[0].name, blocked[0].state.holder)
            previous = {i.name: i.state.state for i in insts}
        else:
            for i in insts:
                previous[i.name], _ = i.state.pause(token, ttl)
                if previous[i.name] == "paused":
                    log.debug("%spause lease renewed: holder=%r ttl=%s", i.backend.tag, token, ttl)
                else:
                    log.info("%sgate paused: holder=%r ttl=%s", i.backend.tag, token, ttl)
                    i.mark("paused", holder=token)
        lease = (blocked or insts)[0]
        body = {"state": aggregate(i.state.state for i in insts), "previous": aggregate(previous.values()),
                **lease.lease_fields(), "owned": owned}
        if unload and owned:
            done = await asyncio.gather(*(i.drain_and_stop(drain, force, f"pause by {token!r}") for i in insts))
            stopped = {i.name: r for i, r in zip(insts, done)}
            busy = [i for i in insts if not stopped[i.name][0]]
            body.update(self.scope(insts, lambda i: {"previous": previous[i.name], "unloaded": stopped[i.name][0],
                                                     "model": stopped[i.name][1], "inflight": i.inflight}))
            if busy:
                log.info("pause by %r: %d request(s) still running after %.0fs; model kept", token,
                         sum(i.inflight for i in busy), drain)
                return json_response(409, {"error": "busy", "inflight": sum(i.inflight for i in busy), **body,
                                           "unloaded": False, **lease.lease_fields()})
            models = [m for _ok, m in done if m]
            body.update(lease.lease_fields(), unloaded=True, model=done[0][1] if len(insts) == 1 else None,
                        unloaded_models=models, state=aggregate(i.state.state for i in insts))
        else:
            body.update(self.scope(insts, lambda i: {"previous": previous[i.name], "state": i.state.state,
                                                     **i.lease_fields()}))
        return json_response(200, body)

    def _resume(self, insts: list[Instance], token: Optional[str], how: str) -> str:
        previous = {}
        for i in insts:
            holder = i.state.holder
            previous[i.name] = i.state.resume()
            if previous[i.name] == "paused":
                log.info("%sgate resumed by %r%s (pause holder was %r)", i.backend.tag, token, how, holder)
                i.mark("resumed", by=token)
        return aggregate(previous.values())

    async def gate_resume(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            insts = self.targets(request)
            load = request.query.get("load")
            target = self.resolve(request, load or None) if load is not None else None
        except GateHTTPError as e:
            return self.error(e)
        blocked = [i for i in insts if i.held_by_other(token)] if token is not None else []
        if blocked:
            log.info("resume by %r refused: %s paused by %r", token, blocked[0].name, blocked[0].state.holder)
            return self.held_response(blocked)
        previous = self._resume(insts, token, "")
        if target is not None:
            return await self.load_response(*target, previous=previous)
        return json_response(200, {"state": "running", "previous": previous})

    async def gate_unload(self, request: web.Request) -> web.Response:
        try:
            force = self.parse_flag(request, "force")
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
            insts = self.targets(request)
        except GateHTTPError as e:
            return self.error(e)
        done = await asyncio.gather(*(i.drain_and_stop(drain, force, "unload") for i in insts))
        models = [m for _ok, m in done if m]
        state = aggregate(i.state.state for i in insts)
        per = self.scope(insts, lambda i: {"unloaded": done[insts.index(i)][0], "model": done[insts.index(i)][1]})
        if not all(ok for ok, _m in done):
            return json_response(409, {"error": "busy", "inflight": sum(i.inflight for i in insts), "unloaded": False,
                                       "state": state, "unloaded_models": models, **per})
        return json_response(200, {"unloaded": bool(models), "model": models[0] if models else None, "state": state,
                                   "unloaded_models": models, **per})

    async def gate_load(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            inst, model = self.resolve(request, await self.read_model(request, required=False))
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
        except GateHTTPError as e:
            return self.error(e)
        if inst.held_by_other(token):
            return self.held_response([inst])
        return await self.load_response(inst, model, drain_timeout=drain)

    async def gate_reload(self, request: web.Request) -> web.Response:
        """Re-read the config now. With apply=1, a loaded model whose command line (or env) changed is restarted
        once idle (not while its instance is paused: it then restarts at its next load, which re-reads anyway)."""
        try:
            apply = self.parse_flag(request, "apply")
            force = self.parse_flag(request, "force")
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
        except GateHTTPError as e:
            return self.error(e)
        try:
            changed = refresh_settings(self.s)
        except ConfigError as e:
            return json_response(400, {"error": "config_error", "message": f"{self.s.config_path}: {e}"})
        per = {}
        for i in self.instances.values():
            b = i.backend
            loaded = b.model if b.alive() else None
            per[i.name] = {"loaded": loaded, "loaded_config_changed": b.config_changed(), "restarted": False,
                           "state": i.state.state}
            i.mark("reloaded", changed=changed)
            log.info("%sconfig re-read: %s; loaded model %s%s", b.tag, "changed" if changed else "unchanged", loaded,
                     " is out of date" if per[i.name]["loaded_config_changed"] else "")
        status = 200
        body = {"reloaded": True, "changed": changed, "models": list(self.s.models), "default": self.s.default_model,
                "warnings": {m.name: m.warnings for m in self.s.models.values() if m.warnings},
                "config_warnings": self.s.warnings}
        for i in self.instances.values():
            r = per[i.name]
            if not (apply and r["loaded_config_changed"]):
                continue
            if i.state.paused:
                r["message"] = "paused: the model restarts with the new config at its next load"
                continue
            stopped, _ = await i.drain_and_stop(drain, force, "config reload")
            if not stopped:
                status = 409
                r.update(error="busy", inflight=i.inflight, message="requests still running; retry, or force=1")
                continue
            target = r["loaded"] if r["loaded"] in i.cfg.models else None
            try:
                r["model"] = await i.backend.ensure(target, explicit=target is not None)
            except BackendError as e:
                status = max(status, e.status)
                r.update(error=e.code, message=e.message)
                continue
            r.update(restarted=True, backend=i.backend.status())
        if self.single:
            body.update(per[self.primary.name])
            if status == 409:
                body["error"] = "busy"
            elif status >= 400 and "error" in body:
                body["backend"] = self.backend.status()
        body.update(self.scope(list(self.instances.values()), lambda i: per[i.name]))
        return json_response(status, body)

    async def gate_resume_and_load(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            inst, model = self.resolve(request, await self.read_model(request, required=True))
            insts = self.targets(request)
        except GateHTTPError as e:
            return self.error(e)
        blocked = [i for i in insts if i.held_by_other(token)]
        if blocked:
            log.info("resume-and-load by %r refused: %s paused by %r", token, blocked[0].name, blocked[0].state.holder)
            return self.held_response(blocked)
        previous = self._resume(insts, token, f" (resume-and-load {model})")
        return await self.load_response(inst, model, previous=previous)

    # -- data plane ----------------------------------------------------------

    def models_list(self) -> list[dict]:
        return self.primary.models_list()

    async def handle_data(self, inst: Instance, request: web.Request) -> web.StreamResponse:
        path, method = request.path, request.method
        if method == "GET" and path in ("/v1/models", "/models"):
            return json_response(200, {"object": "list", "data": inst.models_list()})
        if method == "GET" and path.startswith("/v1/models/"):
            for m in inst.models_list():
                if m["id"] == path[len("/v1/models/"):]:
                    return json_response(200, m)
            return json_response(404, {"error": {"message": "model not found", "type": "not_found_error"}})
        if (method, path) not in self.s.allowed:
            return json_response(404, {"error": "not_allowed", "path": path,
                                       "message": "this endpoint is not exposed by the openjail-llm gate"})
        if inst.state.paused:
            return json_response(423, {"error": "llm_gate_paused",
                                       "message": "inference/model-loading requests are disabled",
                                       "state": inst.state.state})
        try:
            body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return json_response(413, {"error": "Request body too large"})
        inst._enter()
        try:
            try:
                await inst.backend.ensure()
            except BackendError as e:
                return self.backend_error(inst, e)
            return await self.proxy_request(inst, request, body)
        finally:
            inst._leave()

    async def proxy_request(self, inst: Instance, request: web.Request, body: bytes) -> web.StreamResponse:
        if self.session is None:
            return json_response(503, {"error": "gate_not_ready"})
        upstream_url = inst.backend.url + request.path_qs
        # Authorization is deliberately not forwarded: the gate is the boundary, llama-server has no keys.
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() in ("content-type", "accept", "user-agent")}

        request_id = next(self._request_ids)
        tag = f"{inst.backend.tag}#{request_id} {request.method} {request.path}"
        started = time.monotonic()
        headers_at = first_chunk_at = last_chunk_at = None
        max_gap = 0.0
        bytes_out = 0
        tail = b""
        response: Optional[web.StreamResponse] = None

        def client_quiet_for() -> float:
            for mark in (last_chunk_at, headers_at, started):
                if mark is not None:
                    return time.monotonic() - mark
            return 0.0

        log.info("%s start: body=%d bytes", tag, len(body))
        try:
            async with self.session.request(request.method, upstream_url, data=body or None, headers=headers,
                                            allow_redirects=False) as upstream:
                headers_at = time.monotonic()
                log.info("%s upstream headers after %.1fs: status=%d", tag, headers_at - started, upstream.status)
                response_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in {
                    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
                    "transfer-encoding", "upgrade", "content-length", "server",
                    "access-control-allow-origin", "access-control-allow-credentials",
                    "access-control-allow-methods", "access-control-allow-headers"}}
                response = web.StreamResponse(status=upstream.status, reason=upstream.reason,
                                              headers=response_headers)
                try:
                    await response.prepare(request)
                except (ConnectionResetError, BrokenPipeError) as e:
                    raise ClientDisconnected(str(e)) from e
                while True:
                    chunk = await upstream.content.read(64 * 1024)
                    if not chunk:
                        break
                    now = time.monotonic()
                    gap = now - (last_chunk_at if last_chunk_at is not None else headers_at)
                    max_gap = max(max_gap, gap)
                    if self.s.stall_log > 0 and gap >= self.s.stall_log:
                        log.warning("%s stall: %.1fs without upstream bytes (ended at %.1fs by %d bytes carrying: %s)",
                                    tag, gap, now - started, len(chunk), describe_chunk(chunk))
                    try:
                        await response.write(chunk)
                    except (ConnectionResetError, BrokenPipeError) as e:
                        raise ClientDisconnected(str(e)) from e
                    bytes_out += len(chunk)
                    tail = (tail + chunk)[-65536:]
                    last_chunk_at = time.monotonic()
                    inst.last_activity = last_chunk_at
                    if first_chunk_at is None:
                        first_chunk_at = last_chunk_at
                        log.info("%s first chunk forwarded after %.1fs (%d bytes)", tag, first_chunk_at - started,
                                 len(chunk))
                try:
                    await response.write_eof()
                except (ConnectionResetError, BrokenPipeError) as e:
                    raise ClientDisconnected(str(e)) from e
                total = time.monotonic() - started
                log.info("%s done in %.1fs: status=%d bytes=%d longest gap=%.1fs", tag, total,
                         upstream.status, bytes_out, max_gap)
                inst.requests_total += 1
                timings = extract_timings(tail) if upstream.status == 200 else None
                if timings:
                    streamed = "text/event-stream" in upstream.headers.get("Content-Type", "")
                    ttft = None
                    if streamed and first_chunk_at is not None:
                        ttft = first_chunk_at - started
                    elif isinstance(timings.get("prompt_ms"), (int, float)):
                        ttft = timings["prompt_ms"] / 1000  # not streamed: prompt processing time
                    st = request_stats(timings, ttft, total, inst.backend.model)
                    inst.stats.append(st)
                    log.info("%s stats: %s", tag, describe_stats(st))
                return response

        except ClientDisconnected as e:
            log.warning("%s client disconnected after %.1fs (%s; client had received nothing for %.1fs; "
                        "upstream headers: %s, first chunk: %s, longest gap: %.1fs, bytes forwarded: %d): "
                        "upstream request closed", tag, time.monotonic() - started, e, client_quiet_for(),
                        progress(started, headers_at), progress(started, first_chunk_at), max_gap, bytes_out)
            if response is not None and response.prepared:
                return response
            return json_response(499, {"error": "client_disconnected"})

        except asyncio.CancelledError:
            log.warning("%s cancelled after %.1fs (client disconnected or gate shutting down; client had received "
                        "nothing for %.1fs; upstream headers: %s, first chunk: %s, longest gap: %.1fs, "
                        "bytes forwarded: %d): upstream request closed", tag, time.monotonic() - started,
                        client_quiet_for(), progress(started, headers_at), progress(started, first_chunk_at),
                        max_gap, bytes_out)
            raise

        except ClientPayloadError as e:
            log.warning("%s upstream payload error after %.1fs: %s", tag, time.monotonic() - started, e)
            return self.upstream_failure(request, response, 502, {"error": "upstream_payload_error", "detail": str(e)})

        except (ClientConnectionError, asyncio.TimeoutError) as e:
            log.warning("%s upstream connection failure after %.1fs: %s", tag, time.monotonic() - started, e)
            return self.upstream_failure(request, response, 502, {"error": "backend_unreachable", "detail": str(e),
                                                                   "backend": inst.backend.status()})

        except Exception as e:  # noqa: BLE001 - last resort, logged with traceback
            log.exception("%s proxy error", tag)
            return self.upstream_failure(request, response, 502, {"error": "proxy_error", "detail": str(e)})

    @staticmethod
    def upstream_failure(request, response, status, body):
        """Before the headers went out: a JSON error. After: close the connection, so a truncated
        answer cannot look complete."""
        if response is not None and response.prepared:
            transport = request.transport
            if transport is not None and not transport.is_closing():
                transport.close()
            return response
        return json_response(status, body)


def describe_chunk(chunk: bytes) -> str:
    """The kinds of payload in a chunk, never its text."""
    kinds = [name for name, pattern in _CHUNK_MARKERS if pattern.search(chunk)]
    finish = _FINISH_REASON.search(chunk)
    if finish:
        kinds.append("finish_reason=" + finish.group(1).decode("ascii"))
    return ", ".join(kinds) or "no recognised fields"


def progress(started: float, reached_at: Optional[float]) -> str:
    return "never" if reached_at is None else f"after {reached_at - started:.1f}s"


# ============================================================================
# Main
# ============================================================================

class AccessLogger(AbstractAccessLogger):
    """One line per HTTP request, except /healthz (the container healthcheck polls it every 30 s)."""

    def log(self, request, response, time):  # noqa: A002 - aiohttp's signature
        if request.path == "/healthz":
            return
        self.logger.info('%s "%s %s" %s %.3fs', request.remote, request.method, request.path_qs, response.status, time)


async def serve(settings: Settings) -> None:
    gate = Gate(settings)
    await gate.startup()
    data_apps, control_app = gate.apps()
    runners = []
    single = len(settings.instances) == 1
    listeners = [(app, settings.instances[name].port, "data" if single else f"data [{name}]")
                 for name, app in data_apps.items()] + [(control_app, settings.control_port, "control")]
    try:
        for app, port, what in listeners:
            runner = web.AppRunner(app, handler_cancellation=True, access_log=log,
                                   access_log_class=AccessLogger)
            await runner.setup()
            await web.TCPSite(runner, settings.listen, port).start()
            runners.append(runner)
            log.info("%s listener: http://%s:%d", what, settings.listen, port)
        for inst in settings.instances.values():
            log.info("%smodels: %s (default %s)%s", "" if single else f"[{inst.name}] ", ", ".join(inst.models),
                     inst.default_model, "".join(f"; {k}={v}" for k, v in inst.env.items()))
        log.info("state: %s; control on data port: %s; idle unload: %s", gate.state.state, settings.control_on_data,
                 f"{settings.idle_unload:g}s" if settings.idle_unload else "off")
        for w in settings.warnings:
            log.warning("config: %s", w)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        log.info("shutting down")
    finally:
        for runner in runners:
            await runner.cleanup()
        await gate.shutdown()


def main() -> None:
    logging.basicConfig(level=getattr(logging, os.environ.get("OPENJAIL_LLM_LOG_LEVEL", "INFO").upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    path = os.environ.get("OPENJAIL_LLM_CONFIG", "/etc/openjail-llm/llm.toml")
    try:
        settings = load_settings(path)
    except ConfigError as e:
        sys.exit(f"openjail-llm: {e}")
    argv = sys.argv[1:]
    def opt(flag):
        i = argv.index(flag) if flag in argv else -1
        return argv[i + 1] if 0 <= i < len(argv) - 1 and not argv[i + 1].startswith("-") else None
    if "--check" in argv:  # `openjail llm config`: the resolved command lines, without starting anything
        single = not settings.explicit_instances
        if "--json" in argv:
            print(json.dumps({"default": settings.default_model, "warnings": settings.warnings, "instances": [
                {"name": i.name, "port": i.port, "default": i.default_model, "env": i.env, "models": [
                    {"name": n, "command": settings.command_for(settings.model(n, i), i),
                     "env": settings.env_for(settings.model(n, i), i), "warnings": settings.model(n, i).warnings}
                    for n in i.models]} for i in settings.instances.values()],
                # api 2 shape (one instance)
                "models": [{"name": n, "command": settings.command_for(settings.models[n]),
                            "env": settings.env_for(settings.models[n]), "warnings": settings.models[n].warnings}
                           for n in settings.primary_models()] if single else None}))
            return
        for i in settings.instances.values():
            pad = ""
            if not single:
                print(f"instance {i.name}: port {i.port}" + "".join(f", {k}={v}" for k, v in i.env.items())
                      + "".join(f", {k} = {v}" for k, v in i.overrides.items()))
                pad = "  "
            for n in i.models:
                m = settings.model(n, i)
                print(f"{pad}[{n}]{' (default)' if n == i.default_model else ''}")
                print(f"{pad}  " + "".join(f"{k}={v} " for k, v in settings.env_for(m, i).items())
                      + " ".join(settings.command_for(m, i)))
                for w in m.warnings:
                    print(f"{pad}  warning: {w}")
        for w in settings.warnings:
            print(f"warning: {w}")
        return
    if "--bench-args" in argv:  # `openjail llm bench`: llama-bench arguments for a model
        try:
            inst, name = settings.resolve(opt("--bench-args"), opt("--instance"))
        except ConfigError as e:
            sys.exit(f"openjail-llm: {e}")
        m = settings.model(name, inst)
        args, skipped = settings.bench_args(m, inst)
        print(json.dumps({"model": name, "instance": inst.name, "args": args, "env": settings.env_for(m, inst),
                          "skipped": skipped}))
        return
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
