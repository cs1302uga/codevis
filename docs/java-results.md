# Adapt an in-memory Java result

Call `codevis_core.java.adapt(result)` with the observations from one
request. Core reads attributes by name and ignores extra fields. The
producer can define its own classes. Adaptation runs without Java, JPype,
a tracer installation or a JSON conversion.

This preview defines what core consumes. The two
[example producers](../packages/core/tests/java_examples.py) exercise it
before integration with a real tracer. Repeat these checks with the
[standalone tracer](../CONTRIBUTING.md#java-tracer-development) to verify
that its results carry the same meanings.

## Deliver a fresh Java trace

The [standalone integration check](../CONTRIBUTING.md#fresh-java-delivery)
uses the same execution settings for native traces, modern JSON and
images. The installed command still uses the [preview](preview.md).

For a fresh standalone run, the root package keeps one adapted trace
and the original job facts. Native delivery writes the trace. Modern
delivery combines the two into a [v1 result](modern-java.md#modern-v1-result-envelopes).
A failed compilation returns status 1 and a modern result with a null
trace. A missed breakpoint can leave an empty sequence with useful output.

If the writer refuses the result or delivery fails, the command reports
status 3 and attempts [native recovery](adr/0002-rendering-eligibility-and-recovery.md#recovery)
when a recording exists. Recovery never starts another guest.

## Deliver a cached Java trace

With a [verified supplied tracer](preview.md#reuse-a-previous-execution),
the root cache keeps the original job facts alongside the native trace.
The caller can request native output or an image first and request a
modern envelope on a later hit. The writer uses the original arguments,
limits, measurements and diagnostics. For example, a single invalid byte
and the three UTF-8 bytes for `�` can produce the same text. Each job
keeps its measured byte count. Cache notices stay on stderr.

A valid native hit can lack a required export field. Modern delivery
then returns status 3, preserves the destination and attempts native
recovery. Even with `--allow-lossy`, it never substitutes a bare payload
or reruns the guest. A later native request can still use the entry.
If a multithread recording also has an unknown event cause, the
diagnostic identifies the first affected step, counting from one.
A checksum failure instead causes a reported cache miss.

The internal standalone adapter can reuse literal text and explicitly
named files with a full JDK selected by `JAVA_HOME`. Disable source
discovery with `--no-source-discovery` for CLI checks. The adapter runs
fresh if it cannot identify the installation, if source roots can add
dependencies, or if Java or javac options come from the environment.

The key covers the ordered source paths and bytes, resolved settings,
working directory, arguments, stdin and inherited environment. It also
covers the tracer, JavaParser, JPype, Python executable, adapter, core
and selected JDK files (release, launchers, modules and JVM library).
Keep installations and the process environment stable during use.
The cache stores a digest of the environment. A change to an unrelated
environment variable can also cause a miss.

Before publication the adapter checks the source text the tracer staged.
For a single input this includes any file separators. For multiple files
it checks each unit in order. Restoring an edited dependency on disk
cannot hide a different submission. If verification fails, the caller
still receives the fresh result and a cache notice. Files read by guest
code and the clock remain outside this check.

## Export a saved Java trace

Use the integrated `codevis` package when you want to save a native
recording now and export a
[display envelope](standalone-java.md#version-1-result-envelopes)
later in the same process. Start with a standalone Java `result` from
[discovery and capture](standalone-java.md#discover-and-capture).

```python
import codevis

receipt = codevis.save_java_trace(result, "demo.codevis")
modern = codevis.export_java("demo.codevis", receipt=receipt, format="modern")
tutor = codevis.export_java("demo.codevis", receipt=receipt, format="pytutor")
```

The save creates a new native file and refuses to overwrite an existing
path. It needs a filesystem that supports hard links and file identity.
An interrupted recording or a recording with zero steps can be saved.
For a job without a recording, such as a compile failure, use
[`codevis_tracer_java.dumps(result)`](standalone-java.md#save-a-standalone-result).

Keep the returned `JavaTraceReceipt` private. It holds a copy of the
job facts, including source, input, diagnostics, effective limits,
and the original counters. It holds no snapshots or open files.
Two jobs can produce identical native bytes with different elapsed
times or different raw byte counts for the same decoded output.

`export_java` reads the steps and streams from disk, checks the file's
identity, modification time and digest against the receipt, and returns
UTF-8 JSON bytes. Neither operation launches Java. A missing or mismatched
receipt, an edited recording, or an unsupported display raises
`codevis_tracer_java.ExportError`. A malformed native file raises
`ValueError`. Export leaves the file untouched and writes no recovery
copy. You can still read and render the native trace without the receipt.

## Result and capture

The [type definitions](../packages/core/src/codevis_core/java.py) give the
tuple shapes and allowed tags. Supply all four attributes of `Result`.

| Attribute | Meaning |
| --- | --- |
| `diagnostics` | Tuple of messages in request order, possibly empty. |
| `label_quality` | Producer's assessment as text, or `None` if absent. |
| `guest_outcome` | Termination pair, or `None` if no guest ran. |
| `capture` | Recording, or `None` when the request produced no trace. |

For example, a compilation error leaves the caller with diagnostics.

```python
import types

from codevis_core import java

result = java.adapt(
    types.SimpleNamespace(
        capture=None,
        diagnostics=("Main.java:3: cannot find symbol",),
        label_quality=None,
        guest_outcome=None,
    )
)
assert result.trace is None
assert result.diagnostics == ("Main.java:3: cannot find symbol",)
```

A recording with no committed steps still produces a trace. Every capture
requires a `(kind, exception_type)` pair. Use `("unknown", None)` when
termination was unobserved. Only `"uncaught_exception"` can carry an
exception type.
An observed `"success"` says how the guest ended. Capture completeness
and the cause of interruption remain independent.

If you observed the guest process exit, supply an additional integer
attribute `guest_exit_code` on the result. For a nonzero code, use
`("nonzero_exit", None)` unless you observed an uncaught exception.
For example, `("uncaught_exception", "java.lang.Error")` and
`guest_exit_code=1` preserve both observations. Core also recognizes a
nonzero exit from an older producer that supplies `("unknown", None)`
with a nonzero code.

Omit the attribute or use `None` for an unknown code. A result without
a guest cannot supply a code. Never substitute the launcher's status or
a forced cleanup code.
Read the value from `result.guest_outcome.exit_code` after adaptation
and from [the saved trace](native-traces.md#guest-process-exit-codes)
after reload.

A `Capture` has the following attributes.

- `steps` holds committed observations in order.
- `multithread` records whether the producer captured Java thread context,
  even with no steps. Older producers can omit it. Core defaults to false.
- `stdout` and `stderr` each pair a tuple of text chunks with a truncation
  flag. Keep any output recorded after the last step.
- `final_input` describes consumption at capture end, independently of
  the steps. A cursor is `(kind, position, unit)`. For example,
  `("exact", 5, "byte")` records five bytes consumed.
  `("upper_bound", 5, "byte")` records at most five bytes.
  The [standalone tracer](standalone-java.md#standard-input) distinguishes
  byte bounds from [exact line positions](standalone-java.md#complete-lines)
  in UTF-16 units. Read the kind and unit at each step.
  Use `("unknown", None, None)` without reliable evidence.
- `completeness` is `"complete"`, `"incomplete"` or `"unknown"`.
  `stop_reason` is `None`, `"deadline"`, `"limit"`, `"cancelled"` or
  `"tracer_failure"`. A complete capture cannot have a stop reason.
- `provenance` maps names to text describing the original execution.

## Snapshot records

Each `Step` supplies its own `input` cursor and `visible_chunks` pair.
The two counts select prefixes of stdout and stderr respectively. Counts
cannot decrease or exceed the retained streams.

`threads` is a tuple of `(thread_id, calls)` pairs in observation order.
Each call in the oldest-first tuple has the form
`(invocation_id, method, locals, file, line)`. Locations use one-based
lines and `None` for missing details. Keep each invocation's ID for its
entire lifetime. Assign a fresh ID to each new call, including recursive
calls and calls made after an earlier invocation returns.

The v5.0.1 tracer can give the class initializer (`<clinit>`) and `main`
the same ID. New traces must give them distinct IDs in the typed result,
modern JSON and Python Tutor output. Use the same identity for a call
across those representations. Zero is valid and separate jobs may reuse
numbers. This compatibility exception leaves existing imports unchanged.
Core rejects a reused invocation ID within a job.

### Java thread context

With `multithread=True`, every step supplies a `triggering_thread_id`
from its ordered `threads` and a `thread_details` mapping. Give exactly
one `(name, state)` pair for each thread ID. For example, two threads
can both have empty stacks and identical names when the second ends.

```python
threads = (("7", ()), ("9", ()))
triggering_thread_id = "9"
thread_details = {"7": ("worker", "WAITING"), "9": ("worker", "TERMINATED")}
cause = ("thread_death",)
```

Read `name` and `state` from each adapted thread. Names can change or
be empty. States are `NEW`, `RUNNABLE`, `SLEEPING`, `BLOCKED`, `WAITING`,
`TERMINATED` and `UNKNOWN`. A missing state cannot stand for `UNKNOWN`.
At a thread death the trigger has state `TERMINATED` and no frames.
Later steps omit that thread. A normal return identifies the top call
of the triggering thread.

If a thread also appears in the heap, use the same ID in both places.
A thread stack alone does not require a heap entry. Invocation IDs
remain independent. Outside this mode, omit both extra step attributes
or set them to `None`. See the [native encoding](native-traces.md#java-threads).

### Snapshot causes

Supply a `cause` tuple on each step to explain why the producer took
that snapshot. Read it back from `trace.snapshot(n).cause`. An older
producer can omit the attribute. Core then uses `("unknown",)`.

| Tuple | Observation |
| --- | --- |
| `("line_step",)` | Execution stopped at a source line. |
| `("method_exit", call_id, is_entry_invocation)` | Normal return. |
| `("exception",)` | The producer observed an exception. |
| `("thread_start",)` | A thread started. |
| `("thread_death",)` | A thread ended. |
| `("unknown",)` | The cause was unavailable. |

At a return, the invocation ID identifies the top frame of its thread.
The frame is still visible in that snapshot and cannot recur later.
Only the designated entry invocation carries a true entry flag. If
`main` calls itself, the inner call might return with
`("method_exit", "1", False)` before the outer call throws. Other
threads can continue after the entry call returns. Use the guest
outcome to determine how the program ended.

Keep each cause with its original observation. A repeated line or
disappearing frame alone cannot establish a return. Historical modern
imports leave the cause unknown. See the
[native encoding](native-traces.md#java-snapshot-causes).

### Bindings and slots

Preserve the order of local names, qualified `statics` and object fields.
Each name can map directly to a slot.

| Slot | Meaning |
| --- | --- |
| `("ref", id)` | Non-null reference value with target object ID `id`. |
| `("uncertain", handle)` | Token with uncertain identity. |
| `("primitive", type_name, value)` | Exact Java primitive. |
| `("null", type_name)` | Null reference value and recorded reference type. |
| `("omitted", reason)` | Deliberate omission. The reason may be `None`. |
| `("unavailable",)` | Observation could not be obtained. |

Supply float and double bits as hexadecimal strings. Use integers for
integral types, a boolean for `boolean` and one UTF-16 unit for `char`.

When the declared type is known, wrap a named slot in
`("declared", type_name, final, slot)`. For example, two reference variables of
different declared types can store the same reference value.

```python
locals_at_step = {
    "view": ("declared", "Object", True, ("ref", "42")),
    "array": ("declared", "int[]", False, ("ref", "42")),
}
```

Here `view` is final and `array` can be reassigned. Use `None` if the
modifier went unreported. A bare slot leaves the declaration absent.
Core keeps each declaration on its binding. It rejects a declared type
that disagrees with a primitive or typed null. Use bare slots for array
elements.

`objects` maps each ID to one record. A known target needs a table entry
even when its contents are missing.

| Record | Contents |
| --- | --- |
| `("fields", type_name, fields)` | Named bindings in observation order. |
| `("array", type_name, elements)` | Tuple of slots in index order. |
| `("set", type_name, elements)` | Tuple of slots in observed iteration order. |
| `("map", type_name, entries)` | Key and value slots in iteration order. |
| `("string", type_name, text)` | Text including unpaired UTF-16 units. |
| `("box", type_name, value)` | Primitive payload for the wrapper type. |
| `("lambda", type_name, sam, fields)` | Method text and captured fields. |
| `("omitted", type_name, reason)` | Deliberate omission, reason optional. |
| `("unavailable", type_name)` | Contents could not be observed. |

Use simple or `java.lang`-qualified names for Strings and wrappers.
For example, an `Integer` variable can hold `("ref", "17")` with
`("box", "Integer", 42)` at ID `"17"`. An `int` variable holds
`("primitive", "int", 42)` directly. A wrapper uses the same exact
payload as its primitive, including hexadecimal bits for floating point.

For a trusted set or map, supply the order observed at each snapshot.
Read each map key and value together. Looking up a value separately
can move its entry in an access-ordered map. Use bare slots for both
positions, including typed nulls. For example, the set element and the
first map value below refer to the same boxed integer.

```python
objects = {
    "s": ("set", "LinkedHashSet", (("ref", "v"),)),
    "m": (
        "map",
        "LinkedHashMap",
        (
            (("ref", "k"), ("ref", "v")),
            (("null", "String"), ("null", "Integer")),
        ),
    ),
    "k": ("string", "String", "first"),
    "v": ("box", "Integer", 17),
}
```

Read the adapted contents as `java.Set.elements` or `java.Map.entries`.
The set element and the first map value refer to the same boxed integer.
Its object ID is `v` and its primitive value is `17`. Resolve each `ref`
against the same snapshot. Keep raw fields as
`fields` when only fields were observed. Core never reconstructs keys
from display text. See [native collections](native-traces.md#java-collections).

For a lambda, supply the reconstructed method as nonblank text in `sam`.
Use `None` for unreported fields, `{}` for a known empty set, or named
bindings for observed fields. Read the text from
`state.lambda_method.sam` and the fields from `state.contents`.
Unreported fields give `core.Unavailable()`. With no reconstructed method,
use the observed object record and leave `state.lambda_method` as `None`.

Keep records stable throughout the call. Unchanged objects may share
a record across steps. Supply a new record when contents change.
Equal contents alone never establish identity. If a producer knows that
a runtime handle was reassigned, it must supply distinct object IDs for
the two lifetimes. For example, an object with ID `17.1` keeps that ID
after a gap in observation. A replacement might have ID `17.2`. Core
treats both IDs as opaque strings. If you cannot tell whether the original
object returned or a replacement took its place, supply
`("uncertain", "17")`. That handle cannot resolve to an object or
establish aliasing.

Core validates targets and capture relationships and releases the
producer tables. A producer that misreports an exact position as a
bound still supplies valid data.
The [contract tests](../packages/core/tests/test_java_adapter.py) compare
these meanings against independent expectations.

## Benchmark reference

Run the reference benchmark from a quiet Apple M2 Pro using Docker
Desktop and [act](https://nektosact.com/usage/runners.html). At the
repository root, with the benchmark and core changes committed, run

```sh
.github/scripts/benchmark.sh
```

The [launcher](../.github/scripts/benchmark.sh) maps `ubuntu-latest`
to the medium `catthehacker/ubuntu:act-latest` image by immutable
digest. It uses the native Linux ARM64 build, Ubuntu 26.04.1 and standard
CPython 3.14.4. Allow four virtual CPUs, 6 GiB of RAM and no swap.
Docker applies a CPU quota. The host schedules the underlying cores.
Keep the machine idle and run one benchmark at a time.

The launcher archives the committed core, tracer Python sources,
standalone benchmark and workflow, then runs the
[local job](../.github/workflows/benchmark.yml) with no Docker socket
mounted. It checks the effective limits and runs the adapter tests before
timing. A GitHub dispatch lacks the local event flag and skips the job.
Keep the host and runner records, raw samples, logs and checksums under
`~/Backups/codevis/adapter-*/`. Retain failed and inconclusive runs too.

Use the same host, pinned image and limits for M3, M6 and M7. Record the
exact JDK builds for JVM work. Rebaseline on a changed host or runner
image. Keep functional checks on Ubuntu x64, macOS ARM64 and Windows x64.
Private tracing inputs and the earlier engine stay outside this workflow.

## Rehearse the adaptation budget

For a portable development check, run the same workload directly on
standard CPython 3.14. Only the reference run counts toward acceptance.

```sh
uv run --locked python packages/core/tests/benchmark_java.py
PYTHONPATH=.:packages/core/tests uv run --locked python \
  tests/integration/benchmark_standalone.py
```

The first command measures the two independent examples without the
tracer. The [second](../tests/integration/benchmark_standalone.py)
builds the tracer's own `Step`, `Capture`, `Context` and `Result` records
from the same synthetic observations. It checks native reload and
provenance in a separate process so that the timed children do not
inherit the reload's peak memory. Neither command runs Java.

Both commands write JSON lines. Each producer gets two warm-up pairs and
ten measured pairs. Every path runs in a fresh process. Direct construction
runs first in even-numbered pairs starting at zero. Both paths receive
the same initial values and mutations. Each snapshot has 1,000 reachable
objects. Each of the 99 transitions changes 50. Two equal boxes share a
successor, a chain cycles back to the first box and a third root has
omitted state.

Timing starts after import and input preparation. It covers construction,
validation and one full read. The adapted path includes building the
producer result. Peak resident bytes cover the whole process through that
read, including interpreter startup and the overlap of both representations.
A wrong observation or retained producer table fails the run.

Divide each adapted measurement by its direct counterpart. Score each
producer separately. A median above 1.25 for elapsed time or 1.50 for peak
memory fails. Otherwise each limit must hold in at least nine measured
pairs. The outliers can differ. Missing or mixed evidence below that
threshold is inconclusive and blocks acceptance. Retain every run.
