# syntax=docker/dockerfile:1
# openjail-llm: llama-server behind the openjail-llm gate. One Dockerfile, three backends:
#
#   docker build --build-arg BACKEND=rocm|cuda|cpu -t ... llm/      (`openjail llm build` does this)
#
# Only the stages of the chosen backend are built. llama.cpp is fetched at build time from a pinned
# tag and checked against the expected commit; the image never downloads anything at run time
# (no web UI, no HTTPS client: -hf/--model-url cannot work, and the gate refuses them anyway).

ARG BACKEND=rocm
ARG UBUNTU_VERSION=24.04
# ROCm 7.14+ images only come as "-full" (~8 GB compressed). For ROCm 7.2.x use ...:7.2.4-complete.
ARG ROCM_IMAGE=docker.io/rocm/dev-ubuntu-24.04:10.0.0-full
ARG CUDA_VERSION=12.8.1
# full | trim (ROCm only, see the runtime bases below)
ARG ROCM_RUNTIME=full
# Shared CMake options (global; redeclared in each build stage): portable CPU code (GGML_NATIVE off,
# every CPU variant built and picked at run time),
# no web UI (nothing fetched from Hugging Face at build time), no HTTPS client.
ARG CMAKE_COMMON="-DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON \
 -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_OPENSSL=OFF"

# ---------------------------------------------------------------------------- source
FROM docker.io/library/ubuntu:${UBUNTU_VERSION} AS src
ARG LLAMA_CPP_REF=b12124
ARG LLAMA_CPP_COMMIT=8bed7cfb999cebc03d2cc5b78911026a8d57549a
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "$LLAMA_CPP_REF" https://github.com/ggml-org/llama.cpp /src \
    && commit="$(git -C /src rev-parse HEAD)" \
    && if [ -n "$LLAMA_CPP_COMMIT" ] && [ "$commit" != "$LLAMA_CPP_COMMIT" ]; then \
         echo "llama.cpp $LLAMA_CPP_REF is $commit, expected $LLAMA_CPP_COMMIT" >&2; exit 1; fi \
    && echo "$commit" > /src/.commit && rm -rf /src/.git \
    && num="${LLAMA_CPP_REF#b}" && case "$num" in ''|*[!0-9]*) \
         num="$(git ls-remote --tags https://github.com/ggml-org/llama.cpp 'refs/tags/b*' \
           | awk -v c="$commit" '$1 == c { sub("refs/tags/b", "", $2); print $2; exit }')"; \
         case "$num" in ''|*[!0-9]*) num=0;; esac;; esac \
    && echo "-DLLAMA_BUILD_NUMBER=$num -DLLAMA_BUILD_COMMIT=$(cut -c1-7 /src/.commit)" > /src/.buildinfo

