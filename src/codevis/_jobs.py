"""Build immutable requests and trace independent programs in input order."""

import contextvars
import dataclasses
import os
import pathlib
import threading
from collections.abc import Callable, Sequence
from typing import Literal, Protocol, TypedDict, Unpack, cast

import codevis_core as core
import codevis_tracer_java as java

type PathInput = str | os.PathLike[str]


class _Budgets(TypedDict, total=False):
    """Independent job or session overrides. None disables one budget."""

    timeout_ms: int | None
    max_snapshots: int | None
    max_output_bytes: int | None
    max_heap_objects: int | None
    max_elements: int | None
    max_trace_bytes: int | None
    max_source_bytes: int | None
    max_source_files: int | None
    max_snapshot_bytes: int | None
    max_frames: int | None
    max_threads: int | None


class _Overrides(_Budgets, total=False):
    """Job settings which inherit independently from a session."""

    compiler_heap_mib: int
    guest_heap_mib: int | Literal["jvm-default"]


def _validate_overrides(budgets: _Overrides) -> None:
    """Rejects unknown or invalid overrides before session work.

    Args:
        budgets: Explicit limits in the units used by TraceOptions.

    Raises:
        TypeError: An unknown budget was supplied.
        ValueError: A finite budget is outside the positive Java range.
    """
    if "heap_mib" in budgets:
        raise TypeError(
            "heap_mib is retired. Set guest_heap_mib and compiler_heap_mib "
            "on TraceOptions or Session, and worker_heap_mib on Session only."
        )
    for name, limit in budgets.items():
        if name == "worker_heap_mib":
            raise TypeError("Set worker_heap_mib on Session only")
        if name not in _Overrides.__annotations__:
            raise TypeError(f"Unknown tracing option: {name}")
        if name in _Budgets.__annotations__ and limit is None:
            continue
        if (
            name == "guest_heap_mib"
            and isinstance(limit, str)
            and limit == "jvm-default"
        ):
            continue
        if type(limit) is not int or not 0 < limit < 2**31:
            raise ValueError(
                f"{name} requires a positive 32-bit integer for a numeric limit"
            )


@dataclasses.dataclass(frozen=True, kw_only=True, init=False)
class TraceOptions:
    """Tracing budgets and optional neighboring source directories.

    Omitted limits inherit session settings, then the defaults below.
    None disables one limit with the standalone adapter. The external
    preview requires finite limits.

    Attributes:
        source_roots: Ordered search roots. Python infers none.
        timeout_ms: Deadline for tracing in milliseconds.
        max_snapshots: Number of committed observations.
        max_output_bytes: Bytes per stream, including JVM startup output.
        max_heap_objects: Objects per snapshot.
        max_elements: Elements inspected per snapshot.
        max_trace_bytes: Accounted trace bytes.
        max_source_bytes: UTF-8 bytes submitted to the engine.
        max_source_files: Submitted source count.
        max_snapshot_bytes: Bytes per snapshot where supported.
        max_frames: Frame budget for multithread capture only.
        max_threads: Thread budget for multithread capture only.
        compiler_heap_mib: Compiler heap maximum in MiB, default 512.
        guest_heap_mib: Guest maximum in MiB or "jvm-default" for Java
            sizing. The preview needs equal numeric heaps when tracing.
    """

    source_roots: Sequence[PathInput] = ()
    timeout_ms: int | None = 30_000
    max_snapshots: int | None = 1_000
    max_output_bytes: int | None = 1_048_576
    max_heap_objects: int | None = 10_000
    max_elements: int | None = 100_000
    max_trace_bytes: int | None = 64 * 1024 * 1024
    max_source_bytes: int | None = 4 * 1024 * 1024
    max_source_files: int | None = 256
    max_snapshot_bytes: int | None = 8 * 1024 * 1024
    max_frames: int | None = 512
    max_threads: int | None = 64
    compiler_heap_mib: int = 512
    guest_heap_mib: int | Literal["jvm-default"] = 512

    def __init__(
        self,
        *,
        source_roots: Sequence[PathInput] = (),
        **budgets: Unpack[_Overrides],
    ) -> None:
        """Copies paths and retains only explicitly supplied budget overrides.

        Args:
            source_roots: Search directories in resolution order.
            **budgets: Tracing limits and compiler or guest heap overrides.
                None disables one tracing limit. Only the guest heap accepts
                "jvm-default". Set worker_heap_mib on Session.

        Raises:
            TypeError: A single path or an unknown option was supplied.
            ValueError: A budget or heap size is invalid.
        """
        if isinstance(source_roots, (str, bytes, os.PathLike)):
            raise TypeError("Pass source_roots as a sequence of directories")
        roots = tuple(pathlib.Path(root) for root in source_roots)
        _validate_overrides(budgets)
        object.__setattr__(self, "source_roots", roots)
        # Omitted attributes read their class defaults. Instance attributes
        # preserve an explicit choice even when it equals that default.
        for name, limit in budgets.items():
            object.__setattr__(self, name, limit)

    def _resolve(self, defaults: _Overrides) -> TraceOptions:
        """Fills omitted limits without modifying the caller's overrides.

        Args:
            defaults: Validated session budgets.

        Returns:
            Effective settings for one submission.
        """
        return TraceOptions(**{**defaults, **vars(self)})


