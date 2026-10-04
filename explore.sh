#!/usr/bin/env bash
# Answers open design questions. Needs the image (`./openjail build`). Paste the output back.
#   ./explore.sh probe          CLI surface, paths, env vars, service footprint, offline start
#   ./explore.sh join           does a second `docker exec` client share the container's service?
#   ./explore.sh config [DIR]   per-entry ro mounts vs OPENCODE_CONFIG_DIR, using your real config root
set -u
exec > >(tee "explore-${1:-help}.txt") 2>&1
IMG=${OPENJAIL_IMAGE:-openjail/opencode:latest}

setup() {
  W=$(mktemp -d)
  docker volume create openjail-explore-home >/dev/null
  docker volume create openjail-explore-tmp  >/dev/null
  COMMON=(--rm --init --user "$(id -u):$(id -g)" --read-only --cap-drop ALL
          --security-opt no-new-privileges:true -e HOME=/home/opencode -w /workspace
          -v "$W:/workspace" -v openjail-explore-home:/home/opencode -v openjail-explore-tmp:/tmp)
}
teardown() {
  docker volume rm -f openjail-explore-home openjail-explore-tmp >/dev/null
  rm -rf "$W"
}

PROBE='
section() { printf "\n== %s\n" "$*"; }
section version;  opencode --version
section help;     opencode --help 2>&1 | head -60
section "service help";  opencode service --help 2>&1 | head -30
section "debug help";    opencode debug --help 2>&1 | head -30
section paths;           opencode debug paths 2>&1
section "OPENCODE_* names inside the binary"
grep -aoE "OPENCODE_[A-Z0-9_]{3,}" "$(command -v opencode)" | sort -u
section writability
for d in "$HOME" "$HOME/.config/opencode" /tmp /workspace /usr/local/bin; do
  touch "$d/.w" 2>/dev/null && { echo "rw $d"; rm -f "$d/.w"; } || echo "ro $d"
done
section "service start and footprint"
touch /tmp/mark; sleep 1
timeout 30 opencode service start 2>&1 | tail -20
sleep 3
echo "-- new files";     find "$HOME" /tmp -newer /tmp/mark -not -path "*/node_modules/*" 2>/dev/null | head -50
echo "-- listeners";     awk "NR>1 && \$4==\"0A\"{print \$2}" /proc/net/tcp /proc/net/tcp6
echo "-- processes";     ps aux | grep -i "[o]pencode"
'

probe() {
  setup
  docker run "${COMMON[@]}" -i "$IMG" bash -s <<<"$PROBE"
  echo; echo "== offline start (--network none)"
  docker run "${COMMON[@]}" --network none "$IMG" bash -c \
    'opencode --version; opencode debug paths >/dev/null && echo paths-ok; timeout 20 opencode service start 2>&1 | tail -5'
  teardown
}

join() {
  setup
  C=openjail-explore-join
  docker run -d --name "$C" "${COMMON[@]}" "$IMG" sleep 900 >/dev/null
  x() { docker exec "$C" "$@"; }
  for c in serve run pair api plugin; do echo; echo "== opencode $c --help"; x opencode "$c" --help 2>&1 | head -25; done
  echo; echo "== exec 1: service start";  x opencode service start 2>&1 | tail -5
  echo "== exec 2: service status";      x opencode service status 2>&1 | tail -10
  echo "== exec 3: service.json";        x bash -c 'cat ~/.local/state/opencode/service.json; echo; cat ~/.config/opencode/service.json'
  echo "== exec 4: run via --server (explicit)"; x timeout 60 opencode run --help >/dev/null 2>&1
  echo "== exec 5: plain run (does it reuse the service?)"
  x timeout 60 opencode run "reply with the single word ok" 2>&1 | tail -5
  echo "== processes (expect ONE serve --service)"; x bash -c 'ps -eo pid,args | grep "[o]pencode"'
  echo "== service stop, then plain run (does it auto-start one?)"
  x opencode service stop 2>&1 | tail -3
  x timeout 60 opencode run "reply with the single word ok" 2>&1 | tail -5
  x bash -c 'ps -eo pid,args | grep "[o]pencode"'
  docker rm -f "$C" >/dev/null
  teardown
}

config() {
  R=$(realpath "${1:-$HOME/.config/opencode}")
  echo "== config root layout: $R"; ls -la "$R"
  setup
  inspect='echo "-- paths"; opencode debug paths | grep -E "^(config|home) "
echo "-- config sources"; opencode debug config 2>&1 | head -40
echo "-- agents"; opencode debug agents 2>&1 | head -40
echo "-- ~/.config/opencode"; ls -la ~/.config/opencode
touch ~/.config/opencode/.w 2>/dev/null && echo "config dir writable" || echo "config dir NOT writable"'
  echo; echo "######## A: per-entry ro mounts (current openjail)"
  docker run "${COMMON[@]}" "$IMG" mkdir -p /home/opencode/.config/opencode
  M=(); for e in "$R"/*; do M+=(-v "$(realpath "$e"):/home/opencode/.config/opencode/$(basename "$e"):ro"); done
  docker run "${COMMON[@]}" "${M[@]}" "$IMG" bash -c "$inspect"
  echo; echo "######## B: root ro at /openjail/config + OPENCODE_CONFIG_DIR"
  docker run "${COMMON[@]}" -v "$R:/openjail/config:ro" -e OPENCODE_CONFIG_DIR=/openjail/config "$IMG" bash -c "$inspect"
  teardown
}

case ${1:-} in
  probe)  probe ;;
  join)   join ;;
  config) config "${2:-}" ;;
  *) echo "usage: $0 probe|join|config [DIR]"; exit 2 ;;
esac
