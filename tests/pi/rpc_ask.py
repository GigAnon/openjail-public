#!/usr/bin/env python3
"""Run one prompt through `pi --mode rpc` (any command line that ends up there, e.g. `openjail pi --mode rpc`), answer
every select prompt (permission asks) with ANSWER, print each prompt's first title line, stop when the run settles.

    rpc_ask.py ANSWER PROMPT -- COMMAND...      exit 0 if it settled within the timeout ($RPC_TIMEOUT, 60 s)
"""
import json
import os
import select
import subprocess
import sys
import time


def main():
    if "--" not in sys.argv or sys.argv.index("--") != 3:
        sys.exit(__doc__)
    answer, prompt, cmd = sys.argv[1], sys.argv[2], sys.argv[4:]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    p.stdin.write(json.dumps({"type": "prompt", "id": "p1", "message": prompt}) + "\n")
    p.stdin.flush()
    end, settled = time.time() + float(os.environ.get("RPC_TIMEOUT", "60")), False
    while time.time() < end and not settled:
        if not select.select([p.stdout], [], [], 1)[0]:
            continue
        line = p.stdout.readline()
        if not line:
            break
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "extension_ui_request" and ev.get("method") == "select":
            print("ASK " + ev.get("title", "").splitlines()[0], flush=True)
            p.stdin.write(json.dumps({"type": "extension_ui_response", "id": ev["id"], "value": answer}) + "\n")
            p.stdin.flush()
        settled = ev.get("type") == "agent_settled"
    p.kill()
    print("SETTLED" if settled else "TIMEOUT")
    sys.exit(0 if settled else 1)


if __name__ == "__main__":
    main()