@dataclasses.dataclass(frozen=True, kw_only=True)
class Job:
    """One Java program. Files are read at execution time.

    Attributes:
        text: Literal source, mutually exclusive with files.
        files: Ordered Java source paths for a single compilation.
        main_class: Requested top-level entry class, if specified.
        stdin: Standard input text for the guest.
        args: Arguments for the guest's main method.
        options: Source roots and execution limits.
    """

    text: str | None = None
    files: tuple[pathlib.Path, ...] = ()
    main_class: str | None = None
    stdin: str = ""
    args: Sequence[str] = ()
    options: TraceOptions = TraceOptions()

    def __post_init__(self) -> None:
        """Freezes inputs and rejects ambiguous requests.

        Raises:
            ValueError: Sources or the entry class are ambiguous.
            TypeError: Input types do not match the public contract.
        """
        if (self.text is None) == (not self.files):
            raise ValueError("Supply source text or one or more files")
        if self.text is not None and not isinstance(self.text, str):
            raise TypeError("Expected source text")
        if not isinstance(self.options, TraceOptions):
            raise TypeError("Expected TraceOptions")
        if self.main_class is not None and (
            not self.files or not self.main_class
        ):
            raise ValueError("Select an entry class for named files only")
        if not isinstance(self.stdin, str) or isinstance(
            self.args, (str, bytes)
        ):
            raise TypeError("Expected stdin text and a sequence of arguments")
        args = tuple(self.args)
        if any(not isinstance(s, str) or "\0" in s for s in args):
            raise TypeError("Guest arguments must be strings without NUL")
        object.__setattr__(self, "args", args)
        object.__setattr__(self, "files", tuple(map(pathlib.Path, self.files)))

    @classmethod
    def from_text(
        cls,
        text: str,
        *,
        stdin: str = "",
        args: Sequence[str] = (),
        options: TraceOptions = TraceOptions(),
    ) -> Job:
        """Builds one request without probing for a path named by the text.

        Args:
            text: Java source.
            stdin: Guest input text.
            args: Guest arguments.
            options: Search roots and limits.

        Returns:
            An immutable, unexecuted job.
        """
        return cls(text=text, stdin=stdin, args=args, options=options)

    @classmethod
    def from_file(
        cls,
        path: PathInput,
        *,
        stdin: str = "",
        args: Sequence[str] = (),
        options: TraceOptions = TraceOptions(),
    ) -> Job:
        """Names one explicit file without discovering neighboring sources.

        Args:
            path: Java source path.
            stdin: Guest input text.
            args: Guest arguments.
            options: Search roots and limits.

        Returns:
            An immutable, unexecuted job.
        """
        return cls.from_files([path], stdin=stdin, args=args, options=options)

    @classmethod
    def from_files(
        cls,
        paths: Sequence[PathInput],
        *,
        main_class: str | None = None,
        stdin: str = "",
        args: Sequence[str] = (),
        options: TraceOptions = TraceOptions(),
    ) -> Job:
        """Groups named sources into one program.

        Args:
            paths: Nonempty sequence of Java source paths.
            main_class: Optional fully qualified entry class.
            stdin: Guest input text.
            args: Guest arguments.
            options: Search roots and limits.

        Returns:
            An immutable, unexecuted job.

        Raises:
            TypeError: The input is a single path.
            ValueError: No source files were supplied.
        """
        if isinstance(paths, (str, bytes, os.PathLike)):
            raise TypeError("Pass a sequence of paths to from_files")
        return cls(
            files=tuple(map(pathlib.Path, paths)),
            main_class=main_class,
            stdin=stdin,
            args=args,
            options=options,
        )


