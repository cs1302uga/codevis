# Native trace files

The `codevis_core.native` preview reads and writes one UTF-8 JSON object.
The [example file](../packages/core/tests/interrupted.json) records a
deadline after three committed steps. Core needs neither Java nor a
guest execution to inspect it. This format is still under review.

| Operation | Result |
| --- | --- |
| `native.load(path)` | Read a file and return an immutable trace. |
| `native.loads(data)` | Read UTF-8 bytes or decoded text. |
| `native.dumps(trace)` | Return UTF-8 bytes. |
| `native.save(trace, path)` | Validate the encoding and create a new file. |

Saving to an existing path raises `FileExistsError`.

## Header and observations

A new file identifies itself with `"format": "codevis.trace"`,
`"version": {"major": 1, "minor": 0}` and a `required_features` array.
The array is empty unless an observation requires additional support.
The format version is independent of the package version. The `language`
is `java` or `python`. The `provenance` object contains named text values
from the original run. Use an empty object when none are known.

The `steps` array contains only committed snapshots. Each step has
`threads`, `objects`, `input` and `visible_chunks`. Optional `statics`
hold qualified names. Threads carry an `id` and an ordered `frames`
array, oldest call first. Each frame has an invocation `id`, `method`,
`locals` and optional `file` and one-based `line`. Preserve the
observation order of bindings.

A `ref` carries a trace-wide string `id`. Look up its state in that step's
`objects` table. A missing entry is an error. In the example, `o1` identifies
an array at step 2. At step 3 the variables still refer to that array, but its
contents were omitted. Reading the earlier array would invent a value.

| Value or state | Kind | Other fields |
| --- | --- | --- |
| Java primitive | `primitive` | `type`, `value` |
| Java String object | `string` | String `type` and text `value` |
| Java lambda | `lambda` | Guest `type`, method text `sam`, optional `fields` |
| Java wrapper object | `box` | Wrapper `type` and a tagged primitive `value` |
| Java null | `null` | Recorded reference `type` |
| Python None | `none` | None |
| Python integer object | `integer` | `type` of `int`, decimal `value` string |
| Object | `object` | Guest `type` and named `fields` |
| Array | `array` | Guest `type` and ordered `elements` |
| Java set | `set` | Guest `type` and ordered `elements` |
| Java map | `map` | Guest `type` and ordered `entries` |
| Missing observation | `unavailable` | Guest `type` for object states |
| Omission | `omitted` | Optional `reason`, guest `type` for object states |
| Uncertain identity | `uncertain_ref` | Original `handle` |

[Modern Java imports](modern-java.md) use the string and box records
in the object table. A `ref` record represents a non-null reference value
by the object ID of its target. A Java reference variable holding `null`
uses the `null` tag and has no target ID. Java
local, static and field values may include a `declaration` object with
`type_name` and an optional boolean `final`. An absent flag means the
modifier was unreported. Array elements carry no declarations.

Java integers use decimal strings, booleans use JSON booleans and a
char holds one UTF-16 code unit. Java float and double payloads use
exactly 8 and 16 hexadecimal digits respectively, preserving signed zero
and NaN payloads. Python names refer to integer objects by ID. Java null
and Python None each have their own tagged record.

## Java collections

Native 1.0 requires `java.collections` exactly once if any snapshot
contains a `set` or `map` state, even an empty one. Older readers reject
that feature. Arrays, raw fields and class names alone do not require it.

A set stores an array of tagged values in iteration order. A map stores
an array of two-item arrays, each holding the tagged key and value
observed together. For example, this map associates the object at
`k` with a Java null.

```json
{
  "kind": "map",
  "type": "LinkedHashMap",
  "entries": [
    [{"kind": "ref", "id": "k"}, {"kind": "null", "type": "Integer"}]
  ]
}
```

Each confirmed `ref` must resolve in that step's object table.
Order belongs to the individual snapshot. A later snapshot may show
the same map and associations in a different order.

## Java threads

