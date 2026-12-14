# Set up deptry

Status: approved and implemented; verification passed. See `walkthrough.md`.
Researched: 2026-12-10.

## Objective

Add the latest stable deptry to the existing uv development environment and
document a reproducible dependency check. PyPI currently reports **0.25.1**,
released March 18, 2026, with Python 3.14 support. Recheck that version when
implementation begins if approval is delayed.

## Design and scope

- Add `deptry>=0.25.1` to `[dependency-groups].dev` using uv and lock the
  resolved version in `uv.lock`. Follow the existing minimum-version style.
- Run `uv run --locked deptry .` from the repository root so installed package
  metadata is available. Use the existing dev environment, which includes the
  raster extra through `cs1302-pycodevis[raster]`.
- Keep all default rules enabled: missing dependencies (DEP001), unused
  dependencies (DEP002), transitive imports (DEP003), runtime imports of
  development dependencies (DEP004), and declared stdlib dependencies
  (DEP005).
- Start with deptry's default configuration, including its exclusion of
  tests and virtual environments. Tests should not make a runtime dependency
  appear used. Preserve the default `.gitignore` handling.
- Keep `raster` classified as an optional runtime extra. Its imports occur
  inside functions, which deptry scans. Do not classify it as a dev extra.
- Check first-party recognition of `pycodevis`, especially because the dev
  group references the project itself. Add `known_first_party = ["pycodevis"]`
  only if the baseline demonstrates a classification issue.
- Installed metadata should resolve `fonttools` to `fontTools`, `pillow` to
  `PIL`, and `resvg-py` to `resvg_py`. Add explicit module mappings only if
  verified necessary; do not suppress entire rule categories.
- Expected implementation files: `pyproject.toml`, `uv.lock`, and `README.md`.
  No existing CI or pre-commit YAML configuration was found. Creating a new
  automation system is outside this setup's scope.
- Preserve existing dependency versions where compatible. Review any required
  lockfile changes before accepting them. WOFF2 support is unrelated.

## Ordered tasks

### 1. Install and establish a baseline

Dependencies: approval of this plan. Files: `pyproject.toml`, `uv.lock`.

Run `uv add --dev 'deptry>=0.25.1'`, then `uv sync --locked` and
`uv run --locked deptry . --verbose`. Capture command arguments, stdin,
stdout, stderr, and exit status in a verification artifact.

Acceptance: deptry 0.25.1 is locked (or a newer stable release verified at
implementation time), runs under Python 3.14, and parses all production
Python files, including modern type aliases and generic syntax. Runtime
dependency declarations remain unchanged unless a real finding requires a
focused correction.

### 2. Resolve findings and verify the check

Dependencies: task 1. Files: `pyproject.toml` if configuration is needed.

Inspect each diagnostic against actual imports and installed metadata.
Prefer correcting classification or declarations to adding ignores. Record
the reason for any narrowly scoped exception. Do not remove dependencies
solely because a static check reports them unused.

Acceptance: `uv run --locked deptry .` exits zero with no findings; verbose
output confirms production sources and both lazy raster imports are scanned,
tests are excluded, and first-party imports are recognized.

Verification: in a temporary fixture outside the repository, verify that an
undeclared import produces DEP001 and a nonzero exit status. This is a one-off
configuration smoke check, not a new permanent test framework.

### 3. Document and verify the completed setup

Dependencies: task 2. Files: `README.md`, progress/completion artifacts.

Add `uv run --locked deptry .` to the README development checks and explain
that it audits production imports against core and optional dependencies.
It does not replace tests or audit whether development tools are unused.

Run the documented check, `uv lock --check`, `git diff --check`, and the
existing formatting, lint, type, and test commands once after integration.
Review the lockfile for unrelated dependency upgrades. Record results in
`walkthrough.md`, carry forward the source table below, and update `task.md`.

Acceptance: the documented command succeeds with the locked dev environment,
existing checks pass, and only approved setup changes are present. Commit
only when requested.

## Planning baseline

The planning pass inspected project files and queried live PyPI metadata.
Deptry had not yet been installed or run at that point. Implementation
confirmed the first-party classification issue and resolved it with the
planned setting. Module-name mappings were unnecessary. Completed verification
and command evidence are recorded in `walkthrough.md`.

## Sources

<!-- markdownlint-disable MD013 -->

| Source | Version and compatibility | Project integration | Verification and scope |
| --- | --- | --- | --- |
| Python Package Index. (2026). [deptry 0.25.1](https://pypi.org/project/deptry/0.25.1/). | Latest release verified through live JSON; Python >=3.10 and Python 3.14 classifier. | Tool requires project environment metadata. | Recheck latest stable at implementation time. |
| [Research command evidence](/tmp/pycodevis-deptry-plan-evidence-20261210.json) | Records selected live PyPI JSON fields. | Records lazy raster imports and repository configuration discovery. | Includes command arguments, stdin, stdout, stderr, and exit status; initial tree clean. |
| [pyproject.toml](/Users/mepcotterell/devel/cs1302-pycodevis/pyproject.toml) | Requires Python >=3.14. | Existing dev group, minimum-version convention, raster extra, and self-reference. | Preserve existing dependency structure. |
| [README.md](/Users/mepcotterell/devel/cs1302-pycodevis/README.md:55) | Existing uv workflow. | Location for the new documented check. | Existing formatting, lint, type, and test commands. |
| [fonts.py](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/fonts.py:21) and [raster.py](/Users/mepcotterell/devel/cs1302-pycodevis/src/pycodevis/raster.py:36) | — | Actual import names and lazy optional imports. | Verify classification without blanket ignores. |
| deptry contributors. (2026). [Usage and configuration, v0.25.1](https://github.com/osprey-oss/deptry/blob/0.25.1/docs/usage.md). | Version-specific guidance. | Default exclusions, function-local imports, first-party and module mappings. | Supports minimal configuration and verbose baseline inspection. |
| deptry contributors. (2026). [Supported dependency managers](https://deptry.com/supported-dependency-managers/). | PEP 621 and PEP 735 support. | Optional extras are runtime dependencies; dependency groups are development dependencies by default. | No custom dev-group configuration needed initially. |
| deptry contributors. (2026). [Rules and violations, v0.25.1](https://github.com/osprey-oss/deptry/blob/0.25.1/docs/rules-violations.md). | DEP001–DEP005. | Distinguishes runtime and development dependency checks. | Baseline and negative smoke-check expectations. |
| Astral. (n.d.). [Managing dependencies](https://docs.astral.sh/uv/concepts/projects/dependencies/). | — | `uv add --dev` and dependency groups. | Use uv to maintain project metadata and lockfile. |
