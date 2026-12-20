#!/bin/bash
# What can this jail reach? Run it INSIDE a jail (copy it into the project's workspace, then
# `openjail exec bash /workspace/jail-check.sh ...`) and compare with the project's [network] table.
# It needs bash, timeout and getent only, and changes nothing.
#
# usage: jail-check.sh [TARGET ...]
#   TARGET: host:PORT (this host, as the jail sees it) or ADDRESS:PORT (anything else: a LAN device, a container)
# Always tried: name resolution, and the internet by address and by name.
#
# Each line says what happened to one TCP connection:
#   open      it connected: the rules let it through and something answered
#   reached   "connection refused": the rules let it through, nothing listens on that port there
#   closed    no answer in 4 s: dropped by the rules (or the address does not exist, or a firewall elsewhere)
set -u

try() {  # try LABEL ADDRESS PORT
    local out rc
    out=$(timeout 4 bash -c "exec 3<>/dev/tcp/$2/$3" 2>&1); rc=$?
    if [ $rc = 0 ]; then printf '%-8s %s\n' open "$1"
    elif [ $rc = 124 ]; then printf '%-8s %s\n' closed "$1"
    elif printf '%s' "$out" | grep -qi refused; then printf '%-8s %s\n' reached "$1"
    else printf '%-8s %s (%s)\n' closed "$1" "$(printf '%s' "$out" | sed 's/.*: //' | tail -1)"; fi
}

echo "resolver: $(grep -v '^#' /etc/resolv.conf 2>/dev/null | tr '\n' ' ')"
host=$(getent hosts host.docker.internal host.containers.internal 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ')
echo "this host, as seen from here: ${host:-unknown (no alias resolves)}"
echo

name=$(timeout 6 getent hosts example.com 2>/dev/null | awk '{print $1; exit}')
if [ -n "$name" ]; then printf '%-8s %s\n' open "DNS: example.com resolves ($name)"
else printf '%-8s %s\n' closed "DNS: example.com does not resolve"; fi
try "internet by address: 1.1.1.1:443" 1.1.1.1 443
if [ -n "$name" ]; then try "internet by name: example.com:443" example.com 443
else printf '%-8s %s\n' closed "internet by name: example.com:443 (no DNS)"; fi

for t in "$@"; do
    addr=${t%:*}; port=${t##*:}
    if [ "$addr" = host ]; then
        [ -n "$host" ] || { printf '%-8s %s\n' "?" "host:$port (this host's address is unknown here)"; continue; }
        for h in $host; do try "host port $port ($h)" "$h" "$port"; done
    else
        try "$t" "$addr" "$port"
    fi
done
