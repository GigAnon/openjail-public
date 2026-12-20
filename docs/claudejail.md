# claudejail: running Claude Code in an openjail-style container

A design note from October 2026, kept for its reasoning. One thing changed since: Claude Code no longer has a
container and a home of its own. From v3 a project has one container and one home for every agent its image holds
(see the README, "Claude Code" and "Credential deny rules").

Outcome of a design discussion (2026-10-04). Since 2026-10-21 openjail keeps per-project state in
directories under `~/.local/share/openjail` instead of Docker volumes; "volume" below means that per-project home. Status 2026-10-20: a first slice is built and merged into main for v1.1 (`--claude`, see the
README section "Claude Code"); the sketch below is otherwise unchanged. Facts come from Anthropic's
public docs read that day (links at the end); anything not checked is marked **unverified**.

## Conclusion

**Isolating Claude Code itself is the most important part.** Isolating the session's workspace is the easy
half: dev containers already do it. But a container is being started anyway, so it should also hold
Claude Code, its login, its sessions and everything it spawns. The host then runs no Claude process at all,
only the thin launcher that starts Docker.

## Why isolating Claude itself matters

Remote Control (continue a local session from the phone or claude.ai) works by the CLI connecting
outbound to Anthropic. The docs state that execution and filesystem access stay on "your machine".
On a host install that machine is the host, running as the user (the CLI refuses
`--dangerously-skip-permissions` as root, so it is not root, but the user's SSH keys, browser
profiles and other repos are all reachable).

- A compromised claude.ai account can steer any connected session. Outbound connection, no inbound port:
  the firewall is not in the way.
- The session transcript is stored on Anthropic's servers while connected.
- It is opt-in (`/remote-control`, `claude remote-control`, `claude --remote-control`) or auto-connect
  when a session starts; the auto-connect default and who sets it (an org admin can) were **not
  confirmed**. A host install may have it on without the operator knowing.
- It can be hard-disabled with the documented `disableRemoteControl` setting, deliverable through
  managed settings. It is also unavailable when `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` or
  `DISABLE_GROWTHBOOK` is set. That disables the feature, not the code path.
- Trusted Devices (device credential required) exists; off by default on Pro/Max. How strong it is
  against a stolen session token is **unverified**.

In a jail all of this lives in the container: Claude Code, its credentials, MCP servers, hooks,
subagents, Remote Control. Claude Code reads `/etc/claude-code/managed-settings.json` on Linux at the
highest settings precedence. With a read-only rootfs the agent cannot edit it, and unlike a
repo-defined dev container a cloned repository cannot override it. Baking
`{"disableRemoteControl": true}` into the image gives a hard-off the agent and the repo cannot undo
(the key being honoured from that file is **unverified**).

Remaining risks with the jail: the workspace is still host-writable; credentials inside the container
are readable by the agent; with Remote Control off, a compromised account cannot steer the container, but
it can still reach cloud sessions and stored transcripts.

## Dev containers vs claudejail

Dev containers already give: Claude Code in a container, project bind-mounted, a named volume for
`~/.claude` (with `CLAUDE_CONFIG_DIR` set so `.claude.json` lands in it), a non-root user, optional
egress firewall and managed settings. `mounts` and `runArgs` in `devcontainer.json` can add folders and
GPU devices (AMD: `--device=/dev/kfd`, `--device=/dev/dri`, `--group-add`; group GIDs cannot be looked
up dynamically from the static file; **untested**). It also works without VS Code through the Dev
Containers CLI (as far as the docs indicate).

What openjail adds:

- `config/` is never mounted and lives outside the repo, so a cloned repository cannot change container
  settings. `devcontainer.json` is repo-controlled.
- `--cap-drop ALL`, read-only rootfs, `no-new-privileges`. Anthropic's reference firewall needs
  `NET_ADMIN`/`NET_RAW`, which conflicts with `--cap-drop ALL`; egress would need another mechanism.
- No editor on the host acting as a privileged bridge into the container.
- One launcher and one config model for opencode and Claude Code.

Dropped from the claudejail idea: air-gap export/import. Claude Code needs Anthropic (or Bedrock/Vertex)
for every request, so an offline image is useless. `gc` and the per-project volumes still apply.

If only workspace isolation is wanted, a dev container is the cheaper answer.

## Plan usage (not API)

Claude Code (the official CLI, local) supports logging in with a Pro or Max account, and that is its
default credential. For containers and CI, `claude setup-token` prints a one-year OAuth token for
`CLAUDE_CODE_OAUTH_TOKEN`; it authenticates against the subscription. This is the sanctioned path.

Not a path: using subscription OAuth in other tools. Anthropic's terms restrict it (clarified Feb 2026,
enforced April 4, 2026; OpenCode removed Pro/Max login). A reported May 2026 plan to return third-party
access through separate Agent SDK credits was paused on June 15, 2026; scripted use (`claude -p`, Agent
SDK) currently draws from normal subscription limits, a revised plan is pending. For opencode, use a
Console API key (prepaid credits, billed separately from the plan, per-workspace spend limits).

