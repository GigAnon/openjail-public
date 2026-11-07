#!/bin/sh
# Fail the image build when a llama.cpp binary or library has an unresolved shared-library dependency.
# llama.cpp loads its GPU backend (libggml-hip.so, libggml-cuda.so) at run time and silently falls back to the CPU when
# that fails, so a missing ROCm/CUDA library would otherwise only show as a slow model (seen 2026-11-06: ROCm 10 keeps
# its libraries in /opt/rocm/core-10.0/lib, unknown to the dynamic linker).
# libcuda.so.1 is allowed: it comes from the host's driver at run time.
set -eu
dir="${1:-/opt/llama}"
missing=$(
    for f in "$dir"/llama-server "$dir"/llama-bench "$dir"/*.so*; do
        [ -f "$f" ] || continue
        ldd "$f" 2>/dev/null | awk -v f="$(basename "$f")" '/not found/ {print f ": " $1}'
    done | grep -v ': libcuda\.so\.1$' | sort -u || true
)
if [ -n "$missing" ]; then
    echo "unresolved shared libraries:" >&2
    echo "$missing" >&2
    exit 1
fi
echo "check-deps: all shared-library dependencies of $dir resolve"
