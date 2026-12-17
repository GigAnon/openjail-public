# CLI non-regression tests

Tests of the `openjail` script itself, without a container engine, a network or an image.

    python3 -m unittest discover -s tests/cli -q        # everything, about 4-5 minutes
    python3 tests/cli/golden.py [-k NAME] [--update]    # the --dry-run snapshots only

- `golden.py`, `golden/cases.toml`, `golden/expected/`: `openjail --dry-run ...` output per case, normalised
  (container name suffixes, temp paths, uid/gid, host RAM...). `--update` rewrites the expected files: read the diff.
- `fake/`: a fake `docker`/`podman` (scripted state, call log); see `fake/README.md`.
- `test_scen_*.py`, `test_gap_*.py`: commands run against the fake engine in an isolated HOME; assertions on the
  engine calls, the state left behind, exit codes and messages.
- `test_unit_*.py`: functions called directly (the script is loaded with `SourceFileLoader`).
- `test_fake_engine*.py`: the fake engine itself.
- `OPENJAIL_UNDER_TEST=<path>`: run the tests against another copy of the script (used to check that a deliberate
  break is caught).
- `INVENTORY.md`: the checklist the suite was written against; `REVIEW.md`: the independent review and its
  mutation probes. Each `test_gap_*.py` starts with the review lines it covers.

Known bugs are tests of the desired behaviour marked `@unittest.expectedFailure` (`# known bug: ...`): fixing
one turns it into an unexpected success, then remove the decorator.

Not covered here (real engine needed): `tests/podman/run.sh`, `tests/pi/run.sh`, `tests/completion.sh`.
`build` cases in the golden set need no network: `--dry-run build` prints the URLs it would download and downloads nothing.
