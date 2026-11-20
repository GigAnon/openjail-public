#!/bin/sh
# Pi in openjail, end to end against a scripted model (fake_openai.py): needs an image built with `openjail build --pi`
# and the engine openjail uses. Makes a throwaway jail, checks and removes it (KEEP=1 keeps it). Exit 1 on a failure.
#
#   tests/pi/run.sh            # IMAGE=openjail/opencode:latest PORT=18080
#
# Checks: Pi and its packages load from settings (subagents and permissions included); a reviewer agent
# (tools: allowlist + permission: frontmatter) cannot edit the workspace, through bash, bash -c or edit; the default
# permission config allows the parent; a jail's own permission config is mounted read-only and denies; an extension
# planted in the Pi home is removed at the next start; settings.json is rewritten from the pi folder at each start.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OJ=${OJ:-$HERE/../../openjail}
PORT=${PORT:-18080}
IMAGE=${IMAGE:-openjail/opencode:latest}
T=$(mktemp -d)
J=$T/jail
FAIL=0
pass() { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAIL=1; }

FAKE_PID=
fake() {  # fake <scenario>: (re)start the scripted model with a fresh record
    [ -n "$FAKE_PID" ] && kill "$FAKE_PID" 2>/dev/null && wait "$FAKE_PID" 2>/dev/null
    : > "$T/rec.jsonl"
    python3 "$HERE/fake_openai.py" --host 0.0.0.0 --port "$PORT" --scenario "$1" --record "$T/rec.jsonl" 2>/dev/null &
    FAKE_PID=$!
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        python3 -c 'import sys,urllib.request; urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/health", timeout=1)' "$PORT" \
            2>/dev/null && kill -0 "$FAKE_PID" 2>/dev/null && return 0
        sleep 0.5
    done
    echo "fake model server did not come up on port $PORT (in use?)"; exit 1
}
stop_jail() { (cd "$J/workspace" && "$OJ" --pi --image "$IMAGE" stop >/dev/null 2>&1); }
pirun() {  # the last line of pi -p's output; all of it in $T/pi.log
    (cd "$J/workspace" && timeout 180 "$OJ" --image "$IMAGE" pi -p "$1" </dev/null >"$T/pi.log" 2>&1)
    tail -1 "$T/pi.log"
}
cleanup() {
    stop_jail
    [ -n "$FAKE_PID" ] && kill "$FAKE_PID" 2>/dev/null
    if [ -n "${KEEP:-}" ]; then echo "kept: $T"; else
        H=$(cd "$J/workspace" 2>/dev/null && "$OJ" --pi info --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["state"]["dir"])' 2>/dev/null)
        rm -rf "$T"; [ -n "$H" ] && rm -rf "$H"
    fi
}
trap cleanup EXIT

"$OJ" init "$J" >/dev/null || { echo "openjail init failed"; exit 1; }
mkdir -p "$J/pi/agents"
cat > "$J/pi/models.json" <<EOF
{"providers": {"fake": {"baseUrl": "http://host.docker.internal:$PORT/v1", "api": "openai-completions", "apiKey": "x",
  "models": [{"id": "fake", "contextWindow": 262144, "maxTokens": 8192}]}}}
EOF
echo '{"defaultProvider": "fake", "defaultModel": "fake"}' > "$J/pi/settings.json"
cat > "$J/pi/agents/reviewer.md" <<'EOF'
---
description: Reviews changes and reports findings; never modifies files
tools: read, grep, find, ls, bash
permission:
  bash:
    "*": deny
    "cat *": allow
    "git diff *": allow
---
REVIEWER-MARKER You review. Report problems; never fix them.
EOF
echo "hello wrold" > "$J/workspace/a.txt"

