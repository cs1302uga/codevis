"""Models Java values and adapts in-memory results with java.adapt."""

import dataclasses
import re
from collections.abc import Mapping
from typing import Literal, Protocol

import codevis_core as core
from codevis_core import capture, python

_SIGNED_WIDTHS = {"byte": 8, "short": 16, "int": 32, "long": 64}


@dataclasses.dataclass(frozen=True, slots=True)
class Primitive:
    """A Java primitive stored by value.

    Attributes:
        type_name: Declared Java primitive type.
        value: Exact integer, boolean, character or floating-point bit string.
    """

    type_name: str
    value: int | bool | str

    def __post_init__(self) -> None:
        """Checks that the exact payload fits the declared Java type.

        Raises:
            ValueError: The type is unknown or the payload does not fit.
        """
        payload = self.value
        if self.type_name in _SIGNED_WIDTHS:
            bound = 1 << (_SIGNED_WIDTHS[self.type_name] - 1)
            if type(payload) is int and -bound <= payload < bound:
                return
        elif self.type_name == "boolean" and type(payload) is bool:
            return
        elif isinstance(payload, str):
            if (
                self.type_name == "char"
                and len(payload) == 1
                and ord(payload) <= 65535
            ):
                return
            if self.type_name in ("float", "double"):
                digits = 8 if self.type_name == "float" else 16
                if len(payload) == digits and re.fullmatch(
                    "[0-9a-fA-F]+", payload
                ):
                    return
        raise ValueError(f"Invalid Java primitive for {self.type_name!r}")


@dataclasses.dataclass(frozen=True, slots=True)
class Null:
    """An observed Java null with its declared reference type.

    Attributes:
        type_name: The declared class, interface or array type.
    """

    type_name: str

    def __post_init__(self) -> None:
        """Checks the declared reference type.

        Raises:
            ValueError: The type is missing or primitive.
        """
        if (
            not isinstance(self.type_name, str)
            or not self.type_name.strip()
            or self.type_name in _SIGNED_WIDTHS
            or self.type_name in ("boolean", "char", "float", "double", "void")
        ):
            raise ValueError("Expected a Java reference type")


@dataclasses.dataclass(frozen=True, slots=True)
class Declaration:
    """Java facts about a binding, independent of the referenced object.

    Attributes:
        type_name: Declared type, which may differ from the runtime class.
        final: Whether the binding is final, or None if unreported.
    """

    type_name: str
    final: bool | None = None

    def __post_init__(self) -> None:
        """Checks that recorded modifiers have their literal meaning.

        Raises:
            ValueError: The type or final flag is malformed.
        """
        if not isinstance(self.type_name, str) or not self.type_name.strip():
            raise ValueError("Expected a declared Java type")
        if self.final is not None and type(self.final) is not bool:
            raise ValueError("Expected a boolean final flag")


@dataclasses.dataclass(frozen=True, slots=True)
class String:
    """The text stored in a Java String object.

    Attributes:
        value: The recorded text, including any unpaired UTF-16 units.
    """

    value: str

    def __post_init__(self) -> None:
        """Checks the payload without interpreting escape sequences.

        Raises:
            TypeError: The payload is not text.
        """
        if not isinstance(self.value, str):
            raise TypeError("Expected Java string text")


def _check_slots(slots: tuple[core.Value, ...]) -> None:
    """Validates the immutable slots of a Java collection.

    Args:
        slots: Observed set elements or one map entry.

    Raises:
        TypeError: The slots are mutable or include a non-Java value.
    """
    if not isinstance(slots, tuple) or any(
        not isinstance(v, core.Value) or isinstance(v, python.NoneValue)
        for v in slots
    ):
        raise TypeError("Expected a tuple of Java collection values")


@dataclasses.dataclass(frozen=True, slots=True)
class Set:
    """A Java set observed in iteration order at one snapshot.

    Attributes:
        elements: Recorded slots, including any missing observations.
    """

    elements: tuple[core.Value, ...]

    def __post_init__(self) -> None:
        """Checks the set without sorting or merging observations.

        Raises:
            TypeError: The elements are not an immutable tuple of Java slots.
        """
        _check_slots(self.elements)


@dataclasses.dataclass(frozen=True, slots=True)
class Map:
    """A Java map observed in iteration order at one snapshot.

    Attributes:
        entries: Pairs of key and value slots in the order observed together.
    """

    entries: tuple[tuple[core.Value, core.Value], ...]

    def __post_init__(self) -> None:
        """Checks the entries without indexing them by guest keys.

        Raises:
            TypeError: Entries are mutable or contain invalid slots.
            ValueError: An entry does not contain exactly two slots.
        """
        if not isinstance(self.entries, tuple):
            raise TypeError("Expected a tuple of Java map entries")
        for pair in self.entries:
            _check_slots(pair)
            if len(pair) != 2:
                raise ValueError("Expected a Java map key and value")


