FROM debian:13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git less procps ripgrep fd-find jq unzip zip \
        python3 python3-pip python3-venv python-is-python3 file \
    && ln -s "$(command -v fdfind)" /usr/local/bin/fd \
    && rm -rf /var/lib/apt/lists/*

# The image is user-agnostic: openjail runs it with --user <host uid:gid>.
# A 0777 home lets any uid write into a freshly created named volume.
RUN mkdir -p /home/opencode /workspace && chmod 0777 /home/opencode /workspace

COPY --chmod=755 opencode /usr/local/bin/opencode

ENV HOME=/home/opencode
WORKDIR /workspace
CMD ["bash"]
