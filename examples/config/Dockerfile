# Example project image. Copy this directory's files into <jail dir>/config/.
# The build context is config/. The image is rebuilt automatically when this file, anything next to it
# (except openjail.toml) or the base image changes. Build on a connected host if you need the air-gap bundle.

ARG BASE=openjail/opencode:latest
FROM ${BASE}

# The build runs as root. At runtime the container runs as your host uid with a read-only root filesystem.
USER root

# 1. System packages, e.g. a library's headers (the base image already has a C/C++ toolchain: build-essential,
#    pkg-config, python3-dev).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# 2. Python environment. Install under /opt: /home/openjail and /tmp are per-project volumes that mask whatever
#    the image holds there. Debian's python is externally managed (PEP 668), hence the venv.
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && chmod -R a+rX /opt/venv
ENV VIRTUAL_ENV=/opt/venv
ENV PATH=/opt/venv/bin:$PATH
# ROCm PyTorch instead of (or in addition to) requirements.txt; match the index to your ROCm version:
# RUN /opt/venv/bin/pip install --no-cache-dir --index-url https://download.pytorch.org/whl/rocm6.3 torch

# 3. Any other read-only tooling, for example:
# ADD https://example.com/tool-1.2.tar.gz /opt/tool/
# ENV PATH=/opt/tool/bin:$PATH

# Do not set USER, ENTRYPOINT, WORKDIR or HOME (openjail manages them), and do not write to
# /home/openjail, /workspace or /tmp: they are volumes or mounts at runtime.
