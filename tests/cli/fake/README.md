# Fake container engine

`docker` is a stdlib Python script; `podman` is a symlink to it. Put this directory first on PATH
(`OPENJAIL_ENGINE=docker` in the test env) and openjail talks to the fake instead of a real engine.

## Env

- `FAKE_ENGINE_LOG`: each call appends one line: `<program> <argv joined with shlex.join>`, even failing calls.
- `FAKE_ENGINE_ENVLOG`: each `run` and `exec` call appends one JSON line `{"argv": [...], "env": {NAME: value}}`; `env`
  holds the `-e NAME` (no `=`) variables of the call with the values the fake got in its own environment, as a real
  engine client would pass them on (openjail keeps secrets off the client's command line this way). `run` also records
  them in the container's `env`.
- `FAKE_ENGINE_STATE`: JSON state file, read at every call, rewritten only when it changed. Unset: empty, not saved.

## State

    {"containers": [{"name", "id", "image", "labels": {}, "running": true, "ports": {}, "env": [],
                     "mounts": [], "created": "...", "rm": false, "logs": "..."}],
     "images": {"openjail/opencode:latest": {"labels": {}, "id": "sha256:...", "env": ["PATH=..."]}},
     "volumes": {"name": {"labels": {}}},
     "exec": [{"match": "<regex on the exec command, args joined by spaces>", "stdout": "", "stderr": "", "rc": 0}],
     "fail": [{"match": "<regex on the logged call line>", "stderr": "...", "rc": 1}]}

`FAKE_ENGINE_STATE_PODMAN`: when the program is `podman`, the state file of Podman alone (docker and podman then hold
different containers); `FAKE_ENGINE_SECCOMP`: the seccomp profile path Podman's `info` reports.

Missing keys default to empty. `exec` rules: first match wins, default rc 0. `fail` rules: checked
before anything runs; the call is logged and not executed.
Optional: a container may carry `"host_config": {...}` (the HostConfig that `inspect` returns, default `{}`); a
`fail` rule may carry `"stdout"` (printed before its rc is returned, e.g. malformed JSON); `FAKE_ENGINE_ROOTLESS=1`
adds `name=rootless` to Docker's SecurityOptions (`0` makes Podman's info report rootful; default rootless).

Archives (`save`/`load`) are JSON: `{"fake-engine-archive": 1, "images": {...}}`.

## Supported calls

`--version`, `version`, `info`, `ps`, `inspect`, `image inspect|ls|rm`, `images`, `run`, `start`, `stop`,
`kill`, `rm`, `rmi`, `exec`, `logs`, `cp`, `pull`, `tag`, `save`, `load`, `build` (logs, succeeds, adds no
image), `port`, `network inspect`, `volume create|inspect|ls|rm`. Options outside these tables exit 2.

`run` does not execute the command: `-d` records a running container, a foreground run records an exited
one (not kept with `--rm`). `stop`/`kill` remove `--rm` containers.

## Templates

Only the Go-template subset openjail uses: `{{.A.B}}`, `{{json .X}}`, `{{index .Config.Labels "k"}}`,
`{{.Label "k"}}`, `{{range .X}}...{{end}}`, and literal `\t`/`\n`. Other templates exit 2 with
`fake engine: unsupported template: ...`. A plain label map prints as `k=v,k2=v2`.

To add a template: extend `ev()` (single expressions) or `parse_tpl()` (blocks) in `fake/docker`, then add
a case to `tests/cli/test_fake_engine.py`.

Unsupported calls and options fail loudly (exit 2, `fake engine: unsupported ...`).
