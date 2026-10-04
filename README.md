# openjail

Run opencode v2 in a hardened per-project Docker container. Stdlib-only Python, single file.

## Quick start

Needs Docker (your user must be able to run it), Python 3.11+ and internet for the first build.

```
git clone https://github.com/GigAnon/openjail && cd openjail
./openjail build                                 # downloads the latest opencode, builds the image
ln -s "$PWD/openjail" ~/.local/bin/openjail      # optional: put it on your PATH
cd ~/some/project && openjail run                # starts the container and opens the TUI here
```

Your `~/.config/opencode` (providers, agents) is used read-only if it exists. `openjail stop` ends the container.

## Commands

```
./openjail build [--version X.Y.Z]   # default latest; fetch opencode (x64 glibc), build openjail/opencode:<ver>
cd /path/to/project
openjail init [DIR]           # create config/ and workspace/
openjail [opts] opencode [opencode args]
openjail serve               # detached container + opencode background service (no-op if running)
openjail join [container]    # TUI attached to that service
openjail run                 # serve + join
openjail reload              # stop + serve: applies config changes
openjail reload-opencode [name]  # opencode service restart only: agents/skills edits, container kept
openjail gc [--days N]        # delete /tmp files older than N days (7), drop superseded project image tags
openjail export [-o FILE] [--with-project]   # image(s) -> one .tar.gz for an air-gapped host
openjail import FILE          # docker load (+ re-tag the project image for this jail dir)
openjail list [-a]
openjail bash|stop [container]
```

Global options go before the subcommand: `-C DIR` (default: current directory), `--config-dir DIR`, `--gpu amd`, `-e K[=V]`, `--image`, `--dry-run`.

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

## Jail dir: per-project configuration

```
myproject/               # found by walking up from the current directory (or -C)
├── config/              # never mounted into the container
│   ├── openjail.toml
│   └── Dockerfile       # optional; build context is config/
└── workspace/           # mounted at /workspace (a plain directory)
```

`openjail init [DIR]` creates it. Run openjail anywhere under the jail dir: the container is per jail dir, and
opencode starts in the matching subdirectory of `/workspace`. Without a `config/openjail.toml` above the current
directory, that directory itself is the workspace and only command-line flags apply.

```toml
gpu = "amd"
config_dir = "~/.config/opencode"      # host opencode config root (default); relative = under config/
[env]
HIP_VISIBLE_DEVICES = "1"              # HOME and USER are managed by openjail
[[mounts]]
src = "~/models"
dst = "/models"                        # read-only unless rw = true
```

A running container keeps the config it started with: `run`, `join` and `opencode` only attach. Use
`openjail reload` after editing the toml, the Dockerfile or the opencode config root (openjail warns when
they changed). `openjail reload-opencode` is the lighter option when opencode itself is stale (agents, skills): it only
runs `opencode service restart`, no new mounts, so it cannot pick up toml or Dockerfile changes. Single files such as `opencode.jsonc` are bind-mounted, and an editor that replaces the file
leaves the container on the old one until the next start. Full examples are in `examples/config/`.

Flags override the toml (`--gpu`, `--config-dir`, `-e`). `config/Dockerfile` builds the project's own image,
silently, whenever it or the base image changes: start it with `ARG BASE=openjail/opencode:latest` / `FROM ${BASE}` (the default only silences a Docker lint warning; openjail always passes `BASE`).

Trust: `config/` is as trusted as your shell. The agent cannot reach it, and a repository cloned into `workspace/`
cannot ship config. Do not clone a whole jail dir from an untrusted source (openjail warns if the jail dir is a git
repository). Env values are visible to the agent inside the container: no secrets.

## Limits

No user-level config file for privileged per-project settings. `gc` does not prune old base images (`docker rmi openjail/opencode:<ver>`).

## Air-gapped hosts

On a connected host: `openjail build`, then `openjail export` (base image, all its tags) or
`openjail -C <jail> export --with-project` (adds the image built from `config/Dockerfile`; it is built first if needed).
Copy the archive and this repo (only `openjail` is needed) to the target; there, with Docker installed:
`openjail import openjail-bundle.tar.gz`, then use it as usual. Run `import` with `-C <jail>` (or inside it) to
re-tag the project image: its tag embeds a hash of the jail dir's path, so a different path would otherwise rebuild
it, which needs the network. Keep `config/` identical on both sides: the tag also hashes its files and the base image.
