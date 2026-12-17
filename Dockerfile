# Optional Pi (`openjail build --pi`). openjail puts a checksum-verified Node.js and pi/package*.json in the build
# context (pi/ stays empty otherwise); pi-subagents-hub, when pi/package.json takes it from source (`file:hub`), is
# built first (hub/, GigAnon's fork at a pinned commit) and installed as a copy of its package (npm --install-links,
# so dist/ but not src/); npm ci without install scripts resolves the locked packages in this stage, then
# `--pi-package` ones (extra-packages, exact versions; the image keeps the resulting package-lock.json), applies
# openjail's patches to installed packages (pi/patches/<scope>+<name>+<version>.patch, refused on another version),
# builds openchamber-pi-connector (connector/, GigAnon's fork at a pinned commit; no runtime dependencies: only its
# dist/ is kept), and keeps the vendored themes (themes/, awesome-pi-themes' themes/*.json at a pinned commit) that
# the installed Pi loads. Only node (no npm), the packages, the connector and the themes reach the image, under
# /opt/openjail/pi.
FROM debian:13-slim AS pi
COPY pi/ /ctx/
RUN set -e; mkdir -p /opt/openjail/pi; [ -f /ctx/node.tar.gz ] || exit 0; \
    mkdir /node; tar -xzf /ctx/node.tar.gz -C /node --strip-components=1; \
    if [ -d /ctx/hub ]; then \
      cd /ctx/hub; PATH=/node/bin:$PATH npm ci --ignore-scripts --no-audit --no-fund; PATH=/node/bin:$PATH npm run build; \
      rm -rf node_modules; \
    fi; \
    cd /opt/openjail/pi; cp /ctx/package.json /ctx/package-lock.json .; \
    if [ -d /ctx/hub ]; then ln -s /ctx/hub hub; fi; \
    PATH=/node/bin:$PATH npm ci --install-links --ignore-scripts --omit=dev --no-audit --no-fund; \
    if [ -s /ctx/extra-packages ]; then \
      PATH=/node/bin:$PATH npm install --install-links --ignore-scripts --omit=dev --no-audit --no-fund --save-exact $(cat /ctx/extra-packages); \
      for p in $(sed 's/@[^@]*$//' /ctx/extra-packages); do /node/bin/node -e ' \
        const fs = require("fs"), d = "node_modules/" + process.argv[1], j = require("./" + d + "/package.json"); \
        const conv = ["extensions", "skills", "prompts", "themes"].some(x => fs.existsSync(d + "/" + x)); \
        if (!j.pi && !conv) { console.error(process.argv[1] + ": not a Pi package (no \"pi\" manifest, no extensions/ skills/ prompts/ themes/)"); process.exit(1); }' "$p"; done; \
    fi; \
    if ls /ctx/patches/*.patch >/dev/null 2>&1; then \
      apt-get update; apt-get install -y --no-install-recommends patch; \
    fi; \
    for f in /ctx/patches/*.patch; do \
      [ -f "$f" ] || continue; \
      b=$(basename "$f" .patch); v=${b##*+}; n=$(echo "${b%+*}" | tr + /); \
      got=$(/node/bin/node -p "require('./node_modules/$n/package.json').version"); \
      [ "$got" = "$v" ] || { echo "$b: installed $n is $got, the patch is for $v (pi/patches)"; exit 1; }; \
      (cd "node_modules/$n" && patch -p1 --forward < "$f"); \
    done; \
    if [ -d /ctx/connector ]; then \
      cd /ctx/connector; \
      PATH=/node/bin:$PATH npm ci --ignore-scripts --no-audit --no-fund; PATH=/node/bin:$PATH npm run build; \
      mkdir /opt/openjail/pi/openchamber-pi; cp -r dist package.json LICENSE README.md /opt/openjail/pi/openchamber-pi/; \
      cd /opt/openjail/pi; \
    fi; \
    if [ -d /ctx/themes ]; then \
      /node/bin/node /ctx/themes/check-themes.mjs /ctx/themes/themes /opt/openjail/pi/themes "$(cat /ctx/themes/default)"; \
      cp /ctx/themes/LICENSE /opt/openjail/pi/themes/LICENSE; \
    fi; \
    rm -f hub; mkdir bin; cp /node/bin/node bin/; rm -rf /root/.npm

FROM debian:13-slim

# build-essential/pkg-config/python3-dev: a C/C++ toolchain, for pip packages without wheels, node-gyp, cargo's
# linker, cgo, make.
# xvfb/xauth: a virtual X display (xvfb-run). The lib* list: what an Electron app needs (Electron 44's ldd, plus
# electron-builder's default .deb dependencies), e.g. draw.io desktop run with `xvfb-run -a <app> --no-sandbox
# --disable-gpu`; fonts-liberation so rendered text has glyphs.

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash ca-certificates curl git less procps ripgrep fd-find jq unzip zip tmux ncurses-term \
        python3 python3-pip python3-venv python-is-python3 file nano \
        build-essential pkg-config python3-dev \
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
    printf '{\n  "disableRemoteControl": true,\n  "env": { "DISABLE_UPDATES": "1", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1" }\n}\n' \
        > /etc/claude-code/managed-settings.json; \
    claude --version

# Pi's packages are listed in the agent settings openjail writes at each start (subagents load only packages from
# settings, not `pi -e` ones). PI_OFFLINE: no automatic network activity (model catalog refresh), PI_SKIP_VERSION_CHECK
# below: no version check; updates come from rebuilding the image. (Pi 1.7.0 dropped its install telemetry.)
COPY --from=pi /opt/openjail/pi /opt/openjail/pi
RUN set -e; [ -x /opt/openjail/pi/bin/node ] || { rmdir /opt/openjail/pi /opt/openjail 2>/dev/null; exit 0; }; \
    ln -s /opt/openjail/pi/bin/node /usr/local/bin/node; \
    ln -s /opt/openjail/pi/node_modules/.bin/pi /usr/local/bin/pi; \
    printf '%s\n' '#!/bin/sh' '# OpenChamber checks for an opencode binary at start, even when it only connects to a server' \
      '# (here openjail'"'"'s Pi connector). It gets this one: the version the connector reports, nothing else.' \
      'case "$1" in --version|-v) echo "${OPENJAIL_OPENCODE_COMPAT:-0.0.0}" ;;' \
      '  *) echo "no opencode here: OpenChamber reaches Pi through openjail'"'"'s connector" >&2; exit 1 ;; esac' \
      > /opt/openjail/pi/bin/opencode-stub; chmod 755 /opt/openjail/pi/bin/opencode-stub; \
    node --version; pi --version

# The image is user-agnostic: openjail runs it with --user <host uid:gid>.
# /home/openjail is replaced by the project's home directory at run time; 0777 keeps the bare image usable by any uid.
# /home/opencode (the user's name before 2026-11) points there, for absolute paths saved by older versions.
RUN mkdir -p /home/openjail /workspace && chmod 0777 /home/openjail /workspace && ln -s /home/openjail /home/opencode
# `openjail pi` runs Pi in tmux (pi/tmux.conf in the repo).
COPY tmux.conf /etc/openjail/tmux.conf

# opencode, or nothing for a Pi-only image (`openjail --pi build`).
COPY --chmod=755 bin/ /usr/local/bin/

# Baked plugins (offline-ready): `plugin add` into a throwaway HOME, keep its config entry and npm cache.
# openjail copies /opt/openjail/seed into the project's home at start. Build with --plugin SPEC to change the set.
# cockpit's "run subagents in the background" guidance is switched off by default (it misleads the agents).
ARG PLUGINS="opencode-cockpit@0.11.2"
LABEL openjail.plugins="$PLUGINS"
RUN set -e; command -v opencode >/dev/null || exit 0; export HOME=/tmp/seedhome; mkdir -p "$HOME/.cache/opencode/npm" "$HOME/.config/opencode" \
    /opt/openjail/seed/.cache/opencode /opt/openjail/seed/.config; \
    for p in $PLUGINS; do opencode plugin add "$p"; done; \
    cp -a "$HOME/.cache/opencode/npm" /opt/openjail/seed/.cache/opencode/; \
    cp -a "$HOME/.config/opencode" /opt/openjail/seed/.config/; \
    case "$PLUGINS" in *opencode-cockpit*) mkdir -p /opt/openjail/seed/.config/opencode-cockpit; \
      printf '{\n  "subagents": {\n    "guidance": false\n  }\n}\n' > /opt/openjail/seed/.config/opencode-cockpit/config.json;; esac; \
    chmod -R a+rwX /opt/openjail/seed; rm -rf "$HOME"

# No telemetry, no update checks, by default (a user's [env] can still override): Claude Code's nonessential traffic
# (telemetry, error reports, feedback, release notes; also in its managed settings), Pi's version check (Pi has no
# install telemetry since 1.7.0), opencode's update check, and DO_NOT_TRACK for the CLIs that honour it (agents run npm & co.).
# opencode has no analytics; its model catalog fetch stays (cloud providers need it). OpenChamber has none either;
# openjail points its update checks at a dead end when it starts it.
ENV HOME=/home/openjail DISABLE_UPDATES=1 DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    PI_OFFLINE=1 PI_SKIP_VERSION_CHECK=1 OPENCODE_DISABLE_AUTOUPDATE=1 DO_NOT_TRACK=1
WORKDIR /workspace
CMD ["bash"]
