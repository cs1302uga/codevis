# Standalone Java tracing

Use `codevis_tracer_java` with Python 3.14 and a full JDK to discover
executable lines and capture a trusted program. The package runs
`javac` and connects directly to a fresh JVM over the Java Debug Wire
Protocol (JDWP). It needs no preview JAR or other Codevis distribution.
The [CLI preview](preview.md) still uses its configured engine.

Run only trusted programs. Guest code runs with your user permissions.
The temporary working directory, deadlines and heap limits provide no
security sandbox.

## Discover and capture

Run this example in the synced workspace or with the standalone wheel.

```python
import codevis_tracer_java as java

source = """public class Demo {
    public static void main(String[] args) {
        int value = 21;
        System.out.println(value * 2);
    }
}
"""

with java.Session() as session:
    locations = session.breakpoints(java.Job.from_text(source))
    assert ("Demo.java", 4) in locations
    options = java.TraceOptions(all_breakpoints=True)
    result = session.trace(java.Job.from_text(source, options=options))

assert result.status == "completed", result.diagnostics
assert result.capture is not None
for step in result.capture.steps:
    thread, calls = step.threads[0]
    call_id, method, bindings, source_path, line = calls[-1]
    print(source_path, line, step.cause[0])
print("".join(result.capture.stdout[0]), end="")
```

The last line appears twice. The first stop observes the closing brace.
The second observes the normal return of the entry invocation.

```text
Demo.java 3 line_step
Demo.java 4 line_step
Demo.java 5 line_step
Demo.java 5 method_exit
42
```

Discovery reads the compiled line tables without starting the guest.
Supply only source settings for discovery. A `DiscoveryError` exposes
the failure as `error.result`. Tracing returns compilation and execution
failures as results. Opening a missing input raises `FileNotFoundError`.
Check `status`, `phase`, `reason` and `diagnostics` before inspecting a result.
Compilation failure has no capture. A valid recording can have zero steps,
including a successful explicit exit under default capture.

Pass class path entries separately, as in
`java.TraceOptions(class_path=("classes", "lib/*"))`. The tracer checks
the directory for a wildcard such as `lib/*`. A missing entry fails
the job in the `compile` phase with `class_path_error` before starting
the compiler or guest. If `./absent.jar` is the first missing entry,
`result.context.class_path_error` records the original `entry`
(`./absent.jar`), its resolved `path` and the `reason` (`not_found`).
Discovery reports the same failure through `DiscoveryError.result`.

## Choose observations

- For a final observation, omit the selection options. Recursive returns
  can leave more than one retained location.
- Use `TraceOptions(breakpoints=("Demo.java:4",))` to keep every hit.
  Selected lines do not add an entry return. An observed uncaught
  exception can create its own step, even on the same line as a hit.
- Add `keep="latest"` to retain only the newest line hit at each
  source path and line. For visits to A, B and A, playback shows B
  then A. All three commits count toward `max_snapshots`. A stop
  during replacement leaves the earlier observation intact.
- Use `all_breakpoints=True` for chronological capture. A selection filters
  the line events. Normal returns from the selected main method and
  uncaught throws in submitted code can create separate observations.
  `multithread=True` includes lifecycle events and forces chronology.
- Each stack runs from oldest to newest. In a method exit cause, the
  second item is the invocation ID and the third identifies the entry
  invocation. Use `visible_chunks` for output visible at a stop. Later
  output remains available on the capture.

When migrating, replace `accumulate_breakpoints=False` with
`keep="latest"`. If you previously relied on the default for selected
lines, make the same change. Remove `accumulate_breakpoints=True` or
write `keep="all"`. Chronological and multithread capture reject
`keep="latest"`.

Each step records locals, strings, arrays and fields of submitted classes.
Follow a reference value through its ID in `step.objects`. Two variables
that share an object lead to the same entry, even when a field or array
element leads back to that object. Each step retains its own observations.

