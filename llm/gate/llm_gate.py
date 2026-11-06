#!/usr/bin/env python3
"""
openjail-llm gate: lease-based pause/resume and model (un)loading in front of llama-server.

Ported from the previous gate (same /gate/* lease contract), with the backend changed: the gate owns
one llama-server process and starts or stops it. Unloading a model means ending its process,
the only release of VRAM that can be trusted under ROCm.

Listeners (inside the container; `openjail llm up` decides what gets published):

    data     0.0.0.0:11435   inference: an allowlist of OpenAI/Anthropic-compatible endpoints
    control  0.0.0.0:11436   /gate/* (pause, resume, load, unload, status)

With OPENJAIL_LLM_CONTROL_ON_DATA=1 the /gate/* endpoints are also served on the data port
(for clients that must pause the LLM and can only reach the data port, e.g. client in a jail).

Data plane:

    GET  /v1/models, /v1/models/<id>    answered by the gate from its config (no model load)
    POST /v1/chat/completions, /v1/completions, /v1/responses, /v1/responses/input_tokens,
         /v1/messages, /v1/messages/count_tokens       proxied (streaming, no buffering)
    GET  /healthz                       gate liveness (both listeners)

    Anything else is 404: llama-server's other endpoints (slots, props, tools, UI...) are not
    reachable from outside. [gate] extra_paths adds "METHOD /path" entries.

    A request that arrives while no model is loaded loads the default model first ("lazy load"),
    within [gate] load_timeout. While paused, inference is refused with 423 before it reaches
    llama-server, as in the previous gate.

Control plane (all parameters are query-string parameters unless noted):

    GET  /gate/status
    POST /gate/pause?token=&ttl=&unload=1&force=1&drain_timeout=
        Lease semantics unchanged from the previous gate. With unload=1 and an owned lease, the gate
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
        Resume, then load. Unlike the previous gate, refused with 409 when the pause is held by
        another token (a tokenless call only resumes a tokenless pause).

Configuration: TOML file (OPENJAIL_LLM_CONFIG, default /etc/openjail-llm/llm.toml) with [gate],
[server] and [models.<name>] tables; see llm.example.toml. Environment overrides:
OPENJAIL_LLM_LISTEN, OPENJAIL_LLM_DATA_PORT, OPENJAIL_LLM_CONTROL_PORT, OPENJAIL_LLM_BACKEND_PORT,
OPENJAIL_LLM_MODELS_DIR, OPENJAIL_LLM_CONTROL_ON_DATA, OPENJAIL_LLM_LOG_LEVEL, OPENJAIL_LLM_EXPECT_GPU (set by
`openjail llm up` when the container has a GPU: a load is refused when llama-server sees none, instead of silently
running on the CPU).

llama-server's output goes through the gate to the container log; its last error lines are quoted in
/gate/status backend.last_error when it fails.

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
import signal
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

API_VERSION = 2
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
    "stall_log", "max_body_mib", "connect_timeout", "failure_backoff", "extra_paths",
}


class ConfigError(Exception):
    pass


@dataclass
class ModelConfig:
    name: str
    file: str
    args: list[str]
    default: bool = False


@dataclass
class Settings:
    models: dict[str, ModelConfig]
    default_model: str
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
    allowed: frozenset = frozenset(DEFAULT_ALLOWED)
    listen: str = "0.0.0.0"
    data_port: int = 11435
    control_port: int = 11436
    backend_port: int = 8000
    models_dir: str = "/models"
    control_on_data: bool = False
    expect_gpu: bool = False

    def model_path(self, m: ModelConfig) -> str:
        return m.file if m.file.startswith("/") else str(Path(self.models_dir) / m.file)

    def command_for(self, m: ModelConfig) -> list[str]:
        return [
            *self.command,
            "--model", self.model_path(m),
            "--host", "127.0.0.1",
            "--port", str(self.backend_port),
            "--alias", m.name,
            "--no-webui",
            *self.server_args,
            *m.args,
        ]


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


def load_settings(path: str | os.PathLike, env=None) -> Settings:
    env = os.environ if env is None else env
    try:
        raw = tomllib.loads(Path(path).read_text())
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")

    unknown = set(raw) - {"gate", "server", "models", "container", "limits"}
    if unknown:
        raise ConfigError(f"unknown table(s): {', '.join(sorted(unknown))}")

    models_raw = raw.get("models") or {}
    if not isinstance(models_raw, dict) or not models_raw:
        raise ConfigError("at least one [models.<name>] table is needed")
    models: dict[str, ModelConfig] = {}
    for name, m in models_raw.items():
        where = f"[models.{name}]"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", name):
            raise ConfigError(f"{where}: model names use letters, digits and . _ : -")
        if not isinstance(m, dict) or set(m) - {"file", "args", "default"}:
            raise ConfigError(f"{where}: known keys are file, args, default")
        if not isinstance(m.get("file"), str) or not m["file"]:
            raise ConfigError(f"{where}: file is required (GGUF path, relative to the models dir)")
        args = _str_list(m.get("args", []), f"{where} args")
        check_args(args, f"{where} args")
        models[name] = ModelConfig(name, m["file"], args, bool(m.get("default", False)))
    defaults = [m.name for m in models.values() if m.default]
    if len(models) == 1:
        default_model = next(iter(models))
    elif len(defaults) == 1:
        default_model = defaults[0]
    else:
        raise ConfigError("with several models, exactly one needs default = true")

    s = Settings(models=models, default_model=default_model)

    server = raw.get("server") or {}
    if not isinstance(server, dict) or set(server) - {"command", "args"}:
        raise ConfigError("[server]: known keys are command, args")
    if "command" in server:
        s.command = _str_list(server["command"], "[server] command")
        if not s.command:
            raise ConfigError("[server] command: not empty")
    s.server_args = _str_list(server.get("args", []), "[server] args")
    check_args(s.server_args, "[server] args")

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
    return s


# ============================================================================
# Gate state (pause leases): unchanged from the previous gate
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
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Backend:
    """Starts and stops llama-server. Phases: stopped, starting, ready, stopping, failed.

    Loads run as their own task: a client that disconnects while waiting does not cancel the load
    (the next request would otherwise start it again). Every process operation holds _op_lock."""

    def __init__(self, settings: Settings):
        self.s = settings
        self.phase = "stopped"
        self.model: Optional[str] = None         # model of the current (or last failed) process
        self.preferred: Optional[str] = None     # last model loaded through /gate/load or resume
        self.proc: Optional[asyncio.subprocess.Process] = None
        self.started_at: Optional[float] = None
        self.ready_at: Optional[float] = None
        self.load_seconds: Optional[float] = None
        self.last_error: Optional[str] = None
        self.failed_at: Optional[float] = None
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

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.s.backend_port}"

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
            "devices": self.devices,
            "url": self.url,
        }

    async def ensure(self, name: Optional[str] = None, explicit: bool = False) -> str:
        """Make `name` (default: the loaded model, else the default model) the running model and
        return its name. Raises BackendError when it cannot be loaded."""
        if name is not None and name not in self.s.models:
            raise BackendError(400, "unknown_model", f"unknown model {name!r}; known: {', '.join(self.s.models)}")
        if explicit and name is not None:
            self.preferred = name  # what a lazy load brings back after an unload or a crash
        while True:
            if self.ready(name):
                return self.model
            if self._load_task is None or self._load_task.done():
                target = name or self.preferred or self.s.default_model
                if (not explicit and self.phase == "failed" and self.failed_at is not None
                        and target == self.model
                        and time.monotonic() - self.failed_at < self.s.failure_backoff):
                    raise BackendError(503, "backend_failed",
                                       f"llama-server failed recently ({self.last_error}); retry later or "
                                       "POST /gate/load to retry now")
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
            m = self.s.models[target]
            cmd = self.s.command_for(m)
            log.info("starting llama-server for %s: %s", target, " ".join(cmd))
            self.phase = "starting"
            self.model = target
            self.started_at = time.monotonic()
            self.ready_at = None
            self._expected_exit = False
            try:
                await self._check_devices()
            except BackendError as e:
                self._failed(e.message)
                raise
            self._out.clear()
            try:
                # output through the gate (to the container log, line by line), so that the last error lines can be
                # quoted in last_error
                self.proc = await asyncio.create_subprocess_exec(
                    *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT, start_new_session=True)
            except OSError as e:
                self._failed(f"cannot start {cmd[0]}: {e}")
                raise BackendError(502, "backend_start_failed", self.last_error)
            self.loads += 1
            self._reader = asyncio.create_task(self._pump(self.proc))
            self._watch_task = asyncio.create_task(self._watch(self.proc))
            try:
                await self._wait_healthy(self.proc)
            except asyncio.CancelledError:
                await self._kill("load cancelled")
                raise
            except BackendError as e:
                await self._kill("load failed")
                self._failed(e.message)
                raise
            self.ready_at = time.monotonic()
            self.load_seconds = self.ready_at - self.started_at
            self.phase = "ready"
            self.last_error = None
            log.info("model %s ready after %.1fs (pid %d)", target, self.load_seconds, self.proc.pid)

    async def _wait_healthy(self, proc) -> None:
        deadline = time.monotonic() + self.s.load_timeout
        delay = 0.1
        while True:
            if proc.returncode is not None:
                raise BackendError(502, "backend_exited",
                                   f"llama-server exited during load with code {proc.returncode}"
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

    async def _watch(self, proc) -> None:
        code = await proc.wait()
        if proc is not self.proc or self._expected_exit:
            return
        msg = f"llama-server exited unexpectedly with code {code}" + await self._error_tail()
        log.error("%s (model %s)", msg, self.model)
        self._failed(msg)

    async def _pump(self, proc) -> None:
        """Copy llama-server's output to the gate's stdout as it comes, keeping the last lines."""
        partial = b""
        out = sys.stdout.buffer
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            out.write(chunk)
            out.flush()
            *lines, partial = (partial + chunk).split(b"\n")
            self._out.extend(line.decode("utf-8", "replace").rstrip() for line in lines)
        if partial:
            self._out.append(partial.decode("utf-8", "replace").rstrip())

    async def _error_tail(self) -> str:
        """': <last error lines of llama-server>', or '' (after an exit, once its output is read to the end)."""
        if self._reader is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(self._reader), 2)
        found = [l.strip() for l in self._out if _ERROR_LINE.search(l)]
        tail = list(dict.fromkeys(found))[-3:]  # last three distinct
        return (": " + " | ".join(l[:240] for l in tail)) if tail else " (see the container log)"

    async def _check_devices(self) -> None:
        """When the container was started for a GPU, refuse to load on the CPU: llama.cpp silently falls back to it
        when its GPU backend cannot load (missing libraries) or sees no device. Checked once, until it succeeds."""
        if not self.s.expect_gpu or self.devices:
            return
        try:
            p = await asyncio.create_subprocess_exec(
                *self.s.command, "--list-devices", stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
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
        log.info("devices seen by llama-server: %s", "; ".join(devices))

    def _failed(self, msg: str) -> None:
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
        log.info("stopping llama-server pid %d (%s)", proc.pid, reason)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), self.s.stop_timeout)
        except asyncio.TimeoutError:
            log.warning("llama-server pid %d still running after %.0fs: SIGKILL", proc.pid, self.s.stop_timeout)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
        log.info("llama-server pid %d stopped in %.1fs (exit %s)", proc.pid, time.monotonic() - started,
                 proc.returncode)
        self.phase = "stopped"
        self.ready_at = None


_ERROR_LINE = re.compile(r"( E |error|failed|GGML_ASSERT|out of memory|abort|cannot|unable)", re.I)


def _retrieve(task: asyncio.Task) -> None:
    # Avoid "exception was never retrieved" when every waiter went away.
    if not task.cancelled():
        task.exception()


# ============================================================================
# Gate
# ============================================================================

class GateHTTPError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class ClientDisconnected(Exception):
    """Writing to the downstream client failed: the problem is on the client side of the gate."""


_CHUNK_MARKERS = (
    ("tool_calls", re.compile(rb'"tool_calls"')),
    ("reasoning", re.compile(rb'"(?:reasoning|reasoning_content|thinking)"\s*:\s*"(?!")')),
    ("content", re.compile(rb'"content"\s*:\s*"(?!")')),
    ("done", re.compile(rb'\[DONE\]|"done"\s*:\s*true')),
)
_FINISH_REASON = re.compile(rb'"(?:finish_reason|done_reason|stop_reason)"\s*:\s*"([a-z_]+)"')


def json_response(status: int, obj) -> web.Response:
    return web.json_response(obj, status=status, dumps=lambda v: json.dumps(v, separators=(",", ":")),
                             headers={"Cache-Control": "no-store"})


class Gate:
    def __init__(self, settings: Settings):
        self.s = settings
        self.state = GateState(settings.default_state)
        self.backend = Backend(settings)
        self.session: Optional[ClientSession] = None
        self.inflight = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self.last_activity = time.monotonic()
        self._request_ids = itertools.count(1)
        self._idle_task: Optional[asyncio.Task] = None

    # -- lifecycle -----------------------------------------------------------

    async def startup(self) -> None:
        self.session = ClientSession(
            connector=TCPConnector(limit=100, limit_per_host=100, keepalive_timeout=30),
            timeout=ClientTimeout(total=None, connect=self.s.connect_timeout,
                                  sock_connect=self.s.connect_timeout, sock_read=None),
            auto_decompress=False,
        )
        await self.backend.startup()
        if self.s.idle_unload > 0:
            self._idle_task = asyncio.create_task(self._idle_loop())

    async def shutdown(self) -> None:
        self.state.close()
        if self._idle_task:
            self._idle_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._idle_task
        await self.backend.close()
        if self.session is not None:
            await self.session.close()
            self.session = None

    def apps(self) -> tuple[web.Application, web.Application]:
        data = web.Application(client_max_size=self.s.max_body)
        control = web.Application(client_max_size=1024 * 1024)
        for app in (control, data) if self.s.control_on_data else (control,):
            app.router.add_get("/gate/status", self.gate_status)
            app.router.add_post("/gate/pause", self.gate_pause)
            app.router.add_post("/gate/resume", self.gate_resume)
            app.router.add_post("/gate/unload", self.gate_unload)
            app.router.add_post("/gate/load", self.gate_load)
            app.router.add_post("/gate/resume-and-load", self.gate_resume_and_load)
        for app in (control, data):
            app.router.add_get("/healthz", self.healthz)
        data.router.add_route("*", "/{path:.*}", self.handle_data)
        return data, control

    # -- in-flight accounting ------------------------------------------------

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

    async def _idle_loop(self) -> None:
        period = max(1.0, min(5.0, self.s.idle_unload / 4))
        while True:
            await asyncio.sleep(period)
            if (self.backend.ready() and self.inflight == 0
                    and time.monotonic() - self.last_activity >= self.s.idle_unload):
                log.info("no inference for %.0fs ([gate] idle_unload): unloading %s",
                         time.monotonic() - self.last_activity, self.backend.model)
                await self.backend.stop("idle")

    # -- helpers -------------------------------------------------------------

    def lease_fields(self) -> dict:
        remaining = self.state.remaining()
        return {"holder": self.state.holder, "expires_in": None if remaining is None else round(remaining, 3)}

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
        if model == "default":
            return self.s.default_model
        if model not in self.s.models:
            raise GateHTTPError(400, f"unknown model {model!r}; known: {', '.join(self.s.models)}")
        return model

    def held_by_other(self, token: Optional[str]) -> bool:
        return self.state.paused and self.state.holder != token

    def held_response(self) -> web.Response:
        return json_response(409, {"error": "gate_held_by_other", "state": "paused", **self.lease_fields()})

    def backend_error(self, e: BackendError) -> web.Response:
        return json_response(e.status, {"error": e.code, "message": e.message, "state": self.state.state,
                                        "backend": self.backend.status()})

    async def load_response(self, name: Optional[str], previous: Optional[str] = None,
                            drain_timeout: Optional[float] = None) -> web.Response:
        target = name or self.s.default_model
        if self.backend.alive() and self.backend.model != target:
            stopped, _ = await self.drain_and_stop(drain_timeout or self.s.drain_timeout, False,
                                                   f"switching to {target}")
            if not stopped:
                return json_response(409, {"error": "busy", "inflight": self.inflight, "state": self.state.state,
                                           "message": "requests still running; retry, or unload with force=1"})
        try:
            loaded = await self.backend.ensure(target, explicit=True)
        except BackendError as e:
            return self.backend_error(e)
        body = {"state": self.state.state, "model": loaded, "backend": self.backend.status()}
        if previous is not None:
            body["previous"] = previous
        return json_response(200, body)

    # -- control endpoints ---------------------------------------------------

    async def healthz(self, request: web.Request) -> web.Response:
        return json_response(200, {"ok": True, "state": self.state.state, "phase": self.backend.phase})

    async def gate_status(self, request: web.Request) -> web.Response:
        lease = self.lease_fields() if self.state.paused else {}
        return json_response(200, {
            "api_version": API_VERSION,
            "state": self.state.state,
            **lease,
            "default_ttl": self.s.default_ttl,
            "inflight": self.inflight,
            "idle_for": round(time.monotonic() - self.last_activity, 1) if self.inflight == 0 else 0.0,
            "idle_unload": self.s.idle_unload or None,
            "backend": self.backend.status(),
            "models": [{"id": m.name, "default": m.name == self.s.default_model} for m in self.s.models.values()],
            "control_on_data": self.s.control_on_data,
            "upstream": self.backend.url,
            "gate": f"http://{self.s.listen}:{self.s.data_port}",
            "paused_blocks_model_loading": True,
            "http": {"server": "aiohttp", "persistent_connections": True, "handler_cancellation": True},
            "apis": {"openai_compatible": "/v1/*", "anthropic": "/v1/messages"},
        })

    async def gate_pause(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            ttl = self.parse_seconds(request, "ttl", self.s.default_ttl)
            unload = self.parse_flag(request, "unload")
            force = self.parse_flag(request, "force")
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
        except GateHTTPError as e:
            return json_response(e.status, {"error": e.message})

        previous, owned = self.state.pause(token, ttl)
        if not owned:
            log.info("pause by %r ignored: already paused by %r", token, self.state.holder)
        elif previous == "paused":
            log.debug("pause lease renewed: holder=%r ttl=%s", token, ttl)
        else:
            log.info("gate paused: holder=%r ttl=%s", token, ttl)

        body = {"state": "paused", "previous": previous, **self.lease_fields(), "owned": owned}
        if unload and owned:
            stopped, model = await self.drain_and_stop(drain, force, f"pause by {token!r}")
            if not stopped:
                log.info("pause by %r: %d request(s) still running after %.0fs; model kept", token,
                         self.inflight, drain)
                return json_response(409, {"error": "busy", "inflight": self.inflight, **body, "unloaded": False,
                                           **self.lease_fields()})
            body.update(self.lease_fields(), unloaded=True, model=model, state=self.state.state)
        return json_response(200, body)

    async def gate_resume(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            load = request.query.get("load")
            if load is not None:
                load = self.s.default_model if load in ("", "default") else load
                if load not in self.s.models:
                    raise GateHTTPError(400, f"unknown model {load!r}; known: {', '.join(self.s.models)}")
        except GateHTTPError as e:
            return json_response(e.status, {"error": e.message})

        if token is not None and self.held_by_other(token):
            log.info("resume by %r refused: pause held by %r", token, self.state.holder)
            return self.held_response()
        holder = self.state.holder
        previous = self.state.resume()
        if previous == "paused":
            log.info("gate resumed by %r (pause holder was %r)", token, holder)
        if load is not None:
            return await self.load_response(load, previous=previous)
        return json_response(200, {"state": "running", "previous": previous})

    async def gate_unload(self, request: web.Request) -> web.Response:
        try:
            force = self.parse_flag(request, "force")
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
        except GateHTTPError as e:
            return json_response(e.status, {"error": e.message})
        stopped, model = await self.drain_and_stop(drain, force, "unload")
        if not stopped:
            return json_response(409, {"error": "busy", "inflight": self.inflight, "unloaded": False,
                                       "state": self.state.state})
        return json_response(200, {"unloaded": model is not None, "model": model, "state": self.state.state,
                                   "unloaded_models": [model] if model else []})

    async def gate_load(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            model = await self.read_model(request, required=False)
            drain = self.parse_seconds(request, "drain_timeout", self.s.drain_timeout)
        except GateHTTPError as e:
            return json_response(e.status, {"error": e.message})
        if self.held_by_other(token):
            return self.held_response()
        return await self.load_response(model, drain_timeout=drain)

    async def gate_resume_and_load(self, request: web.Request) -> web.Response:
        try:
            token = self.parse_token(request)
            model = await self.read_model(request, required=True)
        except GateHTTPError as e:
            return json_response(e.status, {"error": e.message})
        if self.held_by_other(token):
            log.info("resume-and-load by %r refused: pause held by %r", token, self.state.holder)
            return self.held_response()
        holder = self.state.holder
        previous = self.state.resume()
        log.info("resume-and-load: model=%s (pause holder was %r)", model, holder)
        return await self.load_response(model, previous=previous)

    # -- data plane ----------------------------------------------------------

    def models_list(self) -> list[dict]:
        return [{
            "id": m.name, "object": "model", "created": 0, "owned_by": "openjail-llm",
            "meta": {"default": m.name == self.s.default_model, "loaded": self.backend.ready(m.name)},
        } for m in self.s.models.values()]

    async def handle_data(self, request: web.Request) -> web.StreamResponse:
        path, method = request.path, request.method
        if method == "GET" and path in ("/v1/models", "/models"):
            return json_response(200, {"object": "list", "data": self.models_list()})
        if method == "GET" and path.startswith("/v1/models/"):
            for m in self.models_list():
                if m["id"] == path[len("/v1/models/"):]:
                    return json_response(200, m)
            return json_response(404, {"error": {"message": "model not found", "type": "not_found_error"}})
        if (method, path) not in self.s.allowed:
            return json_response(404, {"error": "not_allowed", "path": path,
                                       "message": "this endpoint is not exposed by the openjail-llm gate"})
        if self.state.paused:
            return json_response(423, {"error": "llm_gate_paused",
                                       "message": "inference/model-loading requests are disabled",
                                       "state": self.state.state})
        try:
            body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return json_response(413, {"error": "Request body too large"})
        self._enter()
        try:
            try:
                await self.backend.ensure()
            except BackendError as e:
                return self.backend_error(e)
            return await self.proxy_request(request, body)
        finally:
            self._leave()

    async def proxy_request(self, request: web.Request, body: bytes) -> web.StreamResponse:
        if self.session is None:
            return json_response(503, {"error": "gate_not_ready"})
        upstream_url = self.backend.url + request.path_qs
        # Authorization is deliberately not forwarded: the gate is the boundary, llama-server has no keys.
        headers = {k: v for k, v in request.headers.items()
                   if k.lower() in ("content-type", "accept", "user-agent")}

        request_id = next(self._request_ids)
        tag = f"#{request_id} {request.method} {request.path}"
        started = time.monotonic()
        headers_at = first_chunk_at = last_chunk_at = None
        max_gap = 0.0
        bytes_out = 0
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
                    last_chunk_at = time.monotonic()
                    self.last_activity = last_chunk_at
                    if first_chunk_at is None:
                        first_chunk_at = last_chunk_at
                        log.info("%s first chunk forwarded after %.1fs (%d bytes)", tag, first_chunk_at - started,
                                 len(chunk))
                try:
                    await response.write_eof()
                except (ConnectionResetError, BrokenPipeError) as e:
                    raise ClientDisconnected(str(e)) from e
                log.info("%s done in %.1fs: status=%d bytes=%d longest gap=%.1fs", tag, time.monotonic() - started,
                         upstream.status, bytes_out, max_gap)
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
                                                                   "backend": self.backend.status()})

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
    data_app, control_app = gate.apps()
    runners = []
    try:
        for app, port, what in ((data_app, settings.data_port, "data"), (control_app, settings.control_port, "control")):
            runner = web.AppRunner(app, handler_cancellation=True, access_log=log,
                                   access_log_class=AccessLogger)
            await runner.setup()
            await web.TCPSite(runner, settings.listen, port).start()
            runners.append(runner)
            log.info("%s listener: http://%s:%d", what, settings.listen, port)
        log.info("models: %s (default %s); state: %s; control on data port: %s; idle unload: %s",
                 ", ".join(settings.models), settings.default_model, gate.state.state, settings.control_on_data,
                 f"{settings.idle_unload:g}s" if settings.idle_unload else "off")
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
    if "--check" in sys.argv[1:]:
        for m in settings.models.values():
            print(f"{m.name}{' (default)' if m.name == settings.default_model else ''}: "
                  f"{' '.join(settings.command_for(m))}")
        return
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
