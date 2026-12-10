"""Persistent multiplexed ``code-tracer.jar batch-trace`` worker pool."""

import atexit
import concurrent.futures
import contextlib
import itertools
import json
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Self

from pycodevis import errors, model
from pycodevis.tracing import _cache, _env, _provision, _runner, _sources


@dataclass(frozen=True)
class BatchTraceJob:
    """Configuration for one modern-format job sent to ``BatchTracerClient``.

    Attributes:
        source: Java source string, single ``Path``, filename-to-source
            ``Mapping[str, str]``, or non-empty ``Sequence[Path]`` (snapshotted
            to an immutable ``str`` at construction).
        id: Optional request identifier; auto-generated when empty.
        stdin: Guest standard input text.
        breakpoints: Optional breakpoint specs (``int`` or ``str``; normalized
            to canonical strings at construction).
        all_breakpoints: Capture every reached breakpoint chronologically.
        accumulate_breakpoints: Accumulate repeated hits per breakpoint line.
        class_path: Optional classpath entries forwarded per job.
        remove_main_args: Omit ``args`` parameter from ``main``.
        remove_method_this: Omit ``this`` receiver metadata from frames.
        type_style: Type label style (``"simple"`` or ``"fqn"``).
        eval_enum_hash: Eagerly evaluate lazy enum hash codes.
        timeout_secs: Per-job timeout in seconds (finite ``> 0``), or ``None``
            for unlimited execution.
        max_snapshots: Maximum captured snapshots per job.
        inspection: Tracer inspection policy (``"TRUSTED"`` or ``"FIELDS"``).
    """

    source: _sources.JavaSource
    id: str = ""
    stdin: str = ""
    breakpoints: tuple[model.BreakpointLike, ...] | None = None
    all_breakpoints: bool = True
    accumulate_breakpoints: bool = False
    class_path: tuple[str, ...] = ()
    remove_main_args: bool = True
    remove_method_this: bool = False
    type_style: Literal["simple", "fqn"] = "simple"
    eval_enum_hash: bool = True
    timeout_secs: float | None = 30.0
    max_snapshots: int = 1000
    inspection: Literal["TRUSTED", "FIELDS"] = "TRUSTED"

    def __post_init__(self) -> None:
        """Snapshot ``source`` and normalize ``breakpoints`` for immutability."""
        object.__setattr__(
            self,
            "source",
            _sources.coerce_java_source(self.source),
        )
        if self.breakpoints is not None:
            object.__setattr__(
                self,
                "breakpoints",
                model.normalize_breakpoints(self.breakpoints),
            )

    def to_request_dict(self, request_id: str) -> dict[str, Any]:
        """Serialize this job into a ``code-tracer batch-trace`` JSON request.

        Args:
            request_id: Non-empty unique request identifier.

        Returns:
            JSON-serializable request dictionary.
        """
        timeout_ms = _runner.validate_timeout_secs(self.timeout_secs)
        assert isinstance(self.source, str)
        req: dict[str, Any] = {
            "id": request_id,
            "source": self.source,
            "format": "modern",
            "stdin": self.stdin,
            "allBreakpoints": self.all_breakpoints,
            "accumulateBreakpoints": self.accumulate_breakpoints,
            "removeMainArgs": self.remove_main_args,
            "removeMethodThis": self.remove_method_this,
            "typeStyle": self.type_style,
            "evalEnumHash": self.eval_enum_hash,
            "inspection": self.inspection,
        }
        if self.breakpoints is not None:
            req["breakpoints"] = [str(b) for b in self.breakpoints]
        if self.class_path:
            req["classPath"] = list(self.class_path)

        limits: dict[str, Any] = {}
        if timeout_ms is not None:
            limits["timeoutMillis"] = timeout_ms
        if self.max_snapshots > 0:
            limits["snapshots"] = self.max_snapshots
        if limits:
            req["limits"] = limits
        return req


