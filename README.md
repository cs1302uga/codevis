# Codevis

Codevis is a Python workspace for tracing programs and drawing memory maps.
The core preview can inspect snapshots, exchange native trace files and
[adapt in-memory Java results](docs/java-results.md). It can also
[read modern Java JSON](docs/modern-java.md) without a JDK.
Use `codevis list` to see the bundled tracers and renderers without a JDK.
Use `codevis render trace.json -o map.svg` to draw a saved step without
running the program. The [internal Java preview](docs/preview.md) can
find executable lines with `codevis breakpoints`, record a trusted program
with `codevis trace` or draw it in one run with `codevis visualize`.
These three commands require a separately supplied engine and a JDK.
All five operations are available from Python.

The [standalone Python tracer](docs/standalone-java.md) can also discover
lines and capture a trusted Java program directly with a full JDK. This
development API runs independently of the CLI preview.

With uv 0.13.15 and standard CPython 3.14, run these commands from the
repository root.

```sh
uv sync --locked
uv run --locked codevis --help
uv run --locked codevis --version
uv run --locked codevis list
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for build and verification steps
and the [migration records](docs/migration/README.md) for the original
projects and their commit mappings.

## Read a Java memory map

Start with [Reading Java memory maps](docs/reading-java-memory-maps.md)
to trace arrows, distinguish reference values from object IDs and predict
what changes after an assignment. The examples require no installation.
To draw your own diagrams, see the [renderer guide](docs/memory-maps.md).

## Inspect an in-memory trace

The Java reference variables `a` and `b` initially store the same reference
value. At step 2, `a` refers to a different array with equal contents.
The Python values `core.Reference("A")` and `core.Reference("B")` identify
the two targets by their object IDs. Select either step directly with
its one-based number. No guest code runs.

```python
import codevis_core as core
from codevis_core import java

first = core.Reference("A")
second = core.Reference("B")
array = core.ObjectState("int[]", (java.Primitive("int", 20),))
before = core.Frame("f", "main", {"a": first, "b": first})
after = core.Frame("f", "main", {"a": second, "b": first})
trace = core.Trace(
    "java",
    (
        core.Snapshot((core.Thread("t", (before,)),), {"A": array}),
        core.Snapshot(
            (core.Thread("t", (after,)),), {"A": array, "B": array}
        ),
    ),
)
step = trace.snapshot(2)
names = step.threads[0].frames[0].locals
assert not step.aliases(names["a"], names["b"])
assert step.resolve(names["a"]).contents == step.resolve(names["b"]).contents
```

Use `Snapshot.aliases` with `Reference` records from the same trace.
It checks object identity. Passing `java.Null` raises `TypeError` because
there is no object to resolve. A known object can have `Omitted` contents.
An `UncertainReference` preserves an ambiguous handle and raises
`UncertainIdentityError` on lookup or
alias comparison. A `Reference` without an entry in the selected
snapshot makes that observation invalid.

## Inspect an interrupted capture

A deadline can interrupt capture after the guest writes more output.
Here, the third step saw `A`. The guest then wrote `B` before the next
snapshot could commit. The last measured input position belongs to
step 3. The final position and guest outcome remain unknown.

```python
import codevis_core as core

steps = tuple(
    core.Snapshot(
        (),
        {},
        input=core.InputCursor("exact", position, "byte"),
        stdout_chunks=1 if position == 2 else 0,
    )
    for position in range(3)
)
trace = core.Trace(
    "java",
    steps,
    stdout=core.OutputStream(("A", "B")),
    completeness="incomplete",
    stop_reason="deadline",
)
assert trace.output("stdout", 3) == "A"
assert trace.output("stdout") == "AB"
assert trace.snapshot(3).input.position == 2
assert trace.final_input.kind == "unknown"
assert trace.render_decision() is core.RenderDecision.NEEDS_PERMISSION
assert not trace.cache_eligible
```

`trace.render_decision(allow_incomplete=True)` requires a warning on
every exported frame. This permission also applies to complete captures
that end in an uncaught exception. It cannot override missing renderer
support or an empty trace. These decisions run in core without drawing
images, running guest code or writing cache entries.

## Exchange a native trace

Run this example from the repository root. It reads the
[hand-authored trace](packages/core/tests/interrupted.json) with core alone.

```python
from codevis_core import native

trace = native.load("packages/core/tests/interrupted.json")
assert trace.output("stdout", 3) == "A"
assert trace.output("stdout") == "AB"
assert native.loads(native.dumps(trace)) == trace
```

Use `native.save(trace, path)` to create a new file. See the
[native format guide](docs/native-traces.md) for compatibility, exact
numeric values and the safeguards for editing unfamiliar extensions.

## License

Codevis is available under the [MIT License](LICENSE). The standalone
tracer bundles JavaParser Core under the
[Apache License 2.0](packages/tracer-java/LICENSE-APACHE). See the
[font license](packages/renderer-memory-map/src/codevis_renderer_memory_map/assets/LICENSE-OFL.txt)
and [historical notices](docs/migration/README.md#licenses-and-attribution)
for the bundled fonts and archived material.
