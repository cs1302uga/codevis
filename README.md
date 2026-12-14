# Codevis

Codevis is a Python workspace for tracing programs and drawing memory maps.
The core preview supports inspecting constructed snapshots. The CLI
supports help and version reporting. Tracing, rendering, visualization,
breakpoint discovery and listing are still unsupported.

With uv 0.13.15 and standard CPython 3.14, run these commands from the
repository root.

```sh
uv sync --locked
uv run --locked codevis --help
uv run --locked codevis --version
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for build and verification steps
and the [migration records](docs/migration/README.md) for the original
projects and their commit mappings.

## Inspect an in-memory trace

In this example, `a` and `b` initially refer to one array. Reassigning `a`
leaves two arrays with equal contents. Select either step directly with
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

Use `Snapshot.aliases` with references from the same trace. A known
object can have `Omitted` contents. An `UncertainReference` preserves
an ambiguous handle and raises `UncertainIdentityError` on lookup or
alias comparison. A known reference without an entry in the selected
snapshot makes that observation invalid.
