# Trace, visualize and redraw Java programs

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
starts a second JVM for version checks. Discovery and tracing share
[one JVM budget per session](#share-a-jvm-budget).

## Trace a program

Run either example once. Running both executes the program twice.

```sh
codevis trace Main.java -o example.json -- hello
```

```python
import pathlib

from codevis_core import native

import codevis

result = codevis.trace_file("Main.java", args=["hello"])
if result.trace is not None:
    pathlib.Path("example.json").write_bytes(native.dumps(result.trace))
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
its parent directory. Comments, spaces and line breaks around the dots in
a package name do not change the inferred root. If the directory does
not match the package, the CLI uses the parent. Repeated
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

### Override tracing budgets

Pass tracing limits to `codevis.Session` to set defaults for its jobs.
Each job inherits only the limits it omits. An explicit value wins even
when it equals the built-in default. Reuse checks the effective limits.

The [internal standalone adapter](../CONTRIBUTING.md#fresh-java-delivery)
accepts `None` to disable any one of the
[eleven tracing budgets](standalone-java.md#jobs-and-resources).
For example, this job restores the 30-second deadline while inheriting
the session's ten-snapshot cap.

```python
import codevis
from codevis import _standalone

job = codevis.Job.from_file(
    "Main.java", options=codevis.TraceOptions(timeout_ms=30_000)
)
with codevis.Session(
    tracer=_standalone.trace, timeout_ms=None, max_snapshots=10
) as session:
    result = session.trace(job)
```

Closing the session can still cancel a job with no tracing deadline.
When supplying this adapter to the CLI, use zero on `trace` or
`visualize` to disable a budget, for example `--max-snapshots 0`.
Python rejects zero. The installed preview requires finite limits.
These overrides leave JVM heaps and the declaration worker timeout alone.

### Choose JVM heaps

The shared `heap_mib` keyword and `--heap-mib` flag are retired. Each
maximum defaults to 512 MiB. Use a positive integer for a numeric cap.
Set compiler and guest defaults on `Session` and override them on
`TraceOptions`. The declaration worker heap belongs to `Session` only.

| JVM | Python | CLI |
| --- | --- | --- |
| Compiler | `compiler_heap_mib` | `--compiler-heap-mib` |
| Guest | `guest_heap_mib` | `--guest-heap-mib` |
| Declaration worker | `worker_heap_mib` | `--worker-heap-mib` |

The installed preview still gives its JVMs the same numeric cap.
To replace `--heap-mib 256` on `trace` or `visualize`, pass both
`--compiler-heap-mib 256` and `--guest-heap-mib 256`. Use only
`--compiler-heap-mib 256` on `breakpoints`. Put flags intended for the
guest after `--`.

The [internal standalone adapter](../CONTRIBUTING.md#fresh-java-delivery)
supports independent maxima and the declaration worker setting. Only
the guest accepts `"jvm-default"` to let Java choose its heap. For example,
the following job inherits the compiler maximum and overrides the session's
guest cap. Discovery uses the compiler alone.

```python
import codevis
from codevis import _standalone

with codevis.Session(
    tracer=_standalone.trace,
    compiler_heap_mib=768,
    worker_heap_mib=384,
    guest_heap_mib=256,
) as session:
    locations = session.breakpoints(codevis.Job.from_file("Main.java"))
    job = codevis.Job.from_file(
        "Main.java", options=codevis.TraceOptions(guest_heap_mib="jvm-default")
    )
    result = session.trace(job)
```

On this path, the equivalent tracing flags are `--compiler-heap-mib 768`,
`--worker-heap-mib 384` and `--guest-heap-mib jvm-default`. Each effective
heap setting participates in cache identity. Breakpoint discovery rejects
guest heap overrides and never requests a cached execution.

## Reuse a previous execution

By default, tracing and visualization run the guest every time. Use
`reuse` when you want to repeat an observation and can accept the
original result even if the clock or a file read by the guest has changed.
A hit skips **all** guest side effects. A miss runs the program. To
guarantee no execution, use `render` with a saved trace.

The preview can verify the bytes it sends directly to the compiler.
It cannot identify all files found through source discovery. The CLI
keeps discovery on by default. For reuse, name every Java file and
add `--no-source-discovery`. In Python, leave `source_roots` empty.
A request with discovery enabled runs fresh and reports the bypass.

Run these commands from the example directory with a fresh private
cache. The second command can draw the first execution in another theme.

```sh
cache="$HOME/.cache/codevis"
codevis trace Main.java --no-source-discovery --cache reuse \
  --cache-dir "$cache" -o first.json -- hello
codevis visualize Main.java --no-source-discovery --cache reuse \
  --cache-dir "$cache" --theme dark -o dark.png -- hello
```

In Python, the same settings apply to text, files and jobs. Check
`cached` on the trace result. The CLI reports hits and fresh requests
on stderr.

```python
import pathlib

import codevis

cache = pathlib.Path.home() / ".cache" / "codevis"
job = codevis.Job.from_file("Main.java", args=["hello"])
first = codevis.trace(job, cache="refresh", cache_dir=cache)
view = codevis.visualize(job, theme="dark", cache="reuse", cache_dir=cache)
if view.trace_result:
    print(view.trace_result.cached, view.trace_result.diagnostics)
```

- `off` skips lookup and storage. Both active modes require a directory.
- `reuse` looks up a match. `refresh` always runs the guest. Either mode
  saves an eligible fresh result. A failed refresh leaves an earlier
  entry intact. A drawing failure still allows a successful capture
  to be reused.
- The preview matches the submitted bytes, paths, entry point, arguments,
  input, limits, working directory, launch environment and builds of the
  JDK, engine and adapter. Keep those installations stable during use.
  Use a full JDK with an identifiable launcher, release file and modules.
  A different renderer, theme, width or export format can use the same
  trace. The original execution provenance stays with it.
- Choose a trusted private directory. The `codevis-v1` subdirectory
  contains the original trace and export data, which can include code,
  arguments, input and captured output. Cache errors appear in diagnostics.
  Keep deliberate saves outside this subdirectory.

For the replacement engine's integration checks, see
[cached Java delivery](java-results.md#deliver-a-cached-java-trace).
The installed preview continues to use the external engine's payload.

### Inspect and clear the cache

Use the same private directory you passed to tracing. These commands work
without Java. Listing prints full execution keys, status, file sizes and
the total bytes used by entries. It omits the lock, temporary files and
directory overhead. Use `--json` for a report with `entries` and `total_bytes`.

```sh
codevis cache list --cache-dir "$cache"
codevis cache list --cache-dir "$cache" --json
```

A `valid` entry passed the checksum and trace checks. A future request
still has to match the inputs and builds. An `invalid` entry is damaged
or incompatible. An `unreadable` entry could be measured but could not be
read. Reuse reports either problem and runs the guest again. A failed
cache write returns the fresh result with a diagnostic. In contrast,
`codevis render` reports an invalid saved trace without running a guest.

To remove one entry, copy its full key from the listing into `key`.
Use the last command only to discard every cached execution.

```sh
codevis cache remove "$key" --cache-dir "$cache"
codevis cache clear --cache-dir "$cache"
```

The Python API exposes the same operations. Both removal calls take
effect immediately.

```python
entries = codevis.inspect_cache(cache)
print(sum(entry.size_bytes for entry in entries))
for entry in entries:
    print(entry.key, entry.status, entry.size_bytes)
    if entry.status == "invalid":
        codevis.remove_cache_entry(cache, entry.key)
```

`remove_cache_entry` returns whether it removed a file. Calling
`codevis.clear_cache(cache)` returns the number removed. Codevis reserves
regular files named with 64 lowercase hexadecimal digits and `.entry`
directly inside `codevis-v1`. Clearing skips links, subdirectories and
other files. Keep saved traces outside the reserved names. Readers retain
selected results after removal. A guest already running can add a new
entry after clearing.

### Supplied tracers

An ordinary supplied callable runs fresh. To support caching, implement
`cache_identity(job)` and return a `codevis.CacheIdentity` with exact
tracer and adapter build IDs and a digest of all tracked inputs and
settings. Include dependency contents, resolution order, runtime and
effective environment. Return `None` if any of these are unknown.

On execution, set `TraceResult.cache_identity` from what the tracer
actually consumed. Matching file hashes before and after compilation
cannot rule out a temporary change. Withhold the identity if the
consumed bytes are uncertain or a worker failed. For a deterministic
label fallback, include the notice in `diagnostics` so it survives a
hit. The preview conservatively skips publication on engine diagnostics.
Only a successful complete capture with matching evidence can be stored.
See [the reuse decision](adr/0003-execution-and-trace-reuse.md).

## Trace independent programs

Use one `Job.from_files` for the files of a single program. Pass separate
jobs to `Session.trace_all` for independent executions. Each position in
the returned tuple corresponds to the same position in the input.

```python
import pathlib

import codevis

cache = pathlib.Path.home() / ".cache" / "codevis"
job = codevis.Job.from_file("Main.java", args=["hello"])
with codevis.Session(cache="reuse", cache_dir=cache) as session:
    first, second = session.trace_all([job, job])
    again = session.trace(job)
    print(first.cached, second.cached, again.cached)
```

With an empty cache and two eligible captures, this prints
`False False True`. Both misses run, even when they refer to the same job.
If the second finishes first, the returned order stays the same and
`again` reuses the second capture. If only the first capture qualifies,
`again` reuses the first. Check each result's `failure`, `diagnostics`
and `trace` independently.

Codevis validates the batch and prepares the preview sources before
lookup. It retains all hits under one lock and releases the lock before
running any guest. A missing preview file rejects the batch. A compilation
or guest failure is an outcome for that job. With caching off or
`cache="refresh"`, every position executes.

The external Java preview runs one request at a time within a batch.
A supplied tracer must support concurrent calls for a batch of misses.
It should report expected failures as trace results. Unexpected exceptions
propagate after worker cleanup. A supplied tracer receives each job with
its execution limits in `job.options`. It enforces its own resource limits
and can report effective inputs and builds through `cache_identity(job)`.
Use result diagnostics for adjustments and unsupported settings.

## Share a JVM budget

Call `session.breakpoints(job)` to compile a program without running it.
Discovery, `trace`, `trace_all` and the capture stage of visualization
share the same tracer even when different threads submit the calls.

```python
with codevis.Session(jvm_limit=2) as session:
    listing = session.breakpoints(job)
    if listing.failure is None:
        result = session.trace(job)
```

The preview defaults to the smaller of four and the CPU count available
to Python. Set `jvm_limit` to a positive integer to override it. Each
invocation reserves two slots together, one for the launcher and one
for a version check or guest. With two or three slots, one invocation
can run at a time. With four, two calls can run concurrently. At one
slot, discovery and fresh tracing return `jvm_limit` without starting
Java. Cache hits use no slots. Waiting for capacity holds no storage
lock and precedes the launch timeout. Closing the session cancels
queued requests and stops active launchers.

The [internal standalone adapter](../CONTRIBUTING.md#fresh-java-delivery)
shares one tracer session across discovery, single calls, batches and
visualization. It opens that session on the first fresh request. A cache
hit needs no JVM slot and can return while another guest is suspended.

```python
import codevis
from codevis import _standalone

job = codevis.Job.from_file("Main.java")
with codevis.Session(tracer=_standalone.trace, jvm_limit=1) as session:
    listing = session.breakpoints(job)
    if listing.failure is None:
        result = session.trace(job)
```

At one slot, the compiler, optional declaration worker and guest run
in sequence. Each exits before the next starts. With spare capacity,
the session can keep a healthy worker for another job. Idle workers
count toward the limit. Closing the session signals queued and running
jobs. The last active caller finishes cleanup.

Set `JAVA_HOME` before creating the session to pin an explicit JDK.
Keep the installation stable. A worker can survive across requests,
so the adapter skips cache publication if it cannot verify the first
trace's toolchain or detects a replacement. Open a new session after
changing installed tools.

For a caller-owned tracer, configure capacity on the tracer itself.
Passing both `tracer` and `jvm_limit` raises `ValueError` in that case.
The tracer must provide
`breakpoints(job)` for discovery. Without it, discovery raises `TypeError`
and never falls back to running the program.

## Close a session with work in progress

Use `session.visualize(job)` for one program or
`session.visualize_all(jobs)` for independent programs. Both accept the
same drawing settings as `codevis.render`. Pass the renderer to the session.
Codevis checks the display settings and Java support before tracing.
It collects the captures, draws them in order and then publishes eligible
cache entries.

```python
with codevis.Session(tracer=my_tracer, renderer=my_renderer) as session:
    results = session.visualize_all(jobs, theme="dark")
    for result in results:
        if result.image is None:
            print(result.reason)
```

Another thread can call `session.close()` to signal cancellation. Repeated
closes are safe. New calls raise `RuntimeError`. Wait for the original call
to return before reusing its resources. It joins its workers and returns
one outcome per input, in order.

| Stage at close | What the caller receives |
| --- | --- |
| Queued or running discovery | A `cancelled` failure without locations |
| Queued capture | A `cancelled` failure without a guest launch |
| Running capture | A `cancelled` failure with any observations returned |
| Capture complete, drawing pending | The trace and a skipped drawing |
| Drawing underway | The trace and a failed drawing with a cancellation reason |
| Drawing complete | The original trace and image |

The external preview stops its launcher and requests guest cleanup.
Codevis never closes a supplied tracer or renderer. A synchronous adapter
can check `codevis.cancellation_requested()` inside its callback. Pass
`timeout=0.1` to wait up to a tenth of a second for that session to close.
The signal applies to the current callback, including on a batch worker.
It does not automatically follow threads an adapter creates. A callback
that ignores cancellation must return before the operation can finish.

If a tracer can only stop all its jobs together, implement `cancel_all()`
as a prompt stop signal. Share the same callable instance between sessions.
Codevis reserves that instance during discovery and capture. An overlapping
discovery or fresh trace raises `RuntimeError` before dispatch. A later
call can reuse the tracer after cleanup. Cache hits need no reservation.

Ordinary close preserves eligible captures for reuse, even when drawing
stops. A main-thread `KeyboardInterrupt` closes the session, discards
pending writes and propagates after cleanup. Python returns no result and
writes no recovery file. Earlier cache entries remain available.

## Draw a step and keep the trace

Use `codevis visualize Main.java -o main.svg -- hello` for a single
image. To draw several views of one run, save the trace first and pass
that file to `render` each time.

```sh
codevis trace Main.java -o run.json -- hello
codevis render run.json -o light.svg
codevis render run.json --theme dark --layout compact -o dark.png
```

The two `render` commands work without Java. To send a trace directly
through a pipe, use `codevis trace Main.java -- hello | codevis render -`.
Only the first command runs the guest.

The default image is an SVG of step 1 in the light desktop layout.
Select a recorded step with `--step N` and set the available desktop
width in CSS pixels with `--width N`. The output extension selects SVG
or PNG. Use `--format png` for PNG on stdout. A conflicting `--format`
and extension stops the request before launch.

In Python, `visualize_file` keeps the trace and image in memory.
`visualize` accepts literal Java text or a `Job`. To save a capture even
when drawing fails, check each stage separately.

```python
import pathlib

from codevis_core import native

import codevis

result = codevis.visualize_file("Main.java", args=["hello"])
if result.trace is not None:
    with pathlib.Path("saved.json").open("xb") as stream:
        stream.write(native.dumps(result.trace))
if result.image is not None:
    result.image.save("main.png")
else:
    print(result.reason)
if result.trace_result is not None:
    for message in result.trace_result.diagnostics:
        print(message)
```

Pass the captured trace or a saved path to `codevis.render`. For example,
`codevis.render("saved.json", theme="dark")` returns a new drawing
without executing the guest. See the [memory map guide](memory-maps.md)
for display and export options.

These views show step 6 of the same synthetic recording. Java copied
the reference value in `scores` into the parameter `values`. These two
reference variables refer to the same array. The method `update` changed
`values[1]`, so `scores[1]` in the caller now reads 8. Follow both arrows
and compare the [object IDs](reading-java-memory-maps.md#objects-and-object-ids).

![Desktop view of two calls sharing an array](images/visualize-scores.png)

![Compact dark view of the same recorded step](images/redraw-scores.png)

### When a drawing is missing

The caller owns any supplied `tracer` and `renderer`. A renderer implements
`supports(language)` and `render(trace, *, step, theme, layout, width,
allow_incomplete)`. The latter returns a `codevis.RenderResult` and must
mark each incomplete image. Codevis checks support before tracing and
checks the actual recording before drawing.

- An unsupported Java request has no `trace_result`. The render status
  is `skipped`, with a reason. No guest ran.
- A compilation failure can leave no trace. Inspect `trace_result.failure`
  and `trace_result.diagnostics`. In this case `render_result` is absent.
- A drawing attempt that fails has status `failed`. The original
  `trace_result` remains available. Use `codevis.render(result.trace)`
  to retry with the bundled renderer.

An uncaught exception or interrupted capture normally skips drawing.
For valid steps, `allow_incomplete=True` or `--allow-incomplete` permits a
marked image. If `visualize` cannot deliver an image after capture, it
tries to save one private native trace and reports the path on stderr.
When possible, it prints a `codevis render` command for a retry. A retry
reads only the saved trace. See the [recovery rules](adr/0002-rendering-eligibility-and-recovery.md#recovery).

### Retry a skipped image

If a program throws an uncaught exception, `visualize` skips the image
by default and exits with status 3. Copy the retry command from stderr.
Keep the quotes around the recovery path. Add `--step` to choose a
snapshot and `-o` to save the image.

```sh
saved='my examples/codevis-example.trace.json'
codevis render "$saved" --allow-incomplete --step 4 -o before.png
codevis render "$saved" --allow-incomplete --step 6 --theme dark -o stopped.png
```

The reference variables `scores` and `alias` share the same non-null
reference value. Step 4 marks
the run as incomplete. The final step shows why the program stopped.
Both images come from the same saved trace.

![Step 4 warns of an uncaught exception above the shared array.](images/retry-light.png)

![Step 6 shows that index 3 is outside the valid range of 0 to 2.](images/retry-dark.png)

If the program produced output before the first snapshot, the recovery
file can still contain that output. With no snapshot to draw, Codevis
omits the retry command. A second interrupt during recovery removes the
unfinished copy.

## Results and delivery

All five commands write to stdout by default. Use `-o -` for explicit
stdout or `-o PATH` for a file. Replacing a regular file requires
`--force`. Inputs stay protected. A failed compile produces no file.

Python reports execution failures alongside any captured observations.
Missing files and configuration errors raise exceptions. The CLI sends
diagnostics to stderr. When tracing to stdout, only the JSON document
appears there.

Native Codevis JSON preserves capture status and any extra output after
the last snapshot. Use `--format modern` for the engine's original modern
Java document. That document lacks the envelope's outcome and provenance.
The preview keeps the guest exit code on completion, guest exit or
uncaught exception when the engine reports it. It ignores termination
codes from timeouts and capture limits because they can reflect cleanup.
When modern export would drop an observed exit code (including zero),
a known safeguard or later output, the CLI warns and refuses unless
you supply `--allow-lossy`. The CLI status still reports the command's
result independently of the guest's code.

If a pipe closes or stops accepting bytes, the reader may have only
part of the trace. When `codevis trace` exits with status 3, check stderr
for a recovery path. Codevis tries to save the full native trace beside
the destination, using temporary storage for stdout or if the adjacent
save fails. It reports recovery errors separately. Treat the saved file
as private because it may contain source and input.

Use the suggested `codevis render` command to draw the recovered trace.
Running `codevis trace` again would repeat the program's side effects.
Successful delivery leaves no recovery copy. A failed compilation with
no capture leaves nothing to recover.

| Status | Meaning |
| ---: | --- |
| 0 | Successful request and delivery |
| 1 | Discovery, compiler, guest or capture failure |
| 2 | Invalid usage, input or configuration |
| 3 | Refused or failed output, even after a guest failure |
| 130 | Interrupted request |

## Cases to repeat with the replacement tracer

- The external launcher cannot run at one slot. The independent test
  adapter models slot contention. Repeat it with real JVMs under one
  shared limit of one. Overlap discovery, a single trace and a batch
  with a hit and two identical misses. Count compiler processes,
  suspended guests and analysis workers. Require a fresh guest per miss,
  bounded progress when analysis needs a paused guest's slot, and
  cleanup after cancellation of active and queued work. Check idle
  worker retirement and host death separately on each supported system.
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
- Repeat the three-session execution count and dependency swap with
  the replacement tracer. Verify discovery against consumed bytes.
  Repeat session cancellation and worker cleanup with the replacement
  tracer and check edited Java exports.
  Verify that the [standalone tracer](../CONTRIBUTING.md#java-tracer-development)
  runs without the migration adapter or the original engine.