@dataclasses.dataclass(frozen=True, slots=True)
class Lambda:
    """A reconstructed implementation of a functional interface method.

    Attributes:
        sam: Recorded method text, independent of captured field values.
    """

    sam: str

    def __post_init__(self) -> None:
        """Checks the observation without parsing or executing its text.

        Raises:
            ValueError: The method text is missing or blank.
        """
        if not isinstance(self.sam, str) or not self.sam.strip():
            raise ValueError("Expected reconstructed Java method text")


def box_type(name: str) -> str:
    """Looks up the primitive type inside a Java wrapper object.

    Args:
        name: Simple or java.lang-qualified wrapper type.

    Returns:
        The corresponding primitive name.

    Raises:
        ValueError: The type is not a primitive wrapper.
    """
    wrappers = {
        "Boolean": "boolean",
        "Byte": "byte",
        "Short": "short",
        "Integer": "int",
        "Long": "long",
        "Character": "char",
        "Float": "float",
        "Double": "double",
    }
    try:
        return wrappers[name.removeprefix("java.lang.")]
    except KeyError as error:
        raise ValueError(f"Unknown Java wrapper {name!r}") from error


type Slot = (
    tuple[Literal["ref", "uncertain", "null"], str]
    | tuple[Literal["primitive"], str, int | bool | str]
    | tuple[Literal["omitted"], str | None]
    | tuple[Literal["unavailable"]]
)
type Binding = Slot | tuple[Literal["declared"], str, bool | None, Slot]
type Fields = Mapping[str, Binding]
type State = (
    tuple[Literal["fields"], str, Fields]
    | tuple[Literal["array"], str, tuple[Slot, ...]]
    | tuple[Literal["set"], str, tuple[Slot, ...]]
    | tuple[Literal["map"], str, tuple[tuple[Slot, Slot], ...]]
    | tuple[Literal["string"], str, str]
    | tuple[Literal["box"], str, int | bool | str]
    | tuple[Literal["lambda"], str, str, Fields | None]
    | tuple[Literal["omitted"], str, str | None]
    | tuple[Literal["unavailable"], str]
)
type Call = tuple[str, str, Fields, str | None, int | None]
type Stack = tuple[str, tuple[Call, ...]]
type ThreadState = Literal[
    "NEW", "RUNNABLE", "SLEEPING", "BLOCKED", "WAITING", "TERMINATED", "UNKNOWN"
]
type Cause = (
    tuple[
        Literal[
            "line_step", "exception", "thread_start", "thread_death", "unknown"
        ]
    ]
    | tuple[Literal["method_exit"], str, bool]
)
type Cursor = (
    tuple[Literal["unknown"], None, None]
    | tuple[Literal["exact", "upper_bound"], int, str]
)
type Stream = tuple[tuple[str, ...], bool]
type Outcome = tuple[
    Literal["unknown", "success", "nonzero_exit", "uncaught_exception"],
    str | None,
]


class Step(Protocol):
    """One committed Java observation, stable during adaptation.

    Producers supply a Cause tuple in cause when they observe the stop.
    Older producers can omit this attribute for an unknown cause.
    Multithread steps also provide triggering_thread_id and a thread_details
    mapping from each thread ID to its (name, ThreadState) pair.
    """

    @property
    def threads(self) -> tuple[Stack, ...]:
        """Thread IDs with their calls in oldest-first order."""
        ...

    @property
    def objects(self) -> Mapping[str, State]:
        """Complete table keyed by producer-confirmed trace-wide IDs."""
        ...

    @property
    def statics(self) -> Fields:
        """Class-qualified static bindings in observation order."""
        ...

    @property
    def input(self) -> Cursor:
        """Consumption kind, position and unit at this step."""
        ...

    @property
    def visible_chunks(self) -> tuple[int, int]:
        """Counts of retained stdout and stderr chunks visible here."""
        ...


