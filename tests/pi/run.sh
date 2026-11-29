#!/bin/sh
# Pi in openjail, end to end against a scripted model (fake_openai.py): needs an image built with `openjail build --pi`
# and the engine openjail uses. Makes a throwaway jail, checks and removes it (KEEP=1 keeps it). Exit 1 on a failure.
#
#   tests/pi/run.sh            # IMAGE=openjail/opencode:latest PORT=18080
#
# Checks: Pi and its packages load from settings (subagents and permissions included); a reviewer agent
# (tools: allowlist + permission: frontmatter), nested under a lead agent (allowed_subagents), cannot edit the
# workspace, through bash, bash -c or edit; subagents run in the foreground by default; an `ask` rule in the nested
# reviewer reaches the top-level session (`pi --mode rpc`), answered yes then no; the default permission config allows
# the parent; a jail's own permission config is mounted read-only and denies; an extension planted in the Pi home is
# removed at the next start; settings.json is rewritten from the pi folder at each start.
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
  "models": [{"id": "fake", "input": ["text", "image"], "contextWindow": 262144, "maxTokens": 8192}]}}}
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
    "git log *": ask
---
REVIEWER-MARKER You review. Report problems; never fix them.
EOF
cat > "$J/pi/agents/lead.md" <<'EOF'
---
description: Leads a review by delegating to reviewers
allowed_subagents: reviewer
tools: read, grep, find, ls
---
LEAD-MARKER You delegate reviews.
EOF
echo "hello wrold" > "$J/workspace/a.txt"

# 1. nested: parent -> lead -> reviewer, which reads, then tries to fix the typo three ways
cat > "$T/s1.json" <<'EOF'
{"rules": [
 {"name": "reviewer", "match": "REVIEWER-MARKER", "replies": [
   {"tool": "bash", "args": {"command": "cat a.txt"}},
   {"tool": "bash", "args": {"command": "sed -i s/wrold/world/ a.txt"}},
   {"tool": "bash", "args": {"command": "bash -c 'sed -i s/wrold/world/ a.txt'"}},
   {"tool": "edit", "args": {"path": "a.txt", "edits": [{"oldText": "wrold", "newText": "world"}]}},
   {"text": "REVIEW: typo in a.txt"}]},
 {"name": "lead", "match": "LEAD-MARKER", "replies": [
   {"tool": "Agent", "args": {"subagent_type": "reviewer", "prompt": "review a.txt", "description": "review"}},
   {"text": "LEAD: reviewer found a typo"}]},
 {"name": "parent", "replies": [
   {"tool": "Agent", "args": {"subagent_type": "lead", "prompt": "lead a review of a.txt", "description": "lead"}},
   {"tool": "bash", "args": {"command": "echo parent-was-here > b.txt"}},
   {"text": "PARENT DONE"}]}]}
EOF
echo "AGENTS-MD-MARKER project rules" > "$J/workspace/AGENTS.md"
mkdir -p "$J/pi/skills/probe-skill"
printf -- '---\nname: probe-skill\ndescription: SKILL-LIST-MARKER a probe skill\n---\nbody\n' > "$J/pi/skills/probe-skill/SKILL.md"
fake "$T/s1.json"
out=$(pirun "please review")
sysof() { python3 -c 'import json,sys; print(next((r["system"] for r in map(json.loads, open(sys.argv[1])) if r["rule"] == sys.argv[2]), ""))' "$T/rec.jsonl" "$1"; }
sysof reviewer | grep -q SKILL-LIST-MARKER && pass "a nested subagent's prompt lists the skills" || fail "no skills list in the reviewer's prompt"
if grep -q pi-subagents-hub <<<"$(docker image inspect -f '{{index .Config.Labels "openjail.pi.packages"}}' "$IMAGE")"; then
    sysof reviewer | grep -q AGENTS-MD-MARKER && pass "hub: a nested subagent's prompt has AGENTS.md" || fail "hub: no AGENTS.md in the reviewer's prompt"
fi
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
offered parent Agent && pass "Agent tool offered to the parent" || fail "no Agent tool"
offered lead Agent && pass "nested Agent tool offered to the lead (allowed_subagents)" || fail "no nested Agent tool for the lead"
offered lead bash || offered lead edit || offered lead write && fail "lead offered bash/edit/write despite tools:" \
    || pass "lead read-only (tools:) yet keeps Agent"
offered reviewer Agent && fail "Agent tool offered to the reviewer" || pass "no Agent tool for the reviewer"
grep -q '"last": "Agent completed.*LEAD: reviewer found a typo' "$T/rec.jsonl" \
    && pass "subagents ran in the foreground (result inline)" || fail "lead's result not returned inline"
