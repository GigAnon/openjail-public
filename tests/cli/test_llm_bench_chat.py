"""`openjail llm bench --chat`: one long answer asked from the running server, from an empty context and from fuller
ones. The server is a small HTTP stand-in for the gate (models list, chat completions with llama-server's timings,
status), so the requests openjail sends and the numbers it reports can be checked without a GPU.
"""
import contextlib
import importlib.machinery
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
mod = importlib.machinery.SourceFileLoader("openjail_bench_mod", str(REPO / "openjail")).load_module()


class FakeServer(ThreadingHTTPServer):
    ctx, mtp, status, timings = 20000, True, 200, True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests = []
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/v1/models":
            return self.reply(200, {"data": [{"id": "m1", "meta": {"ctx": self.server.ctx, "mtp": self.server.mtp}}]})
        self.reply(200, {"gpus": []})  # /gate/status, for the sampler

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        if self.server.status != 200:
            return self.reply(self.server.status, {"error": "llm_gate_paused", "message": "requests are disabled"})
        words = len(body["messages"][0]["content"].split())
        prompt_n = int(words * 2.5)  # this stand-in's tokenizer: 2.5 tokens a word
        gen = min(body["max_tokens"], 900)
        ans = {"choices": [{"finish_reason": "stop", "message": {"content": "lorem"}}],
               "usage": {"prompt_tokens": prompt_n, "completion_tokens": gen}}
        if self.server.timings:
            ans["timings"] = {"prompt_n": prompt_n, "prompt_ms": 1000.0, "prompt_per_second": 2000.0,
                              "predicted_n": gen, "predicted_ms": 9000.0, "predicted_per_second": 100.0,
                              "draft_n": 400, "draft_n_accepted": 300}
        self.reply(200, ans)


