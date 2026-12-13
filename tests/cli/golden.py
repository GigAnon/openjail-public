#!/usr/bin/env python3
"""Golden-output (snapshot) tests for openjail's CLI, run with --dry-run.

Each case in golden/cases.toml runs `openjail --dry-run <args>` in a fresh, isolated environment (fake HOME, a fresh
jail created by `openjail init`, a stub engine that is never used by dry runs) and compares the normalised output
(stdout and stderr together, then `rc=<n>`) with golden/expected/<name>.txt.

    python3 tests/cli/golden.py                 # check every case
    python3 tests/cli/golden.py -k serve        # cases whose name contains "serve"
    python3 tests/cli/golden.py --update        # rewrite the expected files (and drop stale ones)

Stdlib only, Python 3.11 or later. Nothing is written outside a private temp folder (removed at exit) and the
expected/ folder. Each process has its own sandbox, so two runs at once do not clobber each other.
"""
import argparse
import atexit
import difflib
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OPENJAIL = REPO / "openjail"
CASES_FILE = HERE / "golden" / "cases.toml"
EXPECTED = HERE / "golden" / "expected"

WORK = Path(tempfile.mkdtemp(prefix="ojcli-golden-"))  # per process: the paths in the output are normalised
atexit.register(shutil.rmtree, WORK, ignore_errors=True)
INIT_SNAP = WORK.parent / (WORK.name + "-init")  # `openjail init` once per process, copied into each case
atexit.register(shutil.rmtree, INIT_SNAP, ignore_errors=True)
HOME = WORK / "home"
JAIL = WORK / "jail"
BIN = WORK / "bin"  # stub engines: they shadow any real docker/podman, and dry runs never call them
TIMEOUT = 120
FIXED_MTIME = 1_700_000_000
# The login name openjail sees in every case. A fixed, unlikely name: it can never collide with a harness word
# (claude, pi, opencode, home ...) in the output, and the output does not depend on the machine's login or host name.
USER_NAME = "ojtestuser"

# [limits] written into every config that does not set its own [limits] table: the defaults come from the host's RAM
# and CPUs, which would make the output differ between machines.
FIXED_LIMITS = '\n[limits]\nmemory = "8g"\nmemory_swap = "8g"\ncpus = 2\npids = 4096\n'
CASE_KEYS = {"name", "args", "toml", "files", "copy", "env", "cwd", "expect_rc", "note", "min_python"}


def load_cases(path=CASES_FILE):
    data = tomllib.loads(path.read_text())
    cases, seen = [], set()
    for c in data.get("case", []):
        unknown = set(c) - CASE_KEYS
        if unknown:
            raise SystemExit(f"{path}: case {c.get('name')!r}: unknown keys {sorted(unknown)}")
        name = c.get("name", "")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", name):
            raise SystemExit(f"{path}: bad case name {name!r}")
        if name in seen:
            raise SystemExit(f"{path}: duplicate case name {name!r}")
        if not isinstance(c.get("args"), list) or not all(isinstance(x, str) for x in c["args"]):
            raise SystemExit(f"{path}: case {name!r}: args must be a list of strings")
        seen.add(name)
        cases.append(c)
    return cases


def subst(text):
    """`<jail>` and `<home>` in args, env values, toml text and file contents: the fixed paths of this run."""
    return str(text).replace("<jail>", str(JAIL)).replace("<home>", str(HOME))


def base_env(case_env):
    env = {"PATH": f"{BIN}:/usr/bin:/bin", "HOME": str(HOME), "LANG": "C.UTF-8",
           "OPENJAIL_ENGINE": "docker", "GIT_CONFIG_NOSYSTEM": "1", "LOGNAME": USER_NAME, "USER": USER_NAME}
    for k, v in (case_env or {}).items():
        env[k] = subst(v)
    # an empty value unsets a variable for openjail (it reads these with os.environ.get and truthiness)
    return {k: v for k, v in env.items() if v != ""}


def sandbox_env(extra):
    """The environment for init and for the case. Nothing from the caller's shell (XDG_*, OPENJAIL_*) gets in."""
    return base_env(extra)


def prepare_stubs():
    BIN.mkdir(parents=True, exist_ok=True)
    for tool in ("docker", "podman"):
        stub = BIN / tool
        stub.write_text("#!/bin/sh\nexit 1\n")
        stub.chmod(0o755)


