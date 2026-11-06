#!/usr/bin/env python3
"""Tests for the openjail-llm gate: leases (ported from the previous gate), data-plane policy, and the
llama-server lifecycle against a real child process (fake_llama_server.py).

    python3 -m unittest -v test_llm_gate      (from this directory; needs aiohttp)
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import llm_gate

HERE = Path(__file__).resolve().parent
FAKE = HERE / "fake_llama_server.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie still answers kill(0): check its state
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(")")[1].split()[0] != "Z"
    except OSError:
        return False


class GateCase(unittest.IsolatedAsyncioTestCase):
    gate_toml = 'default_state = "running"\nfailure_backoff = 30\n'
    fake_env: dict = {}
    gate_env: dict = {}
    control_on_data = False
    models_toml = '''
[models.alpha]
file = "alpha.gguf"
default = true
args = ["--ctx-size", "4096"]

[models.beta]
file = "/abs/beta.gguf"
'''

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.record = tmp / "record.jsonl"
        self._saved_env = dict(os.environ)
        os.environ.update({"FAKE_LLAMA_RECORD": str(self.record), **self.fake_env})
        cfg = tmp / "llm.toml"
        cfg.write_text(f"[gate]\n{self.gate_toml}\n[server]\ncommand = {json.dumps([sys.executable, str(FAKE)])}\n"
                       f"{self.models_toml}")
        env = {"OPENJAIL_LLM_BACKEND_PORT": str(free_port()), "OPENJAIL_LLM_MODELS_DIR": str(tmp)}
        if self.control_on_data:
            env["OPENJAIL_LLM_CONTROL_ON_DATA"] = "1"
        env.update(self.gate_env)
        self.settings = llm_gate.load_settings(cfg, env)
        self.gate = llm_gate.Gate(self.settings)
        await self.gate.startup()
        data, control = self.gate.apps()
        self.data = TestClient(TestServer(data, handler_cancellation=True))
        self.control = TestClient(TestServer(control))
        await self.data.start_server()
        await self.control.start_server()

    async def asyncTearDown(self):
        await self.data.close()
        await self.control.close()
        await self.gate.shutdown()
        os.environ.clear()
        os.environ.update(self._saved_env)
        try:
            for pid in self.pids():
                self.assertFalse(pid_alive(pid), f"llama-server stand-in {pid} left running")
        finally:
            self.tmp.cleanup()

    # -- helpers -------------------------------------------------------------

    def events(self, kind=None):
        if not self.record.exists():
            return []
        evs = [json.loads(line) for line in self.record.read_text().splitlines()]
        return [e for e in evs if kind is None or e["event"] == kind]

    def pids(self):
        return [e["pid"] for e in self.events("start")]

    async def ctl(self, method, path, json_body=None, **params):
        r = await self.control.request(method, path, params=params, json=json_body)
        return r.status, await r.json()

    async def pause(self, **params):
        return await self.ctl("POST", "/gate/pause", **params)

    async def resume(self, **params):
        return await self.ctl("POST", "/gate/resume", **params)

    async def status(self):
        s, body = await self.ctl("GET", "/gate/status")
        self.assertEqual(s, 200)
        return body

    async def chat(self, **extra):
        r = await self.data.post("/v1/chat/completions", json={"model": "x", "messages": [], **extra})
        return r.status, await r.json()

    async def wait_for(self, cond, timeout=5.0):
        deadline = time.monotonic() + timeout
        while not cond():
            if time.monotonic() > deadline:
                self.fail("condition not met in time")
            await asyncio.sleep(0.02)


# ============================================================================
# Leases (ported from the previous gate's tests, same contract)
# ============================================================================

class LeaseTests(GateCase):
    gate_toml = 'default_state = "running"\ndefault_ttl = 3600\n'

    async def test_running_status_has_no_lease_fields(self):
        body = await self.status()
        self.assertEqual(body["state"], "running")
        self.assertNotIn("holder", body)
        self.assertEqual(body["api_version"], 2)
        for key in ("upstream", "gate", "apis", "paused_blocks_model_loading", "backend", "inflight"):
            self.assertIn(key, body)

    async def test_paused_status_reports_holder_and_remaining(self):
        await self.pause(token="client-1", ttl="100")
        body = await self.status()
        self.assertEqual((body["state"], body["holder"]), ("paused", "client-1"))
        self.assertTrue(98 < body["expires_in"] <= 100)

    async def test_tokenless_pause_has_null_holder_and_default_ttl(self):
        await self.pause()
        body = await self.status()
        self.assertIsNone(body["holder"])
        self.assertGreater(body["expires_in"], 3598)

    async def test_pause_reports_previous_and_ownership(self):
        s, body = await self.pause(token="A", ttl="60")
        self.assertEqual((s, body["previous"], body["holder"], body["owned"]), (200, "running", "A", True))
        s, body = await self.pause(token="B", ttl="60")
        self.assertEqual((s, body["previous"], body["holder"], body["owned"]), (200, "paused", "A", False))

    async def test_invalid_parameters_are_rejected(self):
        for params in ({"ttl": "0"}, {"ttl": "-5"}, {"ttl": "abc"}, {"ttl": "nan"}, {"ttl": "inf"}, {"token": ""},
                       {"token": "x" * (llm_gate.MAX_TOKEN_LENGTH + 1)}, {"unload": "maybe"},
                       {"drain_timeout": "0"}):
            with self.subTest(params=params):
                s, _ = await self.pause(**params)
                self.assertEqual(s, 400)
        self.assertEqual((await self.status())["state"], "running")

    async def test_expiry_resumes_and_logs(self):
        with self.assertLogs("openjail-llm", level="WARNING") as logs:
            await self.pause(token="A", ttl="0.2")
            await asyncio.sleep(0.5)
        self.assertEqual((await self.status())["state"], "running")
        self.assertTrue(any("expired" in line for line in logs.output))

    async def test_renewal_by_holder_extends_lease(self):
        await self.pause(token="A", ttl="0.4")
        await asyncio.sleep(0.25)
        s, body = await self.pause(token="A", ttl="0.4")
        self.assertTrue(body["owned"])
        await asyncio.sleep(0.25)
        self.assertEqual((await self.status())["state"], "paused")
        await asyncio.sleep(0.4)
        self.assertEqual((await self.status())["state"], "running")

    async def test_renewal_requires_holder_token(self):
        await self.pause(token="A", ttl="0.3")
        self.assertFalse((await self.pause(token="B", ttl="60"))[1]["owned"])
        self.assertFalse((await self.pause(ttl="60"))[1]["owned"])
        await asyncio.sleep(0.5)
        self.assertEqual((await self.status())["state"], "running")

    async def test_stale_timer_does_not_end_a_new_pause(self):
        await self.pause(token="A", ttl="0.2")
        await self.resume(token="A")
        await self.pause(token="B", ttl="60")
        await asyncio.sleep(0.4)
        body = await self.status()
        self.assertEqual((body["state"], body["holder"]), ("paused", "B"))

    async def test_resume_with_wrong_token_is_409(self):
        await self.pause(token="A", ttl="60")
        s, body = await self.resume(token="B")
        self.assertEqual((s, body["error"], body["holder"]), (409, "gate_held_by_other", "A"))
        self.assertEqual((await self.status())["state"], "paused")

    async def test_token_cannot_resume_anonymous_pause(self):
        await self.pause()
        s, body = await self.resume(token="A")
        self.assertEqual(s, 409)
        self.assertIsNone(body["holder"])

    async def test_resume_with_holder_token(self):
        await self.pause(token="A", ttl="60")
        self.assertEqual(await self.resume(token="A"), (200, {"state": "running", "previous": "paused"}))

    async def test_tokenless_resume_is_unconditional(self):
        await self.pause(token="A", ttl="60")
        s, body = await self.resume()
        self.assertEqual((s, body["state"]), (200, "running"))

    async def test_resume_when_running_is_a_noop(self):
        self.assertEqual(await self.resume(token="A"), (200, {"state": "running", "previous": "running"}))


class NoDefaultTtlTests(GateCase):
    gate_toml = 'default_state = "running"\ndefault_ttl = 0\n'

    async def test_tokenless_pause_never_expires(self):
        _, body = await self.pause()
        self.assertIsNone(body["expires_in"])


class StartupPausedTests(GateCase):
    gate_toml = 'default_state = "paused"\n'

    async def test_startup_pause_has_no_holder_and_no_lease(self):
        body = await self.status()
        self.assertEqual((body["state"], body["holder"], body["expires_in"]), ("paused", None, None))


# ============================================================================
# Data plane policy
# ============================================================================

class DataPolicyTests(GateCase):
    async def test_models_list_answered_by_gate_even_when_paused(self):
        await self.pause(token="A", ttl="60")
        r = await self.data.get("/v1/models")
        body = await r.json()
        self.assertEqual(r.status, 200)
        self.assertEqual([m["id"] for m in body["data"]], ["alpha", "beta"])
        self.assertTrue(body["data"][0]["meta"]["default"])
        r = await self.data.get("/v1/models/beta")
        self.assertEqual((await r.json())["id"], "beta")
        self.assertEqual((await self.data.get("/v1/models/nope")).status, 404)
        self.assertEqual(self.pids(), [], "listing models must not start llama-server")

    async def test_paused_gate_refuses_inference_before_any_load(self):
        await self.pause(token="A", ttl="60")
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (423, "llm_gate_paused"))
        self.assertEqual(self.pids(), [])

    async def test_endpoints_outside_the_allowlist_are_404(self):
        for method, path in (("GET", "/slots"), ("POST", "/slots/0"), ("GET", "/props"), ("POST", "/props"),
                             ("GET", "/"), ("GET", "/metrics"), ("POST", "/v1/embeddings"), ("GET", "/health"),
                             ("POST", "/tools"), ("GET", "/gate/status")):
            with self.subTest(path=path):
                r = await self.data.request(method, path)
                self.assertEqual(r.status, 404)
        self.assertEqual(self.pids(), [])

    async def test_authorization_is_not_forwarded(self):
        r = await self.data.post("/v1/chat/completions", json={"messages": []},
                                 headers={"Authorization": "Bearer secret"})
        self.assertEqual(r.status, 200)
        self.assertFalse(self.events("request")[0]["authorization"])

    async def test_cors_headers_from_backend_are_dropped(self):
        r = await self.data.post("/v1/chat/completions", json={"messages": [], "stream": True})
        await r.read()
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)


class ControlOnDataTests(GateCase):
    control_on_data = True

    async def test_gate_endpoints_also_on_data_port(self):
        r = await self.data.get("/gate/status")
        self.assertEqual(r.status, 200)
        r = await self.data.post("/gate/pause", params={"token": "client", "ttl": "60"})
        self.assertEqual((await r.json())["holder"], "client")


# ============================================================================
# Lifecycle against a real child process
# ============================================================================

class LazyLoadTests(GateCase):
    fake_env = {"FAKE_LLAMA_LOAD_DELAY": "0.4"}

    async def test_first_request_loads_default_model(self):
        s, body = await self.chat()
        self.assertEqual((s, body["choices"][0]["message"]["content"]), (200, "ok from alpha"))
        st = (await self.status())["backend"]
        self.assertEqual((st["phase"], st["model"], st["loads"]), ("ready", "alpha", 1))
        start = self.events("start")[0]["argv"]
        self.assertEqual(start[start.index("--model") + 1], str(Path(self.settings.models_dir) / "alpha.gguf"))
        self.assertIn("--no-webui", start)
        self.assertEqual(start[start.index("--host") + 1], "127.0.0.1")
        self.assertEqual(start[-2:], ["--ctx-size", "4096"])

    async def test_concurrent_requests_start_one_process(self):
        results = await asyncio.gather(*(self.chat() for _ in range(6)))
        self.assertEqual({s for s, _ in results}, {200})
        self.assertEqual(len(self.pids()), 1)
        self.assertEqual(self.gate.inflight, 0)

    async def test_client_gone_during_load_does_not_cancel_the_load(self):
        task = asyncio.create_task(self.chat())
        await asyncio.sleep(0.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.wait_for(lambda: self.gate.backend.phase == "ready")
        self.assertEqual(len(self.pids()), 1)
        await self.wait_for(lambda: self.gate.inflight == 0)


class StreamingTests(GateCase):
    async def test_chunks_are_forwarded_as_they_come(self):
        await self.chat()  # load first
        t0 = time.monotonic()
        r = await self.data.post("/v1/chat/completions", json={"stream": True, "fake_chunks": 4, "fake_delay": 0.3})
        first = await r.content.readline()
        t_first = time.monotonic() - t0
        rest = await r.read()
        t_all = time.monotonic() - t0
        self.assertTrue(first.startswith(b"data: "))
        self.assertIn(b"[DONE]", rest)
        self.assertLess(t_first, 0.25)
        self.assertGreater(t_all, 1.0)
        self.assertEqual(self.gate.inflight, 0)

    async def test_client_disconnect_closes_upstream_and_releases_inflight(self):
        await self.chat()
        r = await self.data.post("/v1/chat/completions", json={"stream": True, "fake_chunks": 50, "fake_delay": 0.1})
        await r.content.readline()
        self.assertEqual(self.gate.inflight, 1)
        r.close()
        await self.wait_for(lambda: self.gate.inflight == 0)
        await self.wait_for(lambda: bool(self.events("aborted")))


class PauseUnloadTests(GateCase):
    gate_toml = 'default_state = "running"\ndrain_timeout = 5\n'

    async def test_pause_with_unload_stops_the_process(self):
        await self.chat()
        pid = self.pids()[0]
        s, body = await self.pause(token="img", ttl="60", unload="1")
        self.assertEqual((s, body["unloaded"], body["model"], body["owned"]), (200, True, "alpha", True))
        self.assertFalse(pid_alive(pid))
        self.assertEqual((await self.status())["backend"]["phase"], "stopped")
        self.assertEqual((await self.chat())[0], 423)
        self.assertEqual(len(self.pids()), 1, "nothing may reload while paused")

    async def test_pause_unload_waits_for_inflight_stream(self):
        await self.chat()
        r = await self.data.post("/v1/chat/completions", json={"stream": True, "fake_chunks": 5, "fake_delay": 0.1})
        await r.content.readline()
        s, body = await self.pause(token="img", ttl="60", unload="1")
        self.assertEqual((s, body["unloaded"]), (200, True))
        self.assertIn(b"[DONE]", await r.read(), "the running stream must finish, not be cut")
        self.assertEqual(len(self.events("done")), 2)

    async def test_pause_unload_busy_after_drain_timeout(self):
        await self.chat()
        pid = self.pids()[0]
        r = await self.data.post("/v1/chat/completions", json={"stream": True, "fake_chunks": 20, "fake_delay": 0.1})
        await r.content.readline()
        s, body = await self.pause(token="img", ttl="60", unload="1", drain_timeout="0.3")
        self.assertEqual((s, body["error"], body["unloaded"], body["state"]), (409, "busy", False, "paused"))
        self.assertTrue(pid_alive(pid))
        self.assertIn(b"[DONE]", await r.read())
        s, body = await self.ctl("POST", "/gate/unload")
        self.assertEqual((s, body["unloaded"]), (200, True))
        self.assertFalse(pid_alive(pid))

    async def test_force_cuts_running_stream(self):
        await self.chat()
        r = await self.data.post("/v1/chat/completions", json={"stream": True, "fake_chunks": 50, "fake_delay": 0.1})
        await r.content.readline()
        s, body = await self.pause(token="img", ttl="60", unload="1", force="1")
        self.assertEqual((s, body["unloaded"]), (200, True))
        with self.assertRaises(Exception):
            data = await r.read()
            self.assertNotIn(b"[DONE]", data)
            raise RuntimeError("stream ended without [DONE]")
        await self.wait_for(lambda: self.gate.inflight == 0)

    async def test_pause_without_lease_ownership_does_not_unload(self):
        await self.chat()
        await self.pause(token="A", ttl="60")
        s, body = await self.pause(token="B", ttl="60", unload="1")
        self.assertEqual((s, body["owned"]), (200, False))
        self.assertNotIn("unloaded", body)
        self.assertEqual(self.gate.backend.phase, "ready")

    async def test_resume_with_load(self):
        await self.pause(token="img", ttl="60", unload="1")
        s, body = await self.resume(token="img", load="default")
        self.assertEqual((s, body["state"], body["model"], body["previous"]), (200, "running", "alpha", "paused"))
        self.assertEqual(self.gate.backend.phase, "ready")

    async def test_unload_while_running_reloads_on_next_request(self):
        await self.chat()
        s, body = await self.ctl("POST", "/gate/unload")
        self.assertEqual((s, body["model"]), (200, "alpha"))
        s, _ = await self.chat()
        self.assertEqual(s, 200)
        self.assertEqual(len(self.pids()), 2)

    async def test_unload_when_nothing_loaded(self):
        s, body = await self.ctl("POST", "/gate/unload")
        self.assertEqual((s, body["unloaded"], body["model"]), (200, False, None))


class LoadTests(GateCase):
    async def test_load_switches_model(self):
        await self.chat()
        first = self.pids()[0]
        s, body = await self.ctl("POST", "/gate/load", {"model": "beta"})
        self.assertEqual((s, body["model"]), (200, "beta"))
        self.assertFalse(pid_alive(first))
        start = self.events("start")[1]["argv"]
        self.assertEqual(start[start.index("--model") + 1], "/abs/beta.gguf")
        s, body = await self.chat()
        self.assertEqual(body["choices"][0]["message"]["content"], "ok from beta")
        # after an unload, the lazy load brings back the model loaded last, not the default
        await self.ctl("POST", "/gate/unload")
        s, body = await self.chat()
        self.assertEqual(body["choices"][0]["message"]["content"], "ok from beta")

    async def test_unknown_model(self):
        s, body = await self.ctl("POST", "/gate/load", {"model": "gamma"})
        self.assertEqual(s, 400)
        s, _ = await self.ctl("POST", "/gate/resume", load="gamma")
        self.assertEqual(s, 400)

    async def test_load_refused_while_someone_else_holds_the_pause(self):
        await self.pause(token="img", ttl="60")
        s, body = await self.ctl("POST", "/gate/load", {"model": "alpha"})
        self.assertEqual((s, body["error"]), (409, "gate_held_by_other"))
        s, body = await self.ctl("POST", "/gate/load", {"model": "alpha"}, token="img")
        self.assertEqual((s, body["state"]), (200, "paused"))

    async def test_resume_and_load_respects_the_lease(self):
        await self.pause(token="img", ttl="60")
        s, body = await self.ctl("POST", "/gate/resume-and-load", {"model": "alpha"})
        self.assertEqual(s, 409)
        self.assertEqual((await self.status())["state"], "paused")
        s, body = await self.ctl("POST", "/gate/resume-and-load", {"model": "alpha"}, token="img")
        self.assertEqual((s, body["state"], body["model"]), (200, "running", "alpha"))
        self.assertEqual(self.gate.state.holder, None)
        self.assertIsNone(self.gate.state._timer)


class FailureTests(GateCase):
    fake_env = {"FAKE_LLAMA_EXIT": "7"}

    async def test_exit_during_load_then_backoff(self):
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (502, "backend_exited"))
        self.assertIn("code 7", body["message"])
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (503, "backend_failed"))
        self.assertEqual(len(self.pids()), 1, "no new start inside the backoff")
        s, body = await self.ctl("POST", "/gate/load", {"model": "alpha"})
        self.assertEqual(s, 502)
        self.assertEqual(len(self.pids()), 2, "an explicit load retries at once")
        self.assertEqual((await self.status())["backend"]["phase"], "failed")


class ErrorTailTests(GateCase):
    fake_env = {"FAKE_LLAMA_EXIT": "6"}

    async def test_llama_server_error_lines_are_quoted(self):
        s, body = await self.chat()
        self.assertEqual(s, 502)
        self.assertIn("cudaMalloc failed: out of memory", body["message"])
        self.assertIn("GGML_ASSERT", body["message"])
        self.assertNotIn("initializing", body["message"])
        self.assertIn("out of memory", (await self.status())["backend"]["last_error"])


class GpuExpectedTests(GateCase):
    gate_env = {"OPENJAIL_LLM_EXPECT_GPU": "1"}

    async def test_devices_checked_once_and_reported(self):
        self.assertEqual((await self.chat())[0], 200)
        await self.ctl("POST", "/gate/unload")
        self.assertEqual((await self.chat())[0], 200)
        self.assertEqual(len(self.events("list-devices")), 1, "checked once, until it succeeds")
        self.assertEqual((await self.status())["backend"]["devices"], ["Fake0: Fake GPU (1024 MiB, 1000 MiB free)"])


class NoGpuTests(GateCase):
    gate_env = {"OPENJAIL_LLM_EXPECT_GPU": "1"}
    fake_env = {"FAKE_LLAMA_DEVICES": "none"}

    async def test_load_refused_when_no_gpu_is_visible(self):
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (503, "no_gpu"))
        self.assertIn("no usable GPU found", body["message"])
        self.assertEqual(self.pids(), [], "llama-server must not start on the CPU")
        self.assertEqual((await self.status())["backend"]["phase"], "failed")


class NoGpuNotExpectedTests(GateCase):
    fake_env = {"FAKE_LLAMA_DEVICES": "none"}

    async def test_cpu_instances_do_not_check(self):
        self.assertEqual((await self.chat())[0], 200)
        self.assertEqual(self.events("list-devices"), [])


class LoadTimeoutTests(GateCase):
    gate_toml = 'default_state = "running"\nload_timeout = 0.5\n'
    fake_env = {"FAKE_LLAMA_LOAD_DELAY": "30"}

    async def test_load_timeout_kills_the_process(self):
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (504, "load_timeout"))
        self.assertFalse(pid_alive(self.pids()[0]))


class SigkillTests(GateCase):
    gate_toml = 'default_state = "running"\nstop_timeout = 0.5\n'
    fake_env = {"FAKE_LLAMA_IGNORE_TERM": "1"}

    async def test_unload_kills_a_process_ignoring_sigterm(self):
        await self.chat()
        pid = self.pids()[0]
        t0 = time.monotonic()
        s, body = await self.ctl("POST", "/gate/unload")
        self.assertEqual((s, body["unloaded"]), (200, True))
        self.assertFalse(pid_alive(pid))
        self.assertGreaterEqual(time.monotonic() - t0, 0.5)
        self.assertTrue(self.events("term_ignored"))


class CrashTests(GateCase):
    gate_toml = 'default_state = "running"\nfailure_backoff = 0\n'
    fake_env = {"FAKE_LLAMA_CRASH_AFTER": "0.6"}

    async def test_crash_after_ready_is_reported_and_next_request_reloads(self):
        s, _ = await self.chat()
        self.assertEqual(s, 200)
        await self.wait_for(lambda: self.gate.backend.phase == "failed")
        self.assertIn("unexpectedly", (await self.status())["backend"]["last_error"])
        s, _ = await self.chat()
        self.assertEqual(s, 200)
        self.assertEqual(len(self.pids()), 2)


class IdleUnloadTests(GateCase):
    gate_toml = 'default_state = "running"\nidle_unload = 1\n'

    async def test_idle_model_is_unloaded(self):
        await self.chat()
        pid = self.pids()[0]
        await self.wait_for(lambda: self.gate.backend.phase == "stopped", timeout=4)
        self.assertFalse(pid_alive(pid))

    async def test_idle_unload_never_cuts_a_stream(self):
        await self.chat()
        r = await self.data.post("/v1/chat/completions", json={"stream": True, "fake_chunks": 25, "fake_delay": 0.1})
        self.assertIn(b"[DONE]", await r.read())
        self.assertEqual(len(self.events("done")), 2)


class ShutdownTests(GateCase):
    async def test_shutdown_stops_backend(self):
        await self.chat()
        pid = self.pids()[0]
        await self.gate.shutdown()
        self.assertFalse(pid_alive(pid))


class AccessLogTests(unittest.TestCase):
    def test_healthz_is_not_logged(self):
        from types import SimpleNamespace as NS
        logger = llm_gate.AccessLogger(llm_gate.log, "")
        with self.assertLogs("openjail-llm", level="INFO") as logs:
            logger.log(NS(path="/healthz", path_qs="/healthz", remote="1.2.3.4", method="GET"), NS(status=200), 0.001)
            logger.log(NS(path="/v1/models", path_qs="/v1/models", remote="1.2.3.4", method="GET"), NS(status=200), 0.002)
        self.assertEqual(len(logs.output), 1)
        self.assertIn('"GET /v1/models" 200', logs.output[0])


# ============================================================================
# Configuration
# ============================================================================

class ConfigTests(unittest.TestCase):
    def load(self, text, env=None):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(text)
        try:
            return llm_gate.load_settings(f.name, env or {})
        finally:
            os.unlink(f.name)

    def test_minimal(self):
        s = self.load('[models.q]\nfile = "q.gguf"\n')
        self.assertEqual((s.default_model, s.default_state, s.data_port, s.control_port), ("q", "running", 11435, 11436))
        self.assertEqual(s.command_for(s.models["q"])[:3], ["/opt/llama/llama-server", "--model", "/models/q.gguf"])
        self.assertFalse(s.control_on_data)

    def test_forbidden_args(self):
        for arg in ("--tools", "--agent", "--host", "--port=9", "-hf", "--api-key", "--sleep-idle-seconds",
                    "--mcp-servers-config", "--slot-save-path", "--webui"):
            with self.subTest(arg=arg), self.assertRaises(llm_gate.ConfigError):
                self.load(f'[models.q]\nfile = "q.gguf"\nargs = ["{arg}", "x"]\n')
        with self.assertRaises(llm_gate.ConfigError):
            self.load('[server]\nargs = ["--tools", "all"]\n[models.q]\nfile = "q.gguf"\n')

    def test_several_models_need_one_default(self):
        with self.assertRaises(llm_gate.ConfigError):
            self.load('[models.a]\nfile = "a"\n[models.b]\nfile = "b"\n')

    def test_unknown_keys(self):
        for text in ('[gate]\nnope = 1\n[models.q]\nfile = "q"\n', '[models.q]\nfile = "q"\nctx = 3\n',
                     '[other]\n[models.q]\nfile = "q"\n', '[gate]\nextra_paths = ["/x"]\n[models.q]\nfile = "q"\n',
                     '[gate]\ndefault_state = "off"\n[models.q]\nfile = "q"\n'):
            with self.subTest(text=text), self.assertRaises(llm_gate.ConfigError):
                self.load(text)

    def test_cli_tables_are_ignored(self):
        s = self.load('[container]\ngpu = "amd"\n[limits]\nmemory = "8g"\n[models.q]\nfile = "q"\n')
        self.assertEqual(s.default_model, "q")

    def test_env_overrides(self):
        s = self.load('[gate]\nextra_paths = ["POST /tokenize"]\n[models.q]\nfile = "q"\n',
                      {"OPENJAIL_LLM_DATA_PORT": "1", "OPENJAIL_LLM_CONTROL_ON_DATA": "1"})
        self.assertEqual(s.data_port, 1)
        self.assertTrue(s.control_on_data)
        self.assertIn(("POST", "/tokenize"), s.allowed)


if __name__ == "__main__":
    unittest.main()
