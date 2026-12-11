# deptry setup completed

Added deptry 0.25.1 to the uv development environment and documented:

```bash
uv run --locked deptry .
```

## Changes

- `pyproject.toml`: added `deptry>=0.25.1` to the dev group and set
  `known_first_party = ["pycodevis"]`.
- `uv.lock`: locked deptry 0.25.1 and its new dependencies, click 8.5.1,
  requirements-parser 0.13.1, and tomli 2.5.0. No previously locked package
  versions changed.
- `README.md`: added the command and explained its production-import scope.

The initial scan reported 72 DEP003 findings on the project's own imports.
Explicit first-party classification fixed them. All five default rules remain
enabled, with no ignores or custom package mappings. Runtime dependency
declarations and application code are unchanged.

## Verification

- Configured deptry scan: zero findings across all 33 production Python files.
- Verbose scan: every source file included; tests excluded; lazy `PIL` and
  `resvg_py` imports detected.
- Temporary negative fixture: undeclared import produced DEP001 and exit 1.
  The fixture was removed after verification.
- `uv lock --check`: passed.
- Ruff formatting: all 54 files already formatted.
- Ruff lint and ty type checks: passed.
- Pytest: 171 passed in 19.92 seconds on Python 3.14.6.
- `git diff --check`: passed.

Changes are uncommitted. This check audits dependency declarations and imports;
it does not identify unused development tools or replace runtime tests.

## Verification sources

<!-- markdownlint-disable MD013 -->

| Source | Dependency setup | Correctness | Regression checks |
| --- | --- | --- | --- |
| [Setup evidence](/tmp/pycodevis-deptry-setup-evidence-20261210.json) | Installation, baseline, configured scan, and lockfile comparison. | Includes the negative fixture and production-file/import coverage assertions. | No existing locked version changes. |
| [Check evidence](/tmp/pycodevis-deptry-checks-20261210.json) | Documented deptry command and lock consistency. | Zero deptry findings. | Ruff, ty, and whitespace checks, including command arguments, stdin, stdout, stderr, and exit status. |
| [Test evidence](/tmp/pycodevis-deptry-pytest-20261210.json) | Locked project environment. | — | Complete pytest output and exit status: 171 passed. |

## Approved plan sources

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
