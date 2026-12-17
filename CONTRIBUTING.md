# Contributing to Codevis

Read [AGENTS.md](AGENTS.md) first. Use the [glossary](docs/GLOSSARY.md)
for Codevis terminology. Humans and coding agents use the same
[Git rules and labels](.agents/rules/git.md). One uv workspace builds four distributions.
The [internal Java preview](docs/preview.md) discovers breakpoints,
traces trusted programs and draws their memory maps.
The root wheel runs `tests/test_preview*.py` with
synthetic responses and no JDK. Check real requests separately with the
external engine. For discovery, compare Python and CLI locations under
equivalent source roots and verify that the program never starts.
For visualization, count guest runs before and after redrawing the saved
trace. Check a refusal before launch and a drawing failure after capture.
For [execution reuse](docs/preview.md#reuse-a-previous-execution),
use a private cache and count guest side effects in separate processes.
Test a changed and restored dependency, and verify that a hit preserves
provenance and eligible label notices.
For [batch tracing](docs/preview.md#trace-independent-programs), tie each
observation to its input independently of the returned tuple. Force two
equal requests to finish in reverse order with synchronization, then
check the next hit from a new session. Repeat with a failed second job.
For concurrent cache changes, verify that a separate writer attempts
the lock between reads. Run the suite with `python -m unittest` or
`python -c`. With `python -`, spawned writers try to reopen `<stdin>`
as a file and exit before they reach the lock.
For [session cleanup](docs/preview.md#close-a-session-with-work-in-progress),
hold two calls on the same tracer and close one. Check that its queued
jobs never launch and the other call finishes. Interrupt drawing with
a pending write and verify the next lookup misses. Repeat with ordinary
close and require a hit.
Run [the publication tests](tests/integration/java_publication.py) from
outside the checkout with all four wheels installed. Set `JAVA_HOME` to
each pinned JDK in turn and use the installed environment's Python.

```sh
python -I "$checkout/tests/integration/java_publication.py" -v
```

The guest appends one letter per execution in a disposable directory.
After close, the next session must reuse both captures. After interrupt,
it must execute both jobs again. A previously saved third job must hit
in either case.

For [JVM limits](docs/preview.md#share-a-jvm-budget), overlap discovery
with a single call and a mixed batch. Check one-slot progress with the
independent test adapter. Verify the preview refuses fresh work at one
slot and serves hits. On both pinned JDKs, suspend a standalone guest
and queue discovery and duplicate misses. Verify that a hit can return,
each launched JVM exits before the next starts and close cancels waiting
jobs. With two slots, check that the same worker serves successive jobs
and exits on close. A changed toolchain must prevent publication under
an identity that the existing worker cannot verify.
Never commit the JAR, private inputs, cache entries or captured data.

For [saved Java exports](docs/java-results.md#export-a-saved-java-trace),
compare both v1 envelopes with the original job and independent expectations.
Use completed and interrupted recordings. Check that a different save
with identical bytes cannot supply the job's measurements. Run
[`test_preview_export.py`](tests/test_preview_export.py) with the installed
root wheel without Java. Repeat direct and reloaded exports with live
results from both pinned JDKs.

## Fresh Java delivery

The installed CLI still uses the external preview. For integration checks
with trusted inputs, supply the standalone tracer to the root CLI in a
Python process. Run from a directory containing your own `Main.java`
with all four wheels installed and a pinned JDK selected.

```sh
python -I -c 'from codevis import cli, _standalone
raise SystemExit(cli.main(tracer=_standalone.trace))' \
  trace Main.java --format modern -o run.json
```

This internal path exercises `breakpoints`, `trace` and `visualize`.
For fresh delivery, keep the cache off. Use the same inputs
and limits for native, modern, SVG and PNG delivery. Check the v1 document
against the submitted job, including final output, stopped runs and
compile failures. Use an independent side effect to verify that refused
exports and failed writes never repeat the guest. Check the recovered
native file with Java unavailable.

For [tracing budgets](docs/preview.md#override-tracing-budgets), compare
Python `None` with CLI zero on both commands for each limit. With reuse
enabled, check that matching effective limits hit the same entry and
that restoring a finite value forces a miss. Use a bounded guest and an
external watchdog to test cancellation with the tracing deadline off.

Check [JVM heaps](docs/preview.md#choose-jvm-heaps) with distinct role
limits on both pinned JDKs. Compare the actual launches with the Python
requests and CLI flags. Verify that `jvm-default` removes only the guest
cap and discovery starts only the compiler. Check both spellings of the
retired flag before any cache or destination access and after `--`.

For [cached delivery](docs/java-results.md#deliver-a-cached-java-trace),
use the same internal adapter with `JAVA_HOME` set to a pinned JDK and
`--no-source-discovery --cache reuse --cache-dir DIR`. Start with an empty
private cache and a write-only guest marker outside the input roots,
working directory and cache. Request A, A and B in separate sessions.
Check for A, A and AB in the marker after each request. Repeat with
visualization first. Remove a required export field from a valid hit
and check that refusal and native recovery leave the marker unchanged.
Test a damaged checksum separately. Change an explicit second source
after lookup and restore it while javac compiles the staged copy.
Verify the changed output reaches the caller without a cache write.
The next request must execute the original program before a hit can
serve it. Repeat on both pinned JDKs with the installed wheels.

## Java tracer development

Develop and fix the Python tracer in [packages/tracer-java](packages/tracer-java/)
through the usual pull request process. Contributors may inspect, compare
and adapt the original `cs1302-tracer` Java source. Record the upstream
revision for adapted work and retain applicable license and attribution
notices. The former clean-room process is retired. Research, implementation
and integration can share a checkout and a contributor.

Use `cs1302-tracer` v5.0.1 as the compatibility baseline. Cover intended
differences with regression tests. Test the installed tracer without the
preview JAR or other Codevis packages, then check the
[typed adapter](docs/java-results.md) and both writers against independent
expectations. Keep private evidence and student inputs out of Git.
Check the [default save](docs/standalone-java.md#save-a-standalone-result)
after closing the session. Include a mixed batch with a failed job,
a bounded input cursor, a missed breakpoint and an interrupted capture.
For the [version 1 envelopes](docs/standalone-java.md#version-1-result-envelopes),
run the structural tests in [test_export.py](packages/tracer-java/tests/test_export.py)
without Java and the live cases against both pinned JDKs. Compare both
formats with the original result after each write. For
[single-stack steps](docs/standalone-java.md#single-stack-steps), include
repeated locations, a partial run and output after the last selected hit.

The standalone tracer includes the unmodified Maven Central artifact
`com.github.javaparser:javaparser-core:3.28.2` under
[Apache-2.0](packages/tracer-java/LICENSE-APACHE). Check its SHA-256
against the approved pin both before loading it in the isolated worker
and in the installed wheel test. Keep guest classes off the worker's
class path. Tracing must work offline.

For [declaration worker](docs/standalone-java.md#declaration-workers)
changes, compare cold and reused labels. Check retirement per worker,
cleanup on timeout and close, and progress with a single JVM slot.

With a full JDK selected, run the [live tracer tests](docs/standalone-java.md#verification)
separately from the Java-free import checks. Record the JDK build alongside
the results. Exercise both Temurin 21 and 25 for compatibility changes.
The [PR workflow](.github/workflows/pr-lint.yml) verifies the archive
digests for Temurin 21.0.13.1+2 and 25.0.5.1+2. It runs the installed
standalone suite on Ubuntu x86-64, including the
[host termination trial](docs/standalone-java.md#host-termination).
On both JDKs it repeats that trial, the worker retirement test and the
[workspace recovery checks](docs/standalone-java.md#workspace-recovery)
on macOS Apple Silicon and Windows x86-64. Use disposable temporary roots
for host loss, surviving children, concurrent claims and replacement tests.
Update the build numbers and checksums together when changing these pins.

## Local setup

Use Git, uv 0.13.15, Python 3.14, Node.js 24 or later, npm and ShellCheck.
CI and local commands use the pin in [uv.toml](uv.toml).
For a standalone uv installation, upgrade with
`uv --no-config self update 0.13.15`. For a package-managed installation,
use its package manager. Check which binaries your shell finds first.
Run the commands below from the repository root. The hooks use
`uv run --no-project python` for standalone checks. Workspace commands
use `uv run --locked`. Both select [Python 3.14](.python-version).
Install the command-line tools if they are missing. Ensure the uv tool bin
directory and npm global bin directory are on PATH.

```sh
uv python install 3.14
uv lock --check
uv sync --locked
uv run --locked python --version
uv tool install 'prek==0.5.10'
uv tool install 'ruff==0.17.7'
uv tool install 'ty==1.4.0'
npm install --global markdownlint-cli@0.50.0
prek install --install-hooks
prek run --all-files
```

Use the pinned tools above. Tests compare the local and CI pins.
Use the same Ruff version as CI because the docstring checks include
preview rules. Follow the [Python rules](.agents/rules/python.md) for
Google style and full docstrings. Prek runs Ruff and checks every Python
definition, including private and nested helpers. Review the documented
behavior against the tests, including exceptions from called functions.

Installation prepares the pre-commit and commit-msg hooks. Run it once
per clone and again after changing hook stages. Check the diff after
whitespace fixes and stage only the intended edits. Run the build, tests
and registry audit in [AGENTS.md](AGENTS.md#setup-and-checks). For changes
to GitHub workflows, run the following command with actionlint installed.

```sh
actionlint .github/workflows/*.yml
```

## Build and verify the workspace

Keep one [lockfile](uv.lock) at the root. Change requirements in the
owning project and run `uv lock` from the root when dependencies change.
Check the lockfile diff. The root installs all three libraries.
The renderer uses core, Pillow and resvg-py. The tracer needs JPype and can be
installed independently. Only the root provides the `codevis` command.

| Distribution | Import |
| --- | --- |
| codevis | `codevis` |
| codevis-core | `codevis_core` |
| codevis-tracer-java | `codevis_tracer_java` |
| codevis-renderer-memory-map | `codevis_renderer_memory_map` |

```sh
uv lock --check
uv sync --locked
uv build --all-packages
uv run --locked codevis --help
uv run --locked codevis --version
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m unittest discover -s packages/core/tests -v
uv run --locked python -m unittest discover -v \
  -s packages/renderer-memory-map/tests
uv run --locked python .github/scripts/check_wheels.py
```

The build writes source archives and wheels to `dist/`. The installation
check builds again in an empty temporary directory outside the checkout.
It installs each wheel in a fresh environment with its declared dependencies,
using the local builds and locked third-party versions. It checks imports,
the installed package set, CLI ownership, listing and saved trace rendering with
Java off PATH. Logs include platform, Python and JPype versions, wheel
sizes and elapsed build, install and check times. Cache state affects
these timings. No timing threshold applies at this stage.

Pull requests and nightly runs check standard CPython 3.14 on
`ubuntu-24.04` (x64), `macos-15` (Apple Silicon) and `windows-2025` (x64).
The required Ubuntu job also runs the contributor checks and tests.
Missing, skipped or failing required checks block milestone acceptance.
Run the same locked checks locally before review. The hook regression
test submits invalid examples from all four source paths to Prek.

The core wheel runs the snapshot tests in `packages/core/tests/` with
no other workspace distribution installed. Use constructed examples
to test identity across mutations, missing observations and handle reuse.
For [native trace files](docs/native-traces.md), check the reader against
the hand-authored fixture and inspect writer output independently. Keep
the fixture independent of the codec. Exercise the
[Java adapter](docs/java-results.md) with both independent producers.
Run the paired performance comparison separately on a quiet host.
For [modern Java imports](docs/modern-java.md), use the archived fixtures
as data. Build independent v1 envelopes in the core tests. Check step
causes, output prefixes, final streams and incomplete rendering decisions
before a native round trip. Separately reopen live modern exports from
both pinned JDKs after session close.
Keep the private teaching recordings outside Git.
The [renderer](docs/memory-maps.md) wheel runs the tests in
`packages/renderer-memory-map/tests/` without JPype, the tracer or a JDK.
Compare normalized SVG and decoded PNG pixels in both themes. Use synthetic
examples in `docs/images/` for public review. Keep the Recursive font and
its license together in the renderer package.
The tracer contains no engine or bundled Java libraries. Keep package
publishing disabled.

## One issue per short branch

1. Open a bug or feature issue. For maintenance, describe the desired
   workflow change in the feature form. Maintainers assign priority and
   remove the triage label once they choose a next step.
2. Branch from current main. For issue 42, a docs change could use
   `chore/42-trace-guide`. Make atomic commits such as
   `docs(core): explain trace identity`. Rebase your unpublished branch
   before review. Keep main releasable.
3. Open a PR using the template. Put `Closes #42` on its own line outside
   fenced examples. Report
   checks, gaps and any required human review. Update AGENTS.md,
   .github/labeler.yml and CONTRIBUTING.md for layout or workflow changes.
4. Review the merged result and resolve failing checks. Squash with the
   approved Conventional Commit title, inspect the final message and
   delete the branch after merge. Never include agent signatures.
   Preserve upstream notices and use the
   [attribution skill](.agents/skills/manage-attributions/SKILL.md).

## Maintainer setup

Check that the GitHub remote supports this checkout's Git object format
before migration. Have a named maintainer verify a clean checkout of the
exact initial tree, including the asset registry and both policy scripts.
Bootstrap the reviewed files on main before relying on base-branch
workflows. Require pull requests, current reviews and the PR lint jobs
`metadata`, `verify` and `release-review` on main. Dismiss stale approvals.
Use squash merges with the PR title. Restrict bypass and direct pushes.

Use an authenticated GitHub CLI account with permission to manage labels.
The default target is `cs1302uga/codevis`. Preview the commands offline.
The next command creates missing labels and updates managed labels in place.

```sh
.github/scripts/setup-labels.sh --dry-run
.github/scripts/setup-labels.sh
```

Use `--repo OWNER/REPO` for a fork. Only use `--prune-defaults` after
checking its dry run. It deletes the listed GitHub starter labels and
removes their assignments. Custom labels and `good first issue` remain.
Install labels before opening issues or enabling automatic labeling.

PR lint runs the base revision's message and frozen-document checks
against the candidate. It tests proposed
changes with read-only permissions. Labeling runs
on the base branch without checking out PR code. Verify issue forms,
welcome comments, size changes and fork PRs in GitHub after setup.
Use [the reviewer instructions](.agents/personas/code-reviewer.md)
for the checks that need judgment.

## History import

Rehearse with disposable histories first. Record the authorized maintainer,
expected tips and protection settings. Verify the independent inventories,
restored bundles, full ID mappings and all moved files. Keep historical
messages intact. Check every newly authored commit, including the path
moves and merge. Never add a branch-name bypass to the ordinary PR checks.

Prek omits the exact historical paths in its configuration from formatting
and checks their staged blobs against the approved SHA-256 digests in
[the frozen file checker](.github/scripts/check_frozen.py). These paths
may be absent before import. After import, deletion or replacement fails.
Review new digests against their sources before adding the corresponding
documents. Keep active documentation and new migration records under lint.

The frozen file checker also compares the staged visualization archive
under `legacy/cs1302-pycodevis/` with its approved SHA-256 tree ID.
Keep original files and modes intact. Make changes in the active packages.

Verify a clean checkout of the reviewed merge. Only the named maintainer
may use the separately authorized one-time exception to land that merge
with its parents intact. Restore normal protections immediately and record
the result. Verify the destination tip, both source ancestors, mapped notes
and side refs. Confirm a nonconforming ordinary PR is blocked. Record the
merge as the first changelog cutoff before enabling releases.

In each source, update only from the expected cutoff, verifying known refs
in the same local transaction. Compare the full inventories again to catch
new refs. On interruption verify the mappings and any completed update
before resuming. Preserve intervening work and reconcile discrepancies.

## Performance checks

Keep timing separate from pull request checks. On the quiet reference
Mac, use `.github/scripts/benchmark.sh` to run the pinned Linux ARM64
job with act. See the [reference setup](docs/java-results.md#benchmark-reference)
for limits, retained evidence and the portable rehearsal command.
Commit the inputs before measuring. Check the two independent producers
and the standalone result separately. Keep all three verdicts and the
raw pairs, including any failed or inconclusive trials.
A new runner image or host starts a new baseline.

## Release process

Keep the repository variable `CODEVIS_RELEASES_ENABLED` unset until the
release workflow is authorized. The initial `0.0.0` in version.txt and
the Release Please manifest is a bootstrap value, not a published release.
The first changelog starts after the import merge. Release Please proposes
the changelog, manifest and version file on a single branch. The release
job checks that only those files differ from its main revision, updates
all four projects and the lockfile, and pushes a follow-up commit to the
proposal branch. If the branch changes during the job, inspect it before
retrying. Never force the update.

Run the read-only check from the workspace root on any branch.

```sh
uv run --no-project python .github/scripts/release_versions.py
```

To reproduce the update locally on a disposable copy of a release
proposal, first confirm that the manifest and version file agree on
a stable `major.minor.patch` version. Then run both commands.

```sh
uv run --no-project python .github/scripts/release_versions.py --write
uv run --no-project python .github/scripts/release_versions.py
```

Review all four version fields and the four internal dependency ranges.
Each consumer accepts its own patch or a newer patch in the same minor
release. For example, 0.1.2 requires `>=0.1.2,<0.2.0`. The renderer
constrains core even when installed alone. Check ranges separately from
`uv lock --check` because workspace resolution can hide stale bounds.

### Rehearse maintainer approval

While Michael E. Cotterell is the sole maintainer, he can prepare, verify
and accept the candidate. Only he can authorize publication. Keep
`codevis-release-review` free of secrets. Require only `mepcotterell`,
allow self-review and disable administrator bypass. GitHub enforces these
settings outside the workflow.

From `main`, the maintainer dispatches **Rehearse maintainer approval**.
Confirm that the job waits for review. The maintainer approves his own
run in GitHub. Record the revision, actor, waiting state, approver and
result. This job has no write access and publishes nothing. A skipped
job cannot prove enforcement. Keep automation disabled if the rehearsal
fails or the settings change until the gate passes again.

### Prepare the release PR

Recheck protection and the rehearsal record before enabling automation.
After M7, allow GitHub Actions to create pull requests in repository
settings and set the variable to `true` when authorized. Run Coordinated
release on main or push a reviewed merge. Release Please maintains a
version and changelog PR. If GitHub's default token suppresses PR checks,
have a maintainer close and reopen the release PR to trigger them.
Only a PR from `github-actions[bot]` on this repository's
`release-please--branches--main` branch into `main` can skip branch and
issue-link checks. Verify the generated body and commit messages too.

### Accept a candidate

For the exact release PR head, verify the migration record, supported
installs, version fields and ranges, lock, changelog, archive contents,
notices and SHA-256 digests. Require an isolated advisory AI audit by
a different provider from the one used in preparation. Give the auditor
the candidate, test evidence, release notes and known risks. Record the
provider, findings and the maintainer's disposition of every material
finding. Only the maintainer can accept the candidate.

Keep the manifest, checks, audit, dated decision and rationale privately
under `~/Backups/codevis/candidate-reviews/<head-sha>/`. Retain earlier
records. A new head or changed bytes require fresh verification, audit
and acceptance. Rerun affected installation and consumer checks. Verify
digests again if files move. M8 ends with the PR open and the protected
`release-review` job waiting.

### Authorize publication

After separate authorization for a GitHub Release, the maintainer checks
the PR head, artifact digests and decision again and approves the waiting
job. The job records the revision and skips ordinary PRs. Merging the
release PR triggers the tag and GitHub Release. Ordinary squash-merge
permission excludes release PRs. Uploads to PyPI require their own
authorization and digest check. Clear `CODEVIS_RELEASES_ENABLED` to pause
automation.
