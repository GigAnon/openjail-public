#!/usr/bin/env python3
"""Scripted OpenAI-compatible chat server for the pi tests: answers with the tool calls and texts a scenario lists,
records every request. Standard library only.

    fake_openai.py --port 18080 --scenario s.json --record requests.jsonl

Scenario: {"rules": [{"match": "TEXT", "replies": [REPLY, ...]}, ...]}. Each request goes to the first rule whose
"match" occurs in its system prompt, or whose "match_msg" occurs in any of its messages (a rule with neither takes
everything else), and takes that rule's next reply; a rule with no replies left answers "done." (with "repeat": true,
its last reply again). A REPLY is {"text": "..."} or {"tool": NAME, "args": {...}}; either may add
"reasoning": ["piece", ...], streamed first as reasoning_content deltas (llama-server's field), "delay" seconds apart;
"text" may be a list of pieces, streamed the same way.
Recorded per request: the rule, the tools offered, the last message (role and text, truncated).
"""
import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=18080)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--scenario", required=True)
    p.add_argument("--record", required=True)
    a = p.parse_args()
    rules = json.load(open(a.scenario))["rules"]
    lock = threading.Lock()
    calls = [0]

    def text_of(content):
        if isinstance(content, str):
            return content
        return " ".join(c.get("text", "") for c in content or [] if isinstance(c, dict))

    def pick(body):
        msgs = body.get("messages", [])
        system = " ".join(text_of(m.get("content")) for m in msgs if m.get("role") in ("system", "developer"))
        every = " ".join(text_of(m.get("content")) for m in msgs)
        for i, r in enumerate(rules):
            if "match" in r and r["match"] not in system or "match_msg" in r and r["match_msg"] not in every:
                continue
            return i, r
        return -1, {"replies": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.rstrip("/").endswith("/models"):
                return self.send(200, {"object": "list", "data": [{"id": "fake", "object": "model"}]})
            self.send(200 if self.path == "/health" else 404, {"status": "ok"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            with lock:
                i, rule = pick(body)
                if rule.get("repeat") and len(rule["replies"]) == 1:
                    reply = rule["replies"][0]
                else:
                    reply = rule["replies"].pop(0) if rule["replies"] else {"text": "done."}
                calls[0] += 1
                n = calls[0]
                last = (body.get("messages") or [{}])[-1]
                with open(a.record, "a") as f:
                    f.write(json.dumps({"n": n, "rule": rule.get("name", i), "reply": reply,
                                        "tools": sorted(t.get("function", {}).get("name", "") for t in body.get("tools") or []),
                                        "last_role": last.get("role"),
                                        "last": text_of(last.get("content"))[:2000],
                                        "images": sum(1 for m in body.get("messages", []) if isinstance(m.get("content"), list)
                                                      for c in m["content"] if isinstance(c, dict) and c.get("type") == "image_url"),
                                        "system": " ".join(text_of(m.get("content")) for m in body.get("messages", [])
                                                           if m.get("role") in ("system", "developer"))[:50000]}) + "\n")
            if "tool" in reply:
                msg = {"role": "assistant", "content": None,
                       "tool_calls": [{"index": 0, "id": f"call_{n}", "type": "function",
                                       "function": {"name": reply["tool"], "arguments": json.dumps(reply["args"])}}]}
                finish = "tool_calls"
            else:
                msg, finish = {"role": "assistant", "content": reply["text"]}, "stop"
            usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
            base = {"id": f"chatcmpl-{n}", "created": int(time.time()), "model": body.get("model", "fake")}
            if not body.get("stream"):
                return self.send(200, {**base, "object": "chat.completion",
                                       "choices": [{"index": 0, "message": msg, "finish_reason": finish}], "usage": usage})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def ev(obj):
                self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")

            chunk = {**base, "object": "chat.completion.chunk"}
            for piece in reply.get("reasoning", []):
                ev({**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": piece},
                                          "finish_reason": None}]})
                self.wfile.flush()
                time.sleep(reply.get("delay", 0.5))
            if isinstance(msg.get("content"), list):  # "text": [pieces]: streamed "delay" seconds apart
                for piece in msg["content"]:
                    ev({**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": piece}, "finish_reason": None}]})
                    self.wfile.flush()
                    time.sleep(reply.get("delay", 0.5))
            else:
                ev({**chunk, "choices": [{"index": 0, "delta": msg, "finish_reason": None}]})
            ev({**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
            ev({**chunk, "choices": [], "usage": usage})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    srv = ThreadingHTTPServer((a.host, a.port), H)
    print(f"fake openai on {a.host}:{a.port}", file=sys.stderr, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
