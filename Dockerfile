FROM debian:13-slim

# xvfb/xauth: a virtual X display (xvfb-run). The lib* list: what an Electron app needs (Electron 44's ldd, plus
# electron-builder's default .deb dependencies), e.g. draw.io desktop run with `xvfb-run -a <app> --no-sandbox
# --disable-gpu`; fonts-liberation so rendered text has glyphs.

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git less procps ripgrep fd-find jq unzip zip \
        python3 python3-pip python3-venv python-is-python3 file nano \
        xvfb xauth \
        libglib2.0-0t64 libgtk-3-0t64 libnss3 libnspr4 libasound2t64 libatk1.0-0t64 libatk-bridge2.0-0t64 \
        libatspi2.0-0t64 libcairo2 libcups2t64 libdbus-1-3 libpango-1.0-0 libxcomposite1 libxdamage1 libxfixes3 \
        libxkbcommon0 libgbm1 libnotify4 libsecret-1-0 libxss1 libxtst6 xdg-utils fonts-liberation \
    && ln -s "$(command -v fdfind)" /usr/local/bin/fd \
    && rm -rf /var/lib/apt/lists/*

# Optional Claude Code (`openjail build --claude`), from Anthropic's signed apt repo (native binary, no node/npm).
# The managed settings have the highest precedence; the agent cannot edit them (read-only rootfs) and a cloned
# repo cannot override them: Remote Control off, no self-update (updates come from rebuilding the image).
ARG CLAUDE=
ARG CLAUDE_CHANNEL=stable
ARG CLAUDE_VERSION=
RUN set -e; [ -n "$CLAUDE" ] || exit 0; \
    apt-get update; apt-get install -y --no-install-recommends gnupg; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL https://downloads.claude.ai/keys/claude-code.asc -o /etc/apt/keyrings/claude-code.asc; \
    fpr="$(gpg --show-keys --with-colons /etc/apt/keyrings/claude-code.asc | awk -F: '/^fpr:/ {print $10; exit}')"; \
    [ "$fpr" = 31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE ] || { echo "unexpected Claude Code key: $fpr" >&2; exit 1; }; \
    echo "deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/$CLAUDE_CHANNEL $CLAUDE_CHANNEL main" \
        > /etc/apt/sources.list.d/claude-code.list; \
    apt-get update; apt-get install -y --no-install-recommends "claude-code${CLAUDE_VERSION:+=$CLAUDE_VERSION}"; \
    rm -rf /var/lib/apt/lists/*; \
    mkdir -p /etc/claude-code; \
    printf '{\n  "disableRemoteControl": true,\n  "env": { "DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1" }\n}\n' \
        > /etc/claude-code/managed-settings.json; \
    claude --version

# The image is user-agnostic: openjail runs it with --user <host uid:gid>.
# /home/opencode is replaced by the project's home directory at run time; 0777 keeps the bare image usable by any uid.
RUN mkdir -p /home/opencode /workspace && chmod 0777 /home/opencode /workspace

COPY --chmod=755 opencode /usr/local/bin/opencode

# Baked plugins (offline-ready): `plugin add` into a throwaway HOME, keep its config entry and npm cache.
# openjail copies /opt/openjail/seed into the project's home at start. Build with --plugin SPEC to change the set.
# cockpit's "run subagents in the background" guidance is switched off by default (it misleads the agents).
ARG PLUGINS="opencode-cockpit@0.11.2"
LABEL openjail.plugins="$PLUGINS"
RUN set -e; export HOME=/tmp/seedhome; mkdir -p "$HOME/.cache/opencode/npm" "$HOME/.config/opencode" \
    /opt/openjail/seed/.cache/opencode /opt/openjail/seed/.config; \
    for p in $PLUGINS; do opencode plugin add "$p"; done; \
    cp -a "$HOME/.cache/opencode/npm" /opt/openjail/seed/.cache/opencode/; \
    cp -a "$HOME/.config/opencode" /opt/openjail/seed/.config/; \
    case "$PLUGINS" in *opencode-cockpit*) mkdir -p /opt/openjail/seed/.config/opencode-cockpit; \
      printf '{\n  "subagents": {\n    "guidance": false\n  }\n}\n' > /opt/openjail/seed/.config/opencode-cockpit/config.json;; esac; \
    chmod -R a+rwX /opt/openjail/seed; rm -rf "$HOME"

ENV HOME=/home/opencode DISABLE_UPDATES=1 DISABLE_AUTOUPDATER=1
WORKDIR /workspace
CMD ["bash"]
