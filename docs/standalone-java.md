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
from codevis_tracer_java import Job, Session, TraceOptions

source = """public class Demo {
    public static void main(String[] args) {
        int value = 21;
        System.out.println(value * 2);
    }
}
"""

with Session() as session:
    locations = session.breakpoints(Job.from_text(source))
    assert ("Demo.java", 4) in locations
    options = TraceOptions(all_breakpoints=True)
    result = session.trace(Job.from_text(source, options=options))

assert result.status == "completed", result.diagnostics
assert result.capture is not None
for step in result.capture.steps:
    thread, calls = step.threads[0]
    call_id, method, bindings, file, line = calls[-1]
    print(file, line, step.cause[0])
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

## Choose observations

- For a final observation, omit the selection options. Recursive returns
  can leave more than one retained location.
- For the latest stop per selected location, use
  `TraceOptions(breakpoints=("Demo.java:4",))`. Add
  `accumulate_breakpoints=True` to keep every hit.
- Use `all_breakpoints=True` for chronological capture. A selection filters
  the line events. Normal returns from the selected main method and
  uncaught throws in submitted code can create separate observations.
  `multithread=True` includes lifecycle events and forces chronology.
- Each stack runs from oldest to newest. In a method exit cause, the
  second item is the invocation ID and the third identifies the entry
  invocation. Use `visible_chunks` for output visible at a stop. Later
  output remains available on the capture.

Each step records locals, strings, arrays and fields of submitted classes.
Follow a reference value through its ID in `step.objects`. Two variables
that share an object lead to the same entry, even when a field or array
element leads back to that object. Each step retains its own observations.

The tracer reads fields without calling guest methods. It lists instance
fields from the subclass through its submitted superclasses. If a child
declares `mark` and hides a field of the same name in `Parent`, the two
bindings are `mark` and `Parent.mark`. The qualifier uses the parent's
binary name, including its package. Each field records its declared type
and whether it is final.

`step.statics` includes fields of prepared submitted classes, ordered by
binary class name and then by declaration. Each name includes its declaring
class, as in `Links.kept`. An object reachable only through a static field
still counts toward the heap limit. A limit that interrupts inspection
discards the unfinished step and preserves earlier steps.

Other library object bodies remain unavailable. Source label analysis,
logical collection views, input cursors and standalone JSON writers remain
under development. Input text is sent as UTF-8. An unknown cursor gives
no evidence of consumption. Use the [core adapter](java-results.md)
separately for native trace conversion.

## Jobs and resources

Use `Job.from_file(path)` for one UTF-8 file or
`Job.from_files((first, second), main_class="Demo")` for a group.
`Session.trace_all(jobs)` prepares every job before launching
compilers. Results follow submission order. Each execution gets a fresh
guest. Closing a session cancels outstanding work and waits for owned
processes to exit.

Select a JDK with `SessionOptions(jdk_home=path)`, `JAVA_HOME` or the
launcher on `PATH`, in that order. Pass the options when creating a
session. Set `max_jvms` there to bound concurrent processes.
Job settings override session defaults. For example,
`TraceOptions(max_snapshots=3)` stops before the fourth commit.
Omit a budget to inherit it, or supply `None` to disable that budget.
Python rejects zero. The tracing deadline defaults to 30 seconds and
excludes compilation. It starts when `javac` succeeds and includes mapping
compiled classes to submitted sources. Expiry during that analysis reports
`source_analysis_timeout` in phase `trace` without launching the guest.
During execution, `timeout` keeps any recording already established.
Discovery has no tracing deadline. Inspect `result.context.limits` for the resolved
budgets and `result.context.counters` for measured usage.

## Verification

Set `JAVA_HOME` to the full JDK under test and run from the repository root.

```sh
uv run --locked python -m unittest discover -s packages/tracer-java/tests -v
```

Repeat with the installed tracer wheel and the tests copied outside
the checkout, using only the tracer's declared dependencies. Separately
run the workspace wheel checks with Java hidden from the import probes.

The reference for breakpoint binding, event selection and accounting
is `cs1302-tracer` v5.0.1 at `3ade0a16655d9c707833edccf7a5924ebec03c11`.
The Python implementation uses JDWP directly. The reference implementation
uses the Java Debug Interface.