Limits of the token route: a `setup-token` token can only make model requests. It cannot establish
Remote Control sessions or fetch claude.ai connectors. Remote Control needs the full `/login`
credential (`~/.claude/.credentials.json`, mode 0600, in the home volume). Browser login inside a
container usually needs the "paste code" step.

## Sketch (not built)

A tool profile in the same script (binary, config dir, state dirs, start command), `claudejail`
as a symlink or `--tool claude`, rather than a fork. Estimated at hours for a first slice, a day
for polish (estimates, not measured).

- Reused as is: jail dir and `config/`, per-project home and tmp volumes, uid:gid, read-only rootfs,
  caps, mounts, env, gpu option, gc.
- `CLAUDE_CONFIG_DIR` inside the home volume for state (credentials, sessions, `.claude.json`).
  Host config (settings, `CLAUDE.md`, agents, skills, commands) mounted read-only entry by entry as
  openjail does for opencode.
- No background service model: start a sleeping container and exec `claude` into it.
- Managed settings file baked into the image (`disableRemoteControl`, optionally others).
- Install: **no node/npm needed.** Claude Code ships as a native binary (the npm package only wraps the
  same binary; the installed `claude` does not invoke Node). Three ways, in order of fit:
  1. Signed apt repo (Debian 13 base): add `/etc/apt/keyrings/claude-code.asc` from
     `https://downloads.claude.ai/keys/claude-code.asc`, check the fingerprint
     `31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE`, add the `stable` (or `latest`) repo line,
     `apt install claude-code`. System path, no auto-update through Claude Code, matches a read-only
     rootfs and a pinned image. Needs `curl` and `gnupg` at build time.
  2. Direct download in `build`, like opencode: `https://downloads.claude.ai/claude-code-releases/<ver>/`
     publishes a `manifest.json` (SHA256 per platform) and `manifest.json.sig`; verify the signature
     (releases from 2.1.89 on), then the binary checksum. Linux binaries are not individually code-signed,
     so the manifest signature is the integrity check. The manifest's platform key names were not
     checked (**unverified**).
  3. `curl -fsSL https://claude.ai/install.sh | bash` (optionally `-s stable` or a version): installs
     under `~/.local/share/claude/versions/` with a launcher at `~/.local/bin/claude`. In a jail `$HOME`
     is the per-project volume, so this would land in state, not the image. Not recommended.
  Disable self-update in the baked managed settings (`DISABLE_UPDATES`, which also blocks `claude update`;
  `DISABLE_AUTOUPDATER` alone does not). Requirements: x64 or arm64, 4 GB+ RAM, Debian 10+/Ubuntu 20.04+/
  Alpine 3.19+; ripgrep is normally bundled (the image already has it).

## Cloud and local sessions

- Cloud to local: `claude --teleport [<id>]` or `/teleport`. Loads the history and checks out the
  session's branch. It is a copy; new local work does not appear in the cloud session. Needs a clean
  tree, a checkout of the same repository (not a fork), the branch pushed, the same account, and claude.ai
  auth (no API key, no Bedrock/Vertex). Inside a jail the container needs git credentials to fetch.
- Local to cloud: no way to push an existing terminal session from the CLI. `claude --cloud "task"`
  starts a new cloud session for the current repo (clones the GitHub remote at the current branch, so
  push first; otherwise uploads a bundle under 100 MB). The Desktop app can send a local session up
  from its Open in menu.
- `claude -p "msg" --cloud <session-id>` queues a message into a running cloud session.

## Open questions

- Manifest platform key names for the direct-download route (the apt route avoids the question).
- Whether `DISABLE_UPDATES` in managed settings (or the image env) is enough to keep a read-only rootfs
  from producing update errors.
- Does `disableRemoteControl` in `/etc/claude-code/managed-settings.json` behave as expected?
- Does Remote Control run correctly from a container with the full login in the volume?
- Egress restriction without `NET_ADMIN` (host-side proxy or network policy?).
- Auto-connect default for Remote Control today.

## Sources (read 2026-10-04)

- https://code.claude.com/docs/en/setup
- https://code.claude.com/docs/en/authentication
- https://code.claude.com/docs/en/devcontainer
- https://code.claude.com/docs/en/claude-code-on-the-web
- https://code.claude.com/docs/en/remote-control
- https://www.theregister.com/software/2026/02/20/anthropic-clarifies-ban-on-third-party-tool-access-to-claude/5014546
- https://mlq.ai/news/anthropic-ends-paid-access-for-claude-in-third-party-tools-like-openclaw/
- https://www.betterclaw.io/blog/openclaw-anthropic-subscription-ban
- https://thenewstack.io/anthropic-pauses-claude-agent-sdk-subscription-change/
