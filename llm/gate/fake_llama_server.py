#!/usr/bin/env python3
"""Stand-in for llama-server in the gate tests: same command-line flags the gate passes, /health
answering 503 while "loading", OpenAI-style JSON and SSE answers.

Behaviour is set through the environment (the gate's child inherits it):

    FAKE_LLAMA_RECORD        file: one JSON line per event (start, request, done, aborted, term)
    FAKE_LLAMA_LOAD_DELAY    seconds /health answers 503 before 200
    FAKE_LLAMA_EXIT          exit at once with this code (a model that fails to load)
    FAKE_LLAMA_EXIT_MESSAGE  what it prints before that exit (default: a CUDA out-of-memory error and the assert after it)
    FAKE_LLAMA_CRASH_AFTER   seconds after start: die with code 3
    FAKE_LLAMA_IGNORE_TERM   1: ignore SIGTERM (the gate must SIGKILL)
    FAKE_LLAMA_DEVICES       --list-devices output lines, ";"-separated; "none": no device (default: one fake GPU)
    FAKE_LLAMA_ENV           comma-separated variable names recorded with the start event (their values)

Request body extras: "fake_chunks" (SSE chunks, default 3), "fake_delay" (seconds between chunks
or before a non-streaming answer).
"""
import argparse
import asyncio
import json
import os
import signal
import sys
import time

from aiohttp import web


def main():
    p = argparse.ArgumentParser()
    for flag in ("--model", "--host", "--alias"):
        p.add_argument(flag)
    p.add_argument("--port", type=int)
    p.add_argument("--no-webui", action="store_true")
    p.add_argument("--list-devices", action="store_true")
    a, _rest = p.parse_known_args()
    record = os.environ.get("FAKE_LLAMA_RECORD")

    def rec(event, **kw):
        if record:
            with open(record, "a") as f:
                f.write(json.dumps({"event": event, "pid": os.getpid(), "alias": a.alias, **kw}) + "\n")

    if a.list_devices:  # like llama-server: the list, or "(none)", then exit
        rec("list-devices")
        devices = os.environ.get("FAKE_LLAMA_DEVICES", "Fake0: Fake GPU (1024 MiB, 1000 MiB free)")
        if devices == "none":
            print("warning: no usable GPU found, --gpu-layers option will be ignored")
        print("Available devices:")
        for d in ([] if devices == "none" else devices.split(";")):
            print(f"  {d}")
        if devices == "none":
            print("  (none)")
        sys.exit(0)
    rec("start", argv=sys.argv[1:],
        env={k: os.environ.get(k) for k in (os.environ.get("FAKE_LLAMA_ENV") or "").split(",") if k})
    print("0.00.001 I srv  llama_server: initializing ...", flush=True)
    if os.environ.get("FAKE_LLAMA_EXIT"):
        if os.environ.get("FAKE_LLAMA_EXIT_MESSAGE"):
            print(os.environ["FAKE_LLAMA_EXIT_MESSAGE"], flush=True)
        else:
            print("0.38.900 E ggml_backend_cuda_buffer_type_alloc_buffer: allocating 720.00 MiB on device 1: "
                  "cudaMalloc failed: out of memory", flush=True)
            print("/src/ggml/src/ggml-backend-meta.cpp:1856: GGML_ASSERT(meta_buf_ctx->bufs[i]) failed", flush=True)
        sys.exit(int(os.environ["FAKE_LLAMA_EXIT"]))
    ready_at = time.monotonic() + float(os.environ.get("FAKE_LLAMA_LOAD_DELAY") or 0)

    async def health(request):
        if time.monotonic() < ready_at:
            return web.json_response({"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}},
                                     status=503)
        return web.json_response({"status": "ok"})

    def flag(name, default=None):
        argv = sys.argv[1:]
        return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default

    def timings(n_chunks):
        return {"cache_n": 2, "prompt_n": 10, "prompt_ms": 20.0, "prompt_per_second": 500.0,
                "predicted_n": n_chunks, "predicted_ms": 50.0 * n_chunks, "predicted_per_second": 20.0,
                "draft_n": 4, "draft_n_accepted": 3}

    async def props(request):
        parallel = int(flag("--parallel", "4"))
        ctx = int(flag("--ctx-size", "4096"))
        unified = "--kv-unified" in sys.argv
        return web.json_response({"default_generation_settings": {"n_ctx": ctx if unified else ctx // parallel},
                                  "total_slots": parallel, "build_info": "b0-fake",
                                  "modalities": {"vision": "--mmproj" in sys.argv, "audio": False}})

    async def completion(request):
        body = await request.json()
        rec("request", path=request.path, model=body.get("model"), stream=bool(body.get("stream")),
            authorization="authorization" in {k.lower() for k in request.headers})
        delay = float(body.get("fake_delay", 0))
        if not body.get("stream"):
            await asyncio.sleep(delay)
            rec("done", path=request.path)
            return web.json_response({"model": a.alias, "choices": [
                {"index": 0, "message": {"role": "assistant", "content": f"ok from {a.alias}"},
                 "finish_reason": "stop"}], "timings": timings(1)})
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                           "Access-Control-Allow-Origin": "*"})
        await resp.prepare(request)
        try:
            for i in range(int(body.get("fake_chunks", 3))):
                chunk = {"choices": [{"index": 0, "delta": {"content": f"t{i}"}}]}
                await resp.write(f"data: {json.dumps(chunk)}\n\n".encode())
                await asyncio.sleep(delay)
            final = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                     "timings": timings(int(body.get("fake_chunks", 3)))}
            await resp.write(f"data: {json.dumps(final)}\n\n".encode())
            await resp.write(b"data: [DONE]\n\n")
            await resp.write_eof()
        except (ConnectionResetError, asyncio.CancelledError):
            rec("aborted", path=request.path)
            raise
        rec("done", path=request.path)
        return resp

    async def other(request):
        rec("request", path=request.path)
        return web.json_response({"reached": request.path})

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/props", props)
    app.router.add_post("/v1/chat/completions", completion)
    app.router.add_post("/v1/completions", completion)
    app.router.add_route("*", "/{tail:.*}", other)

    async def on_startup(app):
        if os.environ.get("FAKE_LLAMA_CRASH_AFTER"):
            asyncio.get_running_loop().call_later(float(os.environ["FAKE_LLAMA_CRASH_AFTER"]), os._exit, 3)

    app.on_startup.append(on_startup)
    if os.environ.get("FAKE_LLAMA_IGNORE_TERM") == "1":
        signal.signal(signal.SIGTERM, lambda *_: rec("term_ignored"))
        web.run_app(app, host=a.host, port=a.port, print=None, handle_signals=False, handler_cancellation=True)
    else:
        def term(*_):
            rec("term")
            os._exit(0)
        signal.signal(signal.SIGTERM, term)
        web.run_app(app, host=a.host, port=a.port, print=None, handle_signals=False, handler_cancellation=True)


if __name__ == "__main__":
    main()
