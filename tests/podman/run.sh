#!/bin/sh
# Runs openjail's Podman checks in Debian 12 and/or 13 boxes (rootless Podman inside a privileged Docker container).
# usage: tests/podman/run.sh [12] [13]    (default: both)
# env:   IMAGE (default openjail/opencode:latest, taken from the host's Docker), KEEP=1 keeps the boxes for a look
#        (docker exec -it ojpt-13 bash), NO_BUILD=1 uses the boxes' images as they are, BUILD_ARGS extra
#        `docker build` arguments.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
image=${IMAGE:-openjail/opencode:latest}
docker image inspect "$image" >/dev/null 2>&1 || { echo "no $image in Docker: openjail build first" >&2; exit 1; }
rc=0
for v in ${*:-12 13}; do
    box=ojpt-$v
    [ "${NO_BUILD:-}" = 1 ] || echo "=== Debian $v: building the test box" >&2
    # shellcheck disable=SC2086
    [ "${NO_BUILD:-}" = 1 ] || docker build -q ${BUILD_ARGS:-} --build-arg DEBIAN="$v" -t "openjail-podman-test:debian$v" "$here" >/dev/null
    docker rm -f "$box" >/dev/null 2>&1 || true
    docker run -d --privileged --name "$box" -v "$repo/openjail:/opt/openjail/openjail:ro" -v "$here/check.sh:/opt/check.sh:ro" \
        "openjail-podman-test:debian$v" >/dev/null
    echo "=== Debian $v: loading $image into the box's Podman" >&2
    docker save "$image" | docker exec -i "$box" podman load -q >/dev/null
    [ "$image" = openjail/opencode:latest ] || docker exec "$box" podman tag "$image" openjail/opencode:latest
    docker exec -e PODMAN_IGNORE_CGROUPSV1_WARNING=1 "$box" /opt/check.sh || rc=1
    [ "${KEEP:-}" = 1 ] || docker rm -f "$box" >/dev/null
done
exit $rc
