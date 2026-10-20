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

# Baked plugins (offline-ready): `plugin add` into a throwaway HOME, keep its config entry and npm cache.
# openjail copies /opt/openjail/seed into the home volume at start. Build with --plugin SPEC to change the set.
# cockpit's "run subagents in the background" guidance is switched off by default (it misleads the agents).
ARG PLUGINS="opencode-cockpit@0.11.0"
LABEL openjail.plugins="$PLUGINS"
RUN set -e; export HOME=/tmp/seedhome; mkdir -p "$HOME/.cache/opencode/npm" "$HOME/.config/opencode" \
    /opt/openjail/seed/.cache/opencode /opt/openjail/seed/.config; \
    for p in $PLUGINS; do opencode plugin add "$p"; done; \
    cp -a "$HOME/.cache/opencode/npm" /opt/openjail/seed/.cache/opencode/; \
    cp -a "$HOME/.config/opencode" /opt/openjail/seed/.config/; \
    case "$PLUGINS" in *opencode-cockpit*) mkdir -p /opt/openjail/seed/.config/opencode-cockpit; \
      printf '{\n  "subagents": {\n    "guidance": false\n  }\n}\n' > /opt/openjail/seed/.config/opencode-cockpit/config.json;; esac; \
    chmod -R a+rwX /opt/openjail/seed; rm -rf "$HOME"

ENV HOME=/home/opencode
WORKDIR /workspace
CMD ["bash"]