A [multithread recording](java-results.md#java-thread-context) declares
`java.multithread` in `required_features` and sets `capture.multithread`
to `true`. Keep both even when there are no steps, just one visible
thread or no known snapshot causes. Older readers reject these files.

Every step records `triggering_thread_id`, which selects one entry in
its ordered `threads` array. Each entry carries its observed `name` and
`state` alongside `id` and `frames`. Empty stacks and duplicate names
are valid. Without this feature, omit the mode, trigger, names and
states. The reader never infers them from stack order or size.

## Java snapshot causes

If any Java step has a known [cause](java-results.md#snapshot-causes),
`required_features` includes `java.step_cause` once and every step
has a `cause` object. Readers without support reject the file.
An unknown cause in a mixed recording must appear explicitly as
`{"kind":"unknown"}`. A missing field is an error.

The `kind` is the first item of the cause tuple. Only a normal return
has additional fields. For example, this step records the return of
the entry invocation.

```json
{"kind":"method_exit","call_id":"0","is_entry_invocation":true}
```

Keep `call_id` consistent with the frame ID when editing. Empty traces
and traces with no known causes omit the feature and every cause field.
This also applies after removing the last known cause. Earlier files
retain their original interpretation and encoding.

## Reconstructed methods

Include `"java.lambda"` once in `required_features` if any snapshot
contains a `lambda` record. Omit the feature otherwise. A reader that
does not support it must refuse the file. A missing or redundant flag
is invalid. The writer recomputes the list after edits.

```json
{"kind":"lambda","type":"lambda","sam":"int read() { return x; }"}
```

The nonblank `sam` string preserves the reconstructed single abstract
method exactly, including line endings. In this example no fields were
reported. An explicit `"fields": {}` records an observed empty set.
Populated fields use the same bindings and references as ordinary
objects. Names in the method text supply no evidence of a field or alias.

## Where capture stopped

Each of `streams.stdout` and `streams.stderr` stores ordered text `chunks`
and a boolean `truncated`. Each step's `visible_chunks` gives the number of
chunks visible on each stream. Counts cannot decrease or exceed the
retained chunks. In the example, step 3 sees `A`. The whole trace includes
the later `B` exactly once. The file implies no order between streams.

Each step's `input` and `capture.final_input` are independent. The
`exact` and `upper_bound` kinds require a nonnegative integer `position`
and a `unit`. An `unknown` observation has neither field. Record
`capture.completeness` and any `capture.stop_reason` independently
of `guest_outcome`. The example's deadline leaves the guest outcome
unknown. An independently observed uncaught exception can retain its
exception `type` even after a capture failure.

### Guest process exit codes

When the guest's own process status is known, include the integer
`guest_outcome.exit_code` and list `guest.exit_code` exactly once in
`required_features`. Omit both when the code is unknown. Zero is an
observed value. A reader that lacks this feature refuses the file.
Required features can appear in any order, including alongside
`java.lambda`.

An uncaught exception and its exit code describe the same run.

```json
{"kind":"uncaught_exception","type":"java.lang.IllegalStateException","exit_code":1}
```

When the process exits with a nonzero code and no uncaught exception
was observed, use `nonzero_exit`. This kind requires a nonzero integer.
It leaves the cause open. For example, a code of 7 alone cannot tell
you whether the program called `System.exit(7)`.

```json
{"kind":"nonzero_exit","exit_code":7}
```

Include `guest.nonzero_exit` alongside `guest.exit_code` only for this
kind. Readers that recognize exit codes but lack the new kind can then
refuse the file explicitly. The reader also accepts earlier files with
`{"kind":"unknown","exit_code":7}` and only `guest.exit_code`. It reports
`nonzero_exit` in memory. Ordinary resaves use the new encoding. The
rules below preserve the original bytes for compatible extensions.

A successful outcome permits only zero or an absent code. Zero alone
does not imply success. A nonzero code requires permission to render
committed steps and prevents cache reuse.

## Compatible files and edits

Optional data belongs in a record's `extensions` object under a
namespaced key such as `example.org/teaching`. Core keeps the original
bytes for files with extensions or a newer compatible minor version.
An unchanged resave retains the version and all scoped data.

When editing a loaded trace, use `dataclasses.replace` on the original
trace to retain its compatibility information. Constructing a fresh
`Trace` starts a new document. An extension could refer to an old object
ID, so the preview conservatively raises `native.UnsafeEditError` on
changes to known fields of a retained document. Pass
`discard_extensions=True` only to authorize dropping **all** optional
extension data and writing the changed core observations as version 1.0.

`native.UnknownFormatError` means the parsed document lacks the native
identifier. `native.UnsupportedTraceError` means an unsupported major
version or required feature. Invalid JSON, duplicate keys, malformed
records and dangling references raise `ValueError`. A recognized native
file must never fall through to a different reader.
