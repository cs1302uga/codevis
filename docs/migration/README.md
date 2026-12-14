# Codevis history and attribution

Codevis preserves the main histories of two projects. Git assigned new
commit IDs when the histories moved from SHA-1 to SHA-256. Use the
[visualization table](cs1302-pycodevis.tsv) or the
[tracer table](cs1302-pytracer.tsv) to translate IDs in either direction.
Each row pairs an original commit with its recreated commit before any
files moved. The tables exclude the later moves, import merge and
post-cutoff migration records.

## Source cutoffs

The first parent of the import merge is the Codevis base. Each other
parent moves the files of one recreated tip without changing their
contents or modes. The names below identify the temporary import refs.
The merge retains both histories even after those refs are removed.

### Visualization

The 23 commits reachable from `cs1302-pycodevis` at `refs/heads/main`
map to `refs/heads/cs1302-pycodevis/main`. The second parent places the
[original project](../../legacy/cs1302-pycodevis/) under its archive path.
The original and recreated tips follow in that order.

```text
9bd6c5e59ab04053a48c199e5e4bdb8b6f432f55
6301605a76e19b3eee478060f7bbc98fee3c356f15dc5f7b4e91fcf9fcf968b3
```

### Tracer

The single commit on `cs1302-pytracer` at `refs/heads/main` maps to
`refs/heads/cs1302-pytracer/main`. The third parent preserves the
[historical tracer plan](../tracer/plan-draft-5.md) from `docs/plan.md`.
The original and recreated tips follow in that order.

```text
a8f49cd30c0288d0c761366901dd1227d374065e
a249a61c6127c51a5135f7aafbf7ebd3464875cc16b25c6c506ab1cd9f083c5b
```

Draft 5 is a historical record. Current Codevis decisions supersede any
conflicting instructions, including the instruction to give the draft to
tracer implementers. Give implementers only the independently audited
handoff and approved inputs. Keep this repository, its history, the draft,
legacy code and recorded examples outside their environment.

## Verification and scope

The [history verifier](../../.github/scripts/verify_history.py) checked
all 24 mappings against independent inventories and separate export and
import marks for each source. It verified ref targets, reachability,
parent order, identities, dates, message bytes, paths, modes and contents.
It rejected a deliberately altered mapping. IDs quoted in historical
messages still refer to the originals.

Recreating the commits changed the bytes covered by their SSH signatures.
The recreated commits omit those signatures. Private SHA-1 archives
retain the original signed objects. The selected histories contained no
tags, Git notes, gitlinks or additional product branches. Tool checkpoints,
worktree branches and files outside Git were excluded.

## Licenses and attribution

The [MIT License](MIT.txt) covers Michael E. Cotterell's original work in
the historical tracer plan and the archived visualization project,
including his example programs, recordings, diagrams and trace fixtures.
The historical labels `cs1302-pytracer Authors` and
`cs1302-pycodevis Authors` both refer to Michael E. Cotterell.

Keep the [visualizer attribution](../../legacy/cs1302-pycodevis/LICENSE)
for material adapted from cs1302-code-visualizer and the
[upstream tracer notice](cs1302-tracer.LICENSE) for cs1302-tracer.
The import includes no tracer executable. Recursive fonts retain their
[project notice](../../legacy/cs1302-pycodevis/src/pycodevis/assets/LICENSE-OFL.txt)
and [fixture notice](../../legacy/cs1302-pycodevis/tests/fixtures/fonts/LICENSE-OFL.txt)
under the SIL Open Font License 1.1.
