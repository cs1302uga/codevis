"""Discover breakpoints and trace trusted Java programs in fresh guest JVMs."""

import concurrent.futures
import contextlib
import os
import pathlib
import shutil
import subprocess
import threading
import time
from collections.abc import Generator, Iterable
from typing import Any, Self

from codevis_tracer_java import _model, _run, _source, _workspace
from codevis_tracer_java._export import ExportError, dumps
from codevis_tracer_java._model import (
    Capture,
    Context,
    DiscoveryError,
    Job,
    Location,
    Result,
    SessionOptions,
    Step,
    TraceOptions,
)

__all__ = [
    "Capture",
    "Context",
    "DiscoveryError",
    "ExportError",
    "Job",
    "Location",
    "Result",
    "Session",
    "SessionOptions",
    "Step",
    "TraceOptions",
    "breakpoints",
    "dumps",
    "trace",
    "trace_file",
]


def _jdk(home: _model.PathLike | None) -> pathlib.Path:
    """Selects one full JDK before launching any jobs.

    Args:
        home: Explicit JDK or None for environment selection.

    Returns:
        Absolute JDK bin directory.

    Raises:
        ValueError: The selected home lacks the compiler or launcher.
    """
    if home is None:
        home = os.environ.get("JAVA_HOME") or None
    if home is None:
        java = shutil.which("java")
        if java is None:
            raise ValueError("No JDK found")
        home = pathlib.Path(java).resolve().parent.parent
        if (
            str(home) == "/usr"
            and pathlib.Path("/usr/libexec/java_home").exists()
        ):
            home = subprocess.check_output(
                ["/usr/libexec/java_home"], text=True
            ).strip()
    root = pathlib.Path(home).resolve()
    bin_dir = root / "bin"
    ext = ".exe" if os.name == "nt" else ""
    if not all(
        os.access(bin_dir / (tool + ext), os.X_OK) for tool in ("java", "javac")
    ) or not any((root / f).is_file() for f in _run._JVM_PATHS):
        raise ValueError(f"Expected a full JDK at {home}")
    return bin_dir


def _context(job: Job, opts: dict[str, Any]) -> Context:
    """Initializes measurements before compilation.

    Args:
        job: Immutable request.
        opts: Resolved settings.

    Returns:
        Facts for a job with no recording yet.
    """
    selection = "final"
    if opts["all_breakpoints"]:
        selection = "chronological"
    elif opts["breakpoints"]:
        selection = "latest" if opts["keep"] == "latest" else "accumulated"
    return Context(
        selection,
        {k: opts[k] for k in _model.LIMITS},
        {
            "snapshotsCaptured": 0,
            "snapshotsRetained": 0,
            "retainedBytes": 0,
            "droppedSnapshots": 0,
            "elapsedMillis": 0,
            "stdoutBytes": None,
            "stderrBytes": None,
        },
        job.args,
        None,
        None,
        None,
        None,
        None,
        ("", ""),
    )


def _failure(stop: _model.StopError, context: Context) -> Result:
    """Classifies a pre-guest failure without a recording.

    Args:
        stop: Controlled disposition and optional diagnostic.
        context: Initial job facts.

    Returns:
        Result with absent guest evidence.
    """
    reason = stop.args[0]
    phase = "source" if reason.startswith("source") else "compile"
    status = "stopped" if reason.endswith("_limit") else "failed"
    if reason == "source_analysis_timeout":
        status, phase = "stopped", "trace"
    if reason == "cancelled":
        status = "cancelled"
    return Result(
        status,
        reason,
        phase,
        None,
        (str(stop.args[-1]),),
        None,
        None,
        None,
        context,
    )


