# Codevis

Codevis records program executions as traces. A renderer can use a trace
to draw a memory map without running the program again.

## Language

### Recorded execution

**Trace**:
An immutable record of observations from one execution, with the language
semantics, capture completeness, known guest outcome and original provenance
needed to inspect or render it independently.

**Step**:
One observation in the order recorded by the tracer.

**Snapshot**:
The immutable record of program state at one step. Each snapshot can be
inspected independently, even when some values are unavailable.

**Object identity**:
What distinguishes one object from another within a trace, even when
their contents are equal. The same object keeps its identity across
steps, but a matching identifier in another execution establishes no
relationship between the objects. A gap in observations does not end
an identity. A recycled runtime handle can denote a different object.

**Alias**:
One of two or more references to the same object at a given step.

**Object state**:
The recorded contents of an object in a particular snapshot. Two snapshots
can show different states of the same object.

**Reference resolution**:
Identifying the object a reference denotes and finding its recorded state
in the selected snapshot. The object's identity can be known even when its
state is unavailable in that snapshot.

**Unavailable value**:
A value the tracer could not observe. Java `null` and Python `None` are
values a tracer can observe.

**Omitted value**:
A value the trace leaves out, for example because of a capture limit.
An omission alone does not establish what the value was or why it is absent.

### Saved traces

**Codevis format**:
The native saved trace format. Its version is independent of the versions
of the packages that read and write it.

**Recovery trace**:
A private native copy of a usable capture saved when CLI tracing or
visualization cannot deliver the requested output. It preserves the
observations for inspection or rendering without another execution.

### Outcomes and rendering

**Capture completeness**:
The extent to which the tracer recorded the required observations.
A complete capture can include an uncaught guest exception. Completeness
is unknown when a saved trace lacks enough information to establish it.

**Guest outcome**:
How the program under observation ended, when known. A tracing failure
alone does not establish how the program ended.

**Trace result**:
The outcome of a tracing request, including diagnostics and any trace
the tracer captured. A compilation failure can yield a trace result
without a trace.

**Java result**:
The standalone Java tracer's typed record of a request. It carries
diagnostics, label quality, outcome and any captured observations.

**Java adapter**:
The part of core that reads a typed Java result and validates its
observations as a Codevis trace. It works without importing the tracer
or converting the result to JSON.

**Render result**:
The outcome of a rendering request. It records success, a skip or a
failed attempt, including the reason, any image and relevant limitations.

**Visualization result**:
The outcome of a request to trace a program and render its trace.
It retains the results of operations that ran and explains any skipped
operation.

**Skipped rendering**:
A decision to omit a rendering attempt, for example because the caller
did not request an incomplete image. A failed rendering is an attempt
that began but did not succeed.

**Renderer capability**:
A language or trace feature that a renderer can represent accurately,
such as an array with omitted elements.

**Rendering eligibility**:
Whether a particular renderer can render a trace and whether doing so
requires an explicit request to render incomplete results.

**Incomplete rendering**:
An image marked as incomplete because it shows valid steps from an
interrupted execution, an incomplete capture, or a run that ended with
an uncaught guest exception. An omitted value alone does not establish
that execution was interrupted.

### Reuse

**Trace reuse**:
Using the recorded result of an earlier execution to satisfy a new
tracing request with the caller's explicit permission.

**Preparation reuse**:
Using earlier work, such as source analysis, to prepare a new execution.
The guest program still runs.

**Effective execution settings**:
The settings that apply to a tracing job after defaults and overrides
have been resolved. Image styling and the choice of saved trace format
do not affect execution.

**Trace cache**:
A collection of recorded execution results that can be reused across
invocations. Clearing the cache leaves deliberately saved traces intact.

**Cache eligibility**:
Whether a result qualifies for reuse. A successful execution and complete
capture are necessary even when the current request matches the original
inputs and settings.

**Execution match**:
Agreement on the tracer and adapter builds, tracked inputs and effective
settings. A match cannot establish that external state has stayed the same.

**Cache miss**:
A lookup that yields no eligible, readable result matching the request.

**Cache hit**:
An eligible, readable execution result that matches a request for reuse.
In a batch, only entries in the shared view taken after validation and
before lookup can qualify.

**Cache refresh**:
A fresh execution that skips cache lookup and stores the new result if
it qualifies for reuse.

**Execution provenance**:
The record of which execution produced a trace. Reusing the trace
preserves its original provenance.
