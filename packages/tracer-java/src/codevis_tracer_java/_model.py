"""Inputs and observations for one independent Java execution."""

import dataclasses
import os
import pathlib
import types
from collections.abc import Mapping
from typing import Any, NamedTuple

LIMITS = {
    "timeout_ms": 30_000,
    "max_snapshots": 1_000,
    "max_output_bytes": 1_048_576,
    "max_heap_objects": 10_000,
    "max_elements": 100_000,
    "max_trace_bytes": 67_108_864,
    "max_source_bytes": 4_194_304,
    "max_source_files": 256,
    "max_snapshot_bytes": 8_388_608,
    "max_frames": 512,
    "max_threads": 64,
}
_RESOURCE = {
    "compiler_heap_mib": 512,
    "guest_heap_mib": 512,
    "analysis_timeout_ms": 5000,
}
_SESSION = {
    "jdk_home": None,
    "max_jvms": min(4, os.process_cpu_count() or 1),
    "worker_heap_mib": 512,
    "worker_max_requests": 100,
}
_TRACE = {
    "source_roots": (),
    "class_path": (),
    "breakpoints": (),
    "all_breakpoints": False,
    "keep": "all",
    "multithread": False,
    "inspection": "TRUSTED",
    "type_style": "fqn",
    "remove_main_args": False,
}
type PathLike = str | pathlib.Path
type Stream = tuple[tuple[str, ...], bool]
type Call = tuple[str, str, dict[str, tuple], str, int | None]
type Cursor = tuple[str, int | None, str | None]
UNKNOWN: Cursor = ("unknown", None, None)


def _validate(name: str, setting: Any, default: Any) -> None:
    """Checks one explicit setting before any process starts.

    Args:
        name: Option key.
        setting: Explicit value.
        default: Built-in value indicating its type.

    Raises:
        TypeError: Wrong argument type.
        ValueError: Invalid selection or nonpositive number.
    """
    if name in LIMITS and setting is None:
        return
    if name == "guest_heap_mib" and setting == "jvm-default":
        return
    if name == "jdk_home":
        if not isinstance(setting, str | pathlib.Path):
            raise TypeError(name)
        return
    if type(setting) is not type(default):
        raise TypeError(name)
    if type(default) is int and setting <= 0:
        raise ValueError(name)
    if name == "inspection" and setting not in ("TRUSTED", "FIELDS"):
        raise ValueError(name)
    if name == "type_style" and setting not in ("simple", "fqn"):
        raise ValueError(name)
    if name == "keep" and setting not in ("all", "latest"):
        raise ValueError(name)
    if name in ("source_roots", "class_path") and not all(
        isinstance(x, str | pathlib.Path) for x in setting
    ):
        raise TypeError(name)
    if name == "breakpoints":
        for selector in setting:
            if type(selector) is int:
                if selector <= 0:
                    raise ValueError(name)
            elif isinstance(selector, str):
                source_file, _, line = selector.rpartition(":")
                if not source_file or not line.isdecimal() or int(line) <= 0:
                    raise ValueError(name)
            else:
                raise TypeError(name)


@dataclasses.dataclass(frozen=True, init=False, slots=True)
class _Options:
    """Keeps explicit overrides separate from inherited limits.

    Attributes:
        values: Immutable mapping of explicitly supplied keywords.
    """

    values: Mapping[str, Any]

    def __init__(self, **kwargs: Any) -> None:
        """Validates the settings allowed at this level.

        Args:
            **kwargs: Session settings or job overrides.

        Raises:
            TypeError: Unknown option or wrong argument type.
            ValueError: Invalid setting.
        """
        allowed = (
            LIMITS
            | _RESOURCE
            | (_SESSION if isinstance(self, SessionOptions) else _TRACE)
        )
        for name, setting in kwargs.items():
            if name == "accumulate_breakpoints":
                raise TypeError(
                    'Use keep="all" (default) or keep="latest" for breakpoints'
                )
            if name == "heap_mib":
                raise TypeError(
                    "Use guest_heap_mib, compiler_heap_mib or worker_heap_mib"
                )
            if name not in allowed:
                raise TypeError(f"Unsupported option {name}")
            _validate(name, setting, allowed[name])
        if kwargs.get("keep") == "latest" and (
            not kwargs.get("breakpoints")
            or kwargs.get("all_breakpoints")
            or kwargs.get("multithread")
        ):
            raise ValueError('keep="latest" requires selected breakpoints only')
        object.__setattr__(self, "values", types.MappingProxyType(kwargs))