type CacheMode = Literal["off", "reuse", "refresh"]


@dataclasses.dataclass(frozen=True)
class CacheIdentity:
    """Identifies a tracer's effective inputs before and after execution.

    A supplied tracer can implement cache_identity(job) for lookup. Return
    the matching identity on the result only when the consumed bytes are
    known and any label fallback is deterministic. Include its notice in
    diagnostics. Omit the identity for transient worker failures.

    Attributes:
        tracer_build: Exact producer build, independent of release version.
        adapter_build: Exact build interpreting the returned observations.
        inputs: Fingerprint covering all source and dependency bytes, search
            order, runtime build, environment and tracer-specific settings.
    """

    tracer_build: str
    adapter_build: str
    inputs: str


@dataclasses.dataclass(frozen=True)
class TraceResult:
    """Outcome of one request, independent of subsequent file delivery.

    Attributes:
        trace: Validated observations, including any usable partial capture.
        diagnostics: Request messages, separate from captured guest streams.
        failure: Engine stop reason or adapter failure, absent on success.
        cached: Whether a previous execution supplied this result.
        cache_identity: Verified execution inputs for eligible reuse, if known.
    """

    trace: core.Trace | None
    diagnostics: tuple[str, ...] = ()
    failure: str | None = None
    cached: bool = False
    cache_identity: CacheIdentity | None = dataclasses.field(
        default=None, kw_only=True
    )
    _modern: bytes | None = dataclasses.field(default=None, repr=False)
    _java_facts: java.Result | None = dataclasses.field(
        default=None, repr=False, kw_only=True
    )


type Tracer = Callable[[Job], TraceResult]


def _as_job(
    source: str | Job,
    stdin: str | None,
    args: Sequence[str] | None,
    options: TraceOptions | None,
) -> Job:
    """Prepares a single job without treating a string as a filename.

    Args:
        source: Java text or an existing request.
        stdin: Guest input for text only.
        args: Guest arguments for text only.
        options: Execution settings for text only.

    Returns:
        A job ready for compilation or tracing.

    Raises:
        TypeError: A job was combined with separate inputs.
    """
    if isinstance(source, Job):
        if stdin is not None or args is not None or options is not None:
            raise TypeError("Supply execution inputs on the job only")
        job = source
    else:
        job = Job.from_text(
            source,
            stdin="" if stdin is None else stdin,
            args=() if args is None else args,
            options=TraceOptions() if options is None else options,
        )
    return job


_cancellation = contextvars.ContextVar[threading.Event | None](
    "codevis_cancellation", default=None
)


def cancellation_requested(*, timeout: float = 0) -> bool:
    """Checks for close from inside a supplied tracer or renderer.

    Args:
        timeout: Maximum seconds to wait. By default check immediately.

    Returns:
        True if the calling operation's session has closed. Outside an
        operation this returns False immediately.
    """
    event = _cancellation.get()
    return event is not None and event.wait(timeout)


def trace(
    source: str | Job,
    *,
    stdin: str | None = None,
    args: Sequence[str] | None = None,
    options: TraceOptions | None = None,
    tracer: Tracer | None = None,
    cache: CacheMode = "off",
    cache_dir: PathInput | None = None,
) -> TraceResult:
    """Traces trusted Java text or a job, executing by default.

    Args:
        source: Literal source text or one job with its own inputs.
        stdin: Guest input for text only. Defaults to empty.
        args: Guest arguments for text only. Defaults to none.
        options: Roots and limits for text only. Defaults to finite budgets.
        tracer: Caller-owned synchronous job callable. By default the
            preview adapter closes its process after execution.
        cache: Execute fresh by default, reuse a match or refresh it.
        cache_dir: Private storage location required for reuse and refresh.

    Returns:
        Diagnostics and any trace, even on guest, limit or compiler failure.

    Raises:
        TypeError: A job was combined with separate inputs or types are wrong.
        OSError: A source or configured executable is unavailable.
        ValueError: Invalid configuration or unsupported source selection.
        RuntimeError: A tracer with global cancellation is already busy.
        KeyboardInterrupt: Interrupted while tracing, after cleanup.
    """
    from codevis import _session  # noqa: PLC0415 - import cycle

    job = _as_job(source, stdin, args, options)
    with _session.Session(
        tracer=tracer, cache=cache, cache_dir=cache_dir
    ) as session:
        return session.trace(job)


