#!/bin/bash
# Inside the test box, as the unprivileged user: openjail on rootless Podman. One line per check, exit 1 on any FAIL.
set -u
O=/opt/openjail/openjail
unset OPENJAIL_ENGINE  # the automatic choice must pick rootless Podman
pass=0 fail=0
ok()  { pass=$((pass + 1)); echo "PASS  $*"; }
bad() { fail=$((fail + 1)); echo "FAIL  $*"; }
check() { local what=$1; shift; if out=$("$@" 2>&1); then ok "$what"; else bad "$what: $(echo "$out" | tail -2 | tr '\n' ' ')"; fi; }

. /etc/os-release
echo "--- $PRETTY_NAME, $(podman --version), runtime $(podman info -f '{{.Host.OCIRuntime.Name}}'),"\
     "cgroup $(podman info -f '{{.Host.CgroupsVersion}}'), network $(podman info -f '{{.Host.NetworkBackend}}' 2>/dev/null)"
cd ~ && rm -rf j && $O init j >/dev/null && cd j/workspace || exit 1
echo "--- doctor"; $O doctor 2>&1 | grep -E '^(PASS|WARN|FAIL|INFO)' | grep -vE 'config root|git identity|providers|opencode config'
check "engine chosen automatically: rootless Podman" sh -c "$O doctor 2>&1 | grep -q 'engine: rootless Podman found'"
check "serve" $O serve
check "list shows the container" sh -c "$O list | grep -q 'server'"
check "info: JSON, podman, container running with the current config" python3 -c '
import json, subprocess, sys
d = json.loads(subprocess.run([sys.argv[1], "info", "--json"], capture_output=True, text=True).stdout)
assert d["engine"]["name"] == "podman" and d["running"] and d["running"][0]["current_config"] is True, d' "$O"
check "runs as the caller's uid" test "$($O exec id -u 2>/dev/null)" = "$(id -u)"
check "file written in /workspace belongs to the caller" sh -c "$O exec touch /workspace/f && test \$(stat -c %u ~/j/workspace/f) = $(id -u)"
check "home is writable and executable" $O exec sh -c 'cp /bin/true $HOME/t && $HOME/t'
if ! $O exec true >/dev/null 2>&1; then bad "new user namespaces in the container: no container"
elif $O exec unshare -U true >/dev/null 2>&1; then bad "new user namespaces in the container: allowed"
else ok "new user namespaces in the container: blocked"; fi
check "threads and git work" $O exec sh -c 'python3 -c "import threading as t; x=t.Thread(target=lambda: 0); x.start(); x.join()" && git init -q /tmp/g'
check "host.docker.internal resolves" $O exec getent hosts host.docker.internal
# a server on the "host" (this box), as the LLM would be: on all addresses, then on loopback only
python3 -m http.server 18080 --bind 0.0.0.0 >/dev/null 2>&1 & srv=$!
python3 -m http.server 18081 --bind 127.0.0.1 >/dev/null 2>&1 & lo=$!
sleep 1
check "host server on 0.0.0.0 reachable via host.docker.internal" $O exec curl -sf -m 5 -o /dev/null http://host.docker.internal:18080/
if $O exec curl -sf -m 5 -o /dev/null http://host.docker.internal:18081/ 2>/dev/null; then
    echo "INFO  host server on 127.0.0.1 only: reachable too (rootless networking forwards to the host's loopback)"
else
    echo "INFO  host server on 127.0.0.1 only: not reachable (expected, as with Docker)"
fi
kill $srv $lo 2>/dev/null
check "opencode service answers" sh -c "$O exec opencode service status | grep -q http"
check "logs" $O logs -n 1
echo "--- audit (FAIL and HOST lines)"
$O audit --json > ~/audit.json 2>/dev/null; python3 - ~/audit.json <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except ValueError:
    sys.exit(print("      (audit --json printed no JSON)"))
for r in d["results"]:
    if r["level"] in ("FAIL", "HOST"):
        print(f"      {r['id']:6}{r['level']:5} {r['what']}" + (f": {r['detail']}" if r["detail"] else ""))
print("      counts:", d["counts"])
PY
check "audit has no FAIL" python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["counts"].get("FAIL", 0) != 0)' ~/audit.json
check "reload" $O reload
check "stop" $O stop
check "no container left" test -z "$(podman ps -q)"
before=$(podman image ls --format '{{.Repository}}:{{.Tag}}' | sort)
check "export" sh -c "cd ~ && $O export -o ~/b.tar >/dev/null 2>&1 && tar xf ~/b.tar -C ~ openjail-bundle/images.tar.gz"
check "exported names are Docker's (openjail/opencode:...)" sh -c "zcat ~/openjail-bundle/images.tar.gz | tar xO manifest.json | grep -q '\"openjail/opencode:latest\"\\|\"docker.io/openjail/opencode:latest\"'"
check "export left no temporary tags" test "$(podman image ls --format '{{.Repository}}:{{.Tag}}' | sort)" = "$before"
echo "--- $pass passed, $fail failed"
[ "$fail" = 0 ]
