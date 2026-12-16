"""Translate one trusted Codevis job to the external preview JAR and back."""

import concurrent.futures
import contextlib
import dataclasses
import hashlib
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Generator
from typing import Any, Literal

import codevis_core as core

from codevis import _jobs

# The CLI and the result envelope use different spellings for the same limits.
LIMITS = {
    "timeout_ms": "timeoutMillis",
    "max_snapshots": "snapshots",
    "max_output_bytes": "outputBytes",
    "max_heap_objects": "heapObjects",
    "max_elements": "elements",
    "max_trace_bytes": "traceBytes",
    "max_source_bytes": "sourceBytes",
    "max_source_files": "sourceFiles",
    "max_snapshot_bytes": "snapshotBytes",
    "max_frames": "frames",
    "max_threads": "threads",
}
_PACKAGE = re.compile(r"\bpackage\s+([\w.]+)\s*;")
_BUNDLE_HEADER = re.compile(
    r"^//[ \t]*[=-]{3,}.*\.java[ \t]*[=-]{3,}", re.MULTILINE
)
_LITERAL = re.compile(
    r'//[^\n\r]*|/\*.*?\*/|""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
    re.DOTALL,
)


class Budget:
    """Reserves a launcher and one child together for each preview call."""

    def __init__(self, limit: int | None) -> None:
        """Sets the capacity shared by compilation and fresh traces.

        Args:
            limit: Maximum simultaneous JVMs or None for the CPU default.

        Raises:
            ValueError: The explicit limit is not a positive integer.
        """
        if limit is None:
            limit = min(4, os.process_cpu_count() or 1)
        if type(limit) is not int or limit < 1:
            raise ValueError("jvm_limit must be a positive integer")
        # Taking slots one at a time could leave two launchers each
        # waiting for the other to release a slot for its child.
        self._pairs = (
            threading.BoundedSemaphore(limit // 2) if limit >= 2 else None
        )

    @contextlib.contextmanager
    def reserve(self) -> Generator[str | None]:
        """Waits for a pair until the session closes.

        Yields:
            None with a reservation, or a reason to skip the launch.
        """
        if self._pairs is None:
            yield "jvm_limit"
            return
        while not _jobs.cancellation_requested():
            if self._pairs.acquire(timeout=0.05):
                try:
                    yield (
                        "cancelled" if _jobs.cancellation_requested() else None
                    )
                finally:
                    self._pairs.release()
                return
        yield "cancelled"


def neighbor_roots(files: tuple[pathlib.Path, ...]) -> tuple[pathlib.Path, ...]:
    """Infers CLI roots from matching package suffixes or source parents.

    Args:
        files: Explicit source paths in command order.

    Returns:
        Unique roots in first-seen order.

    Raises:
        OSError: An input is unreadable.
    """
    roots = {}
    for source_path in files:
        parent = source_path.resolve(strict=True).parent
        code = _LITERAL.sub(" ", source_path.read_text(encoding="utf-8"))
        package = _PACKAGE.search(code)
        if package:
            parts = package[1].split(".")
            if parent.parts[-len(parts) :] == tuple(parts):
                parent = parent.parents[len(parts) - 1]
        roots[parent] = None
    return tuple(roots)


def _source(
    job: _jobs.Job, *, is_listing: bool = False
) -> tuple[bytes, str | None]:
    """Streams text or bundles files so Python never infers source roots.

    Args:
        job: Explicit text or the files to compile together.
        is_listing: Keep a single file unwrapped for accurate line numbers.

    Returns:
        UTF-8 payload and the logical name of a single unwrapped file.

    Raises:
        OSError: A source could not be read.
        ValueError: Unsafe bundle names or ambiguous entry selection.
    """
    if job.text is not None:
        return job.text.encode(), None
    files = {}
    for path in job.files:
        text = path.read_bytes().decode("utf-8")
        code = _LITERAL.sub(" ", text)
        package = _PACKAGE.search(code)
        prefix = package[1].replace(".", "/") + "/" if package else ""
        name = prefix + path.name
        if (
            not re.fullmatch(r"[\w$]+(?:/[\w$]+)*\.java", name)
            or name in files
            or _BUNDLE_HEADER.search(text)
        ):
            raise ValueError(f"Unsupported or duplicate preview source: {path}")
        files[name] = text
    order = list(files)
    if job.main_class is not None:
        entry = job.main_class.replace(".", "/") + ".java"
        if entry not in files:
            raise ValueError("Entry class must match a named Java source")
        # The engine tries other files if the first has no main. Only offer
        # explicit selection for a conventional, unambiguous declaration.
        code = _LITERAL.sub(" ", files[entry])
        classes = re.findall(
            r"\b(?:class|record|enum|interface)\s+([\w$]+)", code
        )
        if classes != [pathlib.Path(entry).stem] or not re.search(
            r"\bpublic\s+static\s+void\s+main\s*\(\s*(?:java\.lang\.)?"
            r"String\s*(?:\[\s*\]|\.\.\.)\s*[\w$]+\s*\)",
            code,
        ):
            raise ValueError(
                "Select one class with public static void main(String[] args)"
            )
        order.remove(entry)
        order.insert(0, entry)
    if is_listing and len(order) == 1:
        # A single bundle header counts as a source line in the listing.
        return files[order[0]].encode(), order[0]
    bundle = "\n".join(f"// --- {name} ---\n{files[name]}" for name in order)
    return bundle.encode(), None


def _stream(
    observed: core.OutputStream, final: str, is_truncated: bool
) -> core.OutputStream:
    """Retains post-snapshot bytes without advancing any step's boundary.

    Args:
        observed: Output already committed at steps.
        final: Cumulative stream at termination.
        is_truncated: Whether the engine stopped at this stream's limit.

    Returns:
        The retained stream with any suffix in a separate chunk.

    Raises:
        ValueError: The envelope contradicts an earlier observation.
    """
    prefix = "".join(observed.chunks)
    if not final.startswith(prefix):
        raise ValueError("Inconsistent preview output")
    suffix = final[len(prefix) :]
    return core.OutputStream(
        observed.chunks + ((suffix,) if suffix else ()), is_truncated
    )


def _adapt(
    result: dict[str, Any], job: _jobs.Job, digest: str, notice: str
) -> _jobs.TraceResult:
    """Validates the preview envelope and distinguishes stop from guest exit.

    Args:
        result: Parsed single-run engine envelope.
        job: Request with effective roots and budgets.
        digest: SHA-256 of the engine before launching the request.
        notice: JVM startup line introduced by the heap option.

    Returns:
        A validated result including compiler diagnostics or partial state.

    Raises:
        ValueError: An envelope or its observations cannot be trusted.
        KeyError: A required field is absent.
        TypeError: A field has the wrong type.
    """
    if (
        result["schemaVersion"] != 1
        or result["format"] != "modern"
        or result["status"] not in ("stopped", "failed", "completed")
        or type(result["complete"]) is not bool
        or not isinstance(result["stdout"], str)
        or not isinstance(result["stderr"], str)
        or not isinstance(result["stopReason"], str | None)
    ):
        raise ValueError("Unsupported preview envelope")
    limits = result["limits"]
    if any(
        limits[name] != getattr(job.options, key)
        for key, name in LIMITS.items()
    ):
        raise ValueError("Engine did not honor the requested limits")
    diagnostics = result["diagnostics"]
    if not isinstance(diagnostics, list) or not all(
        isinstance(d, str) for d in diagnostics
    ):
        raise ValueError("Invalid preview diagnostics")
    if result.get("classPathError"):
        diagnostics = [*diagnostics, f"Class path: {result['classPathError']}"]
    reason = result["stopReason"]
    if not reason and (
        result["status"] != "completed" or not result["complete"]
    ):
        reason = "tracer_failure"
    if result["trace"] is None:
        return _jobs.TraceResult(
            None, tuple(diagnostics), reason or "missing_trace"
        )
    modern = json.dumps(result["trace"], allow_nan=False).encode()
    raw = core.loads(modern, format="modern")
    counts = result["counters"]
    if not isinstance(counts, dict):
        raise TypeError("Invalid preview counters")
    # After a timeout or a capture limit the counter can describe cleanup.
    code = counts.get("guestExitCode")
    outcome = core.GuestOutcome()
    stop: Literal["deadline", "limit", "tracer_failure"] | None = None
    if not reason:
        outcome = core.GuestOutcome("success", exit_code=code)
    elif reason == "guest_exception":
        outcome = core.GuestOutcome(
            "uncaught_exception", diagnostics[0] if diagnostics else None, code
        )
    elif reason == "guest_exit" and code is not None:
        outcome = core.GuestOutcome(exit_code=code)
    elif reason == "timeout":
        stop = "deadline"
    elif reason.endswith("_limit"):
        stop = "limit"
    else:
        stop = "tracer_failure"
    is_capped = reason == "output_limit"
    budget = job.options.max_output_bytes
    err = result["stderr"]
    notice = notice.rstrip("\n") + (
        "\r\n" if err.startswith(notice.rstrip("\n") + "\r\n") else "\n"
    )
    if is_capped and notice.startswith(err):
        err = ""
    else:
        err = err.removeprefix(notice)
    provenance = dict(
        raw.provenance,
        engine="preview",
        engine_sha256=digest,
        files=json.dumps([str(p.resolve()) for p in job.files]),
        source_roots=json.dumps(
            [str(pathlib.Path(p).resolve()) for p in job.options.source_roots]
        ),
        limits=json.dumps(
            dict(limits, heapMiB=job.options.heap_mib), sort_keys=True
        ),
    )
    trace = dataclasses.replace(
        raw,
        completeness="complete" if result["complete"] else "incomplete",
        guest_outcome=outcome,
        stop_reason=stop,
        provenance=provenance,
        stdout=_stream(
            raw.stdout,
            result["stdout"],
            is_capped and counts["stdoutBytes"] >= budget,
        ),
        stderr=_stream(
            raw.stderr, err, is_capped and counts["stderrBytes"] >= budget
        ),
    )
    return _jobs.TraceResult(trace, tuple(diagnostics), reason, _modern=modern)


def _engine(
    options: _jobs.TraceOptions,
) -> tuple[str, pathlib.Path, list[str], dict[str, str], str]:
    """Resolves the same JDK, search paths and heap for both operations.

    Args:
        options: Effective job settings.

    Returns:
        Launcher, engine path, root flags, child environment and JVM notice.

    Raises:
        OSError: A source root cannot be accessed.
        ValueError: The JDK, external engine or roots are misconfigured.
    """
    roots = []
    for root in options.source_roots:
        path = pathlib.Path(root).resolve(strict=True)
        if not path.is_dir() or os.pathsep in str(path):
            raise ValueError(f"Invalid source root: {path}")
        roots.append(f"--source-path={path}")
    jar = pathlib.Path(os.environ.get("CODEVIS_PREVIEW_JAR", ""))
    if not jar.is_file():
        raise ValueError("Set CODEVIS_PREVIEW_JAR to the external preview JAR")
    home = os.environ.get("JAVA_HOME")
    search = str(pathlib.Path(home) / "bin") if home else None
    java = shutil.which("java", path=search)
    if not java or not shutil.which("javac", path=search):
        raise ValueError("Configure a JDK with java and javac")
    env = os.environ.copy()
    for key in ("CLASSPATH", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS"):
        env.pop(key, None)
    env["JAVA_TOOL_OPTIONS"] = f"-Xmx{options.heap_mib}m"
    notice = f"Picked up JAVA_TOOL_OPTIONS: {env['JAVA_TOOL_OPTIONS']}\n"
    return java, jar, roots, env, notice


def _fingerprint(paths: list[pathlib.Path]) -> str:
    """Identifies installed build files by content, including their order.

    Args:
        paths: Files belonging to a trusted installation.

    Returns:
        A composite SHA-256 fingerprint.

    Raises:
        OSError: An installation file cannot be read.
    """
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def prepare(
    job: _jobs.Job, *, should_identify: bool = True
) -> tuple[_jobs.CacheIdentity | None, Callable[[], _jobs.TraceResult]]:
    """Binds lookup and execution to the same in-memory source bundle.

    Args:
        job: One validated tracing request.
        should_identify: Check the toolchain for explicit reuse or refresh.

    Returns:
        Optional build and input evidence and a single-use execution.

    Raises:
        OSError: An input or engine is unavailable.
        ValueError: The engine or source configuration is invalid.
    """
    source, _ = _source(job)
    # Reject invalid text before an earlier batch position can run.
    job.stdin.encode()
    for argument in job.args:
        argument.encode()
    engine = _engine(job.options)
    java, jar, roots, env, _ = engine
    # Discovered sources can be absent from the engine's source inventory.
    initial = jar.stat() if should_identify and not roots else None
    with jar.open("rb") as jar_stream:
        # Check identity by handle, but compare timestamps only path to path.
        if initial is not None and not os.path.samestat(
            initial, os.fstat(jar_stream.fileno())
        ):
            initial = None
        digest = hashlib.file_digest(jar_stream, "sha256").hexdigest()
    identity = None
    if initial is not None:
        try:
            launcher = pathlib.Path(java).resolve(strict=True)
            home = launcher.parent.parent
            runtime = [
                home / "release",
                launcher,
                launcher.with_name("javac" + launcher.suffix),
                home / "lib/modules",
            ]
            adapter = [
                pathlib.Path(__file__),
                *sorted(pathlib.Path(core.__file__).parent.glob("*.py")),
            ]
            builds = [jar, *runtime, *adapter]
            before = _stamps(builds)
            inputs = [
                str(jar.resolve()),
                str(launcher),
                _fingerprint(runtime),
                [str(p.resolve()) for p in job.files],
                hashlib.sha256(source).hexdigest(),
                env,
            ]
            identity = _jobs.CacheIdentity(
                digest,
                _fingerprint(adapter),
                hashlib.sha256(
                    json.dumps(inputs, sort_keys=True).encode()
                ).hexdigest(),
            )
            if before[0] != _stamp(initial) or _stamps(builds) != before:
                identity = None
        except OSError:
            identity = None

    def execute() -> _jobs.TraceResult:
        """Runs the prepared bytes and checks for changes to installed builds.

        Returns:
            The fresh result with reuse evidence only for a stable toolchain.
        """
        result = _launch(job, source, engine, digest)
        if (
            identity is not None
            and not result.failure
            and not result.diagnostics
        ):
            try:
                if _stamps(builds) == before:
                    return dataclasses.replace(result, cache_identity=identity)
            except OSError:
                pass
        return result

    return identity, execute


def _stamp(file_stat: os.stat_result) -> tuple[int, int, int, int]:
    """Identifies an installed artifact across build checks.

    Args:
        file_stat: Metadata from an open file or its path.

    Returns:
        Device, file identity and change timestamps.
    """
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_ctime_ns,
        file_stat.st_mtime_ns,
    )


def _stamps(paths: list[pathlib.Path]) -> list[tuple[int, int, int, int]]:
    """Checks installed tools for replacement during a run.

    Args:
        paths: Build artifacts, excluding submitted source bytes.

    Returns:
        Device, file identity and change timestamps in input order.

    Raises:
        OSError: An artifact is no longer available.
    """
    return [_stamp(path.stat()) for path in paths]


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Terminates the preview launcher and its guest before returning.

    Args:
        process: Launcher in its own process group on POSIX.
    """
    if process.poll() is not None:
        return
    if os.name == "nt":
        # The installed-wheel checks intentionally use a minimal PATH.
        taskkill = (
            pathlib.Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
        )
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                timeout=5,
                check=False,
            )
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    process.wait()


def _run(
    command: list[str],
    *,
    source_bytes: bytes,
    env: dict[str, str],
    timeout: float,
) -> subprocess.CompletedProcess[bytes]:
    """Waits for the external engine while observing session cancellation.

    Args:
        command: Launcher and arguments.
        source_bytes: Source bytes sent once to standard input.
        env: Effective preview environment.
        timeout: Total time budget in seconds.

    Returns:
        Completed launcher status and output.

    Raises:
        OSError: The process could not start or communicate.
        subprocess.TimeoutExpired: The launcher exceeded its budget.
        concurrent.futures.CancelledError: The session closed.
        KeyboardInterrupt: The caller interrupted the process.
    """
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        start_new_session=os.name != "nt",
    ) as process:
        deadline = time.monotonic() + timeout
        payload: bytes | None = source_bytes
        try:
            while not _jobs.cancellation_requested():
                try:
                    stdout, stderr = process.communicate(
                        payload, timeout=min(0.1, deadline - time.monotonic())
                    )
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
                    payload = None
                else:
                    return subprocess.CompletedProcess(
                        command, process.returncode, stdout, stderr
                    )
            raise concurrent.futures.CancelledError
        finally:
            _stop(process)


def _launch(
    job: _jobs.Job,
    source: bytes,
    engine: tuple[str, pathlib.Path, list[str], dict[str, str], str],
    digest: str,
) -> _jobs.TraceResult:
    """Executes a prepared request without rereading submitted files.

    Args:
        job: Execution settings, input and arguments.
        source: Exact UTF-8 bundle to submit.
        engine: Resolved launcher, JAR, roots, environment and notice.
        digest: Preview JAR SHA-256.

    Returns:
        Validated result or a diagnostic for a failed attempt.

    Raises:
        ValueError: The engine could not start.
        OSError: A process or temporary file was unavailable.
    """
    options = job.options
    java, jar, roots, env, notice = engine
    budgets = [
        f"--{key.replace('_', '-')}={getattr(options, key)}" for key in LIMITS
    ]
    with tempfile.TemporaryDirectory() as temp_dir:
        stdin = pathlib.Path(temp_dir) / "stdin"
        stdin.write_bytes(job.stdin.encode())
        command = [
            java,
            "-jar",
            str(jar.resolve()),
            "trace",
            "--result-envelope",
            "--format=modern",
            "--all-breakpoints",
            "--accumulate-breakpoints",
            "--remove-main-args",
            "--type-style=simple",
            *budgets,
            *roots,
            f"--stdin-file={stdin}",
            "--",
            *job.args,
        ]
        try:
            proc = _run(
                command,
                source_bytes=source,
                env=env,
                timeout=options.timeout_ms / 1000 + 15,
            )
        except concurrent.futures.CancelledError:
            return _jobs.TraceResult(None, ("Session closed",), "cancelled")
        except subprocess.TimeoutExpired:
            return _jobs.TraceResult(
                None, ("Preview engine timed out",), "timeout"
            )
    if not proc.stdout:
        message = proc.stderr.decode(errors="replace").removeprefix(notice)
        raise ValueError(message.strip() or "Preview engine failed to start")
    try:
        result = _adapt(json.loads(proc.stdout), job, digest, notice)
    except (ValueError, KeyError, TypeError) as exc:
        return _jobs.TraceResult(
            None, (f"Invalid preview response: {exc}",), "tracer_failure"
        )
    if proc.returncode and not result.failure and result.trace is not None:
        interrupted = dataclasses.replace(
            result.trace,
            completeness="incomplete",
            stop_reason="tracer_failure",
            guest_outcome=core.GuestOutcome(
                exit_code=result.trace.guest_outcome.exit_code
            ),
        )
        return dataclasses.replace(
            result, trace=interrupted, failure="tracer_failure"
        )
    return result


def _locations(
    listing_bytes: bytes, filename: str | None
) -> tuple[_jobs.Breakpoint, ...]:
    """Reads executable rows without deriving locations from source text.

    Args:
        listing_bytes: Preview engine JSON for every listed source line.
        filename: Logical name when the engine leaves a single file unnamed.

    Returns:
        Breakpoint locations in the order the compiler reported them.

    Raises:
        TypeError: The engine did not return an array.
        ValueError: The document or a location is malformed.
    """
    rows = json.loads(listing_bytes)
    if not isinstance(rows, list):
        raise TypeError("Expected an array of breakpoint rows")
    locations = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or type(row.get("validBreakpoint")) is not bool
        ):
            raise ValueError("Invalid breakpoint flag")
        if not row["validBreakpoint"]:
            continue
        source_file = row.get("file")
        line = row.get("lineNumber")
        if source_file is not None and (
            not isinstance(source_file, str) or not source_file.strip()
        ):
            raise ValueError("Invalid breakpoint file")
        if type(line) is not int or line < 1:
            raise ValueError("Invalid breakpoint line")
        locations.append(_jobs.Breakpoint(source_file or filename, line))
    return tuple(locations)


def breakpoints(job: _jobs.Job) -> _jobs.BreakpointResult:
    """Uses one compile-only invocation, with no tracing or fallback run.

    Args:
        job: One program and the source roots to search.

    Returns:
        Valid locations or an explicit compilation or discovery failure.

    Raises:
        OSError: An input file or executable is unavailable.
        ValueError: The preview configuration or source selection is invalid.
    """
    source, filename = _source(job, is_listing=True)
    options = job.options
    java, jar, roots, env, notice = _engine(options)
    file_count = len(job.files)
    if job.text is not None:
        file_count = max(1, len(_BUNDLE_HEADER.findall(job.text)))
    if (
        file_count > options.max_source_files
        or len(source) > options.max_source_bytes
    ):
        return _jobs.BreakpointResult(
            diagnostics=("Source exceeds the discovery budget",),
            failure="source_limit",
        )
    try:
        proc = _run(
            [
                java,
                "-jar",
                str(jar.resolve()),
                "list-breakpoints",
                "--json",
                *roots,
            ],
            source_bytes=source,
            env=env,
            timeout=options.timeout_ms / 1000,
        )
    except concurrent.futures.CancelledError:
        return _jobs.BreakpointResult(
            diagnostics=("Session closed",), failure="cancelled"
        )
    except subprocess.TimeoutExpired:
        return _jobs.BreakpointResult(
            diagnostics=("Breakpoint discovery timed out",), failure="timeout"
        )
    message = (
        proc.stderr.decode(errors="replace")
        .replace("\r\n", "\n")
        .removeprefix(notice)
        .strip()
    )
    diagnostics = (message,) if message else ()
    if proc.returncode:
        return _jobs.BreakpointResult(
            diagnostics=diagnostics or ("Breakpoint discovery failed",),
            failure="compile_error"
            if proc.returncode == 1
            else "discovery_error",
        )
    try:
        locations = _locations(proc.stdout, filename)
        if file_count > 1 and any(loc.file is None for loc in locations):
            raise ValueError("Missing file in multi-source listing")
    except (TypeError, ValueError) as exc:
        return _jobs.BreakpointResult(
            diagnostics=(*diagnostics, f"Invalid breakpoint response: {exc}"),
            failure="discovery_error",
        )
    return _jobs.BreakpointResult(locations, diagnostics)
