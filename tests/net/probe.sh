#!/bin/bash
# Can this host filter a jail's outbound traffic the way docs/NETWORK-AUDIT.md plans it? Nothing here uses openjail:
# it starts three small containers per engine and reports what works.
#
#   companion  holds the network namespace and the nftables rules (root in the container, CAP_NET_ADMIN only)
#   jail       joins the companion's namespace with openjail's flags (no capability, read-only, your uid)
#   target     a listener on two ports, on the same engine network
#
# usage: tests/net/probe.sh build [ENGINE]   build the probe image in every engine found, or in one (needs network access)
#        tests/net/probe.sh export FILE      save it for a host without network access
#        tests/net/probe.sh import FILE      load it there
#        tests/net/probe.sh [run] [docker|podman ...]   run the checks (default: every engine found)
# env:   KEEP=1 leaves the containers and networks for a look; EXTERNAL=IP:PORT also tries an address outside
#        the host (allowed, then denied).
# The output is meant to be sent back as it is. Exit 1 when a check that the design depends on failed.
set -u
IMAGE=openjail/netprobe:1
P=openjail-netprobe
here=$(cd "$(dirname "$0")" && pwd)
FAIL=0

say()  { printf '%-5s %s\n' "$1" "$2"; }
pass() { say PASS "$1"; }
fail() { say FAIL "$1${2:+: $2}"; FAIL=1; }
warn() { say WARN "$1${2:+: $2}"; }
info() { say INFO "$1"; }
last() { printf '%s' "$1" | tr '\n' ' ' | sed 's/  */ /g' | cut -c1-300; }

engines() { for e in docker podman; do command -v "$e" >/dev/null 2>&1 && echo "$e"; done; }

case "${1:-run}" in
build)
    list=${2:-$(engines)}
    [ -n "$list" ] || { echo "no docker or podman found" >&2; exit 1; }
    for e in $list; do echo "=== $e: building $IMAGE" >&2; "$e" build -t "$IMAGE" "$here" || exit 1; done
    exit 0 ;;
export)
    [ -n "${2:-}" ] || { echo "usage: probe.sh export FILE" >&2; exit 1; }
    e=$(engines | head -1); exec "$e" save -o "$2" "$IMAGE" ;;
import)
    [ -f "${2:-}" ] || { echo "usage: probe.sh import FILE" >&2; exit 1; }
    for e in $(engines); do "$e" load -q -i "$2" || exit 1; done; exit 0 ;;
run) shift ;;
docker|podman) ;;
*) echo "usage: probe.sh [build|export FILE|import FILE|run [docker|podman ...]]" >&2; exit 1 ;;
esac

# what the jail can see of the companion's rules, and whether a TCP connection opens (bash's /dev/tcp: no tool needed)
connect() { "$E" exec "$1" timeout 4 bash -c "exec 3<>/dev/tcp/$2/$3" 2>&1; }
opens()   { connect "$@" >/dev/null 2>&1; }
nft_in()  { "$E" exec -i "$P-companion" nft "$@" 2>&1; }

cleanup() {
    [ "${KEEP:-}" = 1 ] && return
    "$E" rm -f "$P-jail" "$P-jail-keepid" "$P-companion" "$P-target" "$P-target2" >/dev/null 2>&1
    "$E" network rm "$P" "$P-link" >/dev/null 2>&1
}

probe() { probe_checks "$1"; cleanup; trap - EXIT; }

