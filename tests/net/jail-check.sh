#!/bin/bash
# What can this jail reach? Run it INSIDE a jail (copy it into the project's workspace, then
# `openjail exec bash /workspace/jail-check.sh ...`) and compare with the project's [network] table.
# It needs bash, timeout and getent only, and changes nothing.
#
# usage: jail-check.sh [TARGET ...]
#   TARGET: host:PORT (this host, as the jail sees it) or ADDRESS:PORT (anything else: a LAN device, a container);
#           a container NAME:PORT works too when the project's [network] table lists it in `containers` (the name
#           resolves through the hosts file the jail shares with its companion, with no DNS)
# Always tried: name resolution, and the internet by address and by name.
#
# Each line says what happened to one TCP connection:
#   open      it connected: the rules let it through and something answered
#   reached   "connection refused": the rules let it through, nothing listens on that port there
#   refused   refused at once by the jail's rules ("No route to host"; "Permission denied" over IPv6)
#   closed    no answer in 4 s (the address does not exist, or a firewall elsewhere), or no route at all
set -u

try() {  # try LABEL ADDRESS PORT
    local out rc
    out=$(timeout 4 bash -c "exec 3<>/dev/tcp/$2/$3" 2>&1); rc=$?
    if [ $rc = 0 ]; then printf '%-8s %s\n' open "$1"
    elif [ $rc = 124 ]; then printf '%-8s %s\n' closed "$1 (no answer)"
    elif printf '%s' "$out" | grep -qi 'connection refused'; then printf '%-8s %s\n' reached "$1"
    elif printf '%s' "$out" | grep -qi 'no route to host\|permission denied'; then printf '%-8s %s\n' refused "$1"
    else printf '%-8s %s (%s)\n' closed "$1" "$(printf '%s' "$out" | sed 's/.*: //' | tail -1)"; fi
}

echo "resolver: $(grep -v '^#' /etc/resolv.conf 2>/dev/null | tr '\n' ' ')"
host=$(getent hosts host.docker.internal host.containers.internal 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ')
echo "this host, as seen from here: ${host:-unknown (no alias resolves)}"
echo

v4=$(timeout 6 getent ahostsv4 example.com 2>/dev/null | awk '{print $1; exit}')
v6=$(timeout 6 getent ahostsv6 example.com 2>/dev/null | awk '$1 !~ /^::ffff:/ {print $1; exit}')
if [ -n "$v4$v6" ]; then printf '%-8s %s\n' open "DNS: example.com resolves (${v4:-no IPv4} ${v6:-no IPv6})"
else printf '%-8s %s\n' closed "DNS: example.com does not resolve"; fi
try "internet by address: 1.1.1.1:443" 1.1.1.1 443
# by name, one line per family: a host without an IPv6 route to the internet shows "closed" for IPv6 with any rules
if [ -n "$v4" ]; then try "internet by name, IPv4: example.com:443 ($v4)" "$v4" 443
else printf '%-8s %s\n' closed "internet by name, IPv4: example.com:443 (no address)"; fi
if [ -n "$v6" ]; then try "internet by name, IPv6: example.com:443 ($v6)" "$v6" 443
else printf '%-8s %s\n' closed "internet by name, IPv6: example.com:443 (no address)"; fi

for t in "$@"; do
    addr=${t%:*}; port=${t##*:}
    if [ "$addr" = host ]; then
        [ -n "$host" ] || { printf '%-8s %s\n' "?" "host:$port (this host's address is unknown here)"; continue; }
        for h in $host; do try "host port $port ($h)" "$h" "$port"; done
    else
        try "$t" "$addr" "$port"
    fi
done
