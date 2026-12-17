---
status: accepted
date: 2026-12-13
amended: 2026-12-17
---

# Preserve object identity across immutable snapshots

A memory map must distinguish a change to an object from a change to a
reference. Give objects identities within a [trace](../GLOSSARY.md#recorded-execution)
and resolve references in the snapshot the caller selects. Keep these
rules in `codevis-core` so every reader and renderer agrees.

## Identity and state

Consider four successive statements in a Java method.

| Statement | `a` refers to | `b` refers to | Contents of A | Contents of B |
| --- | --- | --- | --- | --- |
| `int[] a = { 10 };` | A | Undeclared | `[10]` | Does not exist |
| `int[] b = a;` | A | A | `[10]` | Does not exist |
| `a[0] = 20;` | A | A | `[20]` | Does not exist |
| `a = new int[] { 20 };` | B | A | `[20]` | `[20]` |

The last two arrays have equal contents and distinct identities. Comparing
contents would collapse them. Assigning new identities at each step would
obscure the mutation. A and B stand for opaque identifiers. Matching
identifiers in independent executions establish no relationship.

Keep each invocation distinct across repeated and recursive calls. Preserve
aliases, cycles and the order of observations. A reference can identify an
object even if the selected snapshot lacks its contents. Never substitute
another snapshot's contents or infer an alias from equal values.
An object can disappear from a bounded snapshot and later reappear.
Preserve its identity. First and last observation alone cannot establish
allocation or death. If the producer reuses a runtime identifier for a
different object, give that object a distinct trace identity.

Each producer must supply a stable trace identity or evidence that
distinguishes successive uses of a runtime handle. For example, a
generation number can distinguish two objects with the same handle
before and after disposal. Garbage collection alone does not establish
that a handle was reassigned. When a legacy file leaves identity
ambiguous, retain the uncertainty if the model can express it. Otherwise
report the limitation and refuse the operation that needs the missing
fact. Never guess whether two references are aliases.

## Public model

Expose completed traces as immutable, typed Python values. Use frozen data
classes, enumerations and immutable collections throughout the public model.
Callers can index and iterate over steps, inspect frames, locations, values,
references and captured output, and resolve a reference against one snapshot.
They need no knowledge of JSON or earlier steps. Transformations produce new
traces. Builders may mutate private state during capture.

Independent access does not require copying the whole heap at every step.
Core may share immutable data or reconstruct state internally. Measure time
and space on representative traces before choosing a storage strategy.
Avoid a modeling dependency without a demonstrated need.

Put language-specific facts in separate modules within core. Preserve the
difference between a Java primitive and a Python name bound to an object.
Distinguish Java `null`, Python `None`, unavailable data, omitted data and
absent fields. Keep a known reason for omission, such as a capture limit.

A trace carries its language, recorded observations, capture completeness,
guest outcome when known, and original execution provenance. A caller who
extracts a trace or reloads it can still apply [the rendering rules](0002-rendering-eligibility-and-recovery.md).
The current request's diagnostics and cache use belong to its result.

The standalone Java tracer owns its result types. Core's Java adapter
accepts their documented fields and relationships without importing the
tracer. Preserve thread and frame associations, static bindings, exact or
bounded input consumption and output associated with each observation.
Validate the resulting trace without a JSON round trip. The integrated
operation keeps the request diagnostics even when there is no capture.

The [Java result contract](../java-results.md) specifies both the fields
and their meanings. Test the adapter against independent examples and
the standalone tracer. Hold a cursor's number constant and change its
meaning from exact consumption to an upper bound. A comparison against
the original expectation must fail even though the field still exists.

## Validation and saved formats

Each format adapter checks its input conventions. Core establishes the
model's validity once before exposing a trace. It may check incrementally.
Check versions, required data, allowed omissions, object and invocation
identity, reference consistency, language rules, step order, source locations
and consistency between outcomes and capture facts. Reject contradictions.
Preserve legitimate gaps in imported traces, including unknown completeness.

| Format | Reader | Writer | Default for |
| --- | --- | --- | --- |
| Codevis | Core | Core | Integrated API and CLI |
| Java job JSON | JSON tools | Java tracer | Standalone Java tracer |
| Modern Java JSON | Core (one stack) | Java tracer | Explicit requests only |
| Python Tutor JSON | Deferred | Java tracer | Explicit requests only |

The [standalone result](../standalone-java.md#save-a-standalone-result)
uses a versioned `codevis.java.result` document. It preserves job facts
even when no recording exists. Core owns the native `codevis.trace`
document. Saving a standalone job requires neither core nor a JDK.

The integrated API delegates to these readers and writers. Only native
writing is available with core alone. Standalone Java writers accept a
typed result. For a saved Java trace, the integrated package supplies a
typed view of the available facts. Report missing required envelope fields.
Never invent an outcome or a trace. Keep request-specific diagnostics out
of trace data and follow each format's rules for result envelopes.

Choosing a format changes serialization only. Preserve every semantic
distinction in a native round trip and all representable facts during
conversion. If writing a fresh result or exporting a saved trace would
erase a known rendering safeguard, refuse by default. Offer native output
when a trace exists and explain the loss before any explicit override.
Apply the [delivery rules](0002-rendering-eligibility-and-recovery.md#recovery)
if the CLI has already captured the run.

Test each Java writer with an independent compatible result and with the
root package's view of a reloaded native trace. Use the same interrupted
run for both. Check aliases, the stopping reason and missing required
fields against independent expectations. Run these integration checks
separately from the tracer's standalone tests.

Identify native files by a format identifier and version. Recognize modern
Java JSON by its documented structure. Allow explicit selection. Distinguish
unknown, ambiguous, malformed and unsupported inputs. Never retry another
reader after recognizing invalid or unsupported native data.

## Evolution

Version the native format independently of package releases. Write the
current version by default. Keep readers and representative files for
every released minor version of each supported major version.

* Add a minor version for optional information that older readers can safely
  ignore. Accept a newer minor version only under that compatibility rule.
  Reject unknown required features even within the same major version.
* Preserve unfamiliar compatible information at its original scope when
  resaving. Keep the input minor version on an unchanged resave of a newer
  compatible file. If a transformation such as renumbering object IDs could
  invalidate opaque references, reject it or require explicit permission
  to discard the affected information.
* Change the major version for new required fields, changed meanings or
  incompatible identity representations. Provide a conversion path. Set a
  retirement policy before the first incompatible release and announce any
  reader retirement in advance.
* Documentation clarifications and implementation changes that leave the
  format unchanged need no format version change.

Keep modern Java JSON compatibility independent of this policy. Test
the M3 contract with independent Java and Python examples and deliberately
corrupted inputs.
A comparator may rename opaque identifiers consistently across a trace.
It must detect broken aliases, changed lifetimes and lost distinctions.
