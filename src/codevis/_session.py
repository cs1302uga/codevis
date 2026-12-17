"""Coordinate ordered captures, drawing and session-owned cancellation."""

import concurrent.futures
import contextlib
import dataclasses
import inspect
import threading
from collections.abc import Generator, Sequence
from typing import Literal, TypedDict, Unpack

import codevis_renderer_memory_map as maps

from codevis import _cache, _jobs, _preview, _standalone, _visualize

# Only tracers with a global stop switch need exclusive access. Use identity
# so caller-owned adapters need neither hashing nor equality semantics.
_exclusive: set[int] = set()
_owners = threading.Lock()


def _diagnostic(failure: str) -> str:
    """Explains a refusal before starting the preview.

    Args:
        failure: Admission failure category.

    Returns:
        A diagnostic for either discovery or capture.
    """
    if failure == "jvm_limit":
        return "The Java preview requires two JVM slots"
    return "Session closed"


class _Display(TypedDict, total=False):
    """Drawing options shared with the one-call visualization functions."""

    step: int
    theme: Literal["light", "dark"]
    layout: Literal["desktop", "compact"]
    width: int | None
    allow_incomplete: bool


class Session(contextlib.AbstractContextManager["Session"]):
    """Traces and draws independent jobs under a shared reuse policy.

    Use a context manager or close after the last call. The caller owns
    supplied adapters. Tracers must allow concurrent calls within a batch.
    Each batch owns and joins its workers before returning.
    """

    def __init__(
        self,
        *,
        tracer: _jobs.Tracer | None = None,
        jvm_limit: int | None = None,
        renderer: _visualize.Renderer = maps,
        cache: _jobs.CacheMode = "off",
        cache_dir: _jobs.PathInput | None = None,
        worker_heap_mib: int = 512,
        **budgets: Unpack[_jobs._Overrides],
    ) -> None:
        """Configures tracing without launching Java or opening the cache.

        Args:
            tracer: Thread-safe job callable or None for the Java preview.
            jvm_limit: Shared capacity for the preview or internal standalone
                adapter. Caller-supplied tracers configure their own limits.
            renderer: Caller-owned drawing adapter for visualization.
            cache: Execute fresh, reuse eligible matches or refresh.
            cache_dir: Private storage location for reuse or refresh.
            worker_heap_mib: Standalone declaration worker maximum in MiB.
            **budgets: Compiler and guest heap defaults and tracing limits.
                None disables a standalone tracing limit. Explicit job
                settings always win.

        Raises:
            TypeError: Unknown budget or noncallable tracer or cancel_all.
            ValueError: Invalid tracing budget or JVM limit, or a supplied
                tracer with an explicit JVM limit.
        """
        if tracer is not None and not callable(tracer):
            raise TypeError("Expected a callable tracer")
        _jobs._validate_overrides(budgets)
        if type(worker_heap_mib) is not int or not 0 < worker_heap_mib < 2**31:
            raise ValueError(
                "worker_heap_mib must be a positive 32-bit integer"
            )
        self._closed = threading.Event()
        self._standalone = None
        if tracer is _standalone.trace:
            self._standalone = _standalone.Adapter(
                worker_heap_mib, jvm_limit, self._closed
            )
            tracer = self._standalone
        elif worker_heap_mib != 512:
            raise ValueError("worker_heap_mib requires the standalone adapter")
        self._budgets = budgets
        self._tracer = tracer
        if (
            self._standalone is None
            and tracer is not None
            and jvm_limit is not None
        ):
            raise ValueError("Configure jvm_limit on the supplied tracer")
        self._budget = _preview.Budget(jvm_limit) if tracer is None else None
        self._cache = cache
        self._directory = cache_dir
        self._renderer = renderer
        self._guard = threading.RLock()
        self._owns_tracer = False
        # Avoid manufacturing a cancellation hook via a dynamic __getattr__.
        self._cancel_all = (
            getattr(tracer, "cancel_all", None)
            if inspect.getattr_static(tracer, "cancel_all", None) is not None
            else None
        )
        if self._cancel_all is not None and not callable(self._cancel_all):
            raise TypeError("Expected a callable cancel_all hook")

    def __exit__(self, *exc: object) -> None:
        """Closes the session and propagates any exception.

        Args:
            *exc: Exception information from the context manager.
        """
        self.close()

    def close(self) -> None:
        """Signals unfinished work and rejects future submissions.

        The submitting call joins its workers and returns completed stages.
        A supplied global cancel_all hook must signal promptly without
        waiting for this call to return. Caller-owned adapters stay open.
        """
        with self._guard:
            if self._closed.is_set():
                return
            self._closed.set()
            if self._standalone is not None:
                self._standalone.close()
            if self._owns_tracer and self._cancel_all is not None:
                self._cancel_all()

    def breakpoints(self, job: _jobs.Job) -> _jobs.BreakpointResult:
        """Discovers executable lines without running or caching a guest.

        Args:
            job: One program to compile.

        Returns:
            Locations or diagnostics from this session's tracer.

        Raises:
            RuntimeError: Closed session or unsafe concurrent use.
            TypeError: Invalid job or missing compile-only operation.
            ValueError: Invalid configuration or source selection.
            OSError: An input or executable is unavailable.
            KeyboardInterrupt: Discovery was interrupted.
        """
        (job,) = self._validate((job,), is_discovery=True)
        discover = (
            _preview.breakpoints
            if self._tracer is None
            else getattr(self._tracer, "breakpoints", None)
        )
        if not callable(discover):
            raise TypeError("Tracer must implement breakpoints(job)")
        try:
            with self._claim(), self._admit() as failure:
                if failure:
                    return _jobs.BreakpointResult(
                        diagnostics=(_diagnostic(failure),), failure=failure
                    )
                result = discover(job)
            if self._closed.is_set():
                return _jobs.BreakpointResult(
                    diagnostics=("Session closed",), failure="cancelled"
                )
            return result
        except KeyboardInterrupt:
            self.close()
            raise

    def trace(self, job: _jobs.Job) -> _jobs.TraceResult:
        """Traces one job with this session's settings.

        Args:
            job: A single program.

        Returns:
            A retained hit or a fresh outcome with any diagnostics.

        Raises:
            RuntimeError: The session closed or global cancellation would
                affect another call.
            TypeError: The request is not a job.
            ValueError: Configuration or source selection is invalid.
            OSError: An input or executable is unavailable.
            KeyboardInterrupt: Tracing was interrupted.
        """
        return self.trace_all((job,))[0]

    def trace_all(
        self, jobs: Sequence[_jobs.Job]
    ) -> tuple[_jobs.TraceResult, ...]:
        """Selects all hits before executing every miss independently.

        The preview runs serially. Supplied tracers can run concurrently.
        Only the last eligible fresh result per key in input order is
        published. Expected guest and capture failures stay in their slots.

        Args:
            jobs: Independent requests. Repeated jobs are permitted.

        Returns:
            One result per input position, in the original order.

        Raises:
            RuntimeError: The session closed or global cancellation would
                affect another call.
            TypeError: An input is not a job.
            ValueError: Configuration or source selection is invalid.
            OSError: An input or executable is unavailable.
            KeyboardInterrupt: The session closed after interruption.
        """
        try:
            return _cache.finalize(self._capture(self._validate(jobs)))
        except KeyboardInterrupt:
            self.close()
            raise

    def visualize(
        self, job: _jobs.Job, **options: Unpack[_Display]
    ) -> _visualize.VisualizationResult:
        """Captures and draws one job under this session's reuse policy.

        Args:
            job: One trusted program.
            **options: Step, theme, layout, width and incomplete-run permission
                as accepted by visualize_all.

        Returns:
            Both stage outcomes, retaining any completed trace.

        Raises:
            RuntimeError: Closed session or unsafe concurrent use.
            TypeError: Invalid job or option type.
            ValueError: Invalid settings or source selection.
            IndexError: Invalid step number.
            OSError: An input or executable is unavailable.
            KeyboardInterrupt: The session closed after interruption.
        """
        return self.visualize_all((job,), **options)[0]

    def visualize_all(
        self,
        jobs: Sequence[_jobs.Job],
        *,
        step: int = 1,
        theme: Literal["light", "dark"] = "light",
        layout: Literal["desktop", "compact"] = "desktop",
        width: int | None = None,
        allow_incomplete: bool = False,
    ) -> tuple[_visualize.VisualizationResult, ...]:
        """Captures independent jobs and draws their traces in input order.

        Args:
            jobs: Independent requests, including any repeated positions.
            step: One-based snapshot number.
            theme: Light or dark palette.
            layout: Desktop or compact display.
            width: Available desktop width in CSS pixels.
            allow_incomplete: Permit marked images of incomplete runs.

        Returns:
            One outcome per position. Close preserves completed stages and
            publishes eligible captures even if drawing was cancelled.

        Raises:
            RuntimeError: Closed session or unsafe concurrent use.
            TypeError: Invalid jobs or option types.
            ValueError: Invalid settings or source selection.
            IndexError: Invalid step number.
            OSError: An input or executable is unavailable.
            KeyboardInterrupt: Pending writes discarded and session closed.
        """
        try:
            batch = self._validate(jobs)
            maps.validate_options(step, theme, layout, width, allow_incomplete)
            options = _Display(
                step=step,
                theme=theme,
                layout=layout,
                width=width,
                allow_incomplete=allow_incomplete,
            )
            if not self._renderer.supports("java"):
                refusal = _visualize.VisualizationResult(
                    None, _visualize._unsupported("java")
                )
                return (refusal,) * len(batch)
            requests = self._capture(batch)
            drawings = []
            with _jobs._cancellation.set(self._closed):
                for request in requests:
                    assert request.result is not None
                    drawings.append(self._draw(request.result, options))
            results = _cache.finalize(requests)
            return tuple(
                _visualize.VisualizationResult(result, drawing)
                for result, drawing in zip(results, drawings, strict=True)
            )
        except KeyboardInterrupt:
            self.close()
            raise

    def _draw(
        self, result: _jobs.TraceResult, options: _Display
    ) -> maps.RenderResult | None:
        """Preserves completed drawings and stops unfinished rendering.

        Args:
            result: Selected hit or fresh execution.
            options: Validated drawing options.

        Returns:
            A drawing, an explained skip or None without a trace.
        """
        trace = result.trace
        if trace is None:
            return None
        reason = "Drawing cancelled"
        if not self._closed.is_set() and result.failure != "cancelled":
            if trace.steps and options.get("step", 1) > len(trace.steps):
                reason = "Step outside the trace"
            else:
                drawing = _visualize.render(
                    trace, renderer=self._renderer, **options
                )
                if not self._closed.is_set():
                    return drawing
                return maps.RenderResult(
                    "failed", drawing.decision, reason=reason
                )
        decision = trace.render_decision(
            supported=self._renderer.supports(trace.language),
            allow_incomplete=options.get("allow_incomplete", False),
        )
        return maps.RenderResult("skipped", decision, reason=reason)

    def _validate(
        self, jobs: Sequence[_jobs.Job], *, is_discovery: bool = False
    ) -> tuple[_jobs.Job, ...]:
        """Validates every position before lookup or execution.

        Args:
            jobs: Caller-supplied batch.
            is_discovery: Compile only, without a guest.

        Returns:
            The batch in input order.

        Raises:
            RuntimeError: Session is closed.
            TypeError: A position is not a Job.
            ValueError: Unsupported heap settings or disabled preview limit.
        """
        if self._closed.is_set():
            raise RuntimeError("Session is closed")
        batch = tuple(jobs)
        if isinstance(jobs, (str, bytes)) or not all(
            isinstance(job, _jobs.Job) for job in batch
        ):
            raise TypeError("Expected a sequence of Job instances")
        if is_discovery and any(
            "guest_heap_mib" in vars(job.options) for job in batch
        ):
            raise ValueError("Discovery does not accept guest_heap_mib")
        if self._budgets:
            batch = tuple(
                dataclasses.replace(
                    job, options=job.options._resolve(self._budgets)
                )
                for job in batch
            )
        if self._tracer is None:
            for job in batch:
                if not is_discovery and (
                    job.options.guest_heap_mib != job.options.compiler_heap_mib
                ):
                    raise ValueError(
                        "Preview guest and compiler heaps must match"
                    )
                for name in _preview.LIMITS:
                    if getattr(job.options, name) is None:
                        raise ValueError(f"The preview requires finite {name}")
        return batch

    @contextlib.contextmanager
    def _claim(self) -> Generator[None]:
        """Reserves an adapter whose stop switch would affect other callers.

        Yields:
            Control for the duration of capture, including worker cleanup.

        Raises:
            RuntimeError: Another call already owns the global stop switch.
        """
        if self._cancel_all is None:
            yield
            return
        key = id(self._tracer)
        with self._guard, _owners:
            if key in _exclusive:
                raise RuntimeError(
                    "Cannot overlap calls with global cancellation"
                )
            _exclusive.add(key)
            self._owns_tracer = True
        try:
            yield
        finally:
            with self._guard, _owners:
                self._owns_tracer = False
                _exclusive.remove(key)

    @contextlib.contextmanager
    def _admit(self) -> Generator[str | None]:
        """Binds the caller's stop signal before JVM admission.

        Yields:
            A refusal reason or None to proceed with fresh work.
        """
        with _jobs._cancellation.set(self._closed):
            if self._closed.is_set():
                yield "cancelled"
            elif self._budget is None:
                yield None
            else:
                with self._budget.reserve() as failure:
                    yield failure

    def _execute(self, request: _cache.Request) -> _jobs.TraceResult:
        """Checks cancellation on the worker thread before and after capture.

        Args:
            request: Prepared miss.

        Returns:
            A completed result or cancellation with any valid observations.
        """
        with self._admit() as failure:
            if failure:
                return _jobs.TraceResult(None, (_diagnostic(failure),), failure)
            result = request.execute()
        if self._closed.is_set():
            return dataclasses.replace(result, failure="cancelled")
        return result

    def _capture(self, batch: tuple[_jobs.Job, ...]) -> list[_cache.Request]:
        """Selects hits and runs misses without publishing pending writes.

        Args:
            batch: Validated requests.

        Returns:
            Prepared positions with completed or cancelled results.

        Raises:
            KeyboardInterrupt: Workers were signalled before joining.
            RuntimeError: Global cancellation would affect another call.
            ValueError: Invalid configuration or source selection.
            OSError: An input or executable is unavailable.
        """
        requests = _cache.prepare(
            batch, self._tracer, self._cache, self._directory
        )
        misses = [r for r in requests if r.result is None]
        if not misses:
            return requests
        with self._claim():
            if self._tracer is None or len(misses) < 2:
                for request in misses:
                    request.result = self._execute(request)
            else:
                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=4
                ) as pool:
                    try:
                        pending = {
                            pool.submit(self._execute, request): request
                            for request in misses
                        }
                        for future in concurrent.futures.as_completed(pending):
                            pending[future].result = future.result()
                    except KeyboardInterrupt:
                        self.close()
                        raise
        return requests