An object can disappear from view and return with the same ID. For
example, a library can hold the object while no local variable refers
to it. Under the
[JDWP object ID rules](https://docs.oracle.com/en/java/javase/21/docs/specs/jdwp/jdwp-spec.html),
an ID can be reused only after explicit disposal, even if the original
object has been garbage collected. The tracer uses one debugger connection
per recording and never disposes of IDs during capture. Compare IDs only
within a recording.

### Local declarations

Named locals and parameters now use the same
[declaration wrapper](java-results.md) as fields. Code that previously
read a bare local slot can unpack `("declared", type_name, is_final, slot)`.
The receiver `this` remains a bare slot.

For example, suppose a method executes these statements.

```java
final String text = "shared";
Object view = text;
```

At the next stop, the two bindings might look like this.

```python
bindings = {
    "text": ("declared", "java.lang.String", True, ("ref", "17")),
    "view": ("declared", "java.lang.Object", False, ("ref", "17")),
}
```

The reference values share one object ID. The declared type and modifier
belong to each variable. The tracer matches the start of the
variable's live range to the source declaration. If the match is ambiguous
or unavailable, `is_final` is `None`. A value that stays constant across
steps gives no evidence of a `final` declaration.

### Generic declarations

For locals, parameters and submitted instance fields, the tracer reads
generic signatures from the compiled program. A variable declared as
`List<String>` shows `java.util.List<java.lang.String>` by default and
`List<String>` with `type_style="simple"`. An `Object` alias keeps its
own declared type. A typed `null` carries the same label as its binding.
These labels remain available when the declaration worker times out.

Raw declarations and static fields keep their erased types. A local
type variable such as `T` stays symbolic. For a nested class such as
`Owner<String>.Member<Integer>`, the label keeps the member's arguments
as `Owner.Member<java.lang.Integer>` or `Member<Integer>`.
Instance fields that require an owner's type arguments use the erased
type. The tracer does not
infer a type argument from the object currently stored in a variable.

### Fields

The tracer reads fields without calling guest methods. It lists instance
fields from the subclass through its submitted superclasses. If a child
declares `mark` and hides a field of the same name in `Parent`, the two
bindings are `mark` and `Parent.mark`. The qualifier uses the parent's
binary name, including its package. Each field records its declared type
and whether it is final.

For `new Object()`, the tracer records an empty field table when the
debugger confirms that `java.lang.Object` has no instance fields. Two
such objects keep distinct IDs. An `Object` variable that refers to a
submitted class still shows that class's fields. An empty field table
means the fields are known, while `unavailable` means their contents
could not be observed.

`step.statics` includes fields of prepared submitted classes, ordered by
binary class name and then by declaration. Each name includes its declaring
class, as in `Links.kept`. An object reachable only through a static field
still counts toward the heap limit. A limit that interrupts inspection
discards the unfinished step and preserves earlier steps.

### Lambdas and method references

For a single-line expression such as `points -> points + bonus` assigned
to an `IntUnaryOperator`, the tracer can reconstruct the interface method
`int applyAsInt(int points) { return points + bonus; }`. The method text
is a display aid. The name `bonus` gives no evidence of its current value.
The [lambda record](java-results.md) leaves the fields unreported. A
native save containing this record requires `java.lambda`.

On Temurin 21 and 25 the tracer checks the generated class against its
submitted host, the compiler's synthetic method and a unique source
expression. Reconstruction currently requires primitive parameters
(or none) and a primitive return type. Block bodies, ambiguous source lines
and missing analysis leave the implementation unavailable. Aliases still
share an object ID.

For a direct method reference such as `title::length`, the tracer reads
the receiver field from the suspended object. An unbound reference such
as `String::length` has an empty field set. These ordinary field records
use the runtime interface name with a `λ` suffix. They require no lambda
feature on their own. Each reported field counts toward `max_elements`.
If the JVM cannot provide the generated class's constant pool, the
tracer keeps the object ID and reports its contents as unavailable.
Guest execution can continue without this metadata.

### Collections and boxed primitives

With the default `inspection="TRUSTED"`, the tracer reads a
`java.util.ArrayList` in index order while the guest is suspended.
The list keeps its own ID and runtime type. Its typed `array` record
contains the first `size` elements, including duplicates, nulls and
references back to the list. Modern v1 shows an array and Python Tutor
shows a `LIST`. Neither writer exposes unused capacity.

An `Arrays.asList(words)` view has its own ID. If the array `words`
is also visible, each snapshot shows both objects with the same element
references. A write through either one appears in both at the next stop.
The tracer counts the positions of each visible object separately. A
backing array reachable only through the view takes no extra heap slot.
Passing an `int[]` to `Arrays.asList` produces a list with one member,
the array itself.

Lists from `List.of` and `List.copyOf` use the same ordered record.
On the supported JDKs, `ImmutableCollections$ListN` stores its elements
in an array. `ImmutableCollections$List12` stores one or two references.
The tracer compares the second reference with the JDK's empty marker
by identity. An ordinary `Object` in that position remains a member.
If the marker cannot be identified, the contents remain unavailable.

The tracer records `java.util.LinkedHashSet` elements and
`java.util.LinkedHashMap` entries in iteration order. It reads each key
and value together while the guest is suspended. It never calls `get`,
which could change the order.
The [typed records](java-results.md) keep shared objects, cycles and
nulls. A null key, value or element has the erased type `Object`.
Each of Java's eight wrapper classes supplies a primitive payload.

These logical views use the field layouts of the exact JDK classes
tested on Temurin 21 and 25. The contents remain unavailable if expected
fields are missing, a list's size exceeds its capacity, or a linked
collection's entry chain disagrees with its size.
Submitted subclasses retain their submitted fields. Field-only inspection
(`inspection="FIELDS"`) and multithread capture skip these logical views.

Each list position, set element, map key, map value and boxed payload
counts once toward `max_elements`. The tracer checks the budget before
requesting array elements or following the references in a short list.
Backing arrays, empty markers and linked nodes stay out of the logical
view. A native save containing a set or map requires the existing
[`java.collections` feature](native-traces.md#java-collections).

Other library object bodies remain unavailable. The v1 writers use
the recorded heap type. Generic arguments on a local belong to its
declaration and do not change that heap type. Use the
[core adapter](java-results.md) separately for native trace conversion.

## Save a standalone result

Use `java.dumps(result)` to save any returned job, including a failure
or cancellation. It returns UTF-8 JSON bytes and works after the session
closes. For a batch, call it once per result in submission order.

```python
import json
from pathlib import Path

encoded = java.dumps(result)
Path("result.json").write_bytes(encoded)
document = json.loads(encoded)
capture = document["capture"]
if capture is not None and capture["steps"]:
    first = capture["steps"][0]
    chunks, truncated = capture["stdout"]
    visible = first["visible_chunks"][0]
    print("".join(chunks[:visible]), end="")
```

The default `format="result"` writes `"format": "codevis.java.result"`
and `"schemaVersion": 1`. This document describes a job. For a native
`codevis.trace` document, use the [core adapter](java-results.md)
and the [native writer](native-traces.md). To export a display envelope
later from that native file, use the integrated
[save and export functions](java-results.md#export-a-saved-java-trace).

- The [result records](java-results.md) keep their field names. Tuples
  become JSON arrays. The job's `status`, `reason` and `phase` remain
  separate from `guest_outcome` and `guest_exit_code`. Unobserved values
  stay null. The `context` includes the effective limits and counters.
- A missing recording has `"capture": null`. A recording with no retained
  snapshots has `"steps": []`. Each retained step has a one-based `step`
  number in execution order. Object, thread and invocation IDs stay intact.
- Each stream stores its chunks and truncation flag once. The two
  `visible_chunks` counts select the stdout and stderr prefixes visible
  at that step. Later output stays in the full streams.
- A step's `input` and the recording's `final_input` each preserve the
  cursor kind, position and unit. For example, reading one character
  from `ABC` can produce `["upper_bound", 3, "byte"]` after buffering.
  That bound alone cannot tell you how many characters the guest used.

## Version 1 result envelopes

Use `java.dumps(result, format="modern")` or
`java.dumps(result, format="pytutor")` for a display envelope.
If the writer cannot represent an observation, such as a positive byte
bound where it needs an exact UTF-16 position, it raises
`java.ExportError` before returning any bytes. You can still save the
original result. None of these calls changes the result or reruns Java.

With core installed, open the entire
[modern v1 document](modern-java.md#modern-v1-result-envelopes)
to preserve completion and final output for single-stack recordings.

| Job observation | Modern v1 | Python Tutor v1 |
| --- | --- | --- |
| No recording, including a compile failure | `trace: null` | `trace: null` |
| Single stack, no committed steps | `trace.steps: []` | `trace.trace: []` |
| Single-stack steps | `trace.steps` in order | `trace.trace` in order |
| Multithread recording | `trace.steps` in order, possibly empty | Refused |

A missed breakpoint can leave a complete recording with zero steps.
A limit can interrupt the first snapshot and leave an incomplete one.
Both retain the submitted source, input and arguments. Python Tutor
cannot represent a multithread recording, even with zero steps.

Both envelopes carry `schemaVersion` 1, the requested `format`, the
original job `phase`, `status`, `stopReason`, `complete`, `trace`, `args`,
`limits`, `counters`, `diagnostics`, `stdout`, `stderr` and `classPathError`.
Cancellation maps to status `stopped` with reason `cancelled`. Only a
completed job sets `complete` to true. A disabled budget becomes numeric
zero on the wire. Stream counters preserve measured byte counts, including
zero. Unobserved counts and an unobserved `guestExitCode` are omitted.
Keep the typed result for the separate guest outcome and exception type.
When an uncaught exception causes the job to fail, the tracer includes
the observed exception type in the diagnostics. This leaves the guest's
stderr and measured byte counts unchanged.

### Single-stack steps

Both writers keep one entry per retained snapshot, even for identical
neighbors. Each step carries only the stdout and stderr visible at that
stop. For example, if a loop prints `012` and stops just before each
print, the three stdout prefixes are `""`, `"0"` and `"01"`. The envelope
keeps `"012"`. A snapshot limit can leave a shorter history.

Both formats use `step_line` for single-stack events. Modern v1 also
records the [snapshot cause](java-results.md#snapshot-causes). A normal
return names the returning frame's `callId` and preserves the observed
`isEntry` flag. Python Tutor uses that invocation number as `frame_id`
and its decimal spelling as `unique_hash`. Locals appear in scope-start
order, with slot number breaking ties. A loop counter follows locals
from the enclosing scope. The writers preserve the recorded order.

The writers support declared bindings, primitive values, typed nulls,
receivers, strings, boxed primitives, arrays and objects with recorded
fields. References share one heap identity across steps. For example,
an `Integer` and a `Number` can refer to the same boxed `17`. Modern v1
stores `17` in the heap record's `value` with `kind: "box"`. Python Tutor
stores it in an instance field named `value` with primitive type `int`.
Two distinct wrappers keep separate IDs even when their values are equal.

Set `should_include_primitive_bits=True` on the internal envelope writer
to add bit patterns to either format. For example, a `byte` holding
`-2` keeps its displayed value and gains a `binary` descriptor with
`type` set to `byte`, `encoding` set to `twos-complement` and `bits` set
to `11111110`. Booleans use one logical bit. A `char` uses one UTF-16
code unit. Floating-point descriptors preserve the captured IEEE 754
bits, including the sign of zero and any recorded NaN payload.

Modern v1 puts `binary` on primitive bindings, fields and boxed heap
records. Python Tutor puts it in `locals_attrs`, `globals_attrs` or
`heap_attrs` and aligns `fieldBinary` with instance fields. Both formats
align `elementBinary` with array and set elements. References and nulls
have a `null` entry in these lists. An empty list stays empty. By default
the writers omit all three metadata properties.

By default, Python Tutor displays a string instance as `String`. Its
`heap_attrs` entry keeps the recorded type, either `java.lang.String`
or `String`. Modern v1 uses that recorded type on the heap entry itself.

The internal envelope writer accepts `should_inline_strings=True` for
Python Tutor. Each reference to a string becomes its text, including
references in fields, arrays, sets and map keys or values. The writer
leaves the type entries in `heap_attrs` and removes the string instances
from `heap`. Two distinct strings with equal text now look identical.
Keep the default to see which bindings share a string. The option leaves
the typed result and modern output unchanged.

For a [reconstructed lambda](#lambdas-and-method-references), modern v1
stores the method text in `sam` with `kind: "lambda"`. Unreported fields
remain `null`. An empty list means the tracer observed no fields. Python
Tutor stores the text in `["JAVA_LAMBDA", method]`. It cannot carry
fields in that record, so the writer rejects any reported field list,
even an empty one. Both formats keep a bound method reference as an
ordinary object with a field pointing to the observed receiver.

Both writers preserve the observed order of linked sets and maps at each
step. A call to `get` can move an entry in an access-ordered map. Earlier
steps keep the order they had before that call.

- Modern v1 represents a set as an array and a map as an object with
  one field per entry. The field name is display text such as
  `Reference[ref=12]` or `null`. Keep the typed recording when you need
  set semantics or a structured map key.
- Python Tutor uses `SET` for elements and `DICT` for key-value pairs.
  A reference key remains a reference. A null key stays null.

If a mutable key changes its hash and appears in two entries, both
writers keep both positions. The modern reader rejects repeated field
names, so use the typed recording for that case.

Both writers reject references without a target in the same snapshot,
including map keys. For a `BufferedReader` or `InputStreamReader` whose
contents are unavailable, both writers keep the type and object ID.
Modern v1 shows an object with an empty field list and Python Tutor
shows an instance without fields. This says nothing about the reader's
internal buffer. The typed recording keeps the contents unavailable.

At each stop, `stdinOffset` counts UTF-16 units and `stdinConsumed`
contains the [observed prefix](#complete-lines). Both writers accept an
exact UTF-16 position or a zero byte bound. They refuse a positive byte
bound or unknown cursor because read-ahead can hide the logical position.

### Multithread steps

Modern v1 keeps the [observed threads](java-results.md#java-thread-context)
in order. Each entry in `threads` has an `id`, `name`, `state` and
`callStack`. Names can change or repeat. Use `triggeringThreadId` to find
the thread that supplied the step's top-level stack and location. An
empty triggering stack gives `file: null`, `method: ""` and `line: 0`,
even when another thread has frames.

A thread and its heap object share one ID. A stack alone creates no
heap entry. Opaque `Thread` and `VirtualThread` objects keep their simple
or fully qualified type and have an empty field list, even if the thread
never starts. A heap entry alone creates no stack. Invocation IDs are
independent of thread and heap IDs.

Only a normal return with `cause.isEntry` set to true yields `main_exit`.
A worker can keep running and even call `main` again. Its return uses
`step_line`, as do other non-entry returns and line stops. Both kinds of
return keep the returning `callId` in the cause. The events `thread_start`,
`thread_death` and `exception` keep their own names. If a cause is unknown,
the writer refuses the entire multithread result and reports the step
number, starting at one.

## Standard input

The tracer supplies UTF-8 bytes to each guest. For sequential reads,
the input file position gives a byte upper bound.
For example, reading just `a` from `a😀` can fetch all five bytes.
The cursor `("upper_bound", 5, "byte")` leaves open how many of those
bytes the program used. The tracer samples `final_input` separately
after the guest exits, even if no step recorded the last read.

An unavailable measurement gives `("unknown", None, None)`. If a sampled
position moves backward or exceeds the input size, it and later positions
are unknown. Programs that reposition the input file are outside this
sequential model. A seek between observations can go undetected.

### Complete lines

For a single `BufferedReader` over a UTF-8 `InputStreamReader` on the
original `System.in`, the tracer can also observe a logical position.
With `a😀\nB\nC` as input, the position is initially zero. The first
`readLine()` consumes four UTF-16 units including the LF. The second
brings the position to six. The unread `C` stays outside that prefix,
even if the JVM has already fetched it. The cursor after the second
read is `("exact", 6, "utf16")`. Reading another stream leaves it alone.

This view uses the reader layouts on Temurin 21 and 25. It covers
nonempty input with LF separators or an unterminated last line. The
tracer checks the reader chain and requires the entire input to fit
in the observed character buffer before using its index as an absolute
position. If the buffer holds only part of the input, the reader mixes
line reads with `read`, `skip` or `reset`, or the layout is unfamiliar,
the tracer uses stream evidence.

At a line breakpoint, the tracer can recheck a reader visible in the
suspended frames. If its buffer position still matches the last completed
line read and capture stops before the step commits, `final_input` can
keep that exact position. A lost connection can let the guest resume.
In that case, or if the tracer stops during a read or before confirming
its position, it uses the byte bound or reports unknown. Earlier steps
keep their own measurements.

## Jobs and resources

Use `Job.from_file(path)` for one UTF-8 file or
`Job.from_files((first, second), main_class="Demo")` for a group.
`Session.trace_all(jobs)` prepares every job before launching
compilers. Results follow submission order. Each execution gets a fresh
guest. Closing a session cancels unfinished work and waits for the
session to reap its processes and remove active job workspaces.

Closing a session preserves earlier batch results, including stops and
failures. If a recording is in progress, cancellation keeps its committed
steps and captured output. A valid job still waiting for a slot returns
`cancelled` without launching a compiler or guest. Its `capture`,
`guest_outcome` and `guest_exit_code` are all `None`. Other sessions
continue independently.

If `main` has returned but another thread keeps the guest alive, closing
the session can still cancel that job. The capture keeps committed
steps and later output. Each step shows only the output visible at that
stop. If the tracer has already finalized the outcome and capture,
closing during cleanup preserves the complete result, including a
failure.

### Host termination

Each compiler, declaration worker and guest has a small Python supervisor.
The supervisor starts one child and waits for it. The child inherits the
requested streams directly. The supervisor runs no JVM and does not consume
a JVM slot. Normal cancellation asks it to stop and reap its child before
the session releases the slot.

If the Python host is killed, its control pipes close. The supervisors
stop their children independently. Across all sessions, every owned
process must exit within five seconds of host termination. This covers
the supervisors themselves. It does not cover arbitrary subprocesses
started by submitted Java code. A killed host can leave temporary files.

The installed test starts four sessions in a disposable host. An independent
observer tracks a compiler, running and suspended guests, active and idle
declaration workers and their supervisors. It terminates only the host,
checks every exit against one deadline and verifies that an unrelated
process survives. Timing starts just before the termination request so
the reported intervals include the time needed to stop the host.

### Workspace recovery

Opening a standalone session checks the current user's private Codevis
temporary directory for work left by a terminated host. Overlapping jobs
and parser workers share a host record. Each workspace has a separate log.
Before each launch the host updates a digest of all workspace identities
and expected launch counts. Each supervisor records its process ID in
the matching log after reaping its child or confirming that no child
started. An interrupted launch without either confirmation prevents
recovery.

Recovery requires exclusive access to the host record, matching directory
and file identities, a complete log for every workspace and confirmation
that the host and all recorded supervisors have exited. It checks the group
again after moving it into a private directory. It removes only the entries
it verified. The five-second shutdown deadline and the age of a directory
have no bearing on this decision.

A live or reused process ID, an unfinished launch, a link, an inaccessible
entry or a changed identity prevents recovery. A later session can retry
after shutdown finishes. Missing evidence can leave files indefinitely.
Sessions keep skip reasons private. They do not add them to trace results,
diagnostics or guest streams. If the private root cannot be verified, jobs
still use temporary directories with normal cleanup only.

Recovery leaves older unregistered directories, caller source trees,
saved output and the execution cache alone. Normal close still reaps
children and removes the session's own workspaces before returning.

### Session options

Select a JDK with `SessionOptions(jdk_home=path)`, `JAVA_HOME` or the
launcher on `PATH`, in that order. Pass the options when creating a
session. Set `max_jvms` there to bound concurrent JVMs. The four settings
`jdk_home`, `max_jvms`, `worker_heap_mib` and `worker_max_requests` belong
to the session. Supplying any of them to `TraceOptions` raises `TypeError`,
even if the value matches the session. If this happens while generating
the last job for `trace_all`, no job in that batch starts. The session
can still accept a corrected batch.

Each job inherits omitted budgets independently. For example, with
`SessionOptions(max_snapshots=1)`, a job using
`TraceOptions(max_snapshots=None)` disables the snapshot cap and keeps
the other limits. The next job inherits the one-snapshot cap again.
With the session cap disabled, `TraceOptions(max_snapshots=3)` restores
a finite cap and stops before the fourth commit. The same rule applies
to each of the eleven budgets in `result.context.limits`. For example,
disabling the snapshot cap still leaves an inherited output limit in
force. Python accepts a positive integer or `None` for each budget.
It rejects zero, negative integers, booleans, floats and strings.

The tracing deadline defaults to 30 seconds and
excludes compilation. It starts when `javac` succeeds and includes mapping
compiled classes to submitted sources. Expiry during that analysis reports
`source_analysis_timeout` in phase `trace` without launching the guest.
During execution, `timeout` keeps any recording already established.
Discovery has no tracing deadline. Inspect `result.context.limits` for the resolved
budgets and `result.context.counters` for measured usage.

### JVM heap limits

Each JVM has its own maximum Java heap. All three settings default to
512 MiB and accept a positive integer in MiB.

| Setting | Applies to | Where to set it |
| --- | --- | --- |
| `compiler_heap_mib` | `javac` for discovery or tracing | Session or job |
| `worker_heap_mib` | Declaration worker | Session only |
| `guest_heap_mib` | Submitted Java program | Session or job |

Replace the retired `heap_mib` keyword with the setting for the JVM you
want to limit. For example, `TraceOptions(compiler_heap_mib=1024)` gives
that job's compiler a 1 GiB maximum. The guest and worker keep their limits.
The next job inherits the session's compiler setting again.

Only `guest_heap_mib` also accepts `"jvm-default"`. With
`SessionOptions(guest_heap_mib=768)`, a job using
`TraceOptions(guest_heap_mib="jvm-default")` leaves heap sizing to Java.
Codevis omits the guest's `-Xmx` flag for that job. Java still chooses
a maximum, which can vary with the runtime and available memory.

### Waiting for guest exit

With `timeout_ms=None`, the tracer waits up to 30 seconds for an exit
status after the entry invocation of `main` returns, its thread throws an
uncaught exception, or a thread calls `System.exit`. The first such event
starts the wait, even when the selected breakpoints omit the return
step. Later requests leave the expiry unchanged. Other threads and
shutdown hooks can still produce output and reach breakpoints.

If the guest is still running at expiry, the job fails in phase `trace`
with no exit code. If the tracer observed an uncaught exception on any
thread, it reports `guest_exception` with the most recent exception type.
Otherwise it reports `guest_exit` with an unknown guest outcome.
In either case the capture is incomplete with no stop tag. The tracer
keeps committed steps and reports the missing exit status in the
diagnostics.

A finite tracing deadline applies throughout shutdown. Expiry stops the
job with reason `timeout` and capture stop tag `deadline`. Cleanup never
supplies a guest exit code.

### Declaration workers

After compilation, the session runs JavaParser Core in a separate Python
process for files with potentially final variables, generic local
variable signatures (including parameters) or compiler-generated lambda
methods. Each worker uses
the selected JDK and a 512 MiB heap by default (`worker_heap_mib`).
It receives only the source text needed for analysis. Each guest still
runs in a fresh JVM.

A healthy worker can serve up to 100 requests by default. Set
`SessionOptions(worker_max_requests=2)`, for example, to retire a worker
after its second result. Each worker counts one request per analyzed job
across all its files. Discovery and jobs that skip the parser count zero.
The session keeps the last result and starts a replacement only when
another job needs one.

Concurrent calls to `breakpoints`, `trace` and `trace_all` share the same
`max_jvms` limit within a session. Idle workers count toward that limit.
The session releases them when another job needs capacity. With one slot,
the compiler exits before analysis and any declaration worker exits before
the guest starts. The next compilation waits for the current job to finish
cleanup. Discovery runs only the compiler. Closing the session also reaps
its idle workers.

Each analysis gets a fresh five-second allowance by default
(`analysis_timeout_ms=5000`), including startup for a new worker.
The tracing deadline keeps running and wins a tie. If only the worker
times out or fails, the session discards it and the guest can still run
with debugger types. Modifiers that need source analysis become unknown.
Lambda method text also becomes unavailable. Check `result.label_quality`
and `result.diagnostics` for analysis failures. A successful parse can
still leave a modifier or lambda body ambiguous. In that case the
individual observation stays unknown or unavailable, the quality remains
`resolved` and the tracer emits no analysis failure notice.

For a completed guest, read `result.label_quality` separately from its
exit code. A job can finish successfully with partial label information.

| Quality | What happened |
| --- | --- |
| `None` | No source analysis was needed. |
| `resolved` | The parser accepted every requested source file. |
| `unsupported` | The parser rejected one or more files. |
| `timeout` | The request exceeded its analysis allowance. |
| `crash` | The worker exited unexpectedly or its pipe broke during a request. |
| `unavailable` | Worker launch, library check or reply validation failed. |

A launched worker can crash during JVM initialization. The worker's
explicit rejection of its parser library reports `unavailable`.

For example, the bundled JavaParser 3.28.2 rejects a local enum that
`javac` accepts on both pinned JDKs. A final local in that file loses
its modifier evidence. A final parameter in another successfully parsed
file keeps its modifier. The same worker can analyze the next job.
If the worker crashes, both modifiers become
unknown. The debugger still supplies both declared types and the shared
object ID in either case.

The [execution cache policy](adr/0003-execution-and-trace-reuse.md#eligibility-and-matching)
excludes timeouts, crashes and unavailable workers from publication by
default. An `unsupported` result alone cannot establish eligibility.
The integration must verify that the fallback is deterministic, documented
and acceptable for the requested quality, and preserve its diagnostic.
The [core adapter](java-results.md#result-and-capture) keeps the quality
and diagnostics on the adapted result. Checking `trace.cache_eligible`
alone only establishes successful execution and complete capture.

## Verification

Set `JAVA_HOME` to the full JDK under test and run from the repository root.

```sh
uv run --locked python -m unittest discover -s packages/tracer-java/tests -v
```

Repeat with the installed tracer wheel and the tests copied outside
the checkout, using only the tracer's declared dependencies. Separately
run the workspace wheel checks with Java hidden from the import probes.

The Linux PR jobs run this suite on both [pinned JDKs](../CONTRIBUTING.md#java-tracer-development).
The macOS and Windows jobs run the host termination and recovery tests
plus `test_worker_retirement` on both JDKs. The retirement test checks
that the worker survives discovery, exits after its last allowed analysis
and leaves its final labels intact. Session close reaps its replacement.

`test_label_allowance` synchronizes four sessions after compilation.
Each session has two JVM slots so it can keep its worker during guest
execution. All four requests must overlap within the analysis allowance.
Each worker analyzes a different program on its second request.
Both rounds use the default five-second allowance. They check scoped
modifiers, a generic alias across two files, a resource and multi-catch
parameter, and a lambda body. An unexpected fallback fails the test
even if the guest prints the expected output.

The reference for breakpoint binding, event selection and accounting
is `cs1302-tracer` v5.0.1 at `3ade0a16655d9c707833edccf7a5924ebec03c11`.
The Python implementation uses JDWP directly. The reference implementation
uses the Java Debug Interface.
