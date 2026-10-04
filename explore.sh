#!/usr/bin/env bash
# Answers the open design questions. Paste the output back.
#   ./explore.sh discover   host side: which latest-version source works (before the first build)
#   ./explore.sh probe      throwaway hardened container: CLI surface, paths, env vars,
#                           service discovery, writability, offline start (after `openjail build`)
set -u
exec > >(tee "explore-${1:-help}.txt") 2>&1
IMG=${OPENJAIL_IMAGE:-openjail/opencode:latest}

discover() {
  echo "== npm latest";    curl -sS -m 20 https://registry.npmjs.org/opencode-ai/latest | head -c 400; echo
  echo "== npm dist-tags"; curl -sS -m 20 https://registry.npmjs.org/-/package/opencode-ai/dist-tags; echo
  echo "== installer: version-ish lines"
  curl -fsSL -m 20 https://opencode.ai/v2/install | grep -nEi 'version|files/bin|sha|checksum' | head -40
  echo "== installer: version resolution (lines 160-215)"
  curl -fsSL -m 20 https://opencode.ai/v2/install | sed -n '160,215p'
  echo "== binary reachable (2.0.6)"
  curl -sSI -m 20 https://opencode.ai/files/bin/2.0.6/opencode-linux-x64.tar.gz | head -5
}

PROBE='
section() { printf "\n== %s\n" "$*"; }
section version;  opencode --version
section help;     opencode --help 2>&1 | head -60
section "subcommands present (help exits 0)?"
for c in serve attach pair service run mini web debug; do
  printf "%s: " "$c"; opencode "$c" --help >/dev/null 2>&1 && echo yes || echo no/err
done
section "service help";  opencode service --help 2>&1 | head -30
section "debug help";    opencode debug --help 2>&1 | head -30
section paths;           opencode debug paths 2>&1
section "OPENCODE_* names inside the binary"
grep -aoE "OPENCODE_[A-Z0-9_]{3,}" "$(command -v opencode)" | sort -u
section "other env names inside the binary"
grep -aoE "\b(XDG_[A-Z_]+|HTTPS?_PROXY|NO_PROXY)\b" "$(command -v opencode)" | sort -u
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
section "second client: does it connect to the running service?"
timeout 30 opencode run "reply with the single word ok" 2>&1 | tail -15
'

probe() {
  W=$(mktemp -d)
  docker volume create openjail-explore-home >/dev/null
  docker volume create openjail-explore-tmp  >/dev/null
  COMMON=(--rm --user "$(id -u):$(id -g)" --read-only --cap-drop ALL
          --security-opt no-new-privileges:true -e HOME=/home/opencode -w /workspace
          -v "$W:/workspace" -v openjail-explore-home:/home/opencode -v openjail-explore-tmp:/tmp)
  docker run "${COMMON[@]}" -i "$IMG" bash -s <<<"$PROBE"
  echo; echo "== offline start (--network none)"
  docker run "${COMMON[@]}" --network none "$IMG" bash -c \
    'opencode --version; opencode debug paths >/dev/null && echo paths-ok; timeout 20 opencode service start 2>&1 | tail -5'
  docker volume rm openjail-explore-home openjail-explore-tmp >/dev/null
  rm -rf "$W"
}

case ${1:-} in
  discover) discover ;;
  probe)    probe ;;
  *) echo "usage: $0 discover|probe"; exit 2 ;;
esac