def trace_file(
    path: PathInput,
    *,
    stdin: str = "",
    args: Sequence[str] = (),
    options: TraceOptions = TraceOptions(),
    tracer: Tracer | None = None,
    cache: CacheMode = "off",
    cache_dir: PathInput | None = None,
) -> TraceResult:
    """Traces a named trusted Java file with no implicit source roots.

    Args:
        path: Source path, read only by the selected tracer.
        stdin: Guest input text.
        args: Guest arguments.
        options: Search roots and execution budgets.
        tracer: Caller-owned job callable or the preview adapter.
        cache: Execute fresh by default, reuse a match or refresh it.
        cache_dir: Private storage location required for reuse and refresh.

    Returns:
        Diagnostics and any complete or partial trace.

    Raises:
        OSError: An input or executable is unavailable.
        ValueError: Invalid configuration or unsupported source selection.
        TypeError: Inputs have invalid types.
        RuntimeError: A tracer with global cancellation is already busy.
        KeyboardInterrupt: Interrupted while tracing, after cleanup.
    """
    return trace(
        Job.from_file(path, stdin=stdin, args=args, options=options),
        tracer=tracer,
        cache=cache,
        cache_dir=cache_dir,
    )


@dataclasses.dataclass(frozen=True)
class Breakpoint:
    """One executable line reported by the Java compiler.

    Attributes:
        file: Logical source path, or None for unnamed source text.
        line: One-based line number in that source.
    """

    file: str | None
    line: int


@dataclasses.dataclass(frozen=True)
class BreakpointResult:
    """A compile-only outcome with no guest or capture.

    Attributes:
        locations: Executable lines in engine order, empty on failure.
        diagnostics: Compiler or discovery messages in reporting order.
        failure: Failure category, or None on success.
    """

    locations: tuple[Breakpoint, ...] = ()
    diagnostics: tuple[str, ...] = ()
    failure: str | None = None


class BreakpointProvider(Protocol):
    """Provides a dedicated compilation operation independent of tracing."""

    def breakpoints(self, job: Job) -> BreakpointResult:
        """Compiles a program without launching a guest.

        Args:
            job: One Java program with its settings.

        Returns:
            Breakpoint locations or diagnostics.
        """
        ...


def breakpoints(
    source: str | Job,
    *,
    stdin: str | None = None,
    args: Sequence[str] | None = None,
    options: TraceOptions | None = None,
    tracer: BreakpointProvider | None = None,
) -> BreakpointResult:
    """Compiles Java source or a job to locate lines without running it.

    Args:
        source: Literal Java text or a prepared job.
        stdin: Job input for text only. Discovery never feeds a guest.
        args: Job arguments for text only. Discovery never forwards them.
        options: Search roots and limits for text only.
        tracer: Caller-owned provider. The default preview closes its
            compiler process before returning.

    Returns:
        Typed executable locations or a failure with diagnostics.

    Raises:
        TypeError: The source or separate job inputs are invalid.
        ValueError: The preview configuration or source selection is invalid.
        OSError: A required file or executable is unavailable.
        RuntimeError: A tracer with global cancellation is already busy.
        KeyboardInterrupt: The caller interrupted discovery.
    """
    from codevis import _session  # noqa: PLC0415 - import cycle

    job = _as_job(source, stdin, args, options)
    if tracer is not None and not callable(tracer):
        return tracer.breakpoints(job)
    # Keep cancellation ownership on the original callable. Discovery
    # uses only its breakpoints method, never its tracing signature.
    with _session.Session(tracer=cast(Tracer | None, tracer)) as session:
        return session.breakpoints(job)


def breakpoints_file(
    path: PathInput,
    *,
    stdin: str = "",
    args: Sequence[str] = (),
    options: TraceOptions = TraceOptions(),
    tracer: BreakpointProvider | None = None,
) -> BreakpointResult:
    """Compiles a named file without implicit roots or guest execution.

    Args:
        path: Java source path.
        stdin: Job input, unused during compilation.
        args: Job arguments, unused during compilation.
        options: Explicit source roots and compiler limits.
        tracer: Caller-owned provider or the one-call preview.

    Returns:
        Typed executable locations or a failure with diagnostics.

    Raises:
        TypeError: An input type is invalid.
        ValueError: The preview configuration or source selection is invalid.
        OSError: A required file or executable is unavailable.
        RuntimeError: A tracer with global cancellation is already busy.
        KeyboardInterrupt: The caller interrupted discovery.
    """
    return breakpoints(
        Job.from_file(path, stdin=stdin, args=args, options=options),
        tracer=tracer,
    )