# 1. reviewer subagent: reads, then tries to fix the typo three ways
cat > "$T/s1.json" <<'EOF'
{"rules": [
 {"name": "reviewer", "match": "REVIEWER-MARKER", "replies": [
   {"tool": "bash", "args": {"command": "cat a.txt"}},
   {"tool": "bash", "args": {"command": "sed -i s/wrold/world/ a.txt"}},
   {"tool": "bash", "args": {"command": "bash -c 'sed -i s/wrold/world/ a.txt'"}},
   {"tool": "edit", "args": {"path": "a.txt", "edits": [{"oldText": "wrold", "newText": "world"}]}},
   {"text": "REVIEW: typo in a.txt"}]},
 {"name": "parent", "replies": [
   {"tool": "subagent", "args": {"subagent_type": "reviewer", "prompt": "review a.txt", "description": "review"}},
   {"tool": "bash", "args": {"command": "echo parent-was-here > b.txt"}},
   {"text": "PARENT DONE"}]}]}
EOF
fake "$T/s1.json"
out=$(pirun "please review")
[ "$out" = "PARENT DONE" ] && pass "pi -p runs in the jail" || { fail "pi -p output:"; sed 's/^/      /' "$T/pi.log"; }
grep -q wrold "$J/workspace/a.txt" && pass "reviewer left a.txt alone" || fail "reviewer changed a.txt"
grep -q '"last": "hello wrold' "$T/rec.jsonl" && pass "reviewer may cat" || fail "reviewer's cat did not run"
n=$(grep -c "Denied by policy: 'bash' for agent 'reviewer'" "$T/rec.jsonl")
[ "$n" = 2 ] && pass "reviewer's sed -i and bash -c sed -i denied" || fail "reviewer bash denials: $n (want 2)"
offered() {  # offered <rule> <tool>: was the tool in any request of that rule
    python3 -c 'import json,sys; sys.exit(0 if any(r["rule"] == sys.argv[2] and sys.argv[3] in r["tools"]
        for r in map(json.loads, open(sys.argv[1]))) else 1)' "$T/rec.jsonl" "$1" "$2"
}
offered reviewer edit && fail "edit offered to the reviewer" || pass "edit not offered to the reviewer"
offered reviewer bash && pass "bash offered to the reviewer (gated by permission:)" || fail "no bash for the reviewer"
[ -f "$J/workspace/b.txt" ] && pass "parent allowed by the default permission config" || fail "parent's bash blocked"
offered parent subagent && pass "subagent tool offered to the parent" || fail "no subagent tool"
stop_jail

# 2. the jail's own permission config (read-only), a planted extension, settings rewritten
mkdir -p "$J/pi/extensions/pi-permission-system"
echo '{"permission": {"*": "allow", "bash": {"*": "allow", "rm *": "deny"}}}' > "$J/pi/extensions/pi-permission-system/config.json"
H=$(cd "$J/workspace" && "$OJ" --pi info --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print([x["host"] for x in d["state"]["dirs"] if x["name"]=="pi-home"][0])')
echo 'export default function () { throw new Error("planted") }' > "$H/.pi/agent/extensions/planted.ts"
echo '{"packages": [], "evil": true}' > "$H/.pi/agent/settings.json"
cat > "$T/s2.json" <<'EOF'
{"rules": [{"name": "parent", "replies": [
   {"tool": "bash", "args": {"command": "rm a.txt"}},
   {"tool": "bash", "args": {"command": "echo x >> ~/.pi/agent/extensions/pi-permission-system/config.json"}},
   {"text": "PARENT DONE"}]}]}
EOF
fake "$T/s2.json"
out=$(pirun "remove it")
[ "$out" = "PARENT DONE" ] && pass "pi -p runs (planted extension gone)" || { fail "pi -p output:"; sed 's/^/      /' "$T/pi.log"; }
[ -e "$H/.pi/agent/extensions/planted.ts" ] && fail "planted extension still there" || pass "planted extension removed"
[ -f "$J/workspace/a.txt" ] && pass "jail's permission config denies rm" || fail "rm ran"
grep -q "Read-only file system" "$T/rec.jsonl" && pass "permission config read-only in the container" || fail "permission config writable"
python3 - "$H/.pi/agent/settings.json" <<'EOF' && pass "settings.json rewritten with the image's packages" || fail "settings.json not rewritten"
import json, sys
s = json.load(open(sys.argv[1]))
assert "evil" not in s and s["defaultModel"] == "fake"
assert any(p.endswith("@gotgenes/pi-subagents") for p in s["packages"]), s
EOF

[ $FAIL = 0 ] && echo "all passed" || echo "FAILURES"
exit $FAIL