class Session:
    """Shares JDK selection and JVM slots across independent requests."""

    def __init__(
        self,
        options: SessionOptions | None = None,
        *,
        _cancel: threading.Event | None = None,
    ) -> None:
        """Validates the JDK and session defaults without starting a guest.

        Args:
            options: Fixed resource settings and inherited job limits.
            _cancel: Optional integration stop signal. This session observes
                it during execution and never sets it.

        Raises:
            TypeError: Invalid options type.
            ValueError: Invalid JDK installation.
        """
        if options is not None and not isinstance(options, SessionOptions):
            raise TypeError("Expected SessionOptions")
        self._settings = options or SessionOptions()
        defaults = self._settings.resolve(None)
        self._java = _jdk(defaults["jdk_home"])
        self._recovery_skips = _workspace.recover()
        self._max = defaults["max_jvms"]
        self._slots = threading.BoundedSemaphore(self._max)
        self._closed = threading.Event()
        self._stop = (
            self._closed
            if _cancel is None
            else _run.Cancellation(self._closed, _cancel)
        )
        self._condition = threading.Condition()
        self._active = 0
        self._idle_workers: list[_run.DeclarationWorker] = []
        self._worker_heap_mib = defaults["worker_heap_mib"]
        self._worker_max_requests = defaults["worker_max_requests"]

    def __enter__(self) -> Self:
        """Returns this session.

        Returns:
            Open session.
        """
        self._check()
        return self

    def __exit__(self, *args: object) -> None:
        """Cancels unfinished requests before leaving the context.

        Args:
            *args: Context manager exception details.
        """
        self.close()

    def _check(self) -> None:
        """Checks admission.

        Raises:
            RuntimeError: The session has closed.
        """
        if self._closed.is_set():
            raise RuntimeError("Session closed")

    def close(self) -> None:
        """Rejects new work and waits for all owned processes to be reaped."""
        with self._condition:
            self._closed.set()
            while self._idle_workers:
                self._idle_workers.pop().close()
            self._condition.wait_for(lambda: self._active == 0)

    @contextlib.contextmanager
    def _worker(self) -> Generator[_run.DeclarationWorker]:
        """Uses the active job's slot for one analysis request.

        Yields:
            An exclusive parser. Only a successful request can return it
            to the session, and only if the guest still has a slot.

        Raises:
            StopError: The session closed before worker acquisition.
            OSError: The worker could not start.
        """
        with self._condition:
            if self._stop.is_set():
                raise _model.StopError("cancelled")
            while self._idle_workers and not self._idle_workers[-1].is_alive():
                self._idle_workers.pop().close()
            worker = self._idle_workers.pop() if self._idle_workers else None
        if worker is None:
            worker = _run.DeclarationWorker(self._java, self._worker_heap_mib)
        try:
            yield worker
            with self._condition:
                if (
                    not self._stop.is_set()
                    and worker.completed < self._worker_max_requests
                    and self._active + len(self._idle_workers) < self._max
                ):
                    self._idle_workers.append(worker)
                    worker = None
        finally:
            if worker is not None:
                worker.close()

    def _prepare(self, job: Job) -> _source.Submission | Result:
        """Freezes source inputs and converts content errors to job results.

        Args:
            job: Request under validation.

        Returns:
            Prepared submission or an admission failure.

        Raises:
            TypeError: Input is not a job.
            OSError: Source path unavailable.
        """
        if not isinstance(job, Job):
            raise TypeError("Expected Job")
        opts = self._settings.resolve(job.options)
        try:
            return _source.prepare(job, opts)
        except UnicodeDecodeError as exc:
            return _failure(
                _model.StopError("compile_error", str(exc)), _context(job, opts)
            )
        except _model.StopError as exc:
            return _failure(exc, _context(job, opts))

    def _execute(
        self,
        submission: _source.Submission | Result,
        is_discovery: bool = False,
    ) -> Result | tuple[Location, ...]:
        """Compiles and optionally runs one validated request under one slot.

        Args:
            submission: Frozen sources or their admission failure.
            is_discovery: Stop after reading executable lines.

        Returns:
            Discovery locations or the typed result.
        """
        if isinstance(submission, Result):
            return submission
        context = _context(submission.job, submission.options)
        with self._slots:
            with self._condition:
                if self._stop.is_set():
                    return _failure(_model.StopError("cancelled"), context)
                # Each active job reserves one slot from javac through exit.
                # Reap under the lock before another compiler can start.
                if self._active + len(self._idle_workers) == self._max:
                    self._idle_workers.pop().close()
                self._active += 1
            try:
                path_error = _source.class_path_error(submission)
                if self._stop.is_set():
                    return _failure(_model.StopError("cancelled"), context)
                if path_error is not None:
                    return _failure(
                        _model.StopError(
                            "class_path_error",
                            f"Missing class path entry: {path_error['entry']}",
                        ),
                        context._replace(class_path_error=path_error),
                    )
                with _workspace.directory() as work:
                    classes_dir = _run.compile_java(
                        submission, work, self._java, self._stop
                    )
                    start_seconds = time.monotonic()
                    timeout_ms = (
                        None
                        if is_discovery
                        else submission.options["timeout_ms"]
                    )

                    def checkpoint() -> None:
                        """Stops mapping before a cancelled or late launch.

                        Raises:
                            StopError: Session closed or tracing budget spent.
                        """
                        if self._stop.is_set():
                            raise _model.StopError("cancelled")
                        if timeout_ms is None:
                            return
                        elapsed_ms = int(
                            (time.monotonic() - start_seconds) * 1000
                        )
                        if elapsed_ms >= timeout_ms:
                            context.counters["elapsedMillis"] = elapsed_ms
                            unit_count = len(submission.files)
                            unit_label = "unit" if unit_count == 1 else "units"
                            raise _model.StopError(
                                "source_analysis_timeout",
                                f"Tracing deadline reached while analyzing "
                                f"{unit_count} compilation {unit_label}.",
                            )

                    compiled = _source.program(
                        submission, classes_dir, checkpoint
                    )
                    if is_discovery:
                        return compiled.locations()
                    checkpoint()
                    quality = _run.analyze_locals(
                        submission, compiled, self._worker, checkpoint
                    )
                    checkpoint()
                    result = _run.Guest(
                        submission, compiled, self._stop, start_seconds
                    ).run(work, self._java, context)
                    diagnostics = result.diagnostics
                    if quality not in (None, "resolved"):
                        notice = (
                            f"Local declaration analysis reported {quality}. "
                            "Using compiled declaration types."
                        )
                        diagnostics += (notice,)
                    return result._replace(
                        label_quality=quality, diagnostics=diagnostics
                    )
            except _model.StopError as stop:
                return _failure(stop, context)
            finally:
                with self._condition:
                    self._active -= 1
                    self._condition.notify_all()

    def breakpoints(self, job: Job) -> tuple[Location, ...]:
        """Compiles a submission without launching its guest.

        Args:
            job: Source-only request.

        Returns:
            Distinct executable lines in path and line order.

        Raises:
            ValueError: Request includes guest-only settings.
            DiscoveryError: Source admission or compilation failed.
            RuntimeError: Session closed.
            TypeError: Invalid job type.
        """
        self._check()
        if not isinstance(job, Job):
            raise TypeError("Expected Job")
        allowed = {
            "compiler_heap_mib",
            "source_roots",
            "class_path",
            "max_source_bytes",
            "max_source_files",
        }
        if (
            job.stdin
            or job.args
            or (job.options and set(job.options.values) - allowed)
        ):
            raise ValueError("Discovery requires source-only options")
        result = self._execute(self._prepare(job), True)
        if isinstance(result, Result):
            raise DiscoveryError(result)
        return result

    def _one(self, sub: _source.Submission | Result) -> Result:
        """Executes one validated tracing job.

        Args:
            sub: Prepared job or source failure.

        Returns:
            One result with independent termination facts.
        """
        result = self._execute(sub)
        assert isinstance(result, Result)
        return result

    def trace(self, job: Job) -> Result:
        """Compiles and traces a trusted job in its own guest.

        Args:
            job: Text or file request.

        Returns:
            Observations or a job failure.

        Raises:
            RuntimeError: Session closed.
            FileNotFoundError: Requested file missing.
        """
        self._check()
        return self._one(self._prepare(job))

    def trace_all(self, jobs: Iterable[Job]) -> tuple[Result, ...]:
        """Validates the whole batch before starting any compilers.

        Args:
            jobs: Ordered independent requests.

        Returns:
            One result per job in submission order.

        Raises:
            RuntimeError: Session closed.
            FileNotFoundError: Requested file missing.
            KeyboardInterrupt: Interrupted after cancellation and cleanup.
        """
        self._check()
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=self._max
        ) as pool:
            try:
                inputs = [self._prepare(job) for job in jobs]
                return tuple(pool.map(self._one, inputs))
            except KeyboardInterrupt:
                self.close()
                raise


def breakpoints(job: Job) -> tuple[Location, ...]:
    """Discovers executable lines in a temporary session.

    Args:
        job: Source-only job.

    Returns:
        Ordered locations without guest execution.

    Raises:
        DiscoveryError: Job failure with diagnostics.
    """
    with Session() as session:
        return session.breakpoints(job)


def trace(source: str, **kwargs: Any) -> Result:
    """Traces Java text in a temporary session.

    Args:
        source: Literal Java source or marked bundle.
        **kwargs: Additional Job.from_text arguments.

    Returns:
        Result for one trusted submission.
    """
    with Session() as session:
        return session.trace(Job.from_text(source, **kwargs))


def trace_file(path: _model.PathLike, **kwargs: Any) -> Result:
    """Traces a Java file in a temporary session.

    Args:
        path: Submitted UTF-8 file.
        **kwargs: Additional Job.from_file arguments.

    Returns:
        Result for one trusted submission.
    """
    with Session() as session:
        return session.trace(Job.from_file(path, **kwargs))