class TraceOptions(_Options):
    """Configures one capture and its budgets.

    Omit selectors for final observations. Selected breakpoints keep every
    hit by default. Use keep="latest" to replace earlier line hits at the
    same location. Chronological and multithread runs keep all events.
    """


class SessionOptions(_Options):
    """JDK selection, concurrency and default budgets for a session."""

    def resolve(self, options: TraceOptions | None) -> dict[str, Any]:
        """Resolves this submission without changing either input.

        Args:
            options: Job-specific settings or None for inheritance.

        Returns:
            Independent settings for this execution.
        """
        settings = {**LIMITS, **_SESSION, **_RESOURCE, **_TRACE, **self.values}
        if options:
            settings.update(options.values)
        if settings["multithread"]:
            settings.update(all_breakpoints=True, inspection="FIELDS")
        return settings


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Job:
    """An immutable request. File inputs are read at submission time.

    Attributes:
        source: Literal Java text for text jobs.
        paths: Ordered source files for file jobs.
        main_class: Optional explicit binary class for a file group.
        stdin: UTF-8 guest input.
        args: Ordered guest arguments.
        options: Job settings overriding session defaults.
    """

    source: str | None = None
    paths: tuple[PathLike, ...] = ()
    main_class: str | None = None
    stdin: str = ""
    args: tuple[str, ...] = ()
    options: TraceOptions | None = None

    def __post_init__(self) -> None:
        """Validates the immutable job before admission.

        Raises:
            TypeError: An input has the wrong type.
            ValueError: Sources are ambiguous or an argument contains NUL.
        """
        if self.source is not None and not isinstance(self.source, str):
            raise TypeError("source")
        if not isinstance(self.paths, tuple) or not all(
            isinstance(x, str | pathlib.Path) for x in self.paths
        ):
            raise TypeError("paths")
        if (self.source is None) != bool(self.paths):
            raise ValueError("Supply text or a nonempty tuple of source files")
        if self.main_class is not None and not isinstance(self.main_class, str):
            raise TypeError("main_class")
        if self.options is not None and not isinstance(
            self.options, TraceOptions
        ):
            raise TypeError("options")
        if not isinstance(self.stdin, str):
            raise TypeError("stdin")
        if not isinstance(self.args, tuple) or not all(
            isinstance(x, str) for x in self.args
        ):
            raise TypeError("args")
        if any("\0" in x for x in self.args):
            raise ValueError("NUL in guest argument")

    @classmethod
    def from_text(
        cls,
        source: str,
        *,
        stdin: str = "",
        args: tuple[str, ...] = (),
        options: TraceOptions | None = None,
    ) -> Job:
        """Creates a text request without checking for a file.

        Args:
            source: Java source or a marked bundle.
            stdin: Text sent to the guest.
            args: Ordered guest arguments.
            options: Job overrides.

        Returns:
            A reusable text job.
        """
        return cls(source=source, stdin=stdin, args=args, options=options)

    @classmethod
    def from_file(
        cls,
        path: PathLike,
        *,
        stdin: str = "",
        args: tuple[str, ...] = (),
        options: TraceOptions | None = None,
    ) -> Job:
        """Creates a single file request.

        Args:
            path: UTF-8 Java file or marked bundle.
            stdin: Text sent to the guest.
            args: Ordered guest arguments.
            options: Job overrides.

        Returns:
            A reusable file job.
        """
        return cls(paths=(path,), stdin=stdin, args=args, options=options)

    @classmethod
    def from_files(
        cls,
        paths: tuple[PathLike, ...],
        main_class: str | None = None,
        *,
        stdin: str = "",
        args: tuple[str, ...] = (),
        options: TraceOptions | None = None,
    ) -> Job:
        """Creates a request for files compiled together.

        Args:
            paths: Ordered source paths.
            main_class: Optional binary entry class.
            stdin: Text sent to the guest.
            args: Ordered guest arguments.
            options: Job overrides.

        Returns:
            A reusable file group.
        """
        return cls(
            paths=paths,
            main_class=main_class,
            stdin=stdin,
            args=args,
            options=options,
        )