class BenchChat(unittest.TestCase):
    def setUp(self):
        self.srv = FakeServer()
        self.addCleanup(self.srv.shutdown)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        port = self.srv.server_address[1]
        c = {"image": "openjail/llm:rocm", "control_port": port, "instances": {"default": (port, port)},
             "explicit": False, "env": {}}
        spec = {"model": "m1", "instance": "default", "args": [], "env": {}, "skipped": []}
        for p in (mock.patch.object(mod, "llm_config", lambda: (None, None, c)),
                  mock.patch.object(mod, "llm_running", lambda: True),
                  mock.patch.object(mod, "llm_image_info", lambda: {}),
                  mock.patch.object(mod, "llm_image_note", lambda info: None),
                  mock.patch.object(mod, "llm_gate_exec", lambda c, argv: mock.Mock(returncode=0, stdout=json.dumps(spec), stderr="")),
                  mock.patch.object(mod, "engine", lambda: "true"),
                  mock.patch.object(mod, "LLM_NAME", "openjail-llm"),
                  mock.patch.dict(os.environ, {"XDG_DATA_HOME": self._tmp.name})):
            p.start()
            self.addCleanup(p.stop)

    def bench(self, *argv):
        a = mod.build_parser().parse_args(["llm", "bench", "--chat", *argv])
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                mod.cmd_llm_bench(a)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def saved(self):
        files = list((Path(self._tmp.name) / "openjail" / "llm-bench").glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text())

    def test_default_is_an_empty_context_and_half_of_it(self):
        code, out, err = self.bench()
        self.assertEqual(code, 0, err)
        warm, empty, half = self.srv.requests
        self.assertEqual(warm["max_tokens"], 1)
        for r in (empty, half):
            self.assertEqual((r["model"], r["max_tokens"], r["stream"], r["cache_prompt"]), ("m1", 1500, False, False))
            self.assertTrue(r["messages"][0]["content"].endswith(mod.CHAT_TASKS["code"][0]))
        self.assertEqual(empty["messages"][0]["content"], mod.CHAT_TASKS["code"][0])
        self.assertIn("def ", half["messages"][0]["content"][:200])  # a context of code for the code task
        res = self.saved()["results"]
        self.assertEqual([(r["task"], r["fill"]) for r in res], [("code", "0"), ("code", "50%")])
        self.assertAlmostEqual(res[1]["prompt_tokens"], 10000, delta=300)  # half of 20000, by the server's own count
        self.assertEqual(res[0]["generation_per_second"], 100.0)
        self.assertIn("75%", out)  # drafts accepted
        self.assertIn("generation t/s", out)
        empty_row, half_row = [l.split() for l in out.splitlines() if l.startswith("code ")]
        self.assertEqual(empty_row[3], "-")  # prefill speed of a prompt of a few tokens is not shown
        self.assertEqual(half_row[3], "2000.0")
        self.assertIn("speculative decoding (MTP) on", err)

    def test_fill_takes_token_counts_and_leaves_room_for_the_answer(self):
        code, out, err = self.bench("--fill", "3000,100%", "--max-tokens", "1000")
        self.assertEqual(code, 0, err)
        res = self.saved()["results"]
        self.assertAlmostEqual(res[0]["prompt_tokens"], 3000, delta=200)
        self.assertIn("would not leave room for the answer", err)
        self.assertLessEqual(res[1]["prompt_tokens"], 20000 - 1000 - 500)
        self.assertEqual(self.srv.requests[1]["max_tokens"], 1000)

    def test_repetitions(self):
        code, out, err = self.bench("--fill", "0", "-r", "3")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.srv.requests), 4)  # the warm-up and three runs
        self.assertEqual(len(self.saved()["results"]), 3)

    def test_the_filler_is_the_same_at_every_run_and_does_not_repeat_itself(self):
        t = mod.filler_text(3000, "lorem")
        self.assertEqual(t, mod.filler_text(3000, "lorem"))
        self.assertEqual(len(t.split()), 3000)
        sentences = [s for s in t.replace("\n", " ").split(". ") if s]
        self.assertGreater(len(set(sentences)), 0.95 * len(sentences))
        code = mod.filler_text(3000, "code")
        self.assertEqual(code, mod.filler_text(3000, "code"))
        functions = code.split("\n\n\n")
        self.assertGreater(len(set(functions)), 0.95 * len(functions))
        compile(code, "filler", "exec")  # it reads as Python

    def test_both_tasks_each_with_its_own_prompt_and_filler(self):
        code, out, err = self.bench("--task", "code,lorem", "--fill", "0,2000")
        self.assertEqual(code, 0, err)
        res = self.saved()["results"]
        self.assertEqual([(r["task"], r["fill"]) for r in res],
                         [("code", "0"), ("code", "2000"), ("lorem", "0"), ("lorem", "2000")])
        self.assertEqual(len(self.srv.requests), 6)  # a warm-up per task, then four runs
        lorem_filled = self.srv.requests[5]["messages"][0]["content"]
        self.assertTrue(lorem_filled.endswith(mod.CHAT_TASKS["lorem"][0]))
        self.assertNotIn("def ", lorem_filled)
        for r in res[1::2]:
            self.assertAlmostEqual(r["prompt_tokens"], 2000, delta=200)

    def test_an_unknown_task(self):
        code, out, err = self.bench("--task", "poetry")
        self.assertIn("code, lorem", str(code))

    def test_a_bad_fill_and_a_percentage_without_a_known_context(self):
        code, out, err = self.bench("--fill", "half")
        self.assertIn("token counts or percentages", str(code))
        self.srv.ctx = None
        code, out, err = self.bench("--fill", "0,50%")
        self.assertIn("context size is not known", str(code))
        code, out, err = self.bench("--fill", "0,4000")
        self.assertEqual(code, 0, err)

    def test_a_paused_gate_is_a_message(self):
        self.srv.status = 423
        code, out, err = self.bench()
        self.assertIn("423", str(code))
        self.assertIn("openjail llm resume", str(code))

    def test_without_timings_the_speed_comes_from_the_token_count_and_the_clock(self):
        self.srv.timings = False
        code, out, err = self.bench("--fill", "0")
        self.assertEqual(code, 0, err)
        r = self.saved()["results"][0]
        self.assertEqual(r["generated_tokens"], 900)
        self.assertGreater(r["generation_per_second"], 0)
        self.assertIsNone(r["prompt_per_second"])

    def test_chat_and_batched_exclude_each_other(self):
        code, out, err = self.bench("--batched", "1,2")
        self.assertIn("choose one", str(code))

    def test_llama_bench_keeps_its_three_repetitions(self):
        a = mod.build_parser().parse_args(["llm", "bench"])
        self.assertIsNone(a.repetitions)
        self.assertFalse(a.chat)


if __name__ == "__main__":
    unittest.main()