class Capture(Protocol):
    """Facts about a recording, including output after its last valid step.

    Set multithread to True for Java thread context, even with no steps.
    Earlier producers that omit this flag supply no such context.
    """

    @property
    def steps(self) -> tuple[Step, ...]:
        """Committed snapshots in capture order."""
        ...

    @property
    def stdout(self) -> Stream:
        """Standard output chunks and truncation flag."""
        ...

    @property
    def stderr(self) -> Stream:
        """Standard error chunks and truncation flag."""
        ...

    @property
    def final_input(self) -> Cursor:
        """Independent input measurement at capture end."""
        ...

    @property
    def completeness(self) -> Literal["complete", "incomplete", "unknown"]:
        """Whether capture recorded all required observations."""
        ...

    @property
    def stop_reason(
        self,
    ) -> Literal["deadline", "limit", "cancelled", "tracer_failure"] | None:
        """Observed interruption cause, if known."""
        ...

    @property
    def provenance(self) -> Mapping[str, str]:
        """Original execution metadata."""
        ...


class Result(Protocol):
    """The structural input accepted from a standalone Java producer.

    A producer may also supply guest_exit_code, an integer when observed
    and None otherwise. A nonzero_exit outcome requires a nonzero code.
    Older producers can omit the attribute for other outcomes.
    """

    @property
    def capture(self) -> Capture | None:
        """Recorded observations, absent for a compilation failure."""
        ...

    @property
    def diagnostics(self) -> tuple[str, ...]:
        """Ordered messages for this request."""
        ...

    @property
    def label_quality(self) -> str | None:
        """Producer's assessment of labels, when available."""
        ...

    @property
    def guest_outcome(self) -> Outcome | None:
        """Observed termination or unknown outcome. None means no guest."""
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class AdaptedResult:
    """Request facts and any resulting trace, independent of producer storage.

    Attributes:
        trace: Validated Java recording, or None without a capture.
        diagnostics: Ordered messages, including compilation failures.
        label_quality: Producer's label assessment, if reported.
        guest_outcome: Guest evidence, or None if there was no guest.
    """

    trace: core.Trace | None
    diagnostics: tuple[str, ...]
    label_quality: str | None
    guest_outcome: capture.GuestOutcome | None


def _value(slot: Slot) -> core.Value:
    """Translates one slot without following edges in the object graph.

    Args:
        slot: Tagged Java observation.

    Returns:
        The corresponding core value.

    Raises:
        ValueError: The observation is malformed.
    """
    match slot:
        case ("ref", target):
            return core.Reference(target)
        case ("uncertain", handle):
            return core.UncertainReference(handle)
        case ("primitive", name, primitive_payload):
            return Primitive(name, primitive_payload)
        case ("null", name):
            return Null(name)
        case ("omitted", reason):
            return core.Omitted(reason)
        case ("unavailable",):
            return core.Unavailable()
        case _:
            raise ValueError("Invalid Java slot")


def _fields(
    fields: Fields,
) -> tuple[dict[str, core.Value], dict[str, Declaration]]:
    """Copies a set of bindings in producer order.

    Args:
        fields: A frame, class or object's named slots.

    Returns:
        Values and any reported declarations indexed by binding name.

    Raises:
        ValueError: A declaration or its value is malformed.
    """
    values = {}
    declarations = {}
    for name, binding in fields.items():
        match binding:
            case ("declared", type_name, final, slot):
                declarations[name] = Declaration(type_name, final)
                values[name] = _value(slot)
            case _:
                values[name] = _value(binding)
    return values, declarations


def _state(state: State) -> core.ObjectState:
    """Converts the recorded contents of a single Java object.

    Args:
        state: Tagged state including its type and any omission reason.

    Returns:
        Immutable contents independent of the producer's table.

    Raises:
        TypeError: A String payload is not text or lambda fields are invalid.
        ValueError: The record has an invalid tag, shape or value.
    """
    match state:
        case ("fields", name, fields):
            values, declarations = _fields(fields)
            return core.ObjectState(name, values, declarations=declarations)
        case ("array", name, elements):
            return core.ObjectState(name, tuple(map(_value, elements)))
        case ("set", name, tuple() as elements):
            return core.ObjectState(name, Set(tuple(map(_value, elements))))
        case ("map", name, tuple() as entries):
            pairs = []
            for entry in entries:
                if not isinstance(entry, tuple) or len(entry) != 2:
                    raise ValueError("Expected a Java map key and value")
                key, mapped_slot = entry
                pairs.append((_value(key), _value(mapped_slot)))
            return core.ObjectState(name, Map(tuple(pairs)))
        case ("string", name, text):
            return core.ObjectState(name, String(text))
        case ("box", str() as name, boxed_payload):
            return core.ObjectState(
                name, Primitive(box_type(name), boxed_payload)
            )
        case ("lambda", name, sam, captured):
            method = Lambda(sam)
            if captured is None:
                return core.ObjectState(
                    name, core.Unavailable(), lambda_method=method
                )
            if not isinstance(captured, Mapping):
                raise TypeError("Invalid Java lambda fields")
            values, declarations = _fields(captured)
            return core.ObjectState(
                name, values, declarations=declarations, lambda_method=method
            )
        case ("omitted", name, reason):
            return core.ObjectState(name, core.Omitted(reason))
        case ("unavailable", name):
            return core.ObjectState(name, core.Unavailable())
        case _:
            raise ValueError("Invalid Java object state")