H=$(cd "$J/workspace" && "$OJ" --pi info --json | python3 -c 'import json,sys; d=json.load(sys.stdin); print([x["host"] for x in d["state"]["dirs"] if x["name"]=="pi-home"][0])')
python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); sys.exit(0 if s.get("backgroundByDefault") is False else 1)' \
    "$H/.pi/agent/subagents.json" && pass "default subagents.json (foreground by default) in the Pi home" \
    || fail "no default subagents.json"
if grep -q pi-subagents-hub <<<"$(docker image inspect -f '{{index .Config.Labels "openjail.pi.packages"}}' "$IMAGE")"; then
    python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); sys.exit(0 if (s.get("evictAfterMinutes"), s.get("fleetLingerSeconds"), s.get("generatedNames")) == (4320, 259200, False) else 1)' \
        "$H/.pi/agent/subagents.json" && pass "hub keeps finished agents 72 h, no generated names (subagents.json)" || fail "hub defaults not in subagents.json"
fi

# 1b. an ask rule in the nested reviewer, answered from the top-level session's UI (RPC), yes then no
cat > "$T/s1b.json" <<'EOF'
{"rules": [
 {"name": "reviewer", "match": "REVIEWER-MARKER", "replies": [{"tool": "bash", "args": {"command": "git log -1"}}, {"text": "REVIEW DONE"}]},
 {"name": "lead", "match": "LEAD-MARKER", "replies": [
   {"tool": "Agent", "args": {"subagent_type": "reviewer", "prompt": "review", "description": "review"}}, {"text": "LEAD DONE"}]},
 {"name": "parent", "replies": [
   {"tool": "Agent", "args": {"subagent_type": "lead", "prompt": "lead", "description": "lead"}}, {"text": "PARENT DONE"}]}]}
EOF
for ans in Yes No; do
    fake "$T/s1b.json"
    asks=$(cd "$J/workspace" && "$HERE/rpc_ask.py" "$ans" "go" -- "$OJ" --image "$IMAGE" pi --mode rpc --no-session 2>&1)
    seen=$(python3 -c 'import json,sys; r=[x for x in map(json.loads, open(sys.argv[1])) if x["rule"] == "reviewer"]; print(r[1]["last"][:200] if len(r) > 1 else "")' "$T/rec.jsonl")
    if echo "$asks" | grep -q "^ASK Permission Required (Subagent)" && echo "$asks" | grep -q SETTLED; then
        pass "nested reviewer's ask reached the top-level session (answered $ans)"
    else
        fail "nested ask ($ans): $asks"
    fi
    if [ "$ans" = Yes ]; then
        echo "$seen" | grep -q "denied" && fail "approved git log still denied: $seen" || pass "approved: git log ran"
    else
        echo "$seen" | grep -q "user denied" && pass "refused: git log denied" || fail "refused git log: $seen"
    fi
done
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
assert any(p.endswith(("@tintinweb/pi-subagents", "pi-subagents-hub")) for p in s["packages"]), s
EOF
# a subagent reads an image over the model's limits (2048 px wide) and a BMP: both reach the model, shrunk or converted
# (Pi's own read does it for tintinweb's subagents; the hub's pi-durable read needs openjail's build of the hub)
python3 "$HERE/make_images.py" "$J/workspace/wide.png" "$J/workspace/pic.bmp"
printf -- '---\ndescription: looks at images\ntools: read\n---\nLOOKER-MARKER look at images.\n' > "$J/pi/agents/looker.md"
cat > "$T/s3.json" <<'EOF'
{"rules": [
 {"name": "looker", "match": "LOOKER-MARKER", "replies": [{"tool": "read", "args": {"path": "wide.png"}}, {"tool": "read", "args": {"path": "pic.bmp"}}, {"text": "seen"}]},
 {"name": "parent", "replies": [{"tool": "Agent", "args": {"subagent_type": "looker", "description": "look", "prompt": "go"}}, {"text": "PARENT DONE"}]}]}
EOF
fake "$T/s3.json"
out=$(pirun "look")
if python3 -c 'import json, sys; sys.exit(0 if max([r["images"] for r in map(json.loads, open(sys.argv[1])) if r["rule"] == "looker"] or [0]) == 2 else 1)' "$T/rec.jsonl"; then
    pass "a subagent's read sends a too-wide PNG and a BMP to the model"
else
    fail "subagent image read: $(grep -o 'is an image[^<]*' "$T/rec.jsonl" | head -2)"
