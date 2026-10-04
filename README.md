# openjail

Run opencode v2 in a hardened per-project Docker container. Stdlib-only Python, single file.

```
./openjail build [--version X.Y.Z]   # default latest; fetch opencode (x64 glibc), build openjail/opencode:<ver>
./explore.sh probe           # answers the open design questions, paste the output back
cd /path/to/project
openjail [opts] opencode [opencode args]
openjail serve               # detached container + opencode background service (no-op if running)
openjail join [container]    # TUI attached to that service
openjail run                 # serve + join
openjail list [-a]
openjail bash|stop [container]
```

Global options go before the subcommand: `-C DIR` (project directory, default cwd), `--config-dir DIR`, `--gpu amd`, `-e K[=V]`, `--image`, `--dry-run`.

## What it does

- Project mounted at `/workspace`, run as the host uid:gid (image is user-agnostic).
- Read-only rootfs, `--cap-drop ALL`, `no-new-privileges`, `--init`, default bridge network.
- Per-project volumes: `openjail-home-<hash>` (HOME, sessions) and `openjail-tmp-<hash>` (/tmp).
- Config root (`--config-dir`, `$OPENJAIL_CONFIG_DIR`, else `~/.config/opencode`): each top-level
  entry is bind-mounted read-only into `~/.config/opencode/`; the rest of that dir stays writable.
  Symlinks are resolved on the host before mounting.
- `--gpu amd`: `/dev/kfd`, `/dev/dri`, and `--group-add` for the numeric gids that own them.

One running container per project: sessions and the service's `service.json` live in the shared per-project
home volume, so a second container would clobber the first. `opencode`, `join` and `run` exec into the running
one; `opencode` otherwise starts an ephemeral container that lives as long as its TUI. `serve` starts a
persistent one (`sleep infinity` as PID 1, then `opencode service start`); stop it with `openjail stop`.
Before each start, empty entries in `~/.config/opencode` (stubs of earlier read-only mounts) are removed.

## Per-project extension (`<project>/.openjail/`)

- `env`: `KEY=VALUE` lines, passed to the container (`HOME` and `USER` are managed by openjail).
  Later layers win: `.openjail/env`, then `-e`.
- `Dockerfile`: builds the project's own image, rebuilt silently when anything in `.openjail/` (except `env`) or the
  base image changes. Start it with `ARG BASE` / `FROM ${BASE}`; the build context is `.openjail/`.
- The directory is mounted read-only at `/workspace/.openjail`.
- Privileged settings (GPU, extra mounts, devices) are deliberately not read from the project: it is writable
  by the agent and may come from a clone. They will live in user-level config.

## Not in this slice

User-level config file (privileged per-project settings), `export`/`import`, `gc`.

## Unverified

- Latest-version discovery uses the installer's endpoint (`opencode.ai/update/api/latest/cli/npm`); not run from the dev sandbox.
- Tarball layout (the build takes the file named `opencode` wherever it is).