probe_checks() {
    E=$1
    echo
    echo "=== $E"
    info "version: $("$E" --version 2>&1 | head -1)"
    rootless=no
    if [ "$E" = podman ]; then
        [ "$(id -u)" != 0 ] && rootless=yes
        info "rootless: $rootless; network backend: $(podman info --format '{{.Host.NetworkBackend}}' 2>/dev/null); rootless network: $(podman info --format '{{.Host.RootlessNetworkCmd}}' 2>/dev/null)"
    else
        info "docker rootless: $(docker info --format '{{range .SecurityOptions}}{{.}} {{end}}' 2>/dev/null | grep -q rootless && echo yes || echo no); your groups: $(id -Gn)"
    fi
    if ! "$E" image inspect "$IMAGE" >/dev/null 2>&1; then
        fail "$E: no $IMAGE" "tests/net/probe.sh build (with network access), or export there and import here"
        return
    fi
    KEEP='' cleanup
    trap cleanup EXIT

    # 1. the three containers
    out=$("$E" network create "$P" 2>&1) || { fail "create a network" "$(last "$out")"; return; }
    out=$("$E" run -d --name "$P-target" --network "$P" "$IMAGE" sh -c 'python3 -m http.server 8001 >/dev/null 2>&1 & exec python3 -m http.server 8000' 2>&1) \
        || { fail "start the target" "$(last "$out")"; return; }
    out=$("$E" run -d --name "$P-companion" --network "$P" --cap-drop ALL --cap-add NET_ADMIN -p 127.0.0.1:18765:8765 \
          "$IMAGE" sleep infinity 2>&1) || { fail "start the companion (CAP_NET_ADMIN only)" "$(last "$out")"; return; }
    pass "companion started with CAP_NET_ADMIN as its only capability"
    out=$("$E" run -d --name "$P-jail" --network "container:$P-companion" --cap-drop ALL --security-opt no-new-privileges \
          --read-only --user "$(id -u):$(id -g)" "$IMAGE" sleep infinity 2>&1)
    if [ $? = 0 ]; then pass "jail joined the companion's network namespace (no capability, read-only, uid $(id -u))"
    else fail "jail joins the companion's network namespace" "$(last "$out")"; return; fi
    T=$("$E" inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$P-target" 2>/dev/null | awk '{print $1}')
    [ -n "$T" ] || { fail "the target has an address"; return; }
    info "target at $T (ports 8000 and 8001)"
    sleep 1
    if opens "$P-jail" "$T" 8000; then pass "before any rule: the jail reaches the target"
    else fail "before any rule: the jail reaches the target" "$(last "$(connect "$P-jail" "$T" 8000)")"; fi

    # 2. rules: nothing leaves
    out=$(nft_in -f - <<'RULES'
table inet openjail {
    chain out {
        type filter hook output priority 0; policy drop;
        oifname "lo" accept
        ct state established,related accept
        counter drop comment "refused"
    }
}
RULES
    )
    if [ $? = 0 ]; then pass "nftables: a default-deny output chain loads in the companion"
    else
        fail "nftables: a default-deny output chain loads in the companion" "$(last "$out")"
        info "kernel modules on the host: $(lsmod 2>/dev/null | awk '$1 ~ /^(nf_tables|nfnetlink|nfnetlink_log|nf_conntrack|nft_ct|nft_log|nft_counter)$/ {printf "%s ", $1}')"
        return
    fi
    if opens "$P-jail" "$T" 8000; then fail "deny all: the jail no longer reaches the target" "it still does"
    else pass "deny all: the jail no longer reaches the target ($(last "$(connect "$P-jail" "$T" 8000)"))"; fi

    # the engine's own resolver sits on loopback on user networks: can the jail still resolve with everything closed?
    res=$("$E" exec "$P-jail" sh -c 'cat /etc/resolv.conf | grep -v "^#" | tr "\n" " "' 2>&1)
    info "resolver seen by the jail: $(last "$res")"
    if "$E" exec "$P-jail" timeout 4 getent hosts "$P-target" >/dev/null 2>&1; then
        warn "deny all: the jail still resolves names" "through the engine's resolver (a rule must close it when DNS is not opened)"
    else info "deny all: the jail resolves no name"; fi

    # 3. the jail cannot see or change the rules
    out=$("$E" exec "$P-jail" nft list ruleset 2>&1)
    if [ $? != 0 ]; then pass "the jail cannot read the rules ($(last "$out"))"; else warn "the jail can read the rules" "it should not need to"; fi
    out=$("$E" exec "$P-jail" nft flush ruleset 2>&1)
    if [ $? != 0 ] && ! opens "$P-jail" "$T" 8000; then pass "the jail cannot flush the rules ($(last "$out"))"
    else fail "the jail cannot flush the rules" "flush succeeded or the target is reachable again"; fi
    out=$("$E" exec "$P-jail" ip link set lo down 2>&1)
    [ $? != 0 ] && pass "the jail cannot change interfaces" || fail "the jail cannot change interfaces" "ip link set worked"

    # 4. one address and port opened while the jail runs
    out=$(nft_in insert rule inet openjail out ip daddr "$T" tcp dport 8000 counter accept comment '"target:8000"')
    if [ $? = 0 ] && opens "$P-jail" "$T" 8000; then pass "a rule added while the jail runs opens $T:8000 at once (no restart)"
    else fail "a rule added while the jail runs opens $T:8000" "$(last "$out")"; fi
    if opens "$P-jail" "$T" 8001; then fail "port filter: $T:8001 stays closed" "it opened"
    else pass "port filter: $T:8001 stays closed"; fi

    # 5. counters
    out=$(nft_in list chain inet openjail out)
    echo "$out" | grep -q 'comment "refused"' && echo "$out" | grep 'comment "refused"' | grep -q 'packets [1-9]' \
        && pass "counters: refused packets are counted ($(echo "$out" | grep 'comment "refused"' | sed 's/^ *//'))" \
        || fail "counters: refused packets are counted" "$(last "$out")"

    # 6. a log of refused packets, read by a listener in the companion
    out=$(nft_in insert rule inet openjail out ip daddr "$T" tcp dport 8001 log group 5 prefix '"openjail refused "' drop)
    if [ $? != 0 ]; then
        fail "log: a rule can hand refused packets to a listener (nflog group)" "$(last "$out")"
        info "kernel modules on the host: $(lsmod 2>/dev/null | awk '$1 ~ /^(nfnetlink_log|nft_log|nf_log_syslog)$/ {printf "%s ", $1}')"
    else
        pass "log: a rule can hand refused packets to a listener (nflog group)"
        "$E" exec -d "$P-companion" sh -c 'timeout 8 tcpdump -Z root -n -l -i nflog:5 -c 1 > /tmp/log.out 2> /tmp/log.err' >/dev/null
        sleep 2
        opens "$P-jail" "$T" 8001
        sleep 3
        seen=$("$E" exec "$P-companion" cat /tmp/log.out 2>/dev/null)
        if echo "$seen" | grep -q "$T"; then pass "log: the listener in the companion saw the refused connection ($(last "$seen"))"
        else fail "log: the listener in the companion saw the refused connection" "$(last "$("$E" exec "$P-companion" cat /tmp/log.err 2>&1)")"; fi
    fi

    # 7. a published port still works with outbound closed (replies to inbound connections are allowed)
    "$E" exec -d "$P-jail" python3 -m http.server 8765 --directory /tmp >/dev/null
    sleep 2
    if timeout 4 bash -c 'exec 3<>/dev/tcp/127.0.0.1/18765' 2>/dev/null; then pass "a port published on the companion reaches a service in the jail"
    else fail "a port published on the companion reaches a service in the jail"; fi

    # 8. a second network joined later, and the target reached by name through it
    if out=$("$E" network create "$P-link" 2>&1) \
       && out=$("$E" run -d --name "$P-target2" --network "$P-link" "$IMAGE" python3 -m http.server 8000 2>&1) \
       && out=$("$E" network connect "$P-link" "$P-companion" 2>&1); then
        pass "the running companion joins a second network (a link to one container)"
        T2=$("$E" inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$P-target2" 2>/dev/null | awk '{print $1}')
        named=$("$E" exec "$P-jail" getent hosts "$P-target2" 2>&1)
        if echo "$named" | grep -q "$T2"; then pass "the jail resolves the linked container by name ($(last "$named"))"
        else warn "the jail resolves the linked container by name" "no: $(last "$named") (rules by address still work; DNS to the engine's resolver is closed by the deny rule unless opened)"; fi
        nft_in insert rule inet openjail out ip daddr "$T2" tcp dport 8000 accept >/dev/null
        if opens "$P-jail" "$T2" 8000; then pass "the jail reaches the linked container once its address is allowed"
        else fail "the jail reaches the linked container once its address is allowed"; fi
    else
        fail "the running companion joins a second network" "$(last "$out")"
    fi

    # 9. Podman: openjail runs its jails with --userns keep-id there
    if [ "$E" = podman ] && [ "$rootless" = yes ]; then
        out=$(podman run -d --name "$P-jail-keepid" --network "container:$P-companion" --userns keep-id --cap-drop ALL \
              --security-opt no-new-privileges --read-only "$IMAGE" sleep infinity 2>&1)
        if [ $? = 0 ]; then
            pass "a jail with --userns keep-id joins the companion's namespace"
            opens "$P-jail-keepid" "$T" 8000 && ! opens "$P-jail-keepid" "$T" 8001 \
                && pass "the rules apply to it the same way" || fail "the rules apply to the keep-id jail the same way"
            podman exec "$P-jail-keepid" nft flush ruleset >/dev/null 2>&1 && fail "the keep-id jail cannot flush the rules" "it can" \
                || pass "the keep-id jail cannot flush the rules"
        else
            fail "a jail with --userns keep-id joins the companion's namespace" "$(last "$out")"
        fi
    fi

    # 10. optional: an address outside this host
    if [ -n "${EXTERNAL:-}" ]; then
        xi=${EXTERNAL%:*}; xp=${EXTERNAL##*:}
        opens "$P-jail" "$xi" "$xp" && fail "outside address $EXTERNAL is closed by default" "it opened" || pass "outside address $EXTERNAL is closed by default"
        nft_in insert rule inet openjail out ip daddr "$xi" tcp dport "$xp" accept >/dev/null
        opens "$P-jail" "$xi" "$xp" && pass "outside address $EXTERNAL opens once allowed" \
            || warn "outside address $EXTERNAL opens once allowed" "no: unreachable from this host, or filtered elsewhere"
    fi

    info "rules at the end:"
    nft_in list ruleset | sed 's/^/      /'
}

echo "openjail network probe: $(date -u +%Y-%m-%dT%H:%MZ), kernel $(uname -r), $(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown OS}")"
info "user: uid $(id -u), unprivileged user namespaces: $(cat /proc/sys/kernel/unprivileged_userns_clone 2>/dev/null || echo 'n/a'), max_user_namespaces: $(cat /proc/sys/user/max_user_namespaces 2>/dev/null || echo 'n/a')"
info "host modules loaded: $(lsmod 2>/dev/null | awk '$1 ~ /^(nf_tables|nfnetlink|nfnetlink_log|nf_conntrack|nft_ct|nft_log|nft_counter|ip_tables|iptable_filter)$/ {printf "%s ", $1}')"
list=${*:-$(engines)}
[ -n "$list" ] || { echo "no docker or podman found" >&2; exit 1; }
for e in $list; do probe "$e"; done
echo
[ $FAIL = 0 ] && echo "all checks the design depends on passed" || echo "FAILURES: see the FAIL lines above"
exit $FAIL
