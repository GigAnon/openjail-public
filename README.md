# openjail

Run opencode v2 in a hardened per-project Docker container. Stdlib-only Python, single file.

```
./openjail build --version 2.0.6   # fetch opencode (x64 glibc), build openjail/opencode:<ver>
./explore.sh probe           # answers the open design questions, paste the output back
cd /path/to/project
openjail [opts] opencode [opencode args]
openjail list [-a]
openjail bash [container]
```

Global options go before the subcommand: `--config-dir DIR`, `--gpu amd`, `-e K[=V]`, `--image`, `--dry-run`.

## What it does

- Project mounted at `/workspace`, run as the host uid:gid (image is user-agnostic).
- Read-only rootfs, `--cap-drop ALL`, `no-new-privileges`, `--init`, default bridge network.
- Per-project volumes: `openjail-home-<hash>` (HOME, sessions) and `openjail-tmp-<hash>` (/tmp).
- Config root (`--config-dir`, `$OPENJAIL_CONFIG_DIR`, else `~/.config/opencode`): each top-level
  entry is bind-mounted read-only into `~/.config/opencode/`; the rest of that dir stays writable.
  Symlinks are resolved on the host before mounting.
- `--gpu amd`: `/dev/kfd`, `/dev/dri`, and `--group-add` for the numeric gids that own them.

## Not in this slice

`serve` / `join` / `run`, project layer (`.openjail/Dockerfile`), per-project env, `export`/`import`, `gc`.
The `explore.sh probe` output decides how `serve`/`join` work (v2 shared background service).

## Unverified

- Latest-version discovery: `--version` is required. npm `opencode-ai` `latest` is v1 (1.18.x), so it is not a source;
  the v2 installer resolves versions from some metadata URL (see `explore.sh discover`, installer lines ~165-205).
- Tarball layout (the build takes the file named `opencode` wherever it is).