# ---------------------------------------------------------------------------- build: ROCm
FROM ${ROCM_IMAGE} AS build-rocm
ARG CMAKE_COMMON
# gfx1100 = RX 7900 XTX/XT/GRE. Several: "gfx1100;gfx1201".
ARG GPU_TARGETS=gfx1100
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake \
    && rm -rf /var/lib/apt/lists/*
COPY --from=src /src /src
WORKDIR /src
RUN HIPCXX="$(hipconfig -l)/clang" HIP_PATH="$(hipconfig -R)" \
    cmake -S . -B build $CMAKE_COMMON $(cat .buildinfo) -DGGML_HIP=ON -DGPU_TARGETS="$GPU_TARGETS" \
    && cmake --build build --target llama-server llama-bench llama-batched-bench -j"$(nproc)"
RUN mkdir -p /out && cp build/bin/llama-server build/bin/llama-bench build/bin/llama-batched-bench /out/ \
    && find build -name '*.so*' -exec cp -P {} /out/ \; \
    && cp .commit /out/llama.cpp.commit && cp LICENSE /out/LICENSE.llama.cpp

# ---------------------------------------------------------------------------- build: CUDA
FROM docker.io/nvidia/cuda:${CUDA_VERSION}-devel-ubuntu${UBUNTU_VERSION} AS build-cuda
ARG CMAKE_COMMON
# 86 = Ampere (RTX A6000, A1000), 89 = Ada (RTX 6000 Ada). Add 52 for Maxwell (GTX 9xx).
# "-real" = machine code (SASS): no PTX JIT at start (the container's HOME is a tmpfs, a JIT cache
# would not survive) and CUDA minor-version compatibility applies. 89-virtual (PTX) lets newer
# GPUs JIT-compile it when the driver is recent enough.
ARG CUDA_ARCHS="86-real;89-real;89-virtual"
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake gcc-14 g++-14 \
    && rm -rf /var/lib/apt/lists/*
ENV CC=gcc-14 CXX=g++-14 CUDAHOSTCXX=g++-14
COPY --from=src /src /src
WORKDIR /src
# NCCL: the nvidia/cuda devel image ships libnccl-dev (the runtime image libnccl2), so llama.cpp is built with it, and
# it is llama.cpp's default exchange between GPUs for tensor split on Linux (GGML_CUDA_ALLREDUCE=internal|none in a
# model's or instance's env opts out). The check after the build makes sure it stays that way.
# libcuda.so comes from the host driver at run time: allow it to be missing at link time.
RUN cmake -S . -B build $CMAKE_COMMON $(cat .buildinfo) -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="$CUDA_ARCHS" \
        -DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined \
    && cmake --build build --target llama-server llama-bench llama-batched-bench -j"$(nproc)"
RUN mkdir -p /out && cp build/bin/llama-server build/bin/llama-bench build/bin/llama-batched-bench /out/ \
    && find build -name '*.so*' -exec cp -P {} /out/ \; \
    && cp .commit /out/llama.cpp.commit && cp LICENSE /out/LICENSE.llama.cpp \
    && { ldd /out/libggml-cuda.so | grep -q libnccl || { echo "llama.cpp was built without NCCL" >&2; exit 1; }; }

# ---------------------------------------------------------------------------- build: CPU only
FROM docker.io/library/ubuntu:${UBUNTU_VERSION} AS build-cpu
ARG CMAKE_COMMON
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake \
    && rm -rf /var/lib/apt/lists/*
COPY --from=src /src /src
WORKDIR /src
RUN cmake -S . -B build $CMAKE_COMMON $(cat .buildinfo) && cmake --build build --target llama-server llama-bench llama-batched-bench -j"$(nproc)"
RUN mkdir -p /out && cp build/bin/llama-server build/bin/llama-bench build/bin/llama-batched-bench /out/ \
    && find build -name '*.so*' -exec cp -P {} /out/ \; \
    && cp .commit /out/llama.cpp.commit && cp LICENSE /out/LICENSE.llama.cpp

FROM build-${BACKEND} AS build

# ---------------------------------------------------------------------------- runtime bases
# ROCm, ROCM_RUNTIME=full (default): the same -full image, every GPU family's kernels included.
# ROCM_RUNTIME=trim: a plain Ubuntu base with only what llama.cpp needs from it (trim.sh): the
# libraries it links to, recursively, those HIP loads at run time, and the kernel files of
# GPU_TARGETS only. Check a trimmed image with llama-bench across prompt and batch sizes
# against the full one: a missing kernel file only shows when a matrix shape needs it.
FROM ${ROCM_IMAGE} AS run-rocm-full
FROM ${ROCM_IMAGE} AS rocm-trimmed
ARG GPU_TARGETS=gfx1100
COPY --from=build /out/ /opt/llama/
COPY trim.sh /usr/local/bin/openjail-llm-trim
RUN sh /usr/local/bin/openjail-llm-trim /trim "$GPU_TARGETS"
FROM docker.io/library/ubuntu:${UBUNTU_VERSION} AS run-rocm-trim
COPY --from=rocm-trimmed /trim/ /
ENV ROCM_PATH=/opt/rocm
FROM run-rocm-${ROCM_RUNTIME} AS run-rocm
FROM docker.io/nvidia/cuda:${CUDA_VERSION}-runtime-ubuntu${UBUNTU_VERSION} AS run-cuda
# The host's driver libraries (libcuda...) and nvidia-smi are bind-mounted here by
# `openjail llm up` with gpu = "nvidia-host" (no NVIDIA container toolkit on the host). The
# toolkit modes put them in standard paths instead; this path is then simply empty.
RUN mkdir -p /usr/local/nvidia/lib64 /usr/local/nvidia/bin
ENV LD_LIBRARY_PATH=/usr/local/nvidia/lib64:/usr/local/cuda/lib64 \
    PATH=/usr/local/nvidia/bin:/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
FROM docker.io/library/ubuntu:${UBUNTU_VERSION} AS run-cpu

# ---------------------------------------------------------------------------- final
FROM run-${BACKEND}
ARG BACKEND
ARG LLAMA_CPP_REF=b12124
ARG LLAMA_CPP_COMMIT=8bed7cfb999cebc03d2cc5b78911026a8d57549a
ARG GPU_TARGETS=gfx1100
ARG CUDA_ARCHS="86-real;89-real;89-virtual"
ARG ROCM_RUNTIME
ARG GATE_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-aiohttp libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /etc/openjail-llm /models /opt/openjail-llm
COPY --from=build /out/ /opt/llama/
COPY gate/llm_gate.py /opt/openjail-llm/llm_gate.py
COPY check-deps.sh /opt/openjail-llm/check-deps.sh
# The binaries have no RPATH: register their directory with the dynamic linker (rather than
# LD_LIBRARY_PATH, which the CUDA base image sets for the driver libraries), and ROCm's own
# library directory, which ROCm 7.14+ images do not register (/opt/rocm/core-10.0/lib). The
# backends (libggml-*.so) are loaded from the binaries' own directory. Then fail the build if
# anything stays unresolved: llama.cpp would silently run on the CPU (libcuda.so.1 excepted,
# it comes from the host).
RUN echo /opt/llama > /etc/ld.so.conf.d/00-openjail-llm.conf \
    && rocm=$(find /opt -maxdepth 5 \( -name 'libamdhip64.so*' -o -name 'librocblas.so*' \) -printf '%h\n' 2>/dev/null | sort -u) \
    && if [ -n "$rocm" ]; then echo "$rocm" > /etc/ld.so.conf.d/10-openjail-rocm.conf; fi \
    && ldconfig \
    && sh /opt/openjail-llm/check-deps.sh
ENV PATH="/opt/llama:${PATH}" \
    HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    OPENJAIL_LLM_CONFIG=/etc/openjail-llm/llm.toml
LABEL openjail.llm=1 \
      openjail.llm.backend="$BACKEND" \
      openjail.llm.llama_cpp="$LLAMA_CPP_REF" \
      openjail.llm.llama_cpp_commit="$LLAMA_CPP_COMMIT" \
      openjail.llm.gpu_targets="$GPU_TARGETS" \
      openjail.llm.cuda_archs="$CUDA_ARCHS" \
      openjail.llm.rocm_runtime="$ROCM_RUNTIME" \
      openjail.llm.gate="$GATE_VERSION"
EXPOSE 11435 11436
HEALTHCHECK --interval=30s --timeout=5s \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:11436/healthz', timeout=3)"
ENTRYPOINT ["python3", "/opt/openjail-llm/llm_gate.py"]
