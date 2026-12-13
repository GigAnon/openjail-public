#!/bin/sh
# Copy into OUT only what llama.cpp needs at run time from this (full ROCm) image: the shared libraries the binaries and
# backends in /opt/llama link to, recursively, plus the libraries loaded with dlopen (not visible to ldd) and the GPU
# kernel files of the targeted architectures only. The trimmed runtime stage is a plain Ubuntu base with OUT copied in.
#
#   trim.sh OUT "gfx1100;gfx1201"
#
# Paths are kept as they are (ROCm 10: /opt/rocm/core-10.0/lib), so the image's dynamic-linker setup finds them the same
# way. glibc itself is not copied: the runtime base has its own, from the same Ubuntu release. A manifest with sizes is
# written to OUT/opt/openjail-llm/trim-manifest.txt.
set -eu
out="$1"
targets=$(echo "${2:-}" | tr ';,' '  ')
mkdir -p "$out"

copy() {  # copy a path, and the file a symlink resolves to, keeping their absolute paths
    for p in "$@"; do
        [ -e "$p" ] || continue
        # under its canonical directory: ldd reports /lib/x86_64-linux-gnu/..., but /lib is a symlink to usr/lib on
        # merged-/usr systems, and a real /lib directory in OUT could not be copied over the runtime base
        p="$(cd "$(dirname "$p")" && pwd -P)/$(basename "$p")"
        cp -a --parents "$p" "$out"
        real=$(readlink -f "$p")
        [ "$real" = "$p" ] || cp -a --parents "$real" "$out"
    done
}

is_glibc() {
    case "$(basename "$1")" in
        libc.so*|libm.so*|libdl.so*|libpthread.so*|librt.so*|ld-linux*|libresolv.so*|libutil.so*|libmvec.so*) return 0 ;;
    esac
    return 1
}

# ROCm library directories: register them so that ldd resolves the ROCm libraries
rocm_dirs=$(find /opt -maxdepth 5 \( -name 'libamdhip64.so*' -o -name 'librocblas.so*' \) -printf '%h\n' 2>/dev/null | sort -u)
if [ -n "$rocm_dirs" ]; then
    echo "$rocm_dirs" > /etc/ld.so.conf.d/10-openjail-rocm.conf
    ldconfig
fi

# dlopen'ed at run time, so ldd never shows them: the code-object manager HIP uses to load kernels
seeds="/opt/llama/llama-server /opt/llama/llama-bench $(ls /opt/llama/*.so* 2>/dev/null | tr '\n' ' ')"
# (and the HIP runtime itself, linked by the HIP backend anyway)
for d in $rocm_dirs; do
    seeds="$seeds $(ls "$d"/libamdhip64.so* "$d"/libamd_comgr.so* "$d"/libhsa-runtime64.so* 2>/dev/null | tr '\n' ' ')"
done
# rocminfo, to check the GPUs from inside the container
# shellcheck disable=SC2044  # paths under /opt in our own image: no spaces
for b in $(find /opt -maxdepth 4 -path '*/bin/rocminfo' 2>/dev/null); do seeds="$seeds $b"; done

# transitive closure of the shared-library dependencies
todo="$seeds"
seen=""
while [ -n "$todo" ]; do
    next=""
    for f in $todo; do
        case " $seen " in *" $f "*) continue ;; esac
        seen="$seen $f"
        for dep in $(ldd "$f" 2>/dev/null | awk '/=> \// {print $3}'); do
            case " $seen $next " in *" $dep "*) continue ;; esac
            next="$next $dep"
        done
    done
    todo="$next"
done
for f in $seen; do
    case "$f" in /opt/llama/*) continue ;; esac  # copied by the Dockerfile itself
    is_glibc "$f" || copy "$f"
done

# GPU kernel files: in the libraries' data directories (rocblas/library, hipblaslt/library...), keep a file only when
# every architecture named in its path is a target (files naming none are architecture-independent: kept)
keep_kernel() {
    for arch in $(echo "$1" | grep -oE 'gfx[0-9a-z]+' | sort -u); do
        case " $targets " in *" $arch "*) ;; *) return 1 ;; esac
    done
    return 0
}
for d in $rocm_dirs; do
    for lib in "$d"/*/library; do
        [ -d "$lib" ] || continue
        find "$lib" -type f -o -type l | while read -r f; do
            if keep_kernel "${f#"$d"/}"; then copy "$f"; fi
        done
    done
done

# marketing names of the GPUs (libdrm), cosmetic but cheap
# shellcheck disable=SC2044
for ids in $(find /opt -maxdepth 6 -name amdgpu.ids 2>/dev/null); do copy "$ids"; done

# the dynamic-linker registration goes with the tree (the runtime base runs ldconfig)
if [ -n "$rocm_dirs" ]; then
    mkdir -p "$out/etc/ld.so.conf.d"
    echo "$rocm_dirs" > "$out/etc/ld.so.conf.d/10-openjail-rocm.conf"
fi

mkdir -p "$out/opt/openjail-llm"
{
    echo "trimmed for: ${targets:-<no targets>}"
    echo "ROCm library dirs: $(echo $rocm_dirs)"
    du -sh "$out" | awk '{print "total: " $1}'
    (cd "$out" && find . -type f -size +10M -exec du -h {} + | sort -rh | head -40)
} > "$out/opt/openjail-llm/trim-manifest.txt"
cat "$out/opt/openjail-llm/trim-manifest.txt"
