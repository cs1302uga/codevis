# Read modern Java traces

Use `codevis_core.load(path)` or `codevis_core.loads(data)` for native
Codevis and modern Java JSON. Both return a validated, immutable trace.
They need only the core package and never execute guest code.

This example reads the archived [person trace](../legacy/cs1302-pycodevis/tests/fixtures/modern_person_087ff44.json)
from the repository root. The constructor's receiver becomes the person
in `main`. The reference variable `greeting` and the person's `name` field
store the same reference value. Both refer to the `String` containing
`"Alice"`.

```python
import pathlib

import codevis_core as core
from codevis_core import java

fixtures = pathlib.Path("legacy/cs1302-pycodevis/tests/fixtures")
trace = core.load(fixtures / "modern_person_087ff44.json")
receiver = trace.snapshot(2).threads[0].frames[1].locals["this"]
last = trace.snapshot(7)
local = last.threads[0].frames[0].locals
assert last.aliases(receiver, local["alice"])
fields = last.resolve(receiver).contents
assert last.aliases(fields["name"], local["greeting"])
assert last.resolve(local["greeting"]).contents == java.String("Alice")
assert trace.output("stdout") == "Alice3\n"
```

## Reader selection

Pass `format="codevis"` or `format="modern"` to require a particular reader.
With no selection, a `codevis.trace` identifier commits the read to the
[native codec](native-traces.md). A bad native version, missing field or
unsupported required feature cannot fall through to Java.

A `modern` identifier selects Java. Older unmarked documents need a
`steps` array starting with a `callStack` observation or a `breakpoints`
object. An unmarked empty array needs explicit selection. A null
`breakpoints` alongside `steps` is common in existing files.

| Condition | Exception |
| --- | --- |
| Unknown identifier or unrecognized shape | `native.UnknownFormatError` |
| Competing step sources or layouts | `core.AmbiguousFormatError` |
| Unsupported feature, kind or stack | `native.UnsupportedTraceError` |
| Malformed JSON, duplicate keys or contradictory data | `ValueError` |

All format errors derive from `ValueError`. The reader accepts single-stack
modern Java payloads and v1 result envelopes. Python Tutor input and
standalone `codevis.java.result` saves are outside this reader. Core writes
only native files.

## Modern v1 result envelopes

Pass the whole [modern result](standalone-java.md#version-1-result-envelopes)
to `core.load` or `core.loads`. No JDK or tracer installation is required.

```python
import codevis_core as core

trace = core.load("run.json", format="modern")
print(trace.completeness, trace.guest_outcome.kind)
print(trace.output("stdout"))
```

Each step keeps the output visible at that stop. The final output can
include more text. For example, if the last step saw `a` and the job wrote
`ab`, only `trace.output("stdout")` includes the trailing `b`. On an
`output_limit` stop the reader requires both byte counts and exactly one
stream at the cap. Otherwise v1 cannot identify which stream was cut off.

A completed job with no hits has an empty sequence and keeps its output.
A null `trace` means no recording exists and raises `ValueError`. Failed
and stopped recordings stay incomplete. Drawing their steps requires
explicit permission. A guest exception keeps its outcome even with exit
code zero. The reader never guesses an exception type from diagnostic
text or interprets a cleanup exit code as a guest failure.

The trace keeps the recorded phase, status and any stop reason in
`provenance`. Explicit causes identify returns by invocation ID. Older
envelopes without causes retain unknown causes. The reader checks the
retained count against the sequence and rejects competing layouts.
It imports observations, leaving job settings, counters and diagnostics
in the original document. Keep that document if you need them.

## Execution order and call IDs

A chronological `steps` array keeps its recorded order. In a
`breakpoints` object, each key groups the hits at one breakpoint.
Empty groups contribute no hits. A single nonempty group keeps its hit
order unless the file supplies step numbers, in which case the reader
orders the hits by number.

To combine multiple nonempty groups, the reader needs a positive integer
`step` on every hit, unique across the whole recording. Gaps are fine.
If two groups each start at step 1, the file cannot tell you which hit
came first. The reader raises `ValueError` for missing, partial or
restarted numbering. Older readers sorted unnumbered groups by file
and line, which could turn a loop through lines 5, 7, 5 into 5, 5, 7.
Use a chronological recording or an export with global step numbers.

Each invocation needs a distinct `callId`. Zero is valid. If the class
initializer and a later `main` use the same ID as the oldest call on
the stack, the reader reports both positions, counting from one.
For example, the following error identifies the third observation even
if the recorded step numbers have gaps.

> At step 3, main reuses call ID '0' from &lt;clinit&gt; at step 1.
> Each invocation needs a distinct ID.

Loading leaves the original file unchanged. It never renumbers calls
or runs the program.

## What an imported step means

- The single stack uses the local thread ID `main`. Calls run oldest
  first. A receiver appears once as `this`. Its explicit local, if
  present, must agree. Separate thread stacks require a later reader.
- `Frame.declarations`, `Snapshot.declarations` and
  `ObjectState.declarations` describe locals, statics and fields.
  The declared type can differ from the runtime class. Missing `final`
  information stays unknown.
- Heap keys are object IDs. A `ref` with no corresponding entry
  keeps its handle as an `UncertainReference`. Lookup and alias tests
  raise `UncertainIdentityError`. An explicit `omitted` or `unavailable`
  heap record still identifies its object. Conflicting keys and IDs fail.
- In this format, the reader decodes a JSON null for a reference slot,
  a null `ref` or the archived convention of a missing reference value
  as Java `null`. This import convention cannot establish why an older
  producer left a value out. A primitive cannot be null. A missing or
  null primitive value is unavailable. The reader also
  accepts explicit slot markers `{"unavailable": true}` and
  `{"omitted": "reason"}`.
- String objects keep text. Boxed objects keep the wrapped primitive.
  A quoted `NaN` carries no payload bits, so conversion uses the standard
  quiet NaN for its width. Arrays keep element order. Map labels stay
  literal, even when they resemble references.
- A `lambda` object keeps the reconstructed method in `sam`. Missing or
  null `fields` means the producer did not report them. An empty list
  means it reported none. Ordinary objects with a null or absent `sam`
  keep their fields, even when the type name ends in `λ`. Non-null method
  text on another kind is a conflict. See the
  [native feature](native-traces.md#reconstructed-methods).
- Each stream contains the changes between cumulative observations.
  Repeated text appears once. Earlier output cannot disappear.
  Treat `stdinOffset` conservatively as an upper bound in producer units.
  The legacy files do not distinguish logical consumption from buffering.
  A missing offset and the independent final cursor remain unknown.
- The reader retains the entry file and main class when present. It
  imports program state and output, leaving source bundles, launch
  arguments, raw input and presentation hints outside the trace.
  In bare payloads, completeness and guest outcome remain unknown. Text that
  looks like an exception on stderr does not establish how the guest ended.
