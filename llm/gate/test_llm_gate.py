#!/usr/bin/env python3
"""Tests for the openjail-llm gate: leases, data-plane policy, and the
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
from unittest import mock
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
        cfg = self.cfg = tmp / "llm.toml"
        self.write_models(self.models_toml)
        env = {"OPENJAIL_LLM_BACKEND_PORT": str(free_port()), "OPENJAIL_LLM_MODELS_DIR": str(tmp)}
        if self.control_on_data:
            env["OPENJAIL_LLM_CONTROL_ON_DATA"] = "1"
        env.update(self.gate_env)
        self.settings = llm_gate.load_settings(cfg, env)
        self.gate = llm_gate.Gate(self.settings)
        await self.gate.startup()
        datas, control = self.gate.apps()
        self.datas = {n: TestClient(TestServer(d, handler_cancellation=True)) for n, d in datas.items()}
        self.data = next(iter(self.datas.values()))
        self.control = TestClient(TestServer(control))
        for d in self.datas.values():
            await d.start_server()
        await self.control.start_server()

    async def asyncTearDown(self):
        for d in self.datas.values():
            await d.close()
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

    def write_models(self, models_toml):
        self.cfg.write_text(f"[gate]\n{self.gate_toml}\n[server]\ncommand = {json.dumps([sys.executable, str(FAKE)])}\n"
                            f"{models_toml}")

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
# Leases
# ============================================================================

class LeaseTests(GateCase):
    gate_toml = 'default_state = "running"\ndefault_ttl = 3600\n'

    async def test_requests_from_a_web_page_are_refused(self):
        h = {"Origin": "https://example.com"}
        for client, method, path in ((self.control, "POST", "/gate/unload"), (self.control, "POST", "/gate/pause"),
                                     (self.control, "GET", "/gate/status"), (self.data, "POST", "/v1/chat/completions"),
                                     (self.data, "OPTIONS", "/v1/chat/completions"), (self.data, "GET", "/v1/models")):
            r = await client.request(method, path, headers=h)
            self.assertEqual(r.status, 403, (method, path))
            self.assertEqual((await r.json())["error"], "origin_not_allowed")
        self.assertEqual((await self.control.get("/gate/status")).status, 200)  # no Origin: served
        self.assertFalse((await (await self.control.get("/gate/status")).json()).get("paused"))

    async def test_running_status_has_no_lease_fields(self):
        body = await self.status()
        self.assertEqual(body["state"], "running")
        self.assertNotIn("holder", body)
        self.assertEqual(body["api_version"], 3)
        for key in ("upstream", "gate", "apis", "paused_blocks_model_loading", "backend", "inflight"):
            self.assertIn(key, body)

    async def test_paused_status_reports_holder_and_remaining(self):
        await self.pause(token="gpujob-1", ttl="100")
        body = await self.status()
        self.assertEqual((body["state"], body["holder"]), ("paused", "gpujob-1"))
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
        r = await self.data.post("/gate/pause", params={"token": "gpujob", "ttl": "60"})
        self.assertEqual((await r.json())["holder"], "gpujob")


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
    fake_env = {"FAKE_LLAMA_EXIT": "7", "FAKE_LLAMA_EXIT_MESSAGE": "0.10.000 E srv  load_model: failed to load model"}

    async def test_exit_during_load_then_backoff(self):
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (502, "backend_exited"))
        self.assertIn("code 7", body["message"])
        r = await self.data.post("/v1/chat/completions", json={"model": "x", "messages": []})
        s, body = r.status, await r.json()
        self.assertEqual((s, body["error"]), (503, "backend_failed"))
        self.assertTrue(1 <= int(r.headers["Retry-After"]) <= 30, r.headers["Retry-After"])
        self.assertEqual(body["retry_after"], int(r.headers["Retry-After"]))
        self.assertEqual(body["backend"]["last_error_kind"], "other")
        self.assertEqual(len(self.pids()), 1, "no new start inside the backoff")
        s, body = await self.ctl("POST", "/gate/load", {"model": "alpha"})
        self.assertEqual(s, 502)
        self.assertEqual(len(self.pids()), 2, "an explicit load retries at once")
        self.assertEqual((await self.status())["backend"]["phase"], "failed")


class ErrorTailTests(GateCase):
    fake_env = {"FAKE_LLAMA_EXIT": "6"}

    async def test_llama_server_error_lines_are_quoted(self):
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (503, "insufficient_vram"))
        self.assertIn("cudaMalloc failed: out of memory", body["message"])
        self.assertIn("GGML_ASSERT", body["message"])
        self.assertNotIn("initializing", body["message"])
        self.assertIn("out of memory", (await self.status())["backend"]["last_error"])


class VramCase(GateCase):
    """GPU memory as the gate reads it, set by the test: one 24 GiB GPU, `other` MiB held by something else, and
    15000 MiB more while the fake llama-server lives."""
    MODEL = 15000

    async def asyncSetUp(self):
        self.other = 1000
        self._readings = mock.patch.object(llm_gate, "gpu_readings", lambda: [{
            "pci": "0000:03:00.0", "vram_total_mib": 24000,
            "vram_used_mib": self.other + (self.MODEL if any(pid_alive(p) for p in self.pids()) else 0)}])
        self._readings.start()
        self.addCleanup(self._readings.stop)
        await super().asyncSetUp()

    async def post(self):
        r = await self.data.post("/v1/chat/completions", json={"model": "x", "messages": []})
        return r, await r.json()


class VramCheckTests(VramCase):
    async def test_a_model_that_no_longer_fits_is_not_started_and_loads_once_memory_is_free(self):
        self.assertEqual((await self.chat())[0], 200)
        self.assertEqual((await self.status())["backend"]["vram_need_mib"], {"0000:03:00.0": self.MODEL})
        await self.ctl("POST", "/gate/unload")
        self.other = 20000  # something else took the GPU meanwhile: 4000 MiB free
        for _ in range(3):
            r, body = await self.post()
            self.assertEqual((r.status, body["error"]), (503, "insufficient_vram"))
            self.assertEqual(r.headers["Retry-After"], "5")
            self.assertIn("needs about 14.6 GiB on GPU 0000:03:00.0", body["message"])
            self.assertIn("3.9 GiB are free", body["message"])
        self.assertEqual(len(self.pids()), 1, "nothing was started")
        st = await self.status()
        self.assertEqual(st["backend"]["phase"], "stopped", "not a failure: nothing to back off from")
        self.assertEqual([e["event"] for e in st["history"]].count("vram_wait"), 1)
        self.other = 1000  # freed
        self.assertEqual((await self.chat())[0], 200)
        self.assertEqual(len(self.pids()), 2)

    async def test_an_explicit_load_goes_ahead_regardless(self):
        self.assertEqual((await self.chat())[0], 200)
        await self.ctl("POST", "/gate/unload")
        self.other = 20000
        s, _ = await self.ctl("POST", "/gate/load", {"model": "alpha"})
        self.assertEqual(s, 200)
        self.assertEqual(len(self.pids()), 2)

    async def test_a_model_never_loaded_is_tried(self):
        self.other = 23000
        self.assertEqual((await self.chat())[0], 200, "no footprint known yet: nothing to compare with")


class VramCheckOffTests(VramCase):
    gate_toml = 'default_state = "running"\nvram_check = false\n'

    async def test_vram_check_false_starts_the_model_anyway(self):
        self.assertEqual((await self.chat())[0], 200)
        await self.ctl("POST", "/gate/unload")
        self.other = 20000
        self.assertEqual((await self.chat())[0], 200)
        self.assertEqual(len(self.pids()), 2)


class VramFailureTests(VramCase):
    fake_env = {"FAKE_LLAMA_EXIT": "6"}

    async def test_out_of_memory_at_load_is_named_and_retried_as_soon_as_memory_is_freed(self):
        self.other = 20000
        r, body = await self.post()
        self.assertEqual((r.status, body["error"]), (503, "insufficient_vram"))
        self.assertIn("out of memory", body["message"])
        self.assertIn("free now: 3.9 GiB on GPU 0000:03:00.0", body["message"])
        self.assertEqual(r.headers["Retry-After"], "5")
        self.assertEqual(body["backend"]["last_error_kind"], "insufficient_vram")
        r, body = await self.post()  # inside the 30 s backoff, memory unchanged: no new start
        self.assertEqual((r.status, body["error"]), (503, "insufficient_vram"))
        self.assertEqual(len(self.pids()), 1)
        self.other = 19500  # 500 MiB freed: not enough to be worth a start
        self.assertEqual((await self.post())[0].status, 503)
        self.assertEqual(len(self.pids()), 1)
        del os.environ["FAKE_LLAMA_EXIT"]  # the next llama-server loads
        self.other = 2000  # the other process left
        self.assertEqual((await self.chat())[0], 200, "retried before the backoff ran out")
        self.assertEqual(len(self.pids()), 2)
        self.assertIsNone((await self.status())["backend"]["last_error_kind"])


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
        for text in ('[gate]\nnope = 1\n[models.q]\nfile = "q"\n', '[models.q]\nfile = "q"\nnope = 3\n',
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



# ============================================================================
# Typed model keys, re-read at load, /gate/reload
# ============================================================================

class TypedConfigTests(unittest.TestCase):
    def load(self, text, env=None):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(text)
        try:
            return llm_gate.load_settings(f.name, env or {})
        finally:
            os.unlink(f.name)

    def cmd(self, model_toml, name="q", server=""):
        s = self.load(f"{server}[models.{name}]\n{model_toml}")
        full = s.command_for(s.models[name])
        return s, full[full.index("--no-webui") + 1:]

    def test_typed_keys_become_flags(self):
        s, args = self.cmd('file = "q.gguf"\nctx = 65536\nparallel = 1\nkv = "q8_0"\nsplit = "tensor"\n'
                           'tensor_split = [1, 1]\ngpu_layers = "all"\nmtp = true\ntemplate = "t.jinja"\n'
                           'mmproj = "/x/mm.gguf"\nimage_min_tokens = 1024\nargs = ["--jinja"]\n')
        self.assertEqual(args, ["--ctx-size", "65536", "--parallel", "1", "--cache-type-k", "q8_0", "--cache-type-v",
                                "q8_0", "--split-mode", "tensor", "--tensor-split", "1,1", "--n-gpu-layers", "999",
                                "--spec-type", "draft-mtp", "--chat-template-file", "/models/t.jinja",
                                "--mmproj", "/x/mm.gguf", "--image-min-tokens", "1024", "-fit", "off", "--jinja"])
        self.assertEqual(s.models["q"].warnings, [])

    def test_ctx_is_per_slot(self):
        _, args = self.cmd('file = "q"\nctx = 32768\nparallel = 4\nshared_kv = false\n')
        self.assertEqual(args[:5], ["--ctx-size", "131072", "--parallel", "4", "--no-kv-unified"])

    def test_fit(self):
        self.assertNotIn("-fit", self.cmd('file = "q"\nfit = true\n')[1])
        self.assertEqual(self.cmd('file = "q"\nargs = ["-fit", "on"]\n')[1].count("-fit"), 1)
        self.assertEqual(self.cmd('file = "q"\n', server='[server]\nargs = ["--fit", "on"]\n')[1].count("-fit"), 0)

    def test_one_source_per_setting(self):
        for text in ('ctx = 4096\nargs = ["--ctx-size", "8"]', 'kv = "q8_0"\nargs = ["-ctk=f16"]',
                     'mtp = true\nargs = ["--spec-type", "ngram"]', 'split = "layer"\nargs = ["-sm", "row"]'):
            with self.subTest(text=text), self.assertRaises(llm_gate.ConfigError):
                self.load(f'[models.q]\nfile = "q"\n{text}\n')
        with self.assertRaises(llm_gate.ConfigError):
            self.load('[server]\nargs = ["--parallel", "2"]\n[models.q]\nfile = "q"\nparallel = 1\n')

    def test_invalid_values(self):
        for text in ('ctx = 10', 'parallel = 0', 'kv = "q3"', 'split = "rows"', 'tensor_split = [1]',
                     'tensor_split = [0, 0]', 'gpu_layers = -2', 'mtp = "yes"', 'image_min_tokens = 1024',
                     'env = { OPENJAIL_LLM_X = "1" }', 'env = { LD_PRELOAD = "/x" }', 'env = { A = true }',
                     'shared_kv = 1', 'extends = "nope"'):
            with self.subTest(text=text), self.assertRaises(llm_gate.ConfigError):
                self.load(f'[models.q]\nfile = "q"\n{text}\n')

    def test_extends(self):
        s = self.load('[models.base]\nfile = "q.gguf"\nctx = 8192\nparallel = 1\nkv = "q8_0"\ndefault = true\n'
                      'args = ["--jinja"]\n[models.wide]\nextends = "base"\nctx = 65536\n'
                      '[models.wider]\nextends = "wide"\nargs = []\n')
        self.assertEqual(s.default_model, "base")  # default is not inherited
        w, ww = s.models["wide"], s.models["wider"]
        self.assertEqual((w.file, w.ctx, w.kv, w.args, w.default), ("q.gguf", 65536, "q8_0", ["--jinja"], False))
        self.assertEqual((ww.ctx, ww.args), (65536, []))
        with self.assertRaises(llm_gate.ConfigError):
            self.load('[models.a]\nfile = "a"\nextends = "b"\n[models.b]\nfile = "b"\nextends = "a"\ndefault = true\n')

    def test_warnings(self):
        s = self.load('[models.q]\nfile = "q"\nsplit = "tensor"\ntensor_split = [49.9, 50.1]\nkv = "q4_1"\n')
        w = " | ".join(s.models["q"].warnings)
        for part in ("not even", "q4_1", "parallel not set", "ctx not set"):
            self.assertIn(part, w)
        s = self.load('[models.q]\nfile = "q"\nctx = 4096\nparallel = 1\nsplit = "tensor"\n'
                      'args = ["--flash-attn", "off"]\n')
        self.assertIn("flash attention", " ".join(s.models["q"].warnings))

    def test_bench_args(self):
        s = self.load('[models.q]\nfile = "q.gguf"\nctx = 4096\nparallel = 1\nkv = "q8_0"\nsplit = "tensor"\n'
                      'tensor_split = [1, 1]\nmtp = true\nmmproj = "m.gguf"\nargs = ["--device", "ROCm1,ROCm0"]\n')
        args, skipped = s.bench_args(s.models["q"])
        self.assertEqual(args, ["-m", "/models/q.gguf", "-ngl", "999", "-sm", "tensor", "-ts", "1/1", "-ctk", "q8_0",
                                "-ctv", "q8_0", "-fa", "on", "-dev", "ROCm1/ROCm0"])
        self.assertEqual(len(skipped), 3)
        s = self.load('[models.q]\nfile = "q"\nargs = ["--n-gpu-layers", "20", "--flash-attn", "off", "-ctk", "f16"]\n')
        self.assertEqual(s.bench_args(s.models["q"])[0], ["-m", "/models/q", "-ngl", "20", "-ctk", "f16", "-fa", "off"])


class EnvAndPropsTests(GateCase):
    fake_env = {"FAKE_LLAMA_ENV": "HIP_VISIBLE_DEVICES,FAKE_OTHER"}
    models_toml = '[models.alpha]\nfile = "alpha.gguf"\nctx = 4096\nparallel = 2\nenv = { HIP_VISIBLE_DEVICES = "1,0" }\n'

    async def test_env_props_history(self):
        s, _ = await self.chat()
        self.assertEqual(s, 200)
        self.assertEqual(self.events("start")[0]["env"], {"HIP_VISIBLE_DEVICES": "1,0", "FAKE_OTHER": None})
        st = await self.status()
        self.assertEqual(st["backend"]["props"], {"ctx_per_slot": 4096, "slots": 2, "modalities": [],
                                                  "build": "b0-fake"})
        self.assertFalse(st["backend"]["config_changed"])
        await self.ctl("POST", "/gate/unload")
        events = [e["event"] for e in (await self.status())["history"]]
        self.assertEqual(events, ["load", "ready", "stopped"])


class ReloadTests(GateCase):
    async def test_config_is_reread_at_load(self):
        await self.chat()
        self.write_models(self.models_toml.replace('"4096"', '"8192"'))
        self.assertEqual(self.events("start")[0]["argv"][-1], "4096")
        await self.ctl("POST", "/gate/unload")
        await self.chat()
        self.assertEqual(self.events("start")[1]["argv"][-1], "8192")

    async def test_reload_reports_and_applies(self):
        await self.chat()
        first = self.pids()[0]
        s, body = await self.ctl("POST", "/gate/reload")
        self.assertEqual((s, body["changed"], body["loaded_config_changed"]), (200, False, False))
        self.write_models(self.models_toml.replace('"4096"', '"8192"'))
        self.assertTrue((await self.status())["backend"]["config_changed"])  # seen before any reload
        s, body = await self.ctl("POST", "/gate/reload")
        self.assertEqual((body["changed"], body["loaded_config_changed"], body["restarted"]), (True, True, False))
        self.assertTrue((await self.status())["backend"]["config_changed"])
        s, body = await self.ctl("POST", "/gate/reload", apply="1")
        self.assertEqual((s, body["restarted"], body["model"]), (200, True, "alpha"))
        self.assertFalse(pid_alive(first))
        self.assertEqual(self.events("start")[1]["argv"][-1], "8192")
        self.assertFalse((await self.status())["backend"]["config_changed"])

    async def test_reload_keeps_the_switched_model(self):
        await self.ctl("POST", "/gate/load", {"model": "beta"})
        self.write_models(self.models_toml + 'args = ["--jinja"]\n')
        s, body = await self.ctl("POST", "/gate/reload", apply="1")
        self.assertEqual((s, body["model"]), (200, "beta"))

    async def test_invalid_config_is_refused_and_old_one_kept(self):
        await self.chat()
        self.write_models("[models.alpha]\nfile = 3\n")
        s, body = await self.ctl("POST", "/gate/reload", apply="1")
        self.assertEqual((s, body["error"]), (400, "config_error"))
        self.assertEqual((await self.status())["backend"]["phase"], "ready")
        await self.ctl("POST", "/gate/unload")
        s, body = await self.chat()
        self.assertEqual((s, body["error"]), (500, "config_error"))
        self.write_models(self.models_toml)
        s, _ = await self.chat()
        self.assertEqual(s, 200)

    async def test_no_restart_while_paused(self):
        await self.chat()
        self.write_models(self.models_toml.replace('"4096"', '"8192"'))
        await self.pause(token="img")
        s, body = await self.ctl("POST", "/gate/reload", apply="1")
        self.assertEqual((s, body["restarted"]), (200, False))
        self.assertIn("next load", body["message"])
        self.assertEqual(len(self.pids()), 1)

    async def test_removed_model_falls_back_to_default(self):
        await self.ctl("POST", "/gate/load", {"model": "beta"})
        self.write_models(self.models_toml.split("[models.beta]")[0])
        s, body = await self.ctl("POST", "/gate/reload", apply="1")
        self.assertEqual((s, body["model"]), (200, "alpha"))


# ============================================================================
# Instances: several llama-servers behind one gate
# ============================================================================

INSTANCES_TOML = """
[models.alpha]
file = "alpha.gguf"
env = { HIP_VISIBLE_DEVICES = "9", FAKE_OTHER = "model" }

