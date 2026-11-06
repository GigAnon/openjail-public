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
    && num="${LLAMA_CPP_REF#b}" && case "$num" in ''|*[!0-9]*) num=0;; esac \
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
    && cmake --build build --target llama-server llama-bench -j"$(nproc)"
RUN mkdir -p /out && cp build/bin/llama-server build/bin/llama-bench /out/ \
    && find build -name '*.so*' -exec cp -P {} /out/ \; \
    && cp .commit /out/llama.cpp.commit && cp LICENSE /out/LICENSE.llama.cpp

# ---------------------------------------------------------------------------- build: CUDA
FROM docker.io/nvidia/cuda:${CUDA_VERSION}-devel-ubuntu${UBUNTU_VERSION} AS build-cuda
ARG CMAKE_COMMON
# 52 = Maxwell (GTX 980 Ti, smoke tests), 86 = Ampere (RTX A6000), 89 = Ada (RTX 6000 Ada).
# "-real" = machine code (SASS): no PTX JIT at start (the container's HOME is a tmpfs, a JIT cache
# would not survive) and CUDA minor-version compatibility applies. 89-virtual (PTX) lets newer
# GPUs JIT-compile it when the driver is recent enough.
ARG CUDA_ARCHS="52-real;86-real;89-real;89-virtual"
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake gcc-14 g++-14 \
    && rm -rf /var/lib/apt/lists/*
ENV CC=gcc-14 CXX=g++-14 CUDAHOSTCXX=g++-14
COPY --from=src /src /src
WORKDIR /src
# libcuda.so comes from the host driver at run time: allow it to be missing at link time.
RUN cmake -S . -B build $CMAKE_COMMON $(cat .buildinfo) -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="$CUDA_ARCHS" \
        -DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined \
    && cmake --build build --target llama-server llama-bench -j"$(nproc)"
RUN mkdir -p /out && cp build/bin/llama-server build/bin/llama-bench /out/ \
    && find build -name '*.so*' -exec cp -P {} /out/ \; \
    && cp .commit /out/llama.cpp.commit && cp LICENSE /out/LICENSE.llama.cpp

# ---------------------------------------------------------------------------- build: CPU only
FROM docker.io/library/ubuntu:${UBUNTU_VERSION} AS build-cpu
ARG CMAKE_COMMON
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake \
    && rm -rf /var/lib/apt/lists/*
COPY --from=src /src /src
WORKDIR /src
RUN cmake -S . -B build $CMAKE_COMMON $(cat .buildinfo) && cmake --build build --target llama-server llama-bench -j"$(nproc)"
RUN mkdir -p /out && cp build/bin/llama-server build/bin/llama-bench /out/ \
    && find build -name '*.so*' -exec cp -P {} /out/ \; \
    && cp .commit /out/llama.cpp.commit && cp LICENSE /out/LICENSE.llama.cpp

# ---------------------------------------------------------------------------- runtime bases
# ROCm: the same -full image (the GPU math libraries are most of its size; trimming them to
# gfx1100 is a later, measured step).
FROM ${ROCM_IMAGE} AS run-rocm
FROM docker.io/nvidia/cuda:${CUDA_VERSION}-runtime-ubuntu${UBUNTU_VERSION} AS run-cuda
# The host's driver libraries (libcuda...) and nvidia-smi are bind-mounted here by
# `openjail llm up` with gpu = "nvidia-host" (no NVIDIA container toolkit on the host). The
# toolkit modes put them in standard paths instead; this path is then simply empty.
RUN mkdir -p /usr/local/nvidia/lib64 /usr/local/nvidia/bin
ENV LD_LIBRARY_PATH=/usr/local/nvidia/lib64:/usr/local/cuda/lib64 \
    PATH=/usr/local/nvidia/bin:/usr/local/cuda/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
FROM docker.io/library/ubuntu:${UBUNTU_VERSION} AS run-cpu

FROM build-${BACKEND} AS build

# ---------------------------------------------------------------------------- final
FROM run-${BACKEND}
ARG BACKEND
ARG LLAMA_CPP_REF=b12124
ARG LLAMA_CPP_COMMIT=8bed7cfb999cebc03d2cc5b78911026a8d57549a
ARG GPU_TARGETS=gfx1100
ARG CUDA_ARCHS="52-real;86-real;89-real;89-virtual"
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-aiohttp libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /etc/openjail-llm /models /opt/openjail-llm
COPY --from=build /out/ /opt/llama/
COPY gate/llm_gate.py /opt/openjail-llm/llm_gate.py
# The binaries have no RPATH: register their directory with the dynamic linker (rather than
# LD_LIBRARY_PATH, which the CUDA base image sets for the driver libraries). The backends
# (libggml-*.so) are loaded from the binaries' own directory.
RUN echo /opt/llama > /etc/ld.so.conf.d/00-openjail-llm.conf && ldconfig
ENV PATH="/opt/llama:${PATH}" \
    HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    OPENJAIL_LLM_CONFIG=/etc/openjail-llm/llm.toml
LABEL openjail.llm=1 \
      openjail.llm.backend="$BACKEND" \
      openjail.llm.llama_cpp="$LLAMA_CPP_REF" \
      openjail.llm.llama_cpp_commit="$LLAMA_CPP_COMMIT" \
      openjail.llm.gpu_targets="$GPU_TARGETS" \
      openjail.llm.cuda_archs="$CUDA_ARCHS"
EXPOSE 11435 11436
HEALTHCHECK --interval=30s --timeout=5s \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:11436/healthz', timeout=3)"
ENTRYPOINT ["python3", "/opt/openjail-llm/llm_gate.py"]