def run_openjail(argv, cwd, env):
    return subprocess.run([sys.executable, "-I", str(OPENJAIL), *argv], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=TIMEOUT)


def ensure_limits(text):
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:  # a deliberately broken config: written as is, openjail reports it
        return text
    if "limits" not in parsed:
        text = text.rstrip("\n") + "\n" + FIXED_LIMITS
    return text


def init_jail():
    """`openjail init` into JAIL. It writes only the jail folder (nothing under HOME), so the first run of the process is
    kept and copied for the other cases: the same files, without a Python start per case."""
    if INIT_SNAP.exists():
        shutil.copytree(INIT_SNAP, JAIL)
        return
    init = run_openjail(["init", str(JAIL)], cwd=str(WORK), env=sandbox_env({}))
    if init.returncode != 0:
        raise RuntimeError(f"openjail init failed: {init.stdout}")
    shutil.copytree(JAIL, INIT_SNAP)


def build_sandbox(case):
    """Fresh HOME and jail for one case; returns the environment to run openjail in."""
    shutil.rmtree(WORK, ignore_errors=True)
    HOME.mkdir(parents=True)
    prepare_stubs()
    env = sandbox_env(case.get("env"))
    init_jail()
    toml = JAIL / "config" / "openjail.toml"
    text = subst(case["toml"]) if "toml" in case else toml.read_text()
    toml.write_text(ensure_limits(text))
    for rel, content in (case.get("files") or {}).items():
        dest = HOME / rel[2:] if rel.startswith("~/") else JAIL / rel.removeprefix("<jail>/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(subst(content))
    for dest, src in (case.get("copy") or {}).items():  # repo file copied into the sandbox (dest: as files)
        target = HOME / dest[2:] if dest.startswith("~/") else JAIL / dest.removeprefix("<jail>/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / src, target)
    cwd = JAIL / case.get("cwd", "workspace")
    cwd.mkdir(parents=True, exist_ok=True)
    pin_mtimes(JAIL, HOME)
    return env, str(cwd)


def pin_mtimes(*roots):
    """Every file and folder in the sandbox gets one fixed mtime: openjail keys some labels on mtimes (the OpenChamber
    AppImage's fingerprint), and the files are written afresh for each case."""
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            for name in dirnames + filenames:
                os.utime(os.path.join(dirpath, name), (FIXED_MTIME, FIXED_MTIME), follow_symlinks=False)
        os.utime(root, (FIXED_MTIME, FIXED_MTIME))


def project_hash():
    """The data-dir hash of this run's jail (openjail's phash: sha1 of the jail path), which depends on the sandbox."""
    return hashlib.sha1(str(JAIL.resolve()).encode()).hexdigest()[:8]


def normalise(text):
    """Remove what differs between machines and between runs; the rest must match exactly.

    The login and host names of the machine running the suite are deliberately not replaced: they could equal a word
    that is part of the output (a user called `claude` would rewrite `--claude`). The sandbox sets USER_NAME instead,
    and no dry-run output carries the host name. Addresses are replaced only when they depend on the machine: the
    bind addresses 0.0.0.0 and 127.0.0.1 stay, since they are what a run line or a message promises."""
    text = text.replace(str(HOME), "<HOME>").replace(str(WORK), "<WORK>").replace(str(REPO), "<REPO>")
    text = text.replace(sys.executable, "<PYTHON>")
    text = re.sub(rf"\b{project_hash()}\b", "<HASH>", text)  # the project hash: data dir, labels
    text = re.sub(r'(hash[": ]+|openjail/)[0-9a-f]{8}\b', r"\1<HASH>", text)  # other projects' hashes (plain dirs)
    text = re.sub(r"openjail\.fp=[0-9a-f]{10}\b", "openjail.fp=<FP>", text)  # covers the sandbox path too
    text = re.sub(r"(?m)\}\n +\.\.\.$", "} ...", text)  # argparse before 3.13 wraps the usage line's last "..."
    text = re.sub(r"(?m)^ +[~^ ]*[~^][~^ ]*\n", "", text)  # traceback caret lines (their layout differs by version)
    text = re.sub(r"(, line )\d+(, in )", r"\1<N>\2", text)  # traceback frames: no script line numbers
    text = re.sub(r"/[^\s\"']*/python3\.\d+/", "<PYLIB>/", text)
    text = re.sub(r"\bpython \d+\.\d+\.\d+", "python <pyver>", text)
    text = re.sub(r"(openjail-[a-z0-9-]+?-(?:(?:claude|pi)-)?)[0-9a-f]{4}\b", r"\1<hex>", text)  # container names
    text = re.sub(r"/tmp/tmp[a-z0-9_]{8}\b", "<TMP>", text)  # tempfile.mkdtemp() build contexts
    text = re.sub(r"--user \d+:\d+", "--user <uid>:<gid>", text)
    text = re.sub(r"\b(passwd|group)-\d+-\d+\b", r"\1-<uid>-<gid>", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?", "<TS>", text)
    text = re.sub(r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b)\d{1,3}(?:\.\d{1,3}){3}\b", "<IP>", text)
    text = re.sub(r"argcomplete: (installed|NOT installed)", "argcomplete: <ARGCOMPLETE>", text)
    text = re.sub(r"(\d+ GiB of RAM|--cache-ram \d+ MiB)", "<RAM>", text)
    text = re.sub(r"(?m)^limits .*\(defaults from this host\)$", "limits <HOST DEFAULTS>", text)  # RAM and CPUs of the host
    text = re.sub(rf"\b{USER_NAME}\b", "<USER>", text)  # only the sandbox login name (see base_env)
    return text


def render(case):
    """The normalised snapshot text for one case: 'rc=<n>' then the output."""
    env, cwd = build_sandbox(case)
    argv = [subst(a) for a in case["args"]]
    result = run_openjail(["--dry-run", *argv], cwd=cwd, env=env)
    out = normalise(result.stdout)
    if out and not out.endswith("\n"):
        out += "\n"
    return result.returncode, f"rc={result.returncode}\n{out}"


def too_old(case):
    """A case whose output depends on the Python version (argparse's help layout) names the oldest one it fits."""
    return tuple(int(x) for x in case.get("min_python", "0").split(".")) > sys.version_info[:2]


def check_case(case):
    """(ok, message). The message is a unified diff when the snapshot differs."""
    name = case["name"]
    rc, actual = render(case)
    if "expect_rc" in case and rc != case["expect_rc"]:
        return False, f"{name}: rc={rc}, expect_rc says {case['expect_rc']}\n{actual}"
    path = EXPECTED / f"{name}.txt"
    if not path.exists():
        return False, f"{name}: no expected file ({path.name}); run with --update"
    expected = path.read_text()
    if expected == actual:
        return True, ""
    diff = difflib.unified_diff(expected.splitlines(keepends=True), actual.splitlines(keepends=True),
                                fromfile=f"expected/{path.name}", tofile=f"actual {name}")
    return False, "".join(diff)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("-k", metavar="SUBSTR", help="only cases whose name contains SUBSTR")
    ap.add_argument("--update", action="store_true", help="rewrite the expected files; delete stale ones")
    a = ap.parse_args(argv)
    cases = load_cases()
    selected = [c for c in cases if (a.k is None or a.k in c["name"]) and not too_old(c)]
    if a.update:
        EXPECTED.mkdir(parents=True, exist_ok=True)
        bad = []
        for c in selected:
            rc, actual = render(c)
            if "expect_rc" in c and rc != c["expect_rc"]:
                bad.append(c["name"])
                print(f"{c['name']}: rc={rc}, expect_rc says {c['expect_rc']}: fix the case", file=sys.stderr)
            (EXPECTED / f"{c['name']}.txt").write_text(actual)
        if a.k is None:
            keep = {f"{c['name']}.txt" for c in cases}
            for stale in sorted(EXPECTED.glob("*.txt")):
                if stale.name not in keep:
                    stale.unlink()
                    print(f"removed stale {stale.name}")
        print(f"wrote {len(selected)} expected files")
        return 1 if bad else 0
    failed = 0
    for c in selected:
        ok, msg = check_case(c)
        if not ok:
            failed += 1
            print(f"FAIL {c['name']}")
            print(msg, end="" if msg.endswith("\n") else "\n")
    print(f"{len(selected)} cases, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
