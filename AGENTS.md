# Codevis contributor instructions

Humans and coding agents follow this file. Tool-specific files point here.
Use the same review and verification standards for every contribution.

## Project and directory map

Codevis reads saved Java traces and draws [memory maps](docs/memory-maps.md)
in Python. The [internal Java preview](docs/preview.md) uses an external
engine for breakpoint discovery and tracing. Start with the
[glossary](docs/GLOSSARY.md) and
[decisions](docs/adr/). The working plan in `docs/plan.md` may be local.

- `docs/adr/` records accepted decisions. Keep historical plan copies intact.
- `legacy/cs1302-pycodevis/` is reserved for the frozen visualization
  snapshot. Keep new development outside that directory.
- `.agents/` holds shared rules, skills, review guidance and license records.
  Keep local notes in ignored `.agents/memory/`. Never store secrets there.
- `src/codevis/` owns the CLI, integrated jobs and migration adapter.
  Listing and saved-trace rendering must work without Java. Breakpoint
  discovery must never run a guest. Keep a visualization's trace available
  after a drawing failure. Keep the preview adapter in the root package.
  The root package owns the
  [execution cache](docs/preview.md#reuse-a-previous-execution).
  Match verified inputs and builds, keep the cache off by default and
  run guests outside the storage lock. For [batch tracing](docs/preview.md#trace-independent-programs),
  select hits before dispatch, run every miss independently and publish
  the last eligible result per key in input order. The integrated
  [session](docs/preview.md#close-a-session-with-work-in-progress) owns
  cancellation. Preserve completed captures on close and discard pending
  writes on interrupt. Keep caller-owned adapters reusable.
  Share the [JVM budget](docs/preview.md#share-a-jvm-budget) across
  discovery and fresh captures in one session. Supplied tracers own
  their limits. Keep cache hits outside admission.
  The libraries under `packages/` are
  `core`, `renderer-memory-map` and `tracer-java`. Develop the
  [standalone Java tracer](CONTRIBUTING.md#java-tracer-development)
  directly in this repository. Contributors may inspect and adapt
  `cs1302-tracer` source. Preserve applicable notices. Keep one root `uv.lock`.
  Run [standalone tests](docs/standalone-java.md#verification) in
  `packages/tracer-java/tests/` with a full JDK. Keep the wheel import
  check independent of Java.
- `.github/` contains workflows, templates and checks. `tests/` covers
  contributor tools and `tests/integration/` checks installed wheels.
  Run batch tests with an entry point that supports spawned processes.
  Use the unittest command below or the PR workflow's `python -c` invocation.
  Keep snapshot tests in `packages/core/tests/`. The isolated core wheel
  runs them without the other packages or Java. Keep the
  [Java result examples](docs/java-results.md) independent of core.
  Run the [paired benchmark](docs/java-results.md#benchmark-reference)
  separately on the designated host. Use `.github/scripts/benchmark.sh`
  for acceptance. Keep private inputs outside the checkout.
  Keep drawing tests in `packages/renderer-memory-map/tests/`. Run them
  with the isolated renderer wheel and core, without Java or the tracer.
  Use synthetic images in `docs/images/` for public examples.
  Test [modern Java import](docs/modern-java.md) against the frozen JSON
  fixtures without importing or executing the archived package.

## Setup and checks

Install the [prerequisites](CONTRIBUTING.md#local-setup). Run these commands
at the root with standard CPython 3.14. The uv commands
and hooks read [.python-version](.python-version) at the repository root.
Use the uv version in [uv.toml](uv.toml) and the Ruff and ty pins in
the [setup guide](CONTRIBUTING.md#local-setup).

```sh
prek install --install-hooks
prek validate-config prek.toml
uv run --no-project python .github/scripts/release_versions.py
uv sync --locked
uv build --all-packages
uv run --locked python -m compileall -q .github/scripts tests src packages
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m unittest discover -s packages/core/tests -v
uv run --locked python -m unittest discover -v \
  -s packages/renderer-memory-map/tests
uv run --locked python .github/scripts/check_wheels.py
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked ty check
uv run --no-project python .github/scripts/check_assets.py
prek run --all-files
```

Prek checks tracked files and may fix whitespace. Inspect the diff.
Verify the exact staged tree in a disposable checkout before bootstrap.
Keep historical documents byte-identical. Run the frozen file check
with `uv run --no-project python .github/scripts/check_frozen.py`.
CI also checks candidate bytes against the base revision's approved
digests. The release check compares
the manifest, version file, four project versions and internal ranges,
then runs `uv lock --check`. Reserve `--write` for a release proposal.
Follow the [review process](CONTRIBUTING.md#release-process).
Follow the [Python rules](.agents/rules/python.md) for Google style and
full docstrings. Prek checks private helpers and complete parameter lists.
Run the [verification skill](.agents/skills/verify-codevis/SKILL.md)
before handoff. Only the maintainer can accept a release candidate after
an isolated advisory audit by a different provider. Keep the protected
job pending until separate GitHub release authorization. PyPI publication
also requires separate authorization. Report failures, skipped work and
unverified behavior.

## Python variable naming rules

Apply these rules when writing, editing or reviewing Python. Follow the
[Python style guide](.agents/rules/python.md) for the rest of the code.
Preserve names required by an existing public API or external format.
For example, read the JSON key `elapsedMillis` into `elapsed_ms`.

### Formatting and casing

- Use `snake_case` for variables and functions. Never use `camelCase`.
- Use `UPPER_SNAKE_CASE` for module constants such as `MAX_RETRIES`.
- Prefix internal module names and private class or instance attributes
  with one underscore, as in `_cache`, `_retry_count` and `_DEFAULT_TIMEOUT_MS`.
- Append one underscore to avoid a Python keyword, as in `class_` or `from_`.

### Safety and readability

- Never shadow built-ins such as `list`, `dict`, `str`, `int`, `id`, `type`
  or `input`. Choose a specific name such as `user_id` or use a trailing
  underscore. Avoid bare `file`. Use `file_path` or `source_stream`.
- Use `_` for unused loop counters and discarded unpacked values, as in
  `for _ in range(5)` and `first, _, last = parts`.
- Never use the single letters `l`, `O` or `I`. Other single-letter names
  are allowed only in comprehensions, lambdas or loops spanning at most
  three lines.
- Reject vague fillers such as `data`, `info`, `val`, `value`, `item`,
  `temp`, `tmp`, `res` and `obj` during review. Use specific names such as
  `source_bytes` or `trace_result`. Spell out words such as `current_date`
  instead of using cryptic abbreviations such as `cur_dt`.

### Meaning and units

- Start boolean names with `is_`, `has_`, `can_` or `should_`. Prefer
  positive names such as `is_ready` over `is_not_ready`.
- Use plural nouns for lists, sets and tuples, such as `active_users`
  and `error_messages`. Omit container suffixes such as `_list` and `_arr`.
- Show the key and the mapped result in dictionary names such as
  `user_by_id` and `scores_by_player`.
- Give raw measurements a unit suffix, as in `timeout_seconds`,
  `max_size_bytes` and `distance_pixels`.
- Use type annotations instead of Hungarian notation. Write
  `names: list[str]` instead of `str_names`.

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
