# Codevis contributor instructions

Humans and coding agents follow this file. Tool-specific files point here.
Use the same review and verification standards for every contribution.

## Project and directory map

Codevis will trace program execution and render memory maps. This checkout
contains contributor automation and architecture decisions. The product
packages arrive at M2. Start with the [glossary](docs/GLOSSARY.md) and
[decisions](docs/adr/). The working plan in `docs/plan.md` may be local.

- `docs/adr/` records accepted decisions. Keep historical plan copies intact.
- `legacy/cs1302-pycodevis/` is reserved for the frozen visualization
  snapshot. Keep new development outside that directory.
- `.agents/` holds shared rules, skills, review guidance and license records.
  Keep local notes in ignored `.agents/memory/`. Never store secrets there.
- `.github/` contains workflows, templates and checks. `tests/` checks the
  automation. The planned Python workspace uses `src/` and `packages/`.

## Setup and checks

Install the [prerequisites](CONTRIBUTING.md#local-setup). Run these commands
at the root. The build check compiles the Python automation. There is no
package build or product test suite yet. Use Python 3.14. The uv commands
and hooks read [.python-version](.python-version) at the repository root.
Use the uv version in [uv.toml](uv.toml) and the Ruff and ty pins in
the [setup guide](CONTRIBUTING.md#local-setup).

```sh
prek install --install-hooks
prek validate-config prek.toml
uv run --no-project python -m compileall -q .github/scripts tests
uv run --no-project python -m unittest discover -s tests -v
uv run --no-project python .github/scripts/check_assets.py
prek run --all-files
```

Prek checks tracked files and may fix whitespace. Inspect the diff.
Verify the exact staged tree in a disposable checkout before bootstrap.
Keep historical documents byte-identical. Run the frozen file check
with `uv run --no-project python .github/scripts/check_frozen.py`.
CI also checks candidate bytes against the base revision's approved
digests. For releases, follow the [review process](CONTRIBUTING.md#release-process).
Follow the [Python rules](.agents/rules/python.md) for Google style and
full docstrings. Run `ruff check .` and `ruff format --check .` for quick
feedback. Prek also checks private helpers and complete parameter lists.
Run the [verification skill](.agents/skills/verify-codevis/SKILL.md)
before handoff. Report failures, skipped work and unverified behavior.

## Workflow and routing

1. Read [Git rules](.agents/rules/git.md) before branch, commit or PR work.
   Start a short branch from current `main`. Use `feat/<issue>-slug`,
   `fix/<issue>-slug` or `chore/<issue>-slug`. Keep commits small and atomic.
2. Read [Python rules](.agents/rules/python.md) for code or tooling and
   [architecture rules](.agents/rules/architecture.md) for design, tracing,
   rendering, migration or release changes. Use the
   [reviewer persona](.agents/personas/code-reviewer.md) for reviews.
3. Invoke [manage-attributions](.agents/skills/manage-attributions/SKILL.md)
   before installing, copying or adapting external skills, prompts or scripts
   into `.agents/`. Read [license instructions](.agents/licenses/README.md)
   and update the registry in the same change.
4. Use Conventional Commits for every commit and PR title. Write
   `<type>[optional scope]: <description>`, such as `fix(core): retain aliases`.
   Link the PR with `Closes #<issue>`. Review and squash into `main`.
5. Never add AI attribution trailers, badges, watermarks, agent sign-offs,
   signatures or tool footers to commit messages, PR titles or descriptions,
   issue comments or source comments. Preserve required upstream notices.
6. Update AGENTS.md, .github/labeler.yml and CONTRIBUTING.md together
   whenever architecture, directory structure or workflows change.
   Keep commits, pushes, posts, merges and releases within the requested
   scope. Never expose student data or restricted tracer material.