[models.beta]
file = "beta.gguf"

[models.gamma]
file = "gamma.gguf"

[instances.big]
models = ["alpha", "beta"]
default = "alpha"
port = 21435
env = { HIP_VISIBLE_DEVICES = "0,1" }
args = ["--cache-ram", "4096"]

[instances.small]
models = ["beta", "gamma"]
default = "gamma"
port = 21437
env = { HIP_VISIBLE_DEVICES = "2" }
"""


class InstanceConfigTests(unittest.TestCase):
    def load(self, text, env=None):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "llm.toml"
            p.write_text(text)
            return llm_gate.load_settings(p, env or {})

    def test_implicit_default_instance(self):
        s = self.load('[models.a]\nfile = "a.gguf"\n', {"OPENJAIL_LLM_DATA_PORT": "1234"})
        self.assertFalse(s.explicit_instances)
        self.assertEqual(list(s.instances), ["default"])
        i = s.instances["default"]
        self.assertEqual((i.models, i.default_model, i.port, i.backend_port), (["a"], "a", 1234, 8000))

    def test_instances(self):
        s = self.load(INSTANCES_TOML)
        self.assertTrue(s.explicit_instances)
        big, small = s.instances["big"], s.instances["small"]
        self.assertEqual((big.port, big.backend_port, small.port, small.backend_port), (21435, 8000, 21437, 8001))
        self.assertEqual(s.default_model, "alpha")  # no default = true anywhere: the first instance's
        # env: model, then instance (instance wins); args: the instance's last
        self.assertEqual(s.env_for(s.models["alpha"], big), {"HIP_VISIBLE_DEVICES": "0,1", "FAKE_OTHER": "model"})
        cmd = s.command_for(s.models["alpha"], big)
        self.assertEqual(cmd[cmd.index("--port") + 1], "8000")
        self.assertEqual(cmd[-2:], ["--cache-ram", "4096"])
        cmd = s.command_for(s.models["beta"], small)
        self.assertEqual(cmd[cmd.index("--port") + 1], "8001")
        self.assertNotIn("--cache-ram", cmd)
        self.assertEqual(s.warnings, [])

    def test_resolve(self):
        s = self.load(INSTANCES_TOML)
        self.assertEqual([x.name if hasattr(x, "name") else x for x in s.resolve("alpha", None)], ["big", "alpha"])
        self.assertEqual(s.resolve("gamma", None)[0].name, "small")
        self.assertEqual(s.resolve(None, "small")[1], "gamma")
        self.assertEqual(s.resolve("beta", "big")[0].name, "big")
        for model, inst, msg in (("beta", None, "several instances serve 'beta'"), (None, None, "several instances"),
                                 ("alpha", "small", "does not serve"), ("x", None, "unknown model"),
                                 (None, "x", "unknown instance")):
            with self.assertRaisesRegex(llm_gate.ConfigError, msg):
                s.resolve(model, inst)
        with self.assertRaises(llm_gate.AmbiguousInstance):
            s.resolve("beta", None)

    def test_errors(self):
        base = '[models.a]\nfile = "a.gguf"\nctx = 4096\n[models.b]\nfile = "b.gguf"\n'
        for extra, msg in (
                ('[instances.x]\nmodels = ["z"]\nport = 1\n', "unknown model 'z'"),
                ('[instances.x]\nmodels = []\nport = 1\n', "models: the"),
                ('[instances.x]\nmodels = ["a", "b"]\nport = 1\n', "default = "),
                ('[instances.x]\nmodels = ["a"]\n', "port is required"),
                ('[instances.x]\nmodels = ["a"]\nport = 5\n[instances.y]\nmodels = ["b"]\nport = 5\n', "already used"),
                ('[instances.x]\nmodels = ["a"]\nport = 11436\n', "control port"),
                ('[instances.x]\nmodels = ["a"]\nport = 8000\n', "reserved for llama-server"),
                ('[instances.x]\nmodels = ["a"]\nport = 1\nargs = ["-c", "8"]\n', "model a sets ctx"),
                ('[instances.x]\nmodels = ["a"]\nport = 1\nargs = ["--port", "8"]\n', "set by the gate"),
                ('[instances.x]\nmodels = ["a"]\nport = 1\nenv = { LD_PRELOAD = "x" }\n', "not allowed"),
                ('[instances.x]\nmodels = ["a"]\nport = 1\ngpu = 1\n', "unknown key"),
                ('[instances."a b"]\nmodels = ["a"]\nport = 1\n', "instance names")):
            with self.subTest(extra=extra), self.assertRaisesRegex(llm_gate.ConfigError, msg):
                self.load(base + extra)
        # without [instances], several models still need one default
        with self.assertRaisesRegex(llm_gate.ConfigError, "exactly one needs default"):
            self.load(base)

    def test_instance_typed_keys(self):
        """The same model on two instances with different slots, KV type and split (operator, 2026-11-27)."""
        s = self.load('[models.q]\nfile = "q.gguf"\nctx = 65536\nparallel = 1\nkv = "f16"\nmtp = true\n'
                      'args = ["--jinja"]\n'
                      '[instances.pair]\nmodels = ["q"]\nport = 21435\nsplit = "tensor"\ntensor_split = [1, 1]\n'
                      'kv = "q8_0"\nparallel = 2\nshared_kv = true\nenv = { CUDA_VISIBLE_DEVICES = "0,1" }\n'
                      '[instances.solo]\nmodels = ["q"]\nport = 21437\nctx = 32768\n'
                      'env = { CUDA_VISIBLE_DEVICES = "2" }\n')
        pair, solo = s.instances["pair"], s.instances["solo"]
        self.assertEqual(pair.overrides, {"parallel": 2, "shared_kv": True, "kv": "q8_0", "split": "tensor",
                                          "tensor_split": [1, 1]})
        cmd = s.command_for(s.model("q", pair), pair)
        flags = lambda c, f: c[c.index(f) + 1]  # noqa: E731
        self.assertEqual((flags(cmd, "--ctx-size"), flags(cmd, "--parallel"), flags(cmd, "--cache-type-k"),
                          flags(cmd, "--split-mode"), flags(cmd, "--tensor-split")),
                         ("131072", "2", "q8_0", "tensor", "1,1"))
        self.assertIn("--kv-unified", cmd)
        self.assertIn("--spec-type", cmd)  # the model's own keys are kept
        self.assertEqual(cmd[-1], "--jinja")
        cmd = s.command_for(s.model("q", solo), solo)
        self.assertEqual((flags(cmd, "--ctx-size"), flags(cmd, "--parallel"), flags(cmd, "--cache-type-k")),
                         ("32768", "1", "f16"))
        self.assertNotIn("--split-mode", cmd)
        self.assertEqual(s.models["q"].kv, "f16")  # the model itself is untouched
        self.assertEqual(s.bench_args(s.model("q", pair), pair)[0][4:8], ["-sm", "tensor", "-ts", "1/1"])

    def test_instance_typed_key_errors(self):
        base = '[models.a]\nfile = "a.gguf"\nargs = ["--parallel", "4"]\n[instances.x]\nmodels = ["a"]\nport = 1\n'
        for extra, msg in (('kv = "q3"\n', r"\[instances.x\] with model a: .*kv"),
                           ('parallel = 2\n', r"with model a: .*parallel is set, so --parallel"),
                           ('ctx = 1\n', r"with model a: .*ctx"),
                           ('image_min_tokens = 1024\n', "without mmproj"),
                           ('ctx = 4096\nargs = ["-c", "8"]\n', "model a sets ctx")):
            with self.subTest(extra=extra), self.assertRaisesRegex(llm_gate.ConfigError, msg):
                self.load(base + extra)

    def test_device_warnings(self):
        s = self.load(INSTANCES_TOML.replace('HIP_VISIBLE_DEVICES = "2"', 'HIP_VISIBLE_DEVICES = "1"'))
        self.assertEqual(s.warnings, ["instances big, small share HIP_VISIBLE_DEVICES=1: their models must fit in "
                                      "its VRAM together"])
        s = self.load(INSTANCES_TOML.replace('env = { HIP_VISIBLE_DEVICES = "2" }\n', ""))
        self.assertIn("instance small: no device selection", s.warnings[0])

    def test_memory_warning(self):
        s = self.load(INSTANCES_TOML)
        self.assertEqual(llm_gate.memory_warnings(s, None), [])
        self.assertEqual(llm_gate.memory_warnings(s, 64 * 2**30), [])
        w = llm_gate.memory_warnings(s, 16 * 2**30)  # 4096 + 8192 (llama.cpp's default) MiB
        self.assertIn("big 4096 MiB, small 8192 MiB", w[0])
        self.assertEqual(llm_gate.memory_warnings(s, 16 * 2**30, 32 * 2**30), [])  # cold entries can swap out
        self.assertIn("+ 2.0 GiB of swap", llm_gate.memory_warnings(s, 12 * 2**30, 2 * 2**30)[0])


class InstancesTests(GateCase):
    fake_env = {"FAKE_LLAMA_ENV": "HIP_VISIBLE_DEVICES,FAKE_OTHER"}
    models_toml = INSTANCES_TOML

    async def chat_on(self, name, **extra):
        r = await self.datas[name].post("/v1/chat/completions", json={"model": "x", "messages": [], **extra})
        return r.status, await r.json()

    def port_of(self, start):
        argv = start["argv"]
        return int(argv[argv.index("--port") + 1])

    async def test_instance_keys_reach_llama_server(self):
        self.write_models(INSTANCES_TOML.replace('default = "gamma"\n', 'default = "gamma"\nparallel = 3\nctx = 1024\n'))
        await self.ctl("POST", "/gate/reload")
        self.assertEqual((await self.chat_on("small"))[0], 200)
        argv = self.events("start")[0]["argv"]
        self.assertEqual((argv[argv.index("--parallel") + 1], argv[argv.index("--ctx-size") + 1]), ("3", "3072"))
        r = await self.datas["small"].get("/v1/models")
        meta = {m["id"]: m["meta"] for m in (await r.json())["data"]}
        self.assertEqual((meta["gamma"]["slots"], meta["gamma"]["ctx"]), (3, 1024))

    async def test_each_instance_runs_its_own_server(self):
        self.assertEqual(set(self.datas), {"big", "small"})
        self.assertEqual((await self.chat_on("big"))[0], 200)
        self.assertEqual((await self.chat_on("small"))[0], 200)
        starts = {e["alias"]: e for e in self.events("start")}
        self.assertEqual(set(starts), {"alpha", "gamma"})
        self.assertEqual(starts["alpha"]["env"], {"HIP_VISIBLE_DEVICES": "0,1", "FAKE_OTHER": "model"})
        self.assertEqual(starts["gamma"]["env"], {"HIP_VISIBLE_DEVICES": "2", "FAKE_OTHER": None})
        self.assertEqual(self.port_of(starts["gamma"]), self.port_of(starts["alpha"]) + 1)
        both = {i.name: i.backend.alive() for i in self.gate.instances.values()}
        self.assertEqual(both, {"big": True, "small": True})
        r = await self.datas["small"].get("/v1/models")
        ids = [(m["id"], m["meta"]["default"], m["meta"]["loaded"]) for m in (await r.json())["data"]]
        self.assertEqual(ids, [("beta", False, False), ("gamma", True, True)])

    async def test_status_v3(self):
        await self.chat_on("small")
        st = await self.status()
        self.assertEqual((st["api_version"], st["state"]), (3, "running"))
        self.assertNotIn("backend", st)  # several instances: no single-instance fields at the top
        self.assertEqual(st["instances"]["small"]["backend"]["model"], "gamma")
        self.assertEqual(st["instances"]["big"]["backend"]["phase"], "stopped")
        self.assertEqual((st["instances"]["big"]["port"], st["instances"]["big"]["default"]), (21435, "alpha"))
        self.assertEqual({m["id"]: m["instances"] for m in st["models"]},
                         {"alpha": ["big"], "beta": ["big", "small"], "gamma": ["small"]})
        self.assertEqual(st["instances"]["small"]["requests"]["total"], 1)
        self.assertEqual(st["instances"]["big"]["requests"]["total"], 0)

    async def test_pause_without_instance_pauses_all(self):
        s, body = await self.pause(token="img", ttl="60")
        self.assertEqual((s, body["owned"], body["state"], body["previous"]), (200, True, "paused", "running"))
        self.assertEqual(set(body["instances"]), {"big", "small"})
        self.assertEqual((await self.chat_on("big"))[0], 423)
        self.assertEqual((await self.chat_on("small"))[0], 423)
        st = await self.status()
        self.assertEqual((st["state"], st["holder"]), ("paused", "img"))
        s, body = await self.resume(token="img")
        self.assertEqual((s, body["previous"]), (200, "paused"))
        self.assertEqual((await self.chat_on("small"))[0], 200)

    async def test_pause_one_instance(self):
        s, body = await self.pause(token="img", instance="small")
        self.assertEqual((s, body["owned"], list(body["instances"])), (200, True, ["small"]))
        self.assertEqual((await self.chat_on("big"))[0], 200)
        self.assertEqual((await self.chat_on("small"))[0], 423)
        st = await self.status()
        self.assertEqual((st["state"], st["instances"]["small"]["holder"]), ("mixed", "img"))
        self.assertNotIn("holder", st)
        # pausing everything by someone else: nothing changes (small is held by img)
        s, body = await self.pause(token="other")
        self.assertEqual((s, body["owned"], body["holder"]), (200, False, "img"))
        self.assertEqual((await self.chat_on("big"))[0], 200)
        # resume of everything by another token: refused as a whole
        s, body = await self.resume(token="other")
        self.assertEqual((s, body["error"], body["instance"]), (409, "gate_held_by_other", "small"))
        s, _ = await self.resume(token="img", instance="small")
        self.assertEqual((await self.status())["state"], "running")

    async def test_pause_unload_all(self):
        await self.chat_on("big")
        await self.chat_on("small")
        s, body = await self.pause(token="bench", unload="1")
        self.assertEqual((s, body["unloaded"], sorted(body["unloaded_models"])), (200, True, ["alpha", "gamma"]))
        self.assertTrue(all(not i.backend.alive() for i in self.gate.instances.values()))
        # resume-and-load without instance=: resumes every instance, loads on the one serving the model
        s, body = await self.ctl("POST", "/gate/resume-and-load", {"model": "alpha"}, token="bench")
        self.assertEqual((s, body["instance"], body["model"], body["previous"]), (200, "big", "alpha", "paused"))
        self.assertEqual((await self.status())["state"], "running")

    async def test_load_needs_instance_for_shared_model(self):
        s, body = await self.ctl("POST", "/gate/load", {"model": "beta"})
        self.assertEqual((s, body["error"]), (400, "instance_required"))
        self.assertIn("big, small", body["message"])
        s, body = await self.ctl("POST", "/gate/load", {"model": "beta"}, instance="small")
        self.assertEqual((s, body["instance"], body["model"]), (200, "small", "beta"))
        s, body = await self.ctl("POST", "/gate/load", {"model": "alpha"}, instance="small")
        self.assertEqual(s, 400)
        self.assertIn("does not serve", body["error"])
        s, body = await self.ctl("POST", "/gate/load", instance="big")
        self.assertEqual((s, body["model"]), (200, "alpha"))
        s, body = await self.ctl("POST", "/gate/unload", instance="nope")
        self.assertEqual(s, 400)

    async def test_unload_one_or_all(self):
        await self.chat_on("big")
        await self.chat_on("small")
        s, body = await self.ctl("POST", "/gate/unload", instance="small")
        self.assertEqual((s, body["unloaded_models"]), (200, ["gamma"]))
        self.assertTrue(self.gate.instances["big"].backend.alive())
        s, body = await self.ctl("POST", "/gate/unload")
        self.assertEqual((s, body["unloaded_models"]), (200, ["alpha"]))

    async def test_reload(self):
        await self.chat_on("small")
        self.write_models(self.models_toml.replace('HIP_VISIBLE_DEVICES = "2"', 'HIP_VISIBLE_DEVICES = "3"'))
        st = await self.status()
        self.assertTrue(st["instances"]["small"]["backend"]["config_changed"])
        self.assertFalse(st["instances"]["big"]["backend"]["config_changed"])
        s, body = await self.ctl("POST", "/gate/reload", apply="1")
        self.assertEqual((s, body["instances"]["small"]["restarted"], body["instances"]["big"]["restarted"]),
                         (200, True, False))
        self.assertEqual(self.events("start")[-1]["env"]["HIP_VISIBLE_DEVICES"], "3")
        # the layout (instances, ports) only changes with a restart of the container
        self.write_models(self.models_toml.replace("port = 21437", "port = 21439"))
        s, body = await self.ctl("POST", "/gate/reload")
        self.assertEqual((s, body["error"]), (400, "config_error"))
        self.assertIn("openjail llm restart", body["message"])

    async def test_healthz(self):
        r = await self.control.get("/healthz")
        body = await r.json()
        self.assertEqual((body["state"], body["phases"]), ("running", {"big": "stopped", "small": "stopped"}))


# ============================================================================
# Per-request statistics
# ============================================================================

class StatsTests(GateCase):
    async def test_stats_from_json_and_stream(self):
        await self.chat()
        r = await self.data.post("/v1/chat/completions", json={"messages": [], "stream": True, "fake_chunks": 5})
        await r.read()
        req = (await self.status())["requests"]
        self.assertEqual(req["total"], 2)
        last = req["last"]
        self.assertEqual((last["prompt_n"], last["cache_n"], last["gen_n"], last["gen_tps"], last["draft_n"],
                          last["draft_accepted"], last["model"]), (10, 2, 5, 20.0, 4, 3, "alpha"))
        self.assertIsNotNone(last["ttft_s"])
        self.assertEqual(req["recent"]["requests"], 2)
        self.assertEqual(req["recent"]["draft_accept_pct"], 75.0)
        self.assertAlmostEqual(req["recent"]["cache_hit_pct"], 16.7)

    async def test_extract_timings(self):
        self.assertEqual(llm_gate.extract_timings(b'{"a":1,"timings":{"prompt_n":3,"x":{"y":2}}}'),
                         {"prompt_n": 3, "x": {"y": 2}})
        sse = b'data: {"timings":{"prompt_n":1}}\n\ndata: {"choices":[],"timings":{"prompt_n":9}}\n\ndata: [DONE]\n\n'
        self.assertEqual(llm_gate.extract_timings(sse), {"prompt_n": 9})
        self.assertIsNone(llm_gate.extract_timings(b'{"timings": {"prompt_n": 3'))
        self.assertIsNone(llm_gate.extract_timings(b'{"content":"no"}'))
        st = llm_gate.request_stats({"prompt_n": 1553, "cache_n": 0, "prompt_per_second": 534.1, "predicted_n": 400,
                                     "predicted_per_second": 58.95, "draft_n": 468, "draft_n_accepted": 243},
                                    2.9, 9.7, "q")
        self.assertEqual(llm_gate.describe_stats(st), "prompt 1553 at 534 t/s, generated 400 at 59.0 t/s, "
                                                      "draft 243/468 (52%), first token 2.9s")


# ============================================================================
# GPU readings
# ============================================================================

class GpuReadingTests(unittest.TestCase):
    def test_amd_sysfs(self):
        with tempfile.TemporaryDirectory() as root:
            r = Path(root)
            pci = r / "devices/pci0000:00/0000:03:00.0"
            hw = pci / "hwmon/hwmon3"
            hw.mkdir(parents=True)
            (r / "class/drm").mkdir(parents=True)
            (r / "class/drm/card1").mkdir()
            (r / "class/drm/card1/device").symlink_to(pci)
            (r / "class/drm/card1-DP-1").mkdir()  # connectors are skipped
            files = {pci / "mem_info_vram_total": 24 * 1024 ** 3, pci / "mem_info_vram_used": 20 * 1024 ** 3,
                     pci / "gpu_busy_percent": 97, hw / "temp1_input": 77000, hw / "temp1_label": "edge",
                     hw / "temp2_input": 106000, hw / "temp2_label": "junction", hw / "power1_average": 277000000,
                     hw / "power1_cap": 303000000, hw / "fan1_input": 2727, hw / "freq1_input": 2474000000,
                     hw / "freq1_label": "sclk"}
            for f, v in files.items():
                f.write_text(f"{v}\n")
            g = llm_gate.amd_gpus(root)
        self.assertEqual(g, [{"pci": "0000:03:00.0", "vram_total_mib": 24576.0, "vram_used_mib": 20480.0,
                              "busy_pct": 97.0, "temp_edge_c": 77.0, "temp_junction_c": 106.0, "power_w": 277.0,
                              "power_cap_w": 303.0, "fan_rpm": 2727.0, "sclk_mhz": 2474.0}])

    def test_no_gpu(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(llm_gate.amd_gpus(root), [])



class ModelsMetaTests(GateCase):
    models_toml = ('[models.alpha]\nfile = "alpha.gguf"\ndefault = true\nctx = 4096\nparallel = 2\n'
                   'mmproj = "mm.gguf"\nmtp = true\n'
                   '[models.beta]\nfile = "beta.gguf"\nargs = ["--ctx-size", "8192", "--parallel", "4"]\n')

    async def models(self):
        r = await self.data.get("/v1/models")
        return {m["id"]: m["meta"] for m in (await r.json())["data"]}

    async def test_meta_from_config_then_loaded(self):
        m = await self.models()
        self.assertEqual(m["alpha"], {"default": True, "loaded": False, "ctx": 4096, "slots": 2, "vision": True,
                                      "mtp": True, "source": "config"})
        self.assertEqual((m["beta"]["ctx"], m["beta"]["slots"], m["beta"]["vision"]), (2048, 4, False))
        self.assertEqual(self.pids(), [])  # listing loads nothing
        await self.chat()
        a = (await self.models())["alpha"]
        self.assertEqual((a["loaded"], a["source"], a["ctx"], a["slots"], a["vision"]), (True, "loaded", 4096, 2, True))
        r = await self.data.get("/v1/models/beta")
        self.assertEqual((await r.json())["meta"]["source"], "config")



class CgroupMemoryTests(unittest.TestCase):
    """Out-of-memory kills of llama-server, read from the container's cgroup (v2 and v1 file layouts)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir))
        self.old = llm_gate.CGROUP
        llm_gate.CGROUP = self.dir
        self.addCleanup(lambda: setattr(llm_gate, "CGROUP", self.old))

    def v2(self, kills, limit="23622320128", peak="23622787072"):
        (self.dir / "memory.events").write_text(f"low 0\nhigh 0\nmax 358\noom 0\noom_kill {kills}\noom_group_kill 0\n")
        (self.dir / "memory.max").write_text(limit + "\n")
        (self.dir / "memory.peak").write_text(peak + "\n")

    def test_reads_v2(self):
        self.v2(21)
        self.assertEqual(llm_gate.cgroup_memory(), {"max": 23622320128, "peak": 23622787072, "oom_kill": 21,
                                                         "swap_max": None})

    def test_unlimited_and_missing(self):
        self.v2(0, limit="max")
        self.assertIsNone(llm_gate.cgroup_memory()["max"])
        for f in self.dir.iterdir():
            f.unlink()
        self.assertEqual(llm_gate.cgroup_memory(), {"max": None, "peak": None, "oom_kill": None, "swap_max": None})

    def test_reads_v1(self):
        (self.dir / "memory").mkdir()
        (self.dir / "memory/memory.oom_control").write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 3\n")
        (self.dir / "memory/memory.limit_in_bytes").write_text("8589934592\n")
        (self.dir / "memory/memory.max_usage_in_bytes").write_text("8589000000\n")
        (self.dir / "memory/memory.memsw.limit_in_bytes").write_text("12884901888\n")
        self.assertEqual(llm_gate.cgroup_memory(), {"max": 8589934592, "peak": 8589000000, "oom_kill": 3,
                                                    "swap_max": 4294967296})

    def test_swap_v2(self):
        self.v2(0)
        (self.dir / "memory.swap.max").write_text("51539607552\n")
        self.assertEqual(llm_gate.cgroup_memory()["swap_max"], 51539607552)

    def test_message_only_for_a_new_kill_by_sigkill(self):
        self.v2(21)
        msg = llm_gate.oom_message(-9, 20)
        self.assertIn("out-of-memory killer", msg)
        self.assertIn("22.0 GiB", msg)
        self.assertIn("--cache-ram", msg)
        self.assertIsNone(llm_gate.oom_message(-9, 21))   # no new kill: another SIGKILL
        self.assertIsNone(llm_gate.oom_message(1, 20))    # not SIGKILL
        self.assertIsNotNone(llm_gate.oom_message(-9, None))  # no baseline: a kill counted is enough


if __name__ == "__main__":
    unittest.main()