def _frame(record: Call) -> core.Frame:
    """Adapts the local bindings of a single invocation.

    Args:
        record: Call identity, method, locals and source location.

    Returns:
        A frame retaining the reported local declarations.

    Raises:
        ValueError: A declaration contradicts its value or the call is invalid.
    """
    call, method, bindings, source_file, line = record
    values, declarations = _fields(bindings)
    return core.Frame(
        call, method, values, source_file, line, declarations=declarations
    )


def _steps(source: Capture) -> tuple[core.Snapshot, ...]:
    """Adapts stable records, reusing unchanged state at the same ID.

    Args:
        source: All committed observations in order.

    Returns:
        Validated snapshots without references to producer tables.

    Raises:
        ValueError: Thread details are invalid or disagree with the stacks.
    """
    result = []
    previous: Mapping[str, State] = {}
    converted: dict[str, core.ObjectState] = {}
    for step in source.steps:
        objects = step.objects
        converted = {
            key: converted[key]
            if key in previous and previous[key] is raw
            else _state(raw)
            for key, raw in objects.items()
        }
        previous = objects
        details = getattr(step, "thread_details", None)
        stacks = step.threads
        if details is not None and (
            not isinstance(details, Mapping)
            or not details
            or details.keys() != {key for key, _ in stacks}
        ):
            raise ValueError(
                "Expected details for exactly the observed threads"
            )
        threads = []
        for key, stack in stacks:
            name = state = None
            if details is not None:
                pair = details[key]
                if not isinstance(pair, tuple) or len(pair) != 2:
                    raise ValueError("Expected a thread name and state pair")
                name, state = pair
                if name is None or state is None:
                    raise ValueError("Missing thread name or state")
            threads.append(
                core.Thread(
                    key, tuple(map(_frame, stack)), name=name, state=state
                )
            )
        statics, declarations = _fields(step.statics)
        kind, position, unit = step.input
        stdout, stderr = step.visible_chunks
        result.append(
            core.Snapshot(
                tuple(threads),
                converted,
                statics,
                capture.InputCursor(kind, position, unit),
                stdout,
                stderr,
                declarations=declarations,
                cause=getattr(step, "cause", ("unknown",)),
                triggering_thread_id=getattr(
                    step, "triggering_thread_id", None
                ),
            )
        )
    return tuple(result)


def adapt(result: Result) -> AdaptedResult:
    """Adapts a Java result in memory without starting a JVM or reading files.

    Args:
        result: A structural result whose observations stay stable throughout
            this call. A capture requires a guest outcome, possibly unknown.

    Returns:
        Request evidence with a validated trace when a capture exists.
        Compilation diagnostics survive even when no guest ran.

    Raises:
        TypeError: A required value has the wrong type.
        ValueError: Observations are malformed or contradict one another.
        AttributeError: A required field is absent.
    """
    messages = result.diagnostics
    quality = result.label_quality
    if not isinstance(messages, tuple) or not all(
        isinstance(message, str) for message in messages
    ):
        raise TypeError("Expected a tuple of diagnostics")
    if quality is not None and not isinstance(quality, str):
        raise TypeError("Expected a label quality description")
    observed = result.guest_outcome
    code = getattr(result, "guest_exit_code", None)
    if observed is None and code is not None:
        raise ValueError("An exit code requires a guest outcome")
    outcome = None
    if observed is not None:
        termination, exception = observed
        outcome = capture.GuestOutcome(termination, exception, code)
    source = result.capture
    trace = None
    if source is not None:
        if outcome is None:
            raise ValueError("A capture requires a guest outcome")
        stdout, out_cut = source.stdout
        stderr, err_cut = source.stderr
        kind, position, unit = source.final_input
        trace = core.Trace(
            "java",
            _steps(source),
            stdout=capture.OutputStream(stdout, out_cut),
            stderr=capture.OutputStream(stderr, err_cut),
            final_input=capture.InputCursor(kind, position, unit),
            completeness=source.completeness,
            stop_reason=source.stop_reason,
            guest_outcome=outcome,
            provenance=source.provenance,
            multithread=getattr(source, "multithread", False),
        )
    return AdaptedResult(trace, messages, quality, outcome)
