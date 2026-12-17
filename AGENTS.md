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
  cancellation. Check [cached Java delivery](docs/java-results.md#deliver-a-cached-java-trace)
  without rerunning a valid hit when export facts are missing. For the
  internal standalone adapter verify the installed builds and compare
  the source bytes used for lookup with the actual submission. Test a
  dependency changed and restored during compilation on both JDKs.
  Compare [effective budgets](docs/preview.md#override-tracing-budgets)
  across Python, CLI and cache reuse. Check cancellation without a deadline.
  Check [JVM heap migration](docs/preview.md#choose-jvm-heaps) against
  compiler, declaration worker and guest launches on both JDKs.
  Preserve completed captures on close and discard pending
  writes on interrupt. Keep caller-owned adapters reusable.
  Run the [installed publication tests](tests/integration/java_publication.py)
  with both pinned JDKs. Check guest side effects in a new session after
  close and interrupt during drawing.
  For [saved Java exports](docs/java-results.md#export-a-saved-java-trace),
  reload the native file and use the receipt from that save. Keep the
  job facts out of the native file. Test identical traces from distinct
  jobs and refuse stale measurements without launching Java.
  Share the [JVM budget](docs/preview.md#share-a-jvm-budget) across
  discovery and fresh captures in one session. Check standalone progress
  at one slot and worker reuse with spare capacity. Caller-owned tracers
  set their own limits. Keep cache hits outside admission.
  The libraries under `packages/` are
  `core`, `renderer-memory-map` and `tracer-java`. Develop the
  [standalone Java tracer](CONTRIBUTING.md#java-tracer-development)
  directly in this repository. Contributors may inspect and adapt
  `cs1302-tracer` source. Preserve applicable notices. Keep one root `uv.lock`.
  Run [standalone tests](docs/standalone-java.md#verification) in
  `packages/tracer-java/tests/` with a full JDK. The Linux PR jobs run
  the installed suite on both pinned Temurin builds. Check normal worker
  retirement separately from host termination on Linux, macOS and Windows.
  Keep the concurrent label test on the default analysis timeout. Verify
  [standalone saves](docs/standalone-java.md#save-a-standalone-result)
  after session close, including jobs without a capture. Exercise
  [fresh CLI delivery](CONTRIBUTING.md#fresh-java-delivery) through the
  supplied tracer before changing the preview default. Check both
  [result envelopes](docs/standalone-java.md#version-1-result-envelopes)
  against independent inputs without rerunning the guest. Preserve
  [retained positions and stream prefixes](docs/standalone-java.md#single-stack-steps)
  in each writer. Keep the wheel
  import check independent of Java. Keep JavaParser in an isolated analysis
  process. Keep [declaration workers](docs/standalone-java.md#declaration-workers)
  private to their session and count idle workers toward its JVM limit.
  Keep each compiler, worker and guest under its own supervisor. Run the
  [host termination trial](docs/standalone-java.md#host-termination)
  from an independent observer with disposable inputs on both JDKs.
  Limit [startup recovery](docs/standalone-java.md#workspace-recovery)
  to verified private workspaces after every owned process has exited.
  Test competing sessions and uncertain ownership in disposable roots.
  Verify the bundled parser digest and license in the
  [installed wheel checks](tests/integration/installed.py).
- `.github/` contains workflows, templates and checks. `tests/` covers
  contributor tools and `tests/integration/` checks installed wheels.
  Run batch tests with an entry point that supports spawned processes.
  Use the unittest command below or the PR workflow's `python -c` invocation.
  Keep snapshot tests in `packages/core/tests/`. The isolated core wheel
  runs them without the other packages or Java. Keep the
  [Java result examples](docs/java-results.md) independent of core.
  Run the [paired benchmark](docs/java-results.md#benchmark-reference)
  separately on the designated host. Use `.github/scripts/benchmark.sh`
  for acceptance. Run both independent producers and the
  [standalone result](tests/integration/benchmark_standalone.py) against
  the same workload. Keep private inputs outside the checkout.
  Keep drawing tests in `packages/renderer-memory-map/tests/`. Run them
  with the isolated renderer wheel and core, without Java or the tracer.
  Use synthetic images in `docs/images/` for public examples.
  Test [modern Java import](docs/modern-java.md) against the frozen JSON
  fixtures without importing or executing the archived package. Check
  [modern result envelopes](docs/modern-java.md#modern-v1-result-envelopes)
  with independent examples in the isolated core wheel.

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
Prek checks docstrings for private helpers and complete parameter lists.
Run the [verification skill](.agents/skills/verify-codevis/SKILL.md)
before handoff. Only the maintainer can accept a release candidate after
an isolated advisory audit by a different provider. Keep the protected
job pending until separate GitHub release authorization. PyPI publication
also requires separate authorization. Report failures, skipped work and
unverified behavior.

## Workflow and routing

1. Read [Git rules](.agents/rules/git.md) before branch, commit or PR work.
   Start a short branch from current `main`. Use `feat/<issue>-slug`,
   `fix/<issue>-slug` or `chore/<issue>-slug`. Keep commits small and atomic.
2. Read and follow the [Python rules](.agents/rules/python.md) before
   writing, editing or reviewing Python, including scripts, tests, examples
   and tooling. Manually review
   [local variable names](.agents/rules/python.md#local-variable-names)
   throughout each function or method you change, even when Ruff passes.
   Check type annotations and Google-style docstrings too.
   Read the [architecture rules](.agents/rules/architecture.md) for design,
   tracing, rendering, migration or release changes. Use the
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