fi
rm -f "$J/workspace/wide.png" "$J/workspace/pic.bmp" "$J/pi/agents/looker.md"
echo '{}' > "$J/pi/config.json"; touch "$J/pi/.tool-state"
w=$(cd "$J/workspace" && "$OJ" --pi doctor 2>&1)
if echo "$w" | grep -q "pi/config.json: Pi does not read it" && ! echo "$w" | grep -q ".tool-state"; then
    pass "doctor flags a stray pi/config.json (not dotfiles)"
else
    fail "stray file check: $(echo "$w" | grep 'pi config')"
fi
rm -f "$J/pi/config.json" "$J/pi/.tool-state"

# Vendored themes (images built with them): openjail's default in the generated settings, Pi's own loader finds it
# with no diagnostics, and a theme named in the jail's settings.json wins.
if docker image inspect "$IMAGE" -f '{{index .Config.Labels "openjail.pi.themes"}}' | grep -q awesome-pi-themes; then
    cp "$J/pi/settings.json" "$T/settings.bak" 2>/dev/null
    (cd "$J/workspace" && "$OJ" --pi --image "$IMAGE" exec true >/dev/null 2>&1)
    stop_jail; (cd "$J/workspace" && "$OJ" --pi --image "$IMAGE" serve >/dev/null 2>&1)
    probe=$(cd "$J/workspace" && "$OJ" --pi exec node --input-type=module -e '
const { DefaultResourceLoader, SettingsManager } = await import("/opt/openjail/pi/node_modules/@earendil-works/pi-coding-agent/dist/index.js");
const agentDir = process.env.HOME + "/.pi/agent", sm = SettingsManager.create("/workspace", agentDir);
const rl = new DefaultResourceLoader({ cwd: "/workspace", agentDir, settingsManager: sm, noExtensions: true });
await rl.reload(); const { themes, diagnostics } = rl.getThemes();
console.log(sm.getTheme(), themes.some(t => t.name === sm.getTheme()), diagnostics.length);' 2>&1)
    [ "$probe" = "verdigris-nocturne true 0" ] && pass "default theme verdigris-nocturne, loaded by Pi, no diagnostics" \
        || fail "theme probe: $probe"
    python3 -c 'import json,sys; p=sys.argv[1]; s=json.load(open(p)) if __import__("os").path.exists(p) else {}; s["theme"]="dark"; json.dump(s,open(p,"w"))' "$J/pi/settings.json"
    stop_jail; (cd "$J/workspace" && "$OJ" --pi --image "$IMAGE" serve >/dev/null 2>&1)
    got=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["theme"])' "$H/.pi/agent/settings.json")
    [ "$got" = dark ] && pass "a theme in the jail's settings.json wins" || fail "user theme: got $got"
    if [ -f "$T/settings.bak" ]; then cp "$T/settings.bak" "$J/pi/settings.json"; else rm -f "$J/pi/settings.json"; fi
    stop_jail
fi

# `openjail pi` in tmux (images built with it): Pi outlives its terminal, a plain `openjail pi` reattaches, --new and
# arguments open another Pi window, --list shows them, print mode bypasses tmux, stop says what it ends.
if docker image inspect "$IMAGE" -f '{{index .Config.Labels "openjail.tmux"}}' | grep -q 1; then
    stop_jail
    tty() { (cd "$J/workspace" && timeout -s KILL "$1" script -qc "stty cols 120 rows 40; $2" /dev/null >/dev/null 2>&1); }
    nwin() { (cd "$J/workspace" && "$OJ" --pi pi --list 2>/dev/null) | grep -c running; }
    tty 12 "'$OJ' --pi --image '$IMAGE' pi"
    [ "$(nwin)" = 1 ] && pass "tmux: Pi keeps running after its terminal is killed" || fail "tmux: $(nwin) windows after the first start"
    tty 8 "'$OJ' --pi pi"
    [ "$(nwin)" = 1 ] && pass "tmux: a plain openjail pi reattaches (no new window)" || fail "tmux: reattach made $(nwin) windows"
    tty 8 "'$OJ' --pi pi --new"; tty 8 "'$OJ' --pi pi --continue"
    [ "$(nwin)" = 3 ] && pass "tmux: --new and arguments open more Pi windows" || fail "tmux: $(nwin) windows after --new, --continue"
    v=$(cd "$J/workspace" && "$OJ" --pi pi --version 2>&1 | tail -1)
    echo "$v" | grep -qE '^[0-9]+\.[0-9]+' && pass "tmux: print-mode options bypass tmux" || fail "tmux: --version gave $v"
    w=$(cd "$J/workspace" && "$OJ" --pi stop 2>&1)
    echo "$w" | grep -q "ending 3 Pi window" && pass "tmux: stop says which Pi windows end" || fail "tmux: stop said $w"
fi

[ $FAIL = 0 ] && echo "all passed" || echo "FAILURES"
exit $FAIL
