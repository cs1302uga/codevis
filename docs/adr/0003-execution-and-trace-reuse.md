---
status: accepted
date: 2026-12-13
amended: 2026-12-14
---

# Require explicit trace reuse and decide batch hits before execution

A program can read the clock or an external file. Matching source and
settings cannot guarantee the same outcome on a second run. Execute by
default and let the caller explicitly choose to reuse an earlier result.

## Execution and preparation

The integrated package owns the persistent trace cache. A standalone tracer
owns its session optimizations. Reusing source analysis still permits a
fresh execution. Give each executed Java job a fresh guest JVM. Defer
additional compilation and image caches until measurements justify them.

| Mode | Lookup | Execution for a valid tracing request | Publication |
| --- | --- | --- | --- |
| `off` | None | Always execute. | None |
| `reuse` | Match eligible entries. | On a miss. | Store eligible results. |
| `refresh` | None | Always execute. | Store eligible fresh results. |

These mode names are provisional. Default to `off`. A caller who requires
no execution can render a saved trace. Defer a separate cache-only mode.

Report fresh execution or reuse on each Python result and in CLI diagnostics,
including for each batch job. Keep diagnostics out of machine-readable
output. Preserve the original execution provenance in the trace. Use fresh
executions for engine comparisons and performance tests unless the workload
specifically measures reuse.

## Eligibility and matching

Only a successful execution with complete capture qualifies. Permitted
omissions alone do not disqualify an otherwise complete capture. Record
label degradation in the entry and restore its notice on every hit.
Allow documented deterministic fallback when it meets the requested
quality. Skip publication by default for worker timeouts, crashes and
unavailable workers. Report these outcomes to the caller.
A rendering failure does not disqualify an otherwise eligible trace.
Exclude guest exceptions, execution-stopping limits, cancellations,
compilation or tracing failures and unknown completeness. Callers can
still save partial traces and request incomplete rendering under
[the rendering rules](0002-rendering-eligibility-and-recovery.md).

Resolve defaults and overrides before computing a deterministic digest.
An explicit default and the same inherited value have the same meaning.

Match on the following inputs.

* Tracer implementation and build, the adapter build that produced the
  native observations, and JDK identity and build.
* Source contents, paths, resolution rules and effective source roots.
* Class path contents, order and guest-visible locations.
* Entry point, standard input, program arguments, working directory and
  relevant effective environment settings.
* Compilation, execution, analysis and capture settings, including
  effective limits and breakpoints.

Exclude renderer selection, theme, fonts, dimensions, image format,
destination paths, trace serialization format and indentation.

An adapter correction can change the meaning of a saved observation
without changing the native file format. Identify the producer and any
adapter actually used. Require reliable build identifiers even for
previews sharing a release version. If the integration cannot identify
either build, execute without lookup or publication. A deliberately
saved trace remains readable under the normal format compatibility rules.

A changed dependency at the same path must invalidate a match. Decline reuse
if a tracked input cannot be examined reliably or a supplied tracer cannot
identify its execution settings. Document which external conditions remain
outside the match. Include newly discoverable files when checking a
candidate. Arbitrary files read by the guest and the clock remain outside
the guarantee.

Before publication, establish which tracked inputs the job actually
consumed. Hash staged bytes only where staging preserves paths and
observable behavior. A file could change during compilation and revert
before a second digest. Decline publication if the key cannot be tied to
the inputs used. A successful result still goes to the caller.

## Persistence and failures

Use ordinary files in a private directory the caller selects. Store the
native trace and the metadata needed to verify eligibility and compatibility.
Avoid duplicate source copies just to compute a key. Treat traces as
potentially sensitive because they may include source, arguments, input
and captured output.

Expose only complete entries to concurrent readers. Report unreadable,
corrupt, truncated or incompatible entries and treat them as misses.
An absent entry is an ordinary miss. If a cache write fails, report it and
return the successful execution result. If an explicitly requested saved
file cannot be read, report that error without launching a guest.

Support entry inspection, storage accounting, selected removal, clearing
and refresh. Preserve unrelated files and deliberately saved traces.
Start without automatic expiration, eviction, quotas or background work.
Reconsider a database if indexing or maintenance needs justify it.

Use one locking protocol for all processes sharing the directory.
Coordinate selection with publication, removal and clearing. Hold the
selection lock until all hits are retained independently of later file
changes. Release it before executing guests. Protect publication only
while making completed entries visible. A job never holds a cache lock
while waiting for a JVM slot or running the guest.

## Batches

1. Validate every request and resolve all effective settings before cache
   lookup, execution, cache writes or output. Misuse rejects the whole batch.
2. In reuse mode take one consistent view after validation and before
   lookup. Determine and retain all hits before submitting fresh work.
   Concurrent refresh or removal cannot change a chosen result.
3. Execute each miss independently. Keep ordinary failures local to their
   jobs. Preserve the approved cancellation and interruption behavior.
4. Finalize in input order. On ordinary close, preserve completed stages
   and return cancellations in place for unfinished work. For each shared
   key publish the last eligible fresh execution in input order. A cancelled
   rendering cannot invalidate a completed eligible execution. A main-thread
   interrupt discards pending writes and propagates after cleanup.

For three identical valid jobs, `off` and `refresh` each execute three guests.
In `reuse`, an eligible existing entry can satisfy all three. An empty cache
requires three executions. Combining misses or consulting the cache as each
worker starts would let scheduling change the meaning of the batch.

## Verification

At M5 use a counting tracer for reversed completion, invalid requests,
mixed hits and misses, input changes and persistent reuse. Fix only an
adapter's cursor interpretation while keeping the release version fixed.
Require a fresh run with the corrected result. Repeat for a tracer build
change. A theme change alone must hit.

Race a second process refreshing two keys against selection. Once a
batch retains its view of A0 and B0, a refresh to A1 then B1 cannot
change either hit. Allow publishers to wait for selection. Verify the
next batch sees both updates and neither batch starts a guest on a hit.
Changing the cache after selection alone cannot demonstrate this race.

Exercise real Java reuse separately. Run a guest that appends its argument
without reading the file. In three sessions sharing a fresh cache, inputs
A, A, B must leave A, A, AB respectively. Check the original provenance
on the hit. A dependency that changes and reverts during compilation
must never lead to publication under a key for different bytes.