class BatchTracerClient:
    """Manages a persistent ``code-tracer.jar batch-trace`` subprocess.

    Fails closed on every non-completed job result (including
    ``guest_exception``) by raising ``TraceError`` with ``.batch_result`` and
    ``.partial_trace`` populated.
    """

    def __init__(
        self,
        toolchain: _provision.Toolchain | None = None,
        *,
        workers: int = 1,
        max_jobs_per_worker: int = 100,
        cache: _cache.TraceCache | None = None,
        extra_jvm_args: Sequence[str] = (),
    ) -> None:
        """Initialize the batch tracer client.

        Args:
            toolchain: Optional pre-provisioned ``Toolchain``.
            workers: Number of guest worker JVMs inside ``batch-trace``.
            max_jobs_per_worker: Jobs executed per guest worker before recycle.
            cache: Optional shared ``TraceCache`` checked before submission.
            extra_jvm_args: Extra JVM flags passed before ``-jar``.

        Raises:
            ValueError: If ``workers < 1`` or ``max_jobs_per_worker < 1``.
        """
        if workers < 1:
            raise ValueError(f"workers must be >= 1; got {workers}.")
        if max_jobs_per_worker < 1:
            raise ValueError(
                f"max_jobs_per_worker must be >= 1; got {max_jobs_per_worker}."
            )
        self._toolchain = toolchain
        self._workers = workers
        self._max_jobs_per_worker = max_jobs_per_worker
        self._cache = cache
        self._extra_jvm_args = tuple(extra_jvm_args)

        self._lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._id_counter = itertools.count(1)
        self._process: subprocess.Popen[str] | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._stderr_lines: list[str] = []
        self._pending: dict[
            str,
            tuple[
                concurrent.futures.Future[dict[str, Any]],
                str | None,
                tuple[str, ...] | None,
            ],
        ] = {}
        self._closed = False
        atexit.register(self.close)

    def __enter__(self) -> Self:
        """Enter context manager.

        Returns:
            This ``BatchTracerClient`` instance.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Exit context manager and terminate the worker process tree."""
        self.close()

    def _resolved_toolchain(self) -> _provision.Toolchain:
        """Return or provision the active ``Toolchain``."""
        if self._toolchain is None:
            self._toolchain = _provision.ensure_toolchain()
        return self._toolchain

    def _ensure_process(self) -> subprocess.Popen[str]:
        """Start or return the active ``batch-trace`` subprocess.

        Returns:
            Running ``subprocess.Popen`` handle for ``batch-trace``.

        Raises:
            RuntimeError: If the client has already been closed.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("BatchTracerClient is closed.")
            if self._process is not None:
                if self._process.poll() is None:
                    return self._process
                _env.terminate_process_tree(self._process)
                self._process = None

            self._stderr_lines.clear()
            tc = self._resolved_toolchain()
            java_exe = _env.jdk_executable(tc.jdk_home, "java")
            cmd = [
                str(java_exe),
                "-Djava.awt.headless=true",
                "--enable-native-access=ALL-UNNAMED",
                *self._extra_jvm_args,
                "-jar",
                str(tc.tracer_jar),
                "batch-trace",
                f"-w={self._workers}",
                f"--max-jobs-per-worker={self._max_jobs_per_worker}",
            ]
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=_env.sanitize_java_env(selected_java_home=tc.jdk_home),
                **_env.popen_process_group_kwargs(),
            )
            self._process = proc
            self._reader_thread = threading.Thread(
                target=self._read_stdout_loop,
                args=(proc,),
                daemon=True,
                name="pycodevis-batch-stdout",
            )
            self._stderr_thread = threading.Thread(
                target=self._drain_stderr_loop,
                args=(proc,),
                daemon=True,
                name="pycodevis-batch-stderr",
            )
            self._reader_thread.start()
            self._stderr_thread.start()
            return proc

    def _drain_stderr_loop(self, proc: subprocess.Popen[str]) -> None:
        """Continuously drain worker stderr so the pipe never blocks."""
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                with self._lock:
                    self._stderr_lines.append(line.rstrip("\n"))
                    if len(self._stderr_lines) > 200:
                        del self._stderr_lines[:100]
        except OSError:
            pass

    def _read_stdout_loop(self, proc: subprocess.Popen[str]) -> None:
        """Read NDJSON responses and resolve matching pending futures."""
        if proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                req_id = msg.get("id")
                if not isinstance(req_id, str):
                    continue
                with self._lock:
                    entry = self._pending.pop(req_id, None)
                    stderr_snapshot = "\n".join(self._stderr_lines)
                if entry is None:
                    continue
                future, cache_key, requested_bps = entry
                if future.done():
                    continue
                result = msg.get("result")
                if not isinstance(result, dict):
                    future.set_exception(
                        errors.TraceError(
                            f"Batch response for {req_id!r} lacked result.",
                            stderr=stderr_snapshot,
                        )
                    )
                    continue
                if result.get("status") != "completed":
                    raw_trace = result.get("trace")
                    partial = raw_trace if isinstance(raw_trace, dict) else None
                    stop_reason = result.get("stopReason")
                    reason = f" ({stop_reason})" if stop_reason else ""
                    future.set_exception(
                        errors.TraceError(
                            f"Batch trace {result.get('status', 'failed')}"
                            f"{reason}",
                            stdout=str(result.get("stdout", "")),
                            stderr=str(
                                result.get("stderr", "") or stderr_snapshot
                            ),
                            batch_result=result,
                            partial_trace=partial,
                        )
                    )
                    continue
                trace_obj = result.get("trace")
                if not isinstance(trace_obj, dict):
                    future.set_exception(
                        errors.TraceError(
                            f"Completed batch job {req_id!r} lacked trace.",
                            stderr=stderr_snapshot,
                            batch_result=result,
                        )
                    )
                    continue
                if (
                    requested_bps
                    and isinstance(trace_obj.get("steps"), list)
                    and len(trace_obj["steps"]) == 0
                ):
                    raw_sources = trace_obj.get("sources")
                    avail = ""
                    if isinstance(raw_sources, dict) and raw_sources:
                        avail = f" (available sources: {sorted(raw_sources)})"
                    future.set_exception(
                        errors.TraceError(
                            f"No execution steps matched breakpoints "
                            f"{list(requested_bps)}{avail}.",
                            stdout=str(result.get("stdout", "")),
                            stderr=str(
                                result.get("stderr", "") or stderr_snapshot
                            ),
                            batch_result=result,
                            partial_trace=trace_obj,
                        )
                    )
                    continue
                if self._cache is not None and cache_key is not None:
                    self._cache.put(cache_key, trace_obj)
                future.set_result(trace_obj)
        except OSError:
            pass
        finally:
            self._fail_orphans(proc)

    def _fail_orphans(self, proc: subprocess.Popen[str]) -> None:
        """Fail all pending futures if ``proc`` exited unexpectedly."""
        with self._lock:
            if self._process is not proc:
                return
            stderr_snapshot = "\n".join(self._stderr_lines)
            orphans = list(self._pending.items())
            self._pending.clear()
        for req_id, (future, _cache_key, _bps) in orphans:
            if not future.done():
                future.set_exception(
                    errors.TraceError(
                        f"Batch tracer exited before answering {req_id!r}.",
                        stderr=stderr_snapshot,
                        returncode=proc.poll(),
                    )
                )

    def _recycle_process(self) -> None:
        """Terminate the active worker process so desynced frames cannot mix."""
        with self._lock:
            proc = self._process
            self._process = None
            orphans = list(self._pending.items())
            self._pending.clear()
        if proc is not None:
            _env.terminate_process_tree(proc)
        for req_id, (future, _cache_key, _bps) in orphans:
            if not future.done():
                future.set_exception(
                    errors.TraceError(
                        f"Batch worker recycled before answering {req_id!r}."
                    )
                )

    def submit(
        self,
        job: BatchTraceJob,
    ) -> concurrent.futures.Future[dict[str, Any]]:
        """Submit ``job`` asynchronously and return a future for its trace.

        Args:
            job: Batch job specification.

        Returns:
            ``Future`` resolving to the modern trace dictionary, or failing
            with ``TraceError``.

        Raises:
            ValueError: If ``job.timeout_secs`` is invalid or ``job.id``
                duplicates an in-flight request ID.
            RuntimeError: If the client has been closed.
        """
        _runner.validate_timeout_secs(job.timeout_secs)
        assert isinstance(job.source, str)
        normalized_bps = (
            tuple(str(b) for b in job.breakpoints)
            if job.breakpoints is not None
            else None
        )
        tc = self._resolved_toolchain()
        cache_key: str | None = None
        if self._cache is not None:
            cache_key = _cache.build_trace_cache_key(
                source=job.source,
                toolchain=tc,
                breakpoints=normalized_bps,
                all_breakpoints=job.all_breakpoints,
                accumulate_breakpoints=job.accumulate_breakpoints,
                class_path=job.class_path,
                stdin=job.stdin,
                stdin_file=None,
                type_style=job.type_style,
                remove_main_args=job.remove_main_args,
                remove_method_this=job.remove_method_this,
                eval_enum_hash=job.eval_enum_hash,
                max_snapshots=job.max_snapshots,
                inspection=job.inspection,
            )
            cached = self._cache.get(cache_key)
            if cached is not None:
                done: concurrent.futures.Future[dict[str, Any]] = (
                    concurrent.futures.Future()
                )
                done.set_result(cached)
                return done

        with self._lock:
            req_id = job.id or f"job-{next(self._id_counter)}"
            if req_id in self._pending:
                raise ValueError(
                    f"Duplicate in-flight BatchTraceJob id {req_id!r}."
                )
            proc = self._ensure_process()
            future: concurrent.futures.Future[dict[str, Any]] = (
                concurrent.futures.Future()
            )
            self._pending[req_id] = (future, cache_key, normalized_bps)

        payload = json.dumps(job.to_request_dict(req_id)) + "\n"
        try:
            with self._stdin_lock:
                stdin_pipe = proc.stdin
                if stdin_pipe is None:
                    with self._lock:
                        self._pending.pop(req_id, None)
                    self._recycle_process()
                    future.set_exception(
                        errors.TraceError(
                            f"Batch worker stdin closed for {req_id!r}."
                        )
                    )
                    return future
                stdin_pipe.write(payload)
                stdin_pipe.flush()
        except OSError as exc:
            with self._lock:
                self._pending.pop(req_id, None)
            self._recycle_process()
            future.set_exception(
                errors.TraceError(f"Failed writing batch job {req_id!r}: {exc}")
            )
        return future

    def execute(self, job: BatchTraceJob) -> dict[str, Any]:
        """Submit ``job`` and block until completion or watchdog expiry.

        If the Python watchdog expires, the worker process is recycled so late
        NDJSON responses cannot misroute to subsequent callers.

        Args:
            job: Batch job specification.

        Returns:
            Modern trace JSON dictionary.

        Raises:
            TraceError: If the job fails, hits ``guest_exception``, or times
                out.
        """
        future = self.submit(job)
        wait_timeout = (
            job.timeout_secs + 15.0 if job.timeout_secs is not None else None
        )
        try:
            return future.result(timeout=wait_timeout)
        except concurrent.futures.TimeoutError as exc:
            self._recycle_process()
            raise errors.TraceError(
                f"Batch trace timed out after {job.timeout_secs}s."
            ) from exc

    def close(self) -> None:
        """Close the batch client and terminate its worker process tree."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            proc = self._process
            self._process = None
            orphans = list(self._pending.items())
            self._pending.clear()

        if proc is not None:
            if proc.stdin is not None:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
            _env.terminate_process_tree(proc)

        for req_id, (future, _cache_key, _bps) in orphans:
            if not future.done():
                future.set_exception(
                    errors.TraceError(
                        f"BatchTracerClient closed before {req_id!r} completed."
                    )
                )