class Location(NamedTuple):
    """One executable source location.

    Attributes:
        file: Package-relative debug path.
        line: One-based line number.
    """

    file: str
    line: int


class Step(NamedTuple):
    """One committed stop before the guest resumes.

    Attributes:
        threads: Thread IDs and oldest-first submitted frames.
        statics: Observed class bindings.
        objects: Observed objects by identity.
        input: Input cursor evidence.
        visible_chunks: Visible stdout and stderr prefix lengths.
        cause: Event type and any invocation identity.
        triggering_thread_id: Multithread event source.
        thread_details: Observed names and states in multithread mode.
    """

    threads: tuple[tuple[str, tuple[Call, ...]], ...]
    statics: dict[str, tuple]
    objects: dict[str, tuple]
    input: Cursor
    visible_chunks: tuple[int, int]
    cause: tuple
    triggering_thread_id: str | None
    thread_details: dict[str, tuple[str, str]] | None


class Capture(NamedTuple):
    """Retained observations and final output.

    Attributes:
        steps: Retained observations in execution order.
        stdout: Chunks and truncation flag.
        stderr: Error chunks and truncation flag.
        final_input: Last observed input position.
        completeness: Whether observation was interrupted.
        stop_reason: Coarse interruption category.
        provenance: Recording origin.
        multithread: Whether thread details were requested.
    """

    steps: tuple[Step, ...]
    stdout: Stream
    stderr: Stream
    final_input: Cursor
    completeness: str
    stop_reason: str | None
    provenance: dict[str, str]
    multithread: bool


class Context(NamedTuple):
    """Original job measurements for later export.

    Attributes:
        selection: Retention mode.
        limits: Effective budgets.
        counters: Measured counts with absent measurements set to None.
        args: Submitted guest arguments.
        class_path_error: Class path failure details if present.
        code: Submitted text when recorded.
        sources: Text by debug path.
        entry_file: Source of the selected main.
        stdin: Submitted input for a recording.
        uncaptured_output: Final streams for failures without capture.
    """

    selection: str
    limits: dict[str, int | None]
    counters: dict[str, int | None]
    args: tuple[str, ...]
    class_path_error: dict[str, str] | None
    code: str | None
    sources: dict[str, str] | None
    entry_file: str | None
    stdin: str | None
    uncaptured_output: tuple[str, str] | None


class Result(NamedTuple):
    """One job disposition independent of its recording.

    Attributes:
        status: Completed, stopped, failed or cancelled.
        reason: Detailed failure or stop reason.
        phase: Source, compile or trace.
        capture: Recording, including a possible empty history.
        diagnostics: Ordered messages.
        label_quality: Source analysis quality when known.
        guest_outcome: Termination kind and exception type when observed.
        guest_exit_code: Observed process status before forced cleanup.
        context: Original job facts.
    """

    status: str
    reason: str | None
    phase: str
    capture: Capture | None
    diagnostics: tuple[str, ...]
    label_quality: str | None
    guest_outcome: tuple[str, str | None] | None
    guest_exit_code: int | None
    context: Context


class StopError(Exception):
    """Signals a controlled stop without committing a partial observation."""


class DiscoveryError(Exception):
    """Reports a failed discovery with the corresponding trace outcome.

    Attributes:
        result: Failure including phase, reason and diagnostics.
    """

    def __init__(self, result: Result) -> None:
        """Stores the original failure.

        Args:
            result: Failed or stopped job.
        """
        self.result = result
        super().__init__("\n".join(result.diagnostics))
