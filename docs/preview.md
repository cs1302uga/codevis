# Discover breakpoints and trace trusted Java programs

Run `codevis list` to see the bundled choices without starting Java.
`codevis list --json` returns
`{"tracers": ["java"], "renderers": ["memory-map"]}`. In Python, use
`codevis.tracers()` and `codevis.renderers()`. These names describe the
available integrations. Listing them does not check local configuration.

## Set up the Java preview

The internal preview runs Java with your account's permissions. Use only
trusted programs. Point `JAVA_HOME` at a JDK with `java` and `javac`, or
put both on PATH. Set `CODEVIS_PREVIEW_JAR` to the trusted external v5.0.1
engine. Codevis never downloads the JAR. The standalone tracer package,
core and renderer do not depend on this adapter.

Save this program as `Main.java` in an empty directory.

```java
public class Main {
    public static void main(String[] args) {
        System.out.println(args[0]);
    }
}
```

## Find executable lines

Use `codevis breakpoints Main.java` to compile the example without running
it. Each output line pairs a logical filename with a one-based line
number, such as `Main.java:3`. Add `--json` for an array of objects with
`file` and `line` fields. To include a helper's locations, name both files.

```sh
codevis breakpoints Main.java Helper.java --source-root . --json
```

```python
import codevis

job = codevis.Job.from_files(
    ["Main.java", "Helper.java"],
    options=codevis.TraceOptions(source_roots=["."]),
)
result = codevis.breakpoints(job)
if result.failure:
    print(result.failure, *result.diagnostics)
else:
    for location in result.locations:
        print(location.file, location.line)
```

Use `codevis.breakpoints_file("Main.java")` for one file and
`codevis.breakpoints(text)` for literal Java source. Unnamed text can
yield locations with `file=None`. Discovery ignores guest input and
arguments. A failed compilation returns diagnostics and no locations.
It never creates a trace. A custom provider supplied as `tracer=` must
implement `breakpoints(job)`.

Discovery shares the tracing rules for source roots. The preview limits
submitted files and UTF-8 bytes, applies the per-JVM heap limit and
times out the compiler request. The engine compiles in its own JVM and
starts a second JVM for version checks. The default budget allows up to
four JVMs, capped by the CPU count available to Python. With fewer than
two slots, discovery returns `jvm_limit` before launch.

## Trace a program

Run either example once. Running both executes the program twice.

```sh
codevis trace Main.java -o example.json -- hello
```

```python
from pathlib import Path

import codevis
from codevis_core import native

result = codevis.trace_file("Main.java", args=["hello"])
if result.trace is not None:
    Path("example.json").write_bytes(native.dumps(result.trace))
if result.failure:
    print(result.failure, *result.diagnostics)
```

`codevis.trace("Main.java")` submits the literal text `Main.java` for
compilation. Use `trace_file` for a path. To compile several named files
as one program, pass a job directly.

```python
options = codevis.TraceOptions(source_roots=["src"], max_snapshots=50)
job = codevis.Job.from_files(
    ["Main.java", "Helper.java"],
    main_class="Main",
    stdin="42\n",
    args=["hello"],
    options=options,
)
result = codevis.trace(job)
```

Python searches for neighboring files only under explicit roots. The CLI
infers a root per named source by removing a matching package suffix from
its parent directory. Otherwise it uses the parent. Repeated
`--source-root DIR` options replace inference. The native trace records the
named files, roots, external engine digest and budgets. It can contain
local paths, program data and output. Treat it as private.

Use `--stdin FILE` or `--stdin -` for UTF-8 guest input. Arguments after
`--` belong to the guest. Run `codevis trace --help` for the positive
integer limits. Each Python option uses the corresponding flag with
underscores in place of hyphens. Both paths default to 30 seconds,
1,000 snapshots, 1 MiB per stream, 64 MiB of accounted trace data and
512 MiB per JVM. The adapter checks the reported capture budgets.
Each request runs fresh with caching off. A caller-supplied
`tracer=callable` takes one job and returns a `TraceResult`. The caller
owns that callable and its resources.

## Results and delivery

All three commands write to stdout by default. Use `-o -` for explicit
stdout or `-o PATH` for a file. Replacing a regular file requires
`--force`. Inputs stay protected. A failed compile produces no file.

Python reports execution failures alongside any captured observations.
Missing files and configuration errors raise exceptions. The CLI sends
diagnostics to stderr. When tracing to stdout, only the JSON document
appears there.

Native Codevis JSON preserves capture status and any extra output after
the last snapshot. Use `--format modern` for the engine's original modern
Java document. That document lacks the envelope's outcome and provenance.
When export would also drop a known safeguard or later output, the CLI
warns and refuses unless you supply `--allow-lossy`. A delivery failure
triggers a private native recovery attempt. Check stderr for the path.

| Status | Meaning |
| ---: | --- |
| 0 | Successful request and delivery |
| 1 | Discovery, compiler, guest or capture failure |
| 2 | Invalid usage, input or configuration |
| 3 | Refused or failed output, even after a guest failure |
| 130 | Interrupted request |

## Cases to repeat with the replacement tracer

- This adapter streams UTF-8 sources to the single-run command. Named
  files use conventional Java names and must contain no bundle delimiters.
  Explicit `--main-class` selection requires a matching file with one
  top-level type and a conventional `public static void main(String[] args)`.
  Test nested entry classes, unusual package syntax and ambiguous sources
  with the replacement. Discovered files can be missing from the engine's
  source list. The preview cannot certify every consumed byte for reuse.
- The preview asks for chronological single-stack snapshots. Thread and
  frame budgets apply only to multithread capture. Repeat those checks
  separately. Input offsets remain upper bounds. The final cursor is
  unknown. See the [modern reader](modern-java.md).
- The engine has no separate guest heap option. The adapter sets
  `JAVA_TOOL_OPTIONS` for both JVMs and removes the launcher notice from
  returned stderr. The engine counts that notice against the stderr
  budget, so very small output limits can stop a run before guest code.
  The preview accepts only finite overrides. Repeat small limits and
  independent heap controls with the replacement.
- This adapter supports fresh runs only. Verify shared session cancellation,
  worker cleanup, reuse and edited Java exports in their dedicated checks.
  Keep the migration adapter, original engine and private evidence outside
  the clean-room handoff.
