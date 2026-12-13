# pytracer plan

Status: approved, 2026-12-11 (draft 5). Revised after an independent
adversarial review, a parsing and symbol-solving review, a review of JPype
with JavaParser for source analysis, and an adversarial review of draft 4.

pytracer is a clean room reimplementation of cs1302-tracer v5.0.1 (MIT),
written in Python. It traces Java programs over the Java Debug Wire Protocol
(JDWP) and records stack and heap snapshots. It provides a command-line tool
and a Python API, and both use the same tracing implementation.

This document holds requirements and decisions only. It leaves
out internal designs. Implementers derive those from the requirements (see
[Clean room process](#clean-room-process)). It contains no links to the
original's repository or release artifacts. Researchers keep those in a
separate record outside this repository.

## Decisions

Each decision has an ID so later documents can cite it.

| ID | Decision |
|---|---|
| D1 | pytracer's own code is Python and talks to the guest JVM over raw JDWP. External `java` and `javac` from a JDK compile and run guest programs. Label-tier source analysis calls JavaParser through JPype in separate worker processes (D39). No JVM runs inside the pytracer process, and no analysis JVM traces a guest. No JDI bridge, Java helper agent, pytracer-authored Java code, or native extension other than JPype. |
| D2 | Strict researcher/implementer separation. See [Clean room process](#clean-room-process). |
| D3 | The long-term goal is compatibility with the original's documented CLI and trace output, reached through milestones. Each milestone lists the behavior it does not support yet. |
| D4 | The compatibility target is pinned to cs1302-tracer v5.0.1. Moving to a later release takes an explicit decision. |
| D5 | Compatibility is the default. pytracer departs from documented v5.0.1 behavior only through an individually approved exception (see [Compatibility exceptions](#compatibility-exceptions)). |
| D6 | The Python API is built around complete tracing jobs. pytracer owns compilation, execution, capture, and cleanup. |
| D7 | The Python API returns a typed result model. The compatible JSON formats come from explicit serialization calls. |
| D8 | Researchers may run the released v5.0.1 executable as a black box. Implementers never receive it. |
| D9 | Compatibility means equivalent documented behavior, not byte-identical JSON (see [Semantic comparison](#semantic-comparison)). |
| D10 | The first public Python API is synchronous. No asyncio interface or snapshot streaming yet. |
| D11 | Expected job failures are outcomes in the result. Incorrect API use raises. Unexpected pytracer defects propagate. KeyboardInterrupt propagates after cleanup. |
| D12 | The Python API has finite default limits regardless of output format. The CLI translates its own v5.0.1 default rules into explicit job settings. |
| D13 | Supported platforms are those with JPype1 1.8.1 or later wheels (1.8.0 is yanked) and a JDK 25 port: macOS 11 or later (universal2), Linux with glibc 2.28 or later (manylinux_2_28, x86_64 and aarch64), and Windows x86_64. JDK 21 and JDK 25 are tested. pytracer also accepts, untested, any other JDK that the v5.0.1 preflight accepts and that passes D33's analysis-worker check. On such a JDK, D32 and the required tier still apply, the D36 options of the nearest tested feature release are used, and labels may fall back as E6 allows. musllinux, Windows on ARM, and Linux i686 are unsupported. |
| D14 | One-call entry points: `pytracer.trace(source_text, ...)` and `pytracer.trace_file(path, ...)`. A string passed to `trace` is always Java source text, never a file name. Common settings, such as standard input and program arguments, are keyword arguments. Less common settings go in one typed options value, not in extra keyword arguments or a dict. |
| D15 | Reusable sessions are part of the first public API, built on pure-Python JDWP (D1). A session reuses its analysis workers (D39), never a guest JVM. |
| D16 | Runtime dependencies start with the standard library. The exceptions are JPype and the bundled JavaParser jars (D39). Any other dependency is pure Python. Every dependency is added only for a concrete requirement, with acceptable provenance and license, pinned, and with tests covering the behavior pytracer relies on. |
| D17 | CPython 3.13 and later. Validated on 3.13, 3.14, and 3.15. A new CPython version is validated only once JPype publishes wheels for it. |
| D18 | Every job runs in a fresh guest JVM. A session shares setup (options, JDK location, temporary workspace, caches, analysis workers) and may prepare queued jobs early, but never reuses a guest JVM across jobs (exception E7 covers CLI batch jobs). Analysis workers (D39) are not guests and keep no job state between requests. |
| D19 | A session runs several jobs at once, up to a limit. |
| D20 | `session.trace_all(jobs)` runs a batch next to a thread-safe `session.trace(job)`. |
| D21 | Closing a session cancels its unfinished jobs. In-flight calls in other threads return a `cancelled` outcome with any valid partial observations. A KeyboardInterrupt in the main thread is re-raised there after cleanup (D11), so the interrupted main-thread call returns no result. That cleanup also closes the session, and later calls raise the documented closed-session error. |
| D22 | The concurrency limit defaults to `min(4, os.process_cpu_count())` child JVMs per session (1 if the count is unknown), and can be changed per session. It counts every JVM pytracer starts for the session: guest `java`, external `javac`, guests started early for queued jobs (even while suspended), and analysis workers (D39). For every limit of 1 or more, every job completes: idle analysis workers and early-started guests give up their slots before a job would wait on a slot they hold. Every `javac` run and every analysis worker gets an explicit heap limit. A guest gets one when its job's settings set one. The Python API's default guest heap limit is finite, and the CLI's default is no heap option, as in v5.0.1 (D12, D36). |
| D23 | A job is one frozen value, `pytracer.Job`, built with `Job.from_text`, `Job.from_file`, or `Job.from_files`. Every entry point builds and runs a `Job`. |
| D24 | `trace_all` validates every job before starting any JVM and raises on misuse; then nothing runs. After that, each job has its own outcome, a failed job does not stop the others, and results come back in input order. |
| D25 | The distribution is `cs1302-pytracer`; the import name is `pytracer`. |
| D26 | The CLI command is `pytracer`, also available as `python -m pytracer`. Both run the same entry point. |
| D27 | MIT license, matching the original. pytracer's own notice reads "Copyright (c) 2026-present cs1302-pytracer Authors". The distribution also carries cs1302-tracer v5.0.1's copyright and permission notice, because pytracer's CLI text, diagnostics, and documentation restate that project's MIT-licensed material. Bundled third-party code keeps its own license (D39). |
| D28 | Every guest connects to pytracer over loopback TCP. pytracer listens on an OS-assigned loopback port, launches the guest as the connecting side, accepts exactly one connection, and closes the listener after the handshake. This applies on every OS (exception E1 on Windows). |
| D29 | If the pytracer process alone is killed (SIGKILL on macOS and Linux, TerminateProcess on Windows), every child process it started, meaning guest JVMs, `javac` runs, and analysis workers, still ends within a bound the specification sets, on every supported OS. This goes beyond v5.0.1, which documents that it does not stop guests in that case. Temporary files a killed process leaves behind are an open item. |
| D30 | Output that describes the Java original changes to describe pytracer (exceptions E2–E4). |
| D31 | The Python API has a public breakpoint-discovery function. It compiles a job's sources and returns typed breakpoint locations without starting a guest. The CLI `list-breakpoints` subcommand is a client of it. |
| D32 | pytracer never rejects a program because its own source analysis cannot handle it. A job fails for source reasons only when the selected JDK's `javac` rejects it (invoked per D36), or when a restated v5.0.1 program requirement does, such as the rules on compact source files, one public top-level type, and one `main` candidate (exception E5). |
| D33 | The Python API picks `java` and `javac` from an explicit JDK-home option, else a nonempty `JAVA_HOME`, else `PATH`. When `JAVA_HOME` is nonempty, the Python API does not fall back to `PATH`. It applies the same validation as the v5.0.1 CLI JDK preflight. A missing, invalid, or mismatched JDK raises a documented exception when a `Session` is created or a one-call function starts, before any job runs. Analysis workers (D39) load their JVM from the same JDK home and never from another JDK. When `java` comes from `PATH`, the JDK home is the one the resolved `java` belongs to, as the specification defines. Validation also checks that an analysis worker can load the JDK's JVM library, for example that its architecture matches Python's, and raises the same documented exception if it cannot. |
| D34 | Source-derived output may come from any evidence pytracer legitimately has: the submitted source text, class files from the job's own `javac` run, class files on the class path, and what the guest reports over JDWP. No requirement obliges pytracer to type-check Java in Python. |
| D35 | Source analysis has two tiers. The required tier (file naming, package placement, entry-point rules) succeeds on every file the selected `javac` accepts, on JDK 21 and 25. The label tier (lambda text, generic and lambda labels, declared types) is best effort, computed with JavaParser in analysis workers (D39) and with class-file evidence (D34): when it cannot analyze a construct, the job uses the fallback the contract documents for unresolved cases. It never changes a job's status, exit code, or snapshots. |
| D36 | pytracer launches guest `java` with the options researchers observe on v5.0.1's guest command line on JDK 21 and 25, including when preview features are enabled. v5.0.1 compiles in-process and runs `javac` only as a CLI preflight version probe, never to compile, so pytracer's `javac` options reproduce the observable effects of v5.0.1's compilation: the options the contract documents, the class-file properties researchers observe in v5.0.1's compiled output (debug attributes, parameter metadata, class-file and preview versions), and its diagnostics. The specification restates each option with its basis. If reproducing an effect would need an undocumented option, it goes to the maintainer as an exception candidate (D37). |
| D37 | The only external JDK tools are `java` and `javac`. pytracer does not run `javap`, `jar`, `jimage`, or other JDK tools, and does not use undocumented `javac` options such as `-XD`. It reads class files and JARs itself. Analysis workers load the selected JDK's JVM through JPype (D39); that is not a tool invocation. |
| D38 | The Python API compiles only the sources a job names, unless the job's options name source roots. The CLI applies the v5.0.1 rules for finding neighboring sources and passes the resulting roots explicitly. |
| D39 | Label-tier analysis uses JavaParser and JavaSymbolSolver 3.28.2, the version v5.0.1 lists, with their dependencies at the resolved versions v5.0.1's dependency list gives. Those versions, such as Guava 33.8.0-jre and Javassist 3.33.0-GA, differ from the ones JavaParser's own POM declares, and the specification restates the full list. The jars ship in the wheel and sdist with their Maven coordinates and SHA-256 digests. pytracer elects Apache-2.0 for the multi-licensed jars, JavaParser and JavaSymbolSolver (LGPL-3.0 or Apache-2.0) and Javassist (MPL-1.1, LGPL-2.1, or Apache-2.0), and the distribution's license expression is `MIT AND Apache-2.0`. A session starts analysis workers when first needed, within its concurrency limit (D22). Each worker is a separate Python process hosting one JVM through JPype, started from the session's JDK (D33) with an explicit heap limit and only the bundled jars on its class path. Workers start without `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS`, `JDK_JAVA_OPTIONS`, or `CLASSPATH` in their environment, and worker stderr never reaches job output. Workers analyze only sources `javac` compiled, read class-path JARs as data, never run guest or class-path code, and do not receive a terminal interrupt directly. A worker is replaced after a job budget, a crash, or a timeout. A worker failure makes that job's labels fall back (D35, E6); it never fails the job. Moving to another version of JavaParser or of any bundled dependency takes an explicit decision and a new label observation corpus. |

## Clean room process

Two roles, kept apart:

- **Researchers**, including everyone who took part in planning, read the
  original's public documentation, the official Java specifications, and the
  maintainer's research notes. They may run the v5.0.1 executable as a black
  box. They write the behavioral specification and its test cases. They do
  not write pytracer code.
- **Implementers** work in fresh contexts. They receive this document, the
  approved specification, its test cases, and the official Java
  specifications. They do not receive the original's source code, decompiled
  code, or executable, the research notes, the planning conversations, or any
  module layout or event-handling approach proposed during research. They do
  not visit the original's repository, issues, pull requests, release pages,
  or published artifacts (jars, Javadoc, source bundles). The specification
  is their only description of the original.
- Implementers also do not read the source code, tests, or fixtures of
  `javac`, JavaParser, JavaSymbolSolver, JPype, or any third-party Java
  grammar. They may call the released JavaParser jars and JPype wheels as
  black boxes and read their Javadoc and user documentation. How the
  original configures or calls JavaParser is internal design and stays out
  of the specification; pytracer's configuration comes from the
  specification and black-box observation. Implementers write required-tier
  lexing from JLS chapters 3 and 19 (Java SE 21 and 25 editions) and
  class-file reading from JVMS chapter 4. Research reports about JavaParser
  and JPype stay on the research side.

Nobody on either side reads or translates the original's implementation.

Every requirement and expected result in the specification states its basis:

- `contract`: externally observable v5.0.1 behavior stated in a file on the
  [contract file list](#compatibility-target), cited by path and section.
  Observable behavior means CLI syntax, defaults, limits, inputs, output
  fields and text, diagnostics, exit statuses, and documented ordering. A
  sentence that describes the original's internal classes, threads, debugger
  requests, or other mechanisms is never a basis, even in a listed file.
- `spec`: an official Java, JDWP, JVM, or Python specification or reference.
- `observed`: researcher observation of the pinned v5.0.1 executable.
- `exception`: an approved compatibility exception (D5).

The specification restates every contract rule it relies on. Where this plan
says "follows the v5.0.1 contract", implementers meet that through the
restated rules, not by reading the contract.

**Contract conflicts.** When a contract statement and an observation of the
pinned executable disagree, or two contract files disagree, the specification
records both. Observed behavior wins for output, diagnostics, and exit
statuses. Each conflict is tagged `contract-conflict` in the inventory and
goes to the maintainer before milestone 2 ends.

**Leakage audit.** Before handoff, someone who did not write the
specification audits it, its test cases, and this plan. They remove code from
the research notes, internal mechanisms of the original, and internal designs
proposed by researchers. Behavior the contract requires stays, even when the
original reached it through a repair. Only the mechanism is removed. Tests of
failure modes are written from observable behavior.

**Gap requests.** An implementer who needs behavior the specification leaves
open, or who finds the specification conflicting with a test case or an
official specification, files a gap request. The request names the
requirement and the input case, and proposes no design. A researcher answers
only by amending the specification with a stated basis. The amendment passes
the leakage audit and is released as a new specification version.

## Compatibility target

- Record the SHA-256 digest of the v5.0.1 release executable.
- **Contract file list.** Archive these v5.0.1 files with their SHA-256
  digests in the research repository, outside this one: `README.md`,
  `docs/index.md`, `docs/BOUNDED_TRACING.md`, `docs/RUNNER_CONTRACT.md`, and
  everything under `docs/reference/`, `docs/guides/`, `docs/tutorials/`, and
  `docs/explanation/`. Contributor and agent material is research input only
  and is never a basis: `docs/contributing/`, `docs/reviews/`,
  `docs/releases/`, `HACKING.md`, `AGENTS.md`, `CLAUDE.md`, the root
  `GLOSSARY.md`, and `.agents/`.
- **Inventory.** List every CLI subcommand, option, default, output field,
  error, exit status, and documented ordering, plus documented host-side and
  guest-environment behavior (compilation without annotation processing,
  class-path handling, environment inheritance, stderr banner handling). Mark
  each item `planned`, `demonstrated`, `exception`, `out of scope (D3)`, or
  `contract-conflict`. Out of scope covers the Java API and its migration and
  recipe guides, the Maven, shell, PowerShell, and cmd launchers and
  `CODE_TRACER_JAR_DIR`, offline Javadoc, and JVM properties given before
  `-jar`. The specification decides how CLI color control maps onto pytracer,
  for example through environment variables such as `NO_COLOR`. A statement
  in an out-of-scope file is still a basis when it describes CLI or
  trace-output behavior.
- **Observation environment.** Record the JDK vendor and full version of
  every observation. CI pins the same builds. Moving a pinned build means
  re-running the affected observations.

### Semantic comparison

JSON outputs are compared by meaning:

- Whitespace and object key order are ignored.
- Opaque identifiers may differ between implementations, but their
  relationships must match across the whole trace: aliasing, object identity
  across snapshots, and invocation lifetimes.
- Values, types, array order, snapshot order, null versus a missing field,
  required diagnostics, and exit statuses must match.
- Text inside a JSON string value is significant unless the contract allows it
  to vary.
- Where the contract fixes exact formatting or text, compare exactly.

The comparison tool must be tested against deliberately corrupted traces and
must fail on them. A normalization rule may not hide a real difference.

### Compatibility exceptions

An exception names the original behavior, the replacement behavior, and the
affected consumers, and needs the maintainer's approval. Tests record each
approved difference explicitly.

The maintainer has approved these exceptions:

| ID | Original (v5.0.1) | pytracer |
|---|---|---|
| E1 | Windows guests use the shared-memory transport. | Loopback TCP with pytracer listening (D28). Shared memory has no published wire protocol, so pure-Python JDWP cannot use it. |
| E2 | `--version` prints a five-line report: the original's version and commit, then the host OS and the JVM the tool runs on. | The first line names pytracer and its version, with commit fields as the specification defines. The lines about the host OS are unchanged. The lines about the running JVM describe the selected JDK from the preflight probes already run, so no extra process starts. |
| E3 | `show-licenses` prints notices for the original's bundled Java libraries. | Prints pytracer's MIT license, cs1302-tracer v5.0.1's copyright and permission notice (D27), JPype's license and notice, and the licenses of the bundled Java libraries under the elections D39 records. |
| E4 | Help and usage text name `code-tracer`. | They name `pytracer`. |
| E5 | A file that `javac`'s parser accepts but the original's own source analysis rejects fails with a `Source analysis rejects …` outcome. This covers javac-valid programs (a local enum) and javac-invalid ones (a top-level `private class`, which `javac` rejects in a later compilation step). | That outcome does not exist. Javac-valid programs are accepted. Javac-invalid ones fail with `javac`'s diagnostics as an ordinary compilation failure. v5.0.1 program requirements are unchanged (D32). A JavaParser rejection or partial parse only makes labels fall back. |
| E6 | Source-derived labels fall back when the original's symbol solver fails, including in cases the contract does not list. | Every fallback the contract documents is reproduced. Either the documented resolved label or the documented fallback is accepted in four situations: cases the specification lists, the B2 constructs, any job whose JDK is not a tested feature release (D13), and any source whose analysis worker fails, times out, or cannot start (D39). This applies only to heap `type`, variable `type`, and whether lambda text is present. The Python result reports each degradation (see [Results](#results)), and the CLI adds a degradation note on stderr. JSON output is unchanged. |
| E7 | `batch-trace` reuses a guest JVM per worker and replaces it after `--max-jobs-per-worker` completed jobs and in other documented cases. JDK-global state and identity hash codes carry over between jobs, and a healthy reused guest reports no `guestExitCode`. Single-stack batch jobs follow the reusable harness's outcome rules: `System.exit(0)` and lingering threads produce `guest_exit`, and lingering threads are interrupted and joined after the entry method returns. | Every batch job runs in a fresh guest JVM (D18) and follows the outcome rules of a dedicated guest, as `trace` does. `--max-jobs-per-worker` is parsed and validated but has no effect. |
| E8 | The JDK preflight accepts any stable JDK 21 or later whose `java` and `javac` versions match. | A JDK that also fails D33's analysis-worker check, for example because its architecture does not match Python's, is a JDK preflight failure. |

## Python API requirements

These describe what callers see. Exact type names, field names, and exception
classes are left to the specification (see [Open items](#open-items)).

```python
import pytracer

result = pytracer.trace_file("Main.java", stdin="5\n", args=["demo"])

job = pytracer.Job.from_text(source_text, stdin="")
with pytracer.Session(options) as session:
    results = session.trace_all([job, pytracer.Job.from_file("Other.java")])
```

### Jobs

- `Job.from_text(source, ...)`, `Job.from_file(path, ...)`, and
  `Job.from_files(paths, main_class=None, ...)` take standard input and
  program arguments as fields, plus an optional typed options value (D14).
- `trace(source_text, ...)` and `trace_file(path, ...)` build a `Job` and run
  it in an implicit one-job session, with the same limits, analysis-worker,
  and cleanup rules as an explicit session.
- How source text from `from_text` or `from_file` is named and compiled
  (single files, source bundles, package declarations) and how the entry
  point is chosen (including nested entry classes and `main_class`) follow
  the v5.0.1 source rules, restated in the specification. Where `main_class`
  has no v5.0.1 counterpart, the specification defines it.
- Neighboring sources on disk are included only when the job's options name
  source roots (D38).

### Sessions

- `Session(options)` is a context manager with an idempotent `close()`.
  Garbage-collecting an open session emits a `ResourceWarning`.
- `session.trace(job)` is thread-safe and blocks until the job finishes.
- `session.trace_all(jobs)` blocks and returns results in input order (D24).
- At most the concurrency limit (D22) of child JVMs exist at once. Further
  work waits.
- Each job's settings, limits included, are fully determined before any JVM
  starts. The specification defines how session and job options combine.
  Setting a session-only option on a `Job` is misuse and raises.
- `close()`, leaving the `with` block, or a KeyboardInterrupt in the main
  thread kills every guest JVM, `javac` process, and analysis worker the
  session owns, including guests started early, before returning or
  propagating. In-flight calls in other threads return `cancelled` (D21).
  A main-thread KeyboardInterrupt closes the session. Calling `trace` or
  `trace_all` after close raises.
- If the session closes while `trace_all` runs in another thread,
  `trace_all` still returns one result per input job, in input order. Jobs
  that already finished keep their outcomes. Running jobs get `cancelled`
  with any valid partial observations. Queued jobs get `cancelled` with no
  observations.
- KeyboardInterrupt reaches a main thread blocked in `trace`, `trace_all`, or
  `close()` on every supported Python and OS. Python 3.13 on Windows needs
  care here, because signals cannot interrupt lock acquisition there.
  Interruptible lock acquisition arrived in 3.14
  ([threading](https://docs.python.org/3.14/library/threading.html#threading.Lock.acquire)).
- A terminal Ctrl+C produces pytracer's defined outcome. Guest JVMs,
  `javac`, and analysis workers do not receive the terminal's interrupt
  directly, so they cannot exit on their own ahead of pytracer's
  cancellation.

### Breakpoint discovery

- A public function (name left to the specification) takes a `Job`, compiles
  its sources, and returns typed breakpoint locations without starting a
  guest (D31). It follows the v5.0.1 `list-breakpoints` contract.
- Line information comes from the line tables in the class files of the
  job's own compilation, because no guest runs.
- The function returns clean, typed locations. Quirks of the v5.0.1 listing
  output (for example its line splitting and file-name fallback) belong to
  the CLI's presentation, and the specification assigns each one to a layer.

### Source analysis

- **Two tiers** (D35). Required analysis runs before `javac` and must work on
  any file the selected `javac` accepts, including syntax the parser
  dependency does not know yet. Label analysis may give up, but only into a
  documented fallback (E6).
- **Class files.** pytracer reads class files itself, following JVMS
  chapter 4 (D34, D37): line tables, local variable and local variable type
  tables, generic signatures, bootstrap methods, inner-class and enclosing-
  method attributes, and source-file names. That covers both the job's
  compiled classes and class-path JARs, including the version-specific
  entries of multi-release JARs.
- **What only source can give.** Source files alone give lambda body text,
  the source's own names,
  explicit type arguments (erased in class files), and `final` on local
  variables (absent from local variable tables).
- **Unicode escapes.** Both tiers translate escapes as JLS §3.3 requires,
  including inside keywords and comments, and report raw-source coordinates.
  The required tier does so from milestone 3. The milestone 2 corpus settles
  whether lambda text shows an escape as written or translated.
- **JDK 25 syntax.** Module import declarations and flexible constructor
  bodies (statements before `super(...)` or `this(...)`) work in the
  required tier now, and label analysis parses them. The remaining label
  gaps are backlog item B2. Until it lands, two kinds of label use the
  documented fallback instead of guessing: labels inside a flexible
  constructor prologue, and labels for names visible only through a module
  that an imported module requires transitively.
- **A clean parse is not validity.** Any parser pytracer uses may accept input
  `javac` rejects, for example a statement at the top level of a file
  (`System.out.println(1);`). Only `javac` decides whether a program is valid
  (D32). pytracer never treats a parse without errors as acceptance, never
  reports a syntax or compilation error that `javac` did not report, and runs
  label analysis only on sources `javac` compiled. Program-requirement
  failures under D32 are the only source failures pytracer adds. The
  specification and the contributor documentation both state this rule.
- **Coordinates.** For every output field that carries a line, column, or
  offset, the specification states whether it counts raw or translated text
  and in which unit.
- **Bounded.** Required-tier analysis runs in the pytracer process and is
  bounded by limits on nesting depth and input size. Label analysis runs in
  analysis workers (D39), bounded by a time limit, the worker heap limit,
  and input size. A worker that exceeds a limit is killed and replaced, and
  that job's labels fall back. Tests with pathological inputs, such as deep
  nesting, maximum-size files, and large class-path JARs, show that both
  tiers stop within their bounds with the specified outcome. Host-wide limits
  on the guest stay the runner's responsibility, as in v5.0.1
  (`docs/RUNNER_CONTRACT.md`).
- **Diagnostics.** Compilation failures report `javac`'s diagnostics with
  the contract's file paths in place of pytracer's temporary paths.

### Results

- A result says whether pytracer captured a trace and, separately, how the
  Java program ended. "The trace is complete" and "the program succeeded" are
  different facts.
- Outcomes cover at least: completed, compilation failed (with diagnostics),
  guest exception, limit reached, tracing failure detected, and cancelled.
  Partial observations are included when they are valid.
- The model distinguishes unavailable data, Java `null`, and incomplete traces.
- A result reports label degradation: none, unsupported construct, untested
  JDK, worker timeout, worker crash, or worker unavailable (E6). The CLI notes
  degradation on stderr. JSON output is unchanged.
- Explicit calls serialize a result to each v5.0.1 output format, following
  that format's rules.

### Errors and limits

- Misuse, such as an invalid option or a missing source file, raises a
  documented exception before any JVM starts.
- JDK problems raise as described in D33.
- Unexpected pytracer defects are never reported as guest failures.
- Every limit v5.0.1 defines has a finite default in the Python API, and so
  does the per-job JVM heap. That covers the tracing deadline, snapshot count,
  output per stream, heap objects and elements per snapshot, accounted trace
  data, submitted source size and file count, and the multithread capture
  limits. These defaults bound pytracer's own retained data, not only the
  guest JVM. Callers can change or explicitly disable each limit. The Python
  API's "no limit" value is documented and distinct from zero, and the CLI
  maps v5.0.1's way of disabling a limit onto it.

### Resource ownership

pytracer owns every temporary file, directory, socket, pipe, and child
process it creates.

- **Per-job resources** (the guest JVM, its `javac` runs, sockets, pipes, and
  the job's temporary files) are released before the job's result is
  delivered, on every path: success, failure, limit, cancellation, and
  interruption. For `trace` and `trace_file`, that is before the call
  returns, and it includes the implicit session's analysis workers.
- **Session resources** (the shared workspace, caches, analysis workers, and
  JVMs started early for queued jobs) belong to the session. Closing the
  session kills and reaps every child process first, then deletes the
  workspace.
- **Host death** (D29). If the pytracer process is killed, every child
  process it started still ends within the specified bound.

Tests on every supported OS must show no leftover child process after each of
these paths, including after the pytracer process is killed.

### Guest connection

- Each guest connects to a loopback listener that pytracer opened for it
  (D28). pytracer accepts exactly one connection per guest and closes the
  listener after the JDWP handshake.
- Tests show that a second connection to the listener is refused and that no
  guest JVM listens for debugger connections.

### Compilation safety

- Every `javac` run disables annotation processing and uses an empty
  processor path on every supported JDK. JDK 21 still runs implicitly
  discovered processors by default. A test puts a processor-bearing JAR on the
  class path and shows it does not run.

## CLI requirements

- `pytracer <subcommand> [options]` and `python -m pytracer <subcommand>
  [options]` match the v5.0.1 `java -jar code-tracer.jar <subcommand>
  [options]` interface after the program name: subcommands, options,
  defaults, output, diagnostics, and exit statuses, except where an approved
  exception (E1–E8 and any later one) applies.
- The CLI is a client of the Python API. It parses arguments, applies the
  v5.0.1 default rules and JDK preflight as explicit job settings (D12, D33),
  and presents results. It contains no second tracing or discovery
  implementation. A JDK that fails D33's analysis-worker check is reported as
  a JDK preflight failure (E8).

## Facts the specification must test

Each item names its basis. The specification turns each into tests.

- `spec`: Frame IDs are valid only while the thread is suspended ([JDWP
  ThreadReference.Frames](https://docs.oracle.com/en/java/javase/25/docs/specs/jdwp/jdwp-protocol.html#JDWP_ThreadReference_Frames)).
  `contract`: distinct invocations get distinct call identities within a job,
  including repeated calls with the same arguments at the same stack depth
  (`docs/reference/output.md`, frame invocation identity).
- `spec`: Method-exit events are not generated when a method ends by a thrown
  exception
  ([MethodExitEvent](https://docs.oracle.com/en/java/javase/25/docs/api/jdk.jdi/com/sun/jdi/event/MethodExitEvent.html)).
  Exceptional unwinding and `finally` need their own tests.
- `spec`: A method can be invoked in the guest only on a thread suspended by
  an event, and by default the invocation resumes all threads ([JDWP
  ClassType.InvokeMethod](https://docs.oracle.com/en/java/javase/25/docs/specs/jdwp/jdwp-protocol.html#JDWP_ClassType_InvokeMethod)).
  `contract`: trusted inspection behaves as documented
  (`docs/explanation/inspection-policies.md`), including what happens when
  other threads reach events during an inspection call.
- `spec`: Local variable tables exist only when compiled with `-g` or
  `-g:vars`
  ([javac](https://docs.oracle.com/en/java/javase/25/docs/specs/man/javac.html)),
  and variable visibility follows the table, which can differ from Java
  lexical scope.
- `spec`: An explicit Dispose command resumes threads suspended by suspend
  commands and leaves the target VM running ([JDWP
  VirtualMachine.Dispose](https://docs.oracle.com/en/java/javase/25/docs/specs/jdwp/jdwp-protocol.html#JDWP_VirtualMachine_Dispose)).
  `contract` and `observed`: after the tracer process is killed, its guest
  can keep running (`docs/RUNNER_CONTRACT.md`, item 6). Researchers confirm
  this on JDK 21 and 25 for a guest that connected to the debugger and has
  event-suspended threads. D29 rests on this second fact.
- `contract`: input consumption is reported as the v5.0.1 trace model
  describes (`docs/explanation/trace-model.md`, input as a consumption
  cursor), including which readers are tracked logically and which only at
  the stream level as an upper bound.
- `spec`: Unicode escapes are translated before line terminators are
  recognized, so `\u000a` ends a `//` comment ([JLS
  §3.3](https://docs.oracle.com/javase/specs/jls/se25/html/jls-3.html#jls-3.3)).
  Researchers observed that compiled line numbers from `javac` 21 and 25 count
  only raw CR, LF, and CRLF, not escaped terminators, while the v5.0.1
  breakpoint listing splits on LF only. The specification confirms these per
  JDK. Tests cover bare CR, CRLF, and U+2028. Tests involving `\u000a` cover
  both tiers.
- Test: a file containing only `System.out.println(1);`, which `javac` 21
  and 25 reject, fails with `javac`'s diagnostics, and no label analysis runs
  on it. Whether a program-requirement diagnostic also appears follows the
  open item on diagnostic precedence.
- Test (E5): a program with a local enum, which `javac` accepts and
  JavaParser 3.28.2 rejects, traces normally, and its labels use the
  documented fallback.
- Test (D33, D39): a label that needs a JDK 24+ type, such as
  `java.lang.classfile.ClassFile`, resolves when the session's JDK is 25.
- Test (D39): label results are the same whether jobs run one at a time or
  concurrently in one session, at the limits CI uses.
- Test (D39): hostile values of `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS`,
  `JDK_JAVA_OPTIONS`, and `CLASSPATH` leave labels and job output unchanged,
  and no analysis worker listens on a port.
- Test (D33): a JDK whose JVM an analysis worker cannot load raises the
  documented JDK exception before any job runs.
- Test (D22): with a concurrency limit of 1, a batch of jobs that need labels
  completes in input order.
- `spec`: label analysis of source with Unicode escapes (an escaped
  keyword, `\u000a` inside a `//` comment, an escaped identifier) follows
  JLS §3.3 and reports raw-source coordinates.
- Synthetic lambda method names differ between `javac` 21 and 25 for the
  same source (observed with nested lambdas on one line). Observations are
  recorded per JDK feature release and compared only against the same
  release.

## Platforms and tooling

- Python: `requires-python = ">=3.13"`. Python versions after 3.15 are
  unverified until added to CI.
- CI:
  - Python-level tests on 3.13, 3.14, and 3.15.
  - JVM integration and process-lifecycle tests on Python 3.13, 3.14, and
    3.15, on macOS, Linux, and Windows, with the pinned JDK 21 and 25 builds.
  - Build the sdist and wheel, install each into a fresh environment, and run
    the README's CLI and Python examples on every supported platform (D13).
    Check the bundled jars against their recorded digests and check that
    every license and notice file is included, the v5.0.1 notice (D27) among
    them.
- The project uses `uv`, with `pyproject.toml` and a committed `uv.lock`. Run
  Ruff (`ruff check`, `ruff format --check`), ty, and the test suite through
  `uv`.
- The README shows one working CLI example and one working Python example,
  each with a visible success condition, and lists the remaining compatibility
  gaps.

## Not in scope

- JDI bridge, Java helper agent, pytracer-authored Java code, native
  extension other than JPype (D1)
- A JVM inside the pytracer process (D1, D39)
- A long-lived guest JVM shared by several jobs (D18, E7)
- Live debugger-style control (pause, step, resume across calls) (D6)
- asyncio or streaming interfaces (D10)
- A plugin system, a JDI-like general API, or complete JDWP command coverage.
  pytracer implements the commands its requirements need.
- A Java API. The Python API replaces it.
- A Java parser or symbol solver written in Python beyond the required
  tier. pytracer analyzes only what its outputs need (D34, D35, D39).

## Milestones

Each milestone ends with its acceptance tests passing and its list of
unsupported behavior updated in the README.

1. **Freeze the contract.** The executable digest is recorded, contract
   files are archived with digests in the research repository, the
   observation JDK builds are recorded, and the inventory is complete. Contract
   conflicts found so far go to the maintainer.
2. **Clean room handoff.** The handoff includes the specification,
   independently written examples, and expected results, each with a stated
   basis. The leakage audit has passed. Researchers investigate the hardest
   requirements (invocation identity, logical input, snapshot-associated
   output, trusted inspection, source analysis) early enough to shape the
   specification. Exit criteria for source analysis:
   - a table of every v5.0.1 output that depends on source analysis, saying
     which evidence (source, class files, JDWP) suffices for each, with a
     rough size estimate per row;
   - an observation corpus for lambda and method-reference text (block and
     expression bodies, comments, indentation, explicit, `var`, and annotated
     parameters, wildcards, method-reference shapes, Unicode escapes, CRLF
     line endings) that settles whether bodies are verbatim or re-printed,
     and whether escapes and line endings appear as written;
   - a black-box check that JavaParser 3.28.2 in an analysis worker on the
     selected JDK resolves the JDK and class-path types the label outputs
     need, on JDK 21 and 25;
   - an option table for guest `java`, from observation, and for `javac`,
     inferred from documented options, compiled-class evidence, and
     diagnostics, on JDK 21 and 25, with a basis for every row (D36);
   - a go/no-go on generic method variable labels (milestone 7c).
3. **Transport and lifecycle.** Compile a small guest with annotation
   processing disabled, launch it suspended, connect it per D28, negotiate
   identifier sizes, handle events arriving between replies, read a known
   value, resume, and exit cleanly through `pytracer.trace`. JDK selection
   follows D33. The milestone adds required-tier source analysis for single
   files (file naming, package placement, entry-point rules), with Unicode
   escapes translated as JLS §3.3 requires, and compilation diagnostics with
   contract paths. A differential test runs a shared corpus through pytracer
   and `javac` 21 and 25. pytracer rejects a file only when `javac` rejects it
   or a restated v5.0.1 program requirement (D32) does, and each
   requirement-based rejection matches the specification. The corpus includes
   files that `javac` accepts and each program requirement rejects, files with
   Unicode escapes outside literals, JDK 25 module imports, and flexible
   constructor bodies (required tier only; labels per B2). The test also
   checks that required analysis agrees with the compiled classes'
   inner-class and enclosing-method attributes. Tests cover fragmented
   packets, disconnects, blocked reads, output flooding, deadlines,
   interruption, and a refused second connection, with no leftover processes
   on any OS after ordinary teardown. Protocol decoding is tested separately
   from live JVMs.
4. **Execution and identity.** Tests cover loops, repeated locations, overloads,
   recursion, constructors, scope changes, missing debug metadata, exceptions,
   and `finally`. Invocation identity is stable and distinct across repeated
   calls.
5. **Heap, output formats, and CLI front end.** Tests cover shared references,
   cycles, inherited and hidden fields, strings, arrays, nulls, primitive
   boundaries, and bounded traversal. Saved snapshots stay unchanged after the
   guest resumes. The typed result model and both v5.0.1 output formats are
   checked against the same approved observations. The milestone adds source
   bundles, breakpoint discovery (D31) from class-file line tables, and
   breakpoint selection. Labels that come in milestone 7 are listed as
   unsupported. The milestone adds the `pytracer` and `python -m pytracer`
   commands with root help and version (E2–E4), `trace` and `list-breakpoints`
   with their v5.0.1 options and defaults translated into job settings, output
   on stdout, and the documented diagnostics and exit statuses. Tests show
   that each default produces the expected job settings. Options whose
   behavior comes in milestone 7 keep their v5.0.1 parsing and validation and
   are listed as unsupported.
6. **Sessions and concurrency.** Tests cover `Session`, `trace_all`, the
   concurrency limit counting every child JVM, option precedence, early
   validation, input-order results, cancellation on close (including during
   `trace_all`), and KeyboardInterrupt cleanup and propagation, including on
   Python 3.13 on Windows. The main-thread call re-raises KeyboardInterrupt,
   and calls in other threads get `cancelled`. Tests also cover a concurrency
   limit of 1 (D22), the implicit session of `trace` and `trace_file`, and a
   session closing after a main-thread KeyboardInterrupt (D21). No leftover
   processes remain on any OS under concurrent load. Host-death acceptance
   (D29) happens here: after the pytracer process is killed, every child
   process ends within the specified bound.
7. **Remaining compatibility.** Neighboring-source discovery (D38), class
   paths, logical input consumption, snapshot-associated output, trusted
   inspection, result envelopes, CLI batch jobs (E7), and multithreaded
   capture each have their own acceptance tests. Analysis workers (D39) come
   first, with tests for limits, replacement after a crash or timeout, label
   fallback and its degradation report, interruption, a hostile worker
   environment, a JDK whose JVM a worker cannot load, and host death, with no
   leftover processes on any supported platform. The milestone 6 session,
   concurrency-limit, cancellation, and KeyboardInterrupt tests run again with
   workers active, and they show that workers count toward D22, are reused
   within a session, and are killed on close. Label work is split so each part
   can be tested, and if needed excepted, on its own:
   - 7a: lambda and method-reference text, static lambda fields, and lambda
     text for local variables;
   - 7b: generic heap labels and lambda heap labels;
   - 7c: generic method variable labels (subject to the milestone 2
     go/no-go).
8. **Distribution and onboarding.** Built distributions are installed in fresh
   environments on every supported platform (D13), bundled jar digests and
   notices are checked, README examples run as written, and the full CI matrix
   is green.

## Backlog

Accepted work with no milestone yet. Each item stays listed as unsupported
in the README until it is scheduled and its tests pass.

- **B2. Labels in JDK 25 syntax.** This item covers lambda text, generic
  labels, and declared types inside flexible constructor prologues, and
  names visible only through a module that an imported module requires
  transitively. JavaParser parses both, but resolving them is unverified or
  known to fail.

B1, Unicode escapes in the required tier, moved to milestone 3 in draft 5.
Its ID is not reused.

## Risks

- **Name collision.** PyPI already has a small, old `pytracer` package
  (0.0.4, "Prints function calls of the Python program"). Installing both into
  one environment would clash on the `pytracer` import and command. This risk is
  accepted (D25, D26); the README mentions it.
- **Hard parity requirements.** Invocation identity, logical input,
  snapshot-associated output, and trusted inspection may need approved
  exceptions if they prove infeasible over pure JDWP.
- **JPype and JavaParser.** JPype is a native dependency. A platform or
  CPython version without JPype wheels cannot be supported (D13, D17), and
  wheels for a new CPython have arrived months after its release. Using the
  same JavaParser version as v5.0.1 does not make labels match. v5.0.1's
  label rules (generic composition, fallback order, method-reference
  reconstruction) still need restating and implementing, and its JavaParser
  configuration must be reconstructed by observation. Workers add native
  crash modes, memory per worker, and a second JVM per session to clean up.
  D32 and D35 keep these from failing jobs.
- **Lambda text format.** If v5.0.1 re-prints lambda bodies instead of
  copying them, exact text means reproducing a pretty-printer from
  observation. Milestone 2 settles this before formats freeze. Comparing
  bodies as Java token sequences would need an exception.
- **Source-analysis cost.** The JPype review estimates 10–26 engineer-weeks
  for the chosen design, with JavaParser in analysis workers. The estimate is
  uncalibrated, and most of its variance lies in matching label rules and in
  Windows bring-up. Earlier estimates for the rejected designs were 16–40
  engineer-weeks for label analysis written in Python and 55–83 for a general
  Java parser library.
- **Concurrency and memory.** The risk is several JVMs running at once on
  small machines, including analysis workers. D22's limit, which counts every
  child JVM, addresses this, together with explicit heap limits on every
  `javac` run and analysis worker and the Python API's finite default guest
  heap. CLI guests have no heap option by default, as in v5.0.1, so the JVM's
  default and the runner bound their memory (`docs/RUNNER_CONTRACT.md`).
  Tests confirm it.

## Open items

Researchers settle these in the specification. If an item turns out to need a
new decision or exception, it goes to the maintainer.

- Names, units, and defaults for every limit, including the guest heap and
  `javac` heap limits, how the CLI's mode-dependent defaults map onto job
  settings, and how the CLI expresses v5.0.1's absent guest heap option.
- How session and job options combine: which options are session-only, whether
  unset job options inherit, and which value wins.
- The outcome taxonomy, result field names, and exception classes.
- Names of the serialization methods, the typed options value, and the
  breakpoint-discovery function.
- The v5.0.1 source and entry-point rules for `from_text`, `from_file`, and
  `from_files`, and the meaning of `main_class`.
- The v5.0.1 guest modes and which mode's outcome rules apply to the Python
  API and to each CLI subcommand (for example, how a guest calling
  `System.exit` is reported). This may need a maintainer decision.
  `batch-trace` is settled by E7.
- The bound on child-process termination after the pytracer process is
  killed (D29).
- Whether pytracer removes temporary files that a killed pytracer process
  left behind, and how it avoids touching workspaces owned by live processes.
- What makes partial observations valid, for example complete committed
  snapshots plus output and input consumption up to the last one, tied to the
  v5.0.1 trace-payload rules for stopped jobs.
- Whether pytracer verifies that the first connection to a guest listener
  comes from the guest it launched. `docs/RUNNER_CONTRACT.md` item 5
  documents this risk for v5.0.1, and E1 extends the listener to Windows.
- The set of black-box observations and the comparator's normalization rules.
- What a session caches, if anything, and how cached data is invalidated.
- The cases where E6 accepts either the resolved label or the fallback.
  E6 is revisited only after the milestone 2 corpus.
- How v5.0.1's source-analysis time limit, and the stop it documents, map
  onto analysis-worker timeouts given D35.
- The analysis-worker heap limit, job budget, and time limit defaults. The
  time limit is set so the label corpus never times out at CI concurrency,
  or it measures CPU time.
- Whether v5.0.1 reports `final` for local variables and parameters, and the
  exact formatting of type labels (wildcards, arrays, nested generics, inner
  types).
- Compilation diagnostics: `<source>` naming, `javac`'s default error cap,
  warnings, message locale, and which diagnostic wins when a program
  requirement and a `javac` error both apply.
