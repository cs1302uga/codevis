"""Provides independent read access to program states in observation order."""

import dataclasses
import types
from collections.abc import Iterable, Mapping
from typing import Literal, get_args

from codevis_core import capture, java, python


def _name(name: str) -> None:
    """Checks an identifier used to find a recorded observation.

    Args:
        name: The supplied name or opaque ID.

    Raises:
        ValueError: The identifier is empty or not text.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Expected a nonempty name or identifier")


@dataclasses.dataclass(frozen=True, slots=True)
class Reference:
    """A producer-confirmed reference within one trace.

    Attributes:
        object_id: Stable opaque ID. Compare IDs only within one execution.
    """

    object_id: str

    def __post_init__(self) -> None:
        """Checks the ID before it can be used for lookup.

        Raises:
            ValueError: The ID is missing.
        """
        _name(self.object_id)

    @classmethod
    def from_handle(cls, handle: str, generation: int) -> Reference:
        """Builds an ID when a producer records reuse of runtime handles.

        Use this scheme consistently for the whole recording. A gap or
        garbage collection alone gives no reason to advance the generation.

        Args:
            handle: Opaque runtime handle.
            generation: Nonnegative producer-confirmed incarnation number.

        Returns:
            A stable reference for this handle and generation.

        Raises:
            ValueError: The handle or generation is invalid.
        """
        _name(handle)
        if type(generation) is not int or generation < 0:
            raise ValueError("Expected a nonnegative handle generation")
        return cls(f"{generation}:{handle}")


class UncertainIdentityError(ValueError):
    """The recording cannot establish the identity required for a lookup."""


@dataclasses.dataclass(frozen=True, slots=True)
class UncertainReference:
    """A legacy observation that cannot establish an object's identity.

    Attributes:
        handle: Original runtime token. Equal tokens do not establish aliasing.
    """

    handle: str

    def __post_init__(self) -> None:
        """Checks the observed token.

        Raises:
            ValueError: The token is missing.
        """
        _name(self.handle)


@dataclasses.dataclass(frozen=True, slots=True)
class Omitted:
    """A value or object state left out of the capture.

    Attributes:
        reason: Recorded reason for the omission, if known.
    """

    reason: str | None = None

    def __post_init__(self) -> None:
        """Validates the reason when one is supplied.

        Raises:
            ValueError: The supplied reason is empty or not text.
        """
        if self.reason is not None:
            _name(self.reason)


@dataclasses.dataclass(frozen=True, slots=True)
class Unavailable:
    """A value that could not be observed, distinct from an omission."""


Value = (
    Reference
    | UncertainReference
    | java.Primitive
    | java.Null
    | python.NoneValue
    | Omitted
    | Unavailable
)
type Bindings = Mapping[str, Value]
type Declarations = Mapping[str, java.Declaration]


def _declarations(values: Bindings, declarations: Declarations) -> Declarations:
    """Copies Java metadata for the named bindings in one scope.

    Args:
        values: Local variables, statics or fields in this scope.
        declarations: Observed types and modifiers by binding name.

    Returns:
        A read-only copy of the supplied declarations.

    Raises:
        ValueError: A declaration is invalid or contradicts its binding.
    """
    records = dict(declarations)
    for key, declaration in records.items():
        if key not in values or not isinstance(declaration, java.Declaration):
            raise ValueError(f"Invalid declaration for {key!r}")
        binding = values[key]
        if isinstance(binding, java.Primitive | java.Null) and (
            binding.type_name != declaration.type_name
        ):
            raise ValueError(f"Declared type disagrees for {key!r}")
    return types.MappingProxyType(records)


def _bindings(values: Bindings) -> Bindings:
    """Takes a read-only copy without retaining the caller's mapping.

    Args:
        values: Named slots in observation order.

    Returns:
        A mapping with immutable keys and recorded values.

    Raises:
        ValueError: A name is invalid.
        TypeError: A binding is not a recorded value.
    """
    result = dict(values)
    for name, binding in result.items():
        _name(name)
        if not isinstance(binding, Value):
            raise TypeError(f"Invalid binding for {name}")
    return types.MappingProxyType(result)


@dataclasses.dataclass(frozen=True, slots=True)
class ObjectState:
    """The recorded contents of one object at one step.

    Attributes:
        type_name: Guest language type.
        contents: Fields, an array, a Java collection, scalar or missing state.
        declarations: Java types and modifiers recorded for fields.
        lambda_method: Reconstructed Java method, independent of the fields.
    """

    type_name: str
    contents: (
        Bindings
        | tuple[Value, ...]
        | java.Set
        | java.Map
        | python.Integer
        | java.String
        | java.Primitive
        | Omitted
        | Unavailable
    )
    declarations: Declarations = dataclasses.field(
        default_factory=dict, kw_only=True
    )
    lambda_method: java.Lambda | None = dataclasses.field(
        default=None, kw_only=True
    )

    def __post_init__(self) -> None:
        """Copies fields and checks that every element is immutable.

        Raises:
            ValueError: The type name or a field name is invalid.
            TypeError: A field, element or payload has an invalid type.
        """
        _name(self.type_name)
        if self.lambda_method is not None and (
            not isinstance(self.lambda_method, java.Lambda)
            or not isinstance(self.contents, Mapping | Unavailable)
        ):
            raise ValueError(
                "Expected a Java lambda with fields or unreported state"
            )
        fields = self.contents if isinstance(self.contents, Mapping) else {}
        object.__setattr__(
            self, "declarations", _declarations(fields, self.declarations)
        )
        if isinstance(self.contents, Mapping):
            object.__setattr__(self, "contents", _bindings(self.contents))
        elif isinstance(self.contents, tuple):
            if not all(isinstance(v, Value) for v in self.contents):
                raise TypeError("Invalid array element")
        elif isinstance(self.contents, java.String):
            if self.type_name not in ("String", "java.lang.String"):
                raise ValueError("Expected a Java String object")
        elif isinstance(self.contents, java.Primitive):
            if java.box_type(self.type_name) != self.contents.type_name:
                raise ValueError("Java wrapper and primitive disagree")
        elif not isinstance(
            self.contents,
            java.Set | java.Map | python.Integer | Omitted | Unavailable,
        ):
            raise TypeError("Invalid object contents")


@dataclasses.dataclass(frozen=True, slots=True)
class Frame:
    """One active call at a recorded location.

    Attributes:
        id: Trace-wide invocation ID, distinct even for recursive calls.
        method: Callable name.
        locals: Local bindings at this step.
        file: Source file when recorded.
        line: One-based source line when recorded.
        declarations: Java types and modifiers recorded for locals.
    """

    id: str
    method: str
    locals: Bindings
    file: str | None = None
    line: int | None = None
    declarations: Declarations = dataclasses.field(
        default_factory=dict, kw_only=True
    )

    def __post_init__(self) -> None:
        """Freezes locals and checks the recorded location.

        Raises:
            ValueError: A location or name is invalid.
            TypeError: A local binding has an invalid type.
        """
        _name(self.id)
        _name(self.method)
        if self.file is not None:
            _name(self.file)
        if self.line is not None and (
            type(self.line) is not int or self.line < 1
        ):
            raise ValueError("Expected a positive source line")
        object.__setattr__(self, "locals", _bindings(self.locals))
        object.__setattr__(
            self, "declarations", _declarations(self.locals, self.declarations)
        )


@dataclasses.dataclass(frozen=True, slots=True)
class Thread:
    """One thread's active calls at a step.

    Attributes:
        id: Trace-wide thread ID.
        frames: Calls in stack order, oldest first.
        name: Observed Java thread name, possibly empty, or None if absent.
        state: Observed Java state, including UNKNOWN, or None if absent.
    """

    id: str
    frames: tuple[Frame, ...]
    name: str | None = dataclasses.field(default=None, kw_only=True)
    state: java.ThreadState | None = dataclasses.field(
        default=None, kw_only=True
    )

    def __post_init__(self) -> None:
        """Checks the thread ID and stack.

        Raises:
            ValueError: The ID, frames or Java thread details are invalid.
        """
        _name(self.id)
        if not isinstance(self.frames, tuple) or not all(
            isinstance(f, Frame) for f in self.frames
        ):
            raise ValueError("Expected a tuple of frames")
        if self.name is not None or self.state is not None:
            if not isinstance(self.name, str) or self.state not in get_args(
                java.ThreadState.__value__
            ):
                raise ValueError("Expected a Java thread name and state")
            if self.state == "TERMINATED" and self.frames:
                raise ValueError("A terminated thread cannot have active calls")


@dataclasses.dataclass(frozen=True, slots=True)
class Snapshot:
    """An independently inspectable observation of the program.

    Attributes:
        threads: Threads in observation order.
        objects: Object states keyed by trace-wide ID at this step only.
        statics: Static bindings, qualified by their owner.
        input: Position observed when this step committed.
        stdout_chunks: Number of retained stdout chunks visible at this step.
        stderr_chunks: Number of retained stderr chunks visible at this step.
        declarations: Java types and modifiers recorded for statics.
        cause: Observed Java stop, or ("unknown",) without evidence.
        triggering_thread_id: Observed trigger in Java multithread mode.
    """

    threads: tuple[Thread, ...]
    objects: Mapping[str, ObjectState]
    statics: Bindings = dataclasses.field(default_factory=dict)
    input: capture.InputCursor = dataclasses.field(
        default_factory=capture.InputCursor
    )
    stdout_chunks: int = 0
    stderr_chunks: int = 0
    triggering_thread_id: str | None = dataclasses.field(
        default=None, kw_only=True
    )
    cause: java.Cause = dataclasses.field(default=("unknown",), kw_only=True)
    declarations: Declarations = dataclasses.field(
        default_factory=dict, kw_only=True
    )

    def __post_init__(self) -> None:
        """Checks every reference edge once, including those in cycles.

        Raises:
            ValueError: A name, count or cause is invalid, IDs repeat or a
                target is absent.
            TypeError: A binding, input, cause or state has an invalid type.
        """
        if not isinstance(self.input, capture.InputCursor):
            raise TypeError("Expected an input observation")
        for count in (self.stdout_chunks, self.stderr_chunks):
            if type(count) is not int or count < 0:
                raise ValueError("Expected a nonnegative chunk count")
        objects = dict(self.objects)
        object.__setattr__(self, "objects", types.MappingProxyType(objects))
        object.__setattr__(self, "statics", _bindings(self.statics))
        object.__setattr__(
            self, "declarations", _declarations(self.statics, self.declarations)
        )
        if not isinstance(self.threads, tuple) or not all(
            isinstance(t, Thread) for t in self.threads
        ):
            raise ValueError("Expected a tuple of threads")
        by_id = {t.id: t for t in self.threads}
        if len(by_id) != len(self.threads):
            raise ValueError("Duplicate thread ID")
        trigger = self.triggering_thread_id
        if any(
            (t.name is not None) != (trigger is not None) for t in self.threads
        ):
            raise ValueError("Thread details and trigger must occur together")
        if trigger is not None:
            _name(trigger)
            if trigger not in by_id:
                raise ValueError("Missing triggering thread")
            if (
                self.cause == ("thread_death",)
                and by_id[trigger].state != "TERMINATED"
            ):
                raise ValueError("Thread death requires a terminated trigger")
        frames = [f for t in self.threads for f in t.frames]
        if len({f.id for f in frames}) != len(frames):
            raise ValueError("Duplicate invocation ID")
        cause = self.cause
        if not isinstance(cause, tuple):
            raise TypeError("Expected a snapshot cause tuple")
        if len(cause) == 3:
            if cause[0] != "method_exit" or type(cause[2]) is not bool:
                raise ValueError("Expected a return ID and boolean entry flag")
            _name(cause[1])
            if not any(
                t.frames and t.frames[-1].id == cause[1]
                for t in self.threads
                if trigger is None or t.id == trigger
            ):
                raise ValueError("Return must identify a current top frame")
        elif len(cause) != 1 or cause[0] not in (
            "unknown",
            "line_step",
            "exception",
            "thread_start",
            "thread_death",
        ):
            raise ValueError("Invalid Java snapshot cause")
        for name, state in objects.items():
            _name(name)
            if not isinstance(state, ObjectState):
                raise TypeError(f"Invalid state for {name}")
            contents = state.contents
            if isinstance(contents, Mapping):
                self._check_refs(contents.values())
            elif isinstance(contents, tuple):
                self._check_refs(contents)
            elif isinstance(contents, java.Set):
                self._check_refs(contents.elements)
            elif isinstance(contents, java.Map):
                for pair in contents.entries:
                    self._check_refs(pair)
        self._check_refs(self.statics.values())
        for frame in frames:
            self._check_refs(frame.locals.values())

    def _check_refs(self, values: Iterable[Value]) -> None:
        """Checks direct references in one group of slots.

        Args:
            values: Observed slots, possibly including uncertain handles.

        Raises:
            ValueError: A known reference has no local target.
        """
        for slot in values:
            if (
                isinstance(slot, Reference)
                and slot.object_id not in self.objects
            ):
                raise ValueError(f"Dangling reference {slot.object_id!r}")

    def resolve(self, value: Value) -> ObjectState:
        """Looks up a reference from this trace at this step.

        Args:
            value: A binding or element containing a reference.

        Returns:
            The target's recorded state, including any explicit omission.

        Raises:
            UncertainIdentityError: The target identity is unknown.
            TypeError: The value is not a reference.
            KeyError: This step contains no state for that ID.
        """
        if isinstance(value, UncertainReference):
            raise UncertainIdentityError(
                f"Uncertain identity for handle {value.handle!r}"
            )
        if not isinstance(value, Reference):
            raise TypeError("Expected an object reference")
        return self.objects[value.object_id]

    def aliases(self, left: Value, right: Value) -> bool:
        """Checks whether two references denote the same object.

        Args:
            left: First reference from this trace.
            right: Second reference from this trace.

        Returns:
            True exactly when both references identify one object here.

        Raises:
            UncertainIdentityError: Either identity is uncertain.
            TypeError: Either value is not a reference.
            KeyError: Either target is absent at this step.
        """
        self.resolve(left)
        self.resolve(right)
        return left == right


@dataclasses.dataclass(frozen=True, slots=True)
class Trace:
    """An ordered recording of snapshots from one execution.

    Attributes:
        language: Language of the observed program.
        steps: Committed snapshots only, in capture order.
        stdout: All retained standard output, including any later suffix.
        stderr: Independently retained standard error.
        final_input: Final measurement, unknown unless observed independently.
        completeness: Whether the capture recorded all required observations.
        stop_reason: Known cause of interruption, if any.
        guest_outcome: Independently observed guest termination.
        provenance: Original execution metadata as named text values.
        multithread: Whether Java thread context was recorded, even if empty.
    """

    language: Literal["java", "python"]
    steps: tuple[Snapshot, ...]
    stdout: capture.OutputStream = dataclasses.field(
        default_factory=capture.OutputStream
    )
    stderr: capture.OutputStream = dataclasses.field(
        default_factory=capture.OutputStream
    )
    final_input: capture.InputCursor = dataclasses.field(
        default_factory=capture.InputCursor
    )
    completeness: Literal["complete", "incomplete", "unknown"] = "unknown"
    stop_reason: (
        Literal["deadline", "limit", "cancelled", "tracer_failure"] | None
    ) = None
    guest_outcome: capture.GuestOutcome = dataclasses.field(
        default_factory=capture.GuestOutcome
    )

    provenance: Mapping[str, str] = dataclasses.field(default_factory=dict)
    multithread: bool = dataclasses.field(default=False, kw_only=True)
    # Retain compatible input bytes and a digest of the understood fields
    # across dataclasses.replace edits. Normal 1.0 traces need neither.
    _native_source: tuple[bytes, bytes] | None = dataclasses.field(
        default=None, repr=False, compare=False, kw_only=True
    )

    def __post_init__(self) -> None:
        """Checks the language and invocation identities across observations.

        Raises:
            ValueError: Capture facts, output boundaries, language or call
                lifetimes are inconsistent.
            TypeError: Steps or observations have the wrong types.
        """
        metadata = dict(self.provenance)
        for key, description in metadata.items():
            _name(key)
            if not isinstance(description, str):
                raise TypeError("Expected text provenance values")
        object.__setattr__(self, "provenance", types.MappingProxyType(metadata))
        if self.language not in ("java", "python"):
            raise ValueError("Unsupported language")
        if type(self.multithread) is not bool or (
            self.multithread and self.language != "java"
        ):
            raise ValueError("Invalid Java multithread mode")
        if not isinstance(self.steps, tuple):
            raise TypeError("Expected a tuple of snapshots")
        if not (
            isinstance(self.stdout, capture.OutputStream)
            and isinstance(self.stderr, capture.OutputStream)
            and isinstance(self.final_input, capture.InputCursor)
            and isinstance(self.guest_outcome, capture.GuestOutcome)
        ):
            raise TypeError("Invalid capture observations")
        if self.completeness not in ("complete", "incomplete", "unknown"):
            raise ValueError("Invalid capture completeness")
        if self.stop_reason is not None and (
            self.stop_reason
            not in ("deadline", "limit", "cancelled", "tracer_failure")
            or self.completeness == "complete"
        ):
            raise ValueError("Invalid stop reason for this capture")
        stdout = stderr = 0
        calls: dict[str, tuple[str, str | None, str]] = {}
        active: dict[str, set[str]] = {}
        dead: set[str] = set()
        has_entry_returned = False
        for step in self.steps:
            if not isinstance(step, Snapshot):
                raise TypeError("Expected a snapshot")
            if self.language != "java" and step.cause != ("unknown",):
                raise ValueError("Snapshot causes require a Java trace")
            if self.language != "java" and any(
                isinstance(object_state.contents, java.Set | java.Map)
                for object_state in step.objects.values()
            ):
                raise ValueError("Java collections require a Java trace")
            trigger = step.triggering_thread_id
            if self.multithread != (trigger is not None):
                raise ValueError("Thread context disagrees with capture mode")
            if not stdout <= step.stdout_chunks <= len(self.stdout.chunks):
                raise ValueError("Invalid stdout boundary")
            if not stderr <= step.stderr_chunks <= len(self.stderr.chunks):
                raise ValueError("Invalid stderr boundary")
            stdout, stderr = step.stdout_chunks, step.stderr_chunks
            for thread in step.threads:
                if thread.id in dead:
                    raise ValueError("Thread reappeared after death")
                previous = active.get(thread.id, set())
                parent = None
                for frame in thread.frames:
                    call = (thread.id, parent, frame.method)
                    if frame.id in calls and (
                        frame.id not in previous or calls[frame.id] != call
                    ):
                        raise ValueError(f"Reused invocation ID {frame.id!r}")
                    calls[frame.id] = call
                    parent = frame.id
                active[thread.id] = {f.id for f in thread.frames}
            if trigger is not None and step.cause == ("thread_death",):
                dead.add(trigger)
            if step.cause[0] == "method_exit":
                _, call_id, is_entry = step.cause
                # The exiting frame is visible here, but never active again.
                active[calls[call_id][0]].remove(call_id)
                if is_entry and has_entry_returned:
                    raise ValueError("Multiple entry invocation returns")
                has_entry_returned = has_entry_returned or is_entry

    def snapshot(self, step: int) -> Snapshot:
        """Selects an observation directly by its displayed step number.

        Args:
            step: One-based position in capture order.

        Returns:
            The selected snapshot.

        Raises:
            IndexError: The step is outside the recorded range.
        """
        if type(step) is not int or not 1 <= step <= len(self.steps):
            raise IndexError("Step outside the trace")
        return self.steps[step - 1]

    def output(
        self, stream: Literal["stdout", "stderr"], step: int | None = None
    ) -> str:
        """Reads one stream independently of the other.

        Args:
            stream: Name of the retained output stream.
            step: One-based step, or None for all captured output.

        Returns:
            The visible text, without reconstructing any truncated suffix.

        Raises:
            ValueError: The stream name is invalid.
            IndexError: The requested step is outside the trace.
        """
        if stream not in ("stdout", "stderr"):
            raise ValueError("Expected stdout or stderr")
        chunks = (
            self.stdout.chunks if stream == "stdout" else self.stderr.chunks
        )
        if step is None:
            return "".join(chunks)
        state = self.snapshot(step)
        end = state.stdout_chunks if stream == "stdout" else state.stderr_chunks
        return "".join(chunks[:end])

    def render_decision(
        self, *, supported: bool = True, allow_incomplete: bool = False
    ) -> capture.RenderDecision:
        """Applies common safeguards before drawing any frames.

        Args:
            supported: Whether the renderer supports all observed features.
            allow_incomplete: Explicit permission to draw marked images.

        Returns:
            The reason to skip, or the required presentation for every frame.

        Raises:
            TypeError: The capability or permission flag is not a boolean.
        """
        if type(supported) is not bool or type(allow_incomplete) is not bool:
            raise TypeError("Expected boolean rendering options")
        decision = capture.RenderDecision
        if not self.steps:
            return decision.NO_STEPS
        if not supported:
            return decision.UNSUPPORTED
        if (
            self.completeness == "incomplete"
            or self.stop_reason is not None
            or self.guest_outcome.kind in ("uncaught_exception", "nonzero_exit")
        ):
            return (
                decision.MARKED
                if allow_incomplete
                else decision.NEEDS_PERMISSION
            )
        return decision.RENDER

    @property
    def cache_eligible(self) -> bool:
        """Whether execution and capture qualify, subject to workflow checks.

        The caller must still verify label quality, input identity, build
        identity and the requested reuse mode before publication.
        """
        return (
            self.completeness == "complete"
            and self.guest_outcome.kind == "success"
            and self.stop_reason is None
        )
