"""Modern trace parser, immutable domain IR, and semantic transforms.

Consumes ``cs1302-tracer`` modern JSON (commit ``91c34ec``), validates its
structure, and produces frozen hashable IR snapshots ready for measurement.
Legacy Python Tutor traces are rejected with ``TraceParseError``.
"""

import json
import math
import re
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pycodevis import errors

type StringStyle = Literal["default", "compact", "inline"]
type ArrayOrientation = Literal["horizontal", "vertical"]
type BreakpointLike = int | str

_JAVA_MAX_INT = 2_147_483_647
_ASCII_POSITIVE_INT_RE = re.compile(r"^[0-9]+$")


@dataclass(frozen=True)
class _BreakpointSpec:
    """Internal normalized breakpoint selector (line or ``file:line``)."""

    file: str | None
    line: int

    def format(self) -> str:
        """Return canonical string representation for tracer CLI and caches."""
        if self.file is None:
            return str(self.line)
        return f"{self.file}:{self.line}"


def _normalize_step_file(file_path: str | None) -> str | None:
    """Normalize trace file path to POSIX form without leading ``./``.

    Returns:
        Normalized POSIX file path, or ``None``.
    """
    if file_path is None:
        return None
    norm = file_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _parse_ascii_line_number(
    raw: str, *, allow_neg_one: bool, spec: str
) -> int:
    """Parse a strict ASCII Java ``int`` line number.

    Returns:
        Parsed 1-based line number (or ``-1`` when permitted).

    Raises:
        ValidationError: If ``raw`` is not a valid ASCII integer in range.
    """
    if allow_neg_one and raw == "-1":
        return -1
    if not _ASCII_POSITIVE_INT_RE.fullmatch(raw):
        raise errors.ValidationError(
            f"Invalid breakpoint line number in {spec!r}."
        )
    line = int(raw)
    if line < 1 or line > _JAVA_MAX_INT:
        raise errors.ValidationError(
            f"Breakpoint line must be in 1..{_JAVA_MAX_INT}"
            f"{' or -1' if allow_neg_one else ''}; got {spec!r}."
        )
    return line


def parse_breakpoint_spec(spec: BreakpointLike) -> _BreakpointSpec:
    """Validate and parse an ``int`` or ``str`` breakpoint selector.

    File-qualified selectors match against canonical package-based source paths
    emitted by ``cs1302-tracer`` (for example, ``a/demo/Helper.java:4`` or any
    path-segment suffix such as ``demo/Helper.java:4`` or ``Helper.java:4``).

    Accepts:
    - Positive 1-based Java ``int`` line numbers (``5`` or ``"5"``) matching
      any file.
    - Unqualified final-step sentinel ``-1`` (or ``"-1"``).
    - Bare filenames (``"Helper.java:5"``) or package-path suffixes
      (``"demo/Helper.java:5"``, ``"a/demo/Helper.java:5"``).

    Args:
        spec: Integer line number or breakpoint spec string.

    Returns:
        Normalized ``_BreakpointSpec``.

    Raises:
        ValidationError: If ``spec`` is malformed, ``bool``, ``0``, exceeds
            Java ``int`` range, or uses an unsafe or non-``.java`` file
            selector.
    """
    if isinstance(spec, bool):
        raise errors.ValidationError(
            f"Breakpoint must be int or str, not bool ({spec!r})."
        )
    if isinstance(spec, int):
        if spec == -1 or 1 <= spec <= _JAVA_MAX_INT:
            return _BreakpointSpec(file=None, line=spec)
        raise errors.ValidationError(
            f"Breakpoint line must be in 1..{_JAVA_MAX_INT} or -1; "
            f"got {spec!r}."
        )
    if not isinstance(spec, str):
        raise errors.ValidationError(
            f"Breakpoint must be int or str; got {type(spec).__name__}."
        )

    cleaned = spec.strip()
    if not cleaned:
        raise errors.ValidationError(
            "Breakpoint specification must not be empty."
        )
    if ":" not in cleaned:
        line = _parse_ascii_line_number(cleaned, allow_neg_one=True, spec=spec)
        return _BreakpointSpec(file=None, line=line)

    raw_file_part, raw_line_part = cleaned.rsplit(":", 1)
    raw_file = raw_file_part.strip()
    raw_line = raw_line_part.strip()
    if not raw_file:
        raise errors.ValidationError(
            f"Invalid breakpoint file prefix in {spec!r}."
        )
    if ":" in raw_file:
        raise errors.ValidationError(
            f"Breakpoint file path must not contain ':': {spec!r}."
        )
    if any(
        ord(ch) < 32 or ord(ch) == 127 or ch in "\u0085\u2028\u2029"
        for ch in raw_file
    ):
        raise errors.ValidationError(
            f"Breakpoint file path contains disallowed characters: {spec!r}."
        )
    norm_file = raw_file.replace("\\", "/")
    if norm_file.startswith("/") or "//" in norm_file:
        raise errors.ValidationError(
            f"Breakpoint file path must be relative: {spec!r}."
        )
    segments = norm_file.split("/")
    if any(seg in {"", ".", ".."} for seg in segments):
        raise errors.ValidationError(
            f"Breakpoint file path contains invalid segments: {spec!r}."
        )
    if not norm_file.endswith(".java") or segments[-1] == ".java":
        raise errors.ValidationError(
            f"Breakpoint file path must end with a non-empty '.java' "
            f"filename: {spec!r}."
        )
    line = _parse_ascii_line_number(raw_line, allow_neg_one=False, spec=spec)
    return _BreakpointSpec(file=norm_file, line=line)


def normalize_breakpoints(
    breakpoints: Sequence[BreakpointLike],
) -> tuple[str, ...]:
    """Validate, deduplicate, and canonically sort breakpoint specifications.

    Args:
        breakpoints: Non-empty sequence of ``int`` or ``str`` breakpoint
            selectors (must not be a bare ``str`` or ``bytes``).

    Returns:
        Sorted tuple of canonical breakpoint strings (e.g. ``("5", "Helper.java:5")``).

    Raises:
        ValidationError: If ``breakpoints`` is a bare ``str``/``bytes``, empty,
            or contains any invalid selector.
    """
    if isinstance(breakpoints, (str, bytes, bytearray)):
        raise errors.ValidationError(
            "breakpoints must be a sequence of int/str selectors, not a bare "
            f"{type(breakpoints).__name__}; pass [{breakpoints!r}]."
        )
    if not breakpoints:
        raise errors.ValidationError(
            "breakpoints sequence must be non-empty (pass None for default)."
        )
    specs = {parse_breakpoint_spec(bp) for bp in breakpoints}
    ordered = sorted(
        specs,
        key=lambda s: (0 if s.file is None else 1, s.file or "", s.line),
    )
    return tuple(s.format() for s in ordered)


def step_has_multiple_files(step: Step | PreparedStep) -> bool:
    """Return whether ``step`` belongs to a multi-file trace or call stack."""
    if step.is_multi_file:
        return True
    files = {
        norm for f in step.call_stack if (norm := _normalize_step_file(f.file))
    }
    return len(files) > 1


def format_frame_location(
    frame: StackFrame,
    *,
    include_file: bool,
) -> str:
    """Format a frame header/location label as ``method:line`` or ``file:method:line``.

    Args:
        frame: Stack frame to format.
        include_file: Prefix with ``frame.file`` when present.

    Returns:
        Formatted location string.
    """
    if include_file and frame.file:
        return f"{frame.file}:{frame.method_name}:{frame.line}"
    return f"{frame.method_name}:{frame.line}"


_TERMINAL_SKIP_EVENTS = frozenset((
    "raw_input",
    "mouse_input",
    "instruction_limit_reached",
))
_NON_FINITE_STRINGS = frozenset(("NaN", "Infinity", "-Infinity"))
_TRAILING_BRACKETS_RE = re.compile(r"(?:\[\])+$")
_KNOWN_EMPTY_MAP_SIMPLE_NAMES = frozenset((
    "Map",
    "HashMap",
    "LinkedHashMap",
    "TreeMap",
    "ConcurrentHashMap",
    "Hashtable",
    "EnumMap",
    "WeakHashMap",
    "IdentityHashMap",
    "UnmodifiableMap",
    "SynchronizedMap",
    "CheckedMap",
    "EmptyMap",
    "SingletonMap",
    "Map1",
    "MapN",
))


def utf16_length(text: str) -> int:
    """Compute Java UTF-16 code-unit length safely, including lone surrogates.

    Args:
        text: Python string representing a Java ``String`` payload.

    Returns:
        Number of UTF-16 code units (supplementary code points count as ``2``).
    """
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def _escape_java_codepoint(ch: str, *, for_char: bool) -> str:
    """Format one character as a Java-escaped, XML 1.0-safe sequence.

    Args:
        ch: Single Unicode character.
        for_char: Escape single quotes when ``True``, double quotes otherwise.

    Returns:
        Escaped character representation.
    """
    code = ord(ch)
    simple: dict[str, str] = {
        "\b": "\\b",
        "\t": "\\t",
        "\n": "\\n",
        "\f": "\\f",
        "\r": "\\r",
        "\\": "\\\\",
    }
    if ch in simple:
        return simple[ch]
    if for_char and ch == "'":
        return "\\'"
    if not for_char and ch == '"':
        return '\\"'
    if code < 0x20 or code == 0x7F or 0xD800 <= code <= 0xDFFF:
        return f"\\u{code:04x}"
    return ch


def format_java_char(ch: str) -> str:
    r"""Format a Java ``char`` value as a single-quoted XML 1.0-safe literal.

    Args:
        ch: Single-character string (or raw string payload).

    Returns:
        Single-quoted Java character literal such as ``"'\u0000'"`` or
        ``"'x'"``.
    """
    escaped = "".join(_escape_java_codepoint(c, for_char=True) for c in ch)
    return f"'{escaped}'"


def format_java_string(text: str) -> str:
    """Format a Java ``String`` value as a double-quoted XML 1.0-safe literal.

    Escapes control characters, backslashes, double quotes, and lone UTF-16
    surrogates so SVG ``<text>`` and ``<desc>`` stay valid XML 1.0 while
    preserving Java string semantics.

    Args:
        text: Raw Java string contents.

    Returns:
        Double-quoted Java string literal.
    """
    escaped = "".join(_escape_java_codepoint(c, for_char=False) for c in text)
    return f'"{escaped}"'


def _format_primitive(value: float | bool) -> str:
    """Format a finite primitive scalar using Java-style literal syntax.

    Args:
        value: Finite ``int``, ``float``, or ``bool`` value.

    Returns:
        Formatted display string.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if not value and math.copysign(1.0, value) < 0.0:
            return "-0.0"
        return repr(value)
    return str(value)


def strip_type_prefixes(
    type_name: str,
    prefixes: Sequence[str],
) -> str:
    """Strip package prefixes longest-first at identifier dot boundaries.

    Args:
        type_name: Raw declared or runtime Java type label (may include
            generics and array brackets).
        prefixes: Ordered or unordered package prefixes (e.g.,
            ``("java.lang.",)``).

    Returns:
        Type label with matching package prefixes removed.
    """
    if not type_name or not prefixes:
        return type_name
    normalized = sorted(
        {
            p if p.endswith(".") else f"{p}."
            for p in prefixes
            if p and p.strip()
        },
        key=len,
        reverse=True,
    )
    result = type_name
    for prefix in normalized:
        pattern = re.compile(rf"(?<![A-Za-z0-9_$]){re.escape(prefix)}")
        result = pattern.sub("", result)
    return result


def _simple_class_name(type_name: str) -> str:
    """Extract the simple class name without package, generics, or outer.

    Args:
        type_name: Raw Java type label.

    Returns:
        Unqualified simple class name.
    """
    base = type_name.split("<", 1)[0].strip()
    unqualified = base.rsplit(".", 1)[-1]
    return unqualified.rsplit("$", 1)[-1]


def _is_known_empty_map_type(type_name: str) -> bool:
    """Return whether ``type_name`` identifies a standard Java ``Map`` type."""
    simple = _simple_class_name(type_name)
    if simple in _KNOWN_EMPTY_MAP_SIMPLE_NAMES:
        return True
    base = type_name.split("<", 1)[0].strip()
    return base.startswith("java.util.") and simple.endswith("Map")


def _array_dimensions(type_name: str) -> int:
    """Count trailing ``[]`` array dimensions in ``type_name``.

    Args:
        type_name: Array type string.

    Returns:
        Number of trailing ``[]`` pairs.
    """
    match = _TRAILING_BRACKETS_RE.search(type_name.strip())
    return 0 if match is None else len(match.group(0)) // 2


@dataclass(frozen=True)
class ModelOptions:
    """Presentation and filtering options applied by ``prepare_step``.

    Attributes:
        string_style: How ``String`` heap objects are presented
            (``"default"``, ``"compact"``, or ``"inline"``).
        array_orientation: Base orientation for 1D arrays (``"horizontal"`` or
            ``"vertical"``).
        alternate_array_orientations: Flip orientation on even-dimensional
            arrays (2D, 4D, ...).
        array_orientations: Per-heap-ID orientation overrides as
            ``((heap_id, orientation), ...)``.
        include_types: Retain declared type labels on stack/static/field rows.
        strip_type_prefixes: Package prefixes stripped from displayed type
            labels.
        include_enum_static_fields: Keep enum ``$VALUES`` and enum constants
            in ``statics`` when ``True``; filter them when ``False``.
        include_unreachable_heap_objects: Keep heap objects that are not
            transitively reachable via structured ``ObjectRef`` edges from
            retained stack frame locals or retained static fields when
            ``True``; prune them when ``False`` (default).
    """

    string_style: StringStyle = "default"
    array_orientation: ArrayOrientation = "horizontal"
    alternate_array_orientations: bool = False
    array_orientations: tuple[tuple[str, ArrayOrientation], ...] = ()
    include_types: bool = True
    strip_type_prefixes: tuple[str, ...] = ("java.lang.",)
    include_enum_static_fields: bool = False
    include_unreachable_heap_objects: bool = False


@dataclass(frozen=True)
class NullValue:
    """Represents Java ``null``."""

    display: str = "null"


@dataclass(frozen=True)
class PrimitiveValue:
    """Represents a finite Java primitive scalar (``int``, ``float``, ``bool``).

    Attributes:
        raw: Python ``int``, finite ``float``, or ``bool`` value.
        display: Java-formatted display text.
    """

    raw: float | bool
    display: str


@dataclass(frozen=True)
class CharValue:
    """Represents a Java ``char`` primitive value.

    Attributes:
        raw: Raw single-character string.
        display: Single-quoted, Java-escaped XML 1.0-safe literal.
    """

    raw: str
    display: str


@dataclass(frozen=True)
class SpecialFloatValue:
    """Represents a non-finite IEEE-754 float (``NaN``, ``Infinity``, etc.).

    Confining non-finite floats to a string-carrying dataclass keeps all IR
    objects hashable with reflexive equality.

    Attributes:
        text: One of ``"NaN"``, ``"Infinity"``, or ``"-Infinity"``.
    """

    text: Literal["NaN", "Infinity", "-Infinity"]

    @property
    def display(self) -> str:
        """Display text matching Java ``Double.toString``."""
        return self.text


@dataclass(frozen=True)
class InlineStringValue:
    """Represents an inlined ``String`` literal (``string_style="inline"``).

    Attributes:
        raw: Unescaped Java string contents.
        display: Double-quoted, Java-escaped XML 1.0-safe literal.
    """

    raw: str
    display: str


@dataclass(frozen=True)
class CompactStringRef:
    """Represents a compact string reference (``string_style="compact"``).

    Attributes:
        target_id: Original String heap object ID shown inside the value box.
        raw: Unescaped Java string contents.
        display: Double-quoted, Java-escaped XML 1.0-safe literal.
    """

    target_id: str
    raw: str
    display: str


@dataclass(frozen=True)
class ObjectRef:
    """Represents a reference to a heap object.

    Attributes:
        target_id: Opaque stringified heap object ID.
    """

    target_id: str


type Value = (
    NullValue
    | PrimitiveValue
    | CharValue
    | SpecialFloatValue
    | InlineStringValue
    | CompactStringRef
    | ObjectRef
)


@dataclass(frozen=True)
class Variable:
    """Single variable, static field, or object field entry.

    Attributes:
        name: Variable or field name (or ``<binaryClass>.<field>`` for
            statics).
        type_name: Declared type label, or ``None`` if absent.
        value: Decoded immutable ``Value``.
        is_final: Whether the declaration is ``final``.
    """

    name: str
    type_name: str | None
    value: Value
    is_final: bool = False


@dataclass(frozen=True)
class MapEntry:
    """Single key-value entry inside a modern ``MapObject``.

    Attributes:
        key_label: Literal string key label from the tracer (never parsed as a
            structured reference).
        value: Decoded entry value.
    """

    key_label: str
    value: Value


@dataclass(frozen=True)
class InstanceObject:
    """Ordinary Java object, record, or enum instance on the heap.

    Attributes:
        id: Opaque string heap ID.
        type_name: Runtime class label (enum instances end with ``.<CONST>``).
        fields: Ordered tuple of instance fields (preserving shadowed names).
    """

    id: str
    type_name: str
    fields: tuple[Variable, ...]


@dataclass(frozen=True)
class MapObject:
    """Java ``Map`` heap object serialized as synthetic ``entry`` fields.

    Attributes:
        id: Opaque string heap ID.
        type_name: Runtime map class label.
        entries: Ordered tuple of literal-key ``MapEntry`` records.
    """

    id: str
    type_name: str
    entries: tuple[MapEntry, ...]


@dataclass(frozen=True)
class ArrayObject:
    """Java array heap object (``type_name`` ends with ``[]``).

    Attributes:
        id: Opaque string heap ID.
        type_name: Runtime array type label (e.g., ``"int[][]"``).
        elements: Ordered tuple of array elements.
        orientation: Resolved display orientation (``"horizontal"`` or
            ``"vertical"``).
    """

    id: str
    type_name: str
    elements: tuple[Value, ...]
    orientation: ArrayOrientation = "horizontal"


@dataclass(frozen=True)
class CollectionObject:
    """Java non-array collection (``List``, ``Set``, etc.) on the heap.

    Attributes:
        id: Opaque string heap ID.
        type_name: Runtime collection class label.
        elements: Ordered tuple of captured elements.
    """

    id: str
    type_name: str
    elements: tuple[Value, ...]


@dataclass(frozen=True)
class StringObject:
    """Separate ``java.lang.String`` heap object.

    Attributes:
        id: Opaque string heap ID.
        type_name: Runtime type label (typically ``"String"``).
        raw: Unescaped Java string contents.
        display: Double-quoted, Java-escaped XML 1.0-safe literal.
        utf16_len: Java UTF-16 code-unit length.
    """

    id: str
    type_name: str
    raw: str
    display: str
    utf16_len: int


@dataclass(frozen=True)
class BoxObject:
    """Boxed primitive wrapper (``Integer``, ``Double``, ``Character``, etc.).

    Attributes:
        id: Opaque string heap ID.
        type_name: Wrapper runtime class label.
        value: Decoded primitive, char, or special-float value.
    """

    id: str
    type_name: str
    value: Value


@dataclass(frozen=True)
class FallbackObject:
    """Fallback box for deferred or future modern ``kind`` values.

    Attributes:
        id: Opaque string heap ID.
        type_name: Runtime type label.
        kind: Original tracer ``kind`` string (e.g., ``"color"``,
            ``"lambda"``).
        summary: Escaped text summary (hex color, SAM text, etc.).
        fields: Optional nested fields preserving any object references.
    """

    id: str
    type_name: str
    kind: str
    summary: str
    fields: tuple[Variable, ...] = ()


type HeapObject = (
    InstanceObject
    | MapObject
    | ArrayObject
    | CollectionObject
    | StringObject
    | BoxObject
    | FallbackObject
)


@dataclass(frozen=True)
class StackFrame:
    """Single call-stack frame ordered oldest-to-newest (``main`` first).

    Attributes:
        call_id: Monotonic invocation identity.
        method_name: Method name.
        line: 1-based source line number for this frame.
        file: Optional source file path.
        is_highlighted: ``True`` for the active topmost invocation.
        locals: Ordered tuple of visible locals (with ``this`` first when
            present).
    """

    call_id: int
    method_name: str
    line: int
    file: str | None
    is_highlighted: bool
    locals: tuple[Variable, ...]


@dataclass(frozen=True)
class Step:
    """Parsed modern execution snapshot before presentation transforms.

    Attributes:
        step_number: 1-based step index.
        line: 1-based current source line.
        file: Optional current source file path.
        event: Event tag (typically ``"step_line"``).
        method: Active method name.
        call_stack: Call frames ordered oldest-to-newest (``main`` at ``0``).
        statics: Ordered static field declarations.
        heap: Ordered tuple of ``(heap_id, HeapObject)`` pairs.
    """

    step_number: int
    line: int
    file: str | None
    event: str
    method: str
    call_stack: tuple[StackFrame, ...]
    statics: tuple[Variable, ...]
    heap: tuple[tuple[str, HeapObject], ...]
    is_multi_file: bool = False

    def heap_map(self) -> dict[str, HeapObject]:
        """Return a fresh dictionary lookup view of ``heap``.

        Returns:
            Dictionary mapping opaque string heap IDs to ``HeapObject``s.
        """
        return dict(self.heap)


@dataclass(frozen=True)
class Trace:
    """Parsed modern trace document.

    Attributes:
        code: Original Java source string (or raw encoded bundle text).
        steps: Ordered tuple of rendered snapshots.
        stdin: Guest standard input string.
        entry_file: Optional entry source filename.
        sources: Ordered ``(relative_path, source_text)`` pairs emitted by the
            tracer when present.
    """

    code: str
    steps: tuple[Step, ...]
    stdin: str = ""
    entry_file: str | None = None
    sources: tuple[tuple[str, str], ...] = ()

    def sources_map(self) -> dict[str, str]:
        """Return a fresh dictionary lookup view of ``sources``.

        Returns:
            Dictionary mapping relative source filenames to source text.
        """
        return dict(self.sources)


@dataclass(frozen=True)
class PreparedStep:
    """Presentation-ready snapshot after filtering, string, and array passes.

    Attributes:
        step_number: 1-based step index.
        line: 1-based source line.
        file: Optional source filename.
        call_stack: Transformed call frames (oldest-to-newest).
        statics: Filtered and prefix-stripped static fields.
        heap: Transformed, ordered ``(heap_id, HeapObject)`` pairs.
        include_types: Whether declared type labels are visible.
    """

    step_number: int
    line: int
    file: str | None
    call_stack: tuple[StackFrame, ...]
    statics: tuple[Variable, ...]
    heap: tuple[tuple[str, HeapObject], ...]
    include_types: bool
    is_multi_file: bool = False

    def heap_map(self) -> dict[str, HeapObject]:
        """Return a fresh dictionary lookup view of ``heap``.

        Returns:
            Dictionary mapping opaque string heap IDs to ``HeapObject``s.
        """
        return dict(self.heap)


def _decode_value(raw: Any, *, declared_type: str | None = None) -> Value:
    """Decode one JSON value from modern format into an immutable ``Value``.

    Args:
        raw: Decoded JSON scalar, ``{"ref": id}``, or ``None``.
        declared_type: Optional Java type hint for ``char`` and special floats.

    Returns:
        Decoded immutable ``Value``.

    Raises:
        TraceParseError: If ``raw`` uses an unsupported JSON structure.
    """
    if raw is None:
        return NullValue()
    if isinstance(raw, dict):
        if "ref" in raw:
            ref_id = raw["ref"]
            if ref_id is None:
                return NullValue()
            return ObjectRef(target_id=str(ref_id))
        raise errors.TraceParseError(
            f"Unsupported object value in modern trace: {raw!r}"
        )
    if isinstance(raw, bool):
        return PrimitiveValue(raw=raw, display=_format_primitive(raw))
    if isinstance(raw, int):
        return PrimitiveValue(raw=raw, display=_format_primitive(raw))
    if isinstance(raw, float):
        if math.isnan(raw):
            return SpecialFloatValue("NaN")
        if math.isinf(raw):
            return SpecialFloatValue("Infinity" if raw > 0 else "-Infinity")
        return PrimitiveValue(raw=raw, display=_format_primitive(raw))
    if isinstance(raw, str):
        base_type = _simple_class_name(declared_type) if declared_type else None
        if base_type in {"char", "Character"}:
            return CharValue(raw=raw, display=format_java_char(raw))
        if base_type in {"float", "double", "Float", "Double"}:
            if raw == "NaN":
                return SpecialFloatValue("NaN")
            if raw == "Infinity":
                return SpecialFloatValue("Infinity")
            if raw == "-Infinity":
                return SpecialFloatValue("-Infinity")
        return InlineStringValue(raw=raw, display=format_java_string(raw))
    raise errors.TraceParseError(
        f"Unsupported value type {type(raw).__name__} in modern trace."
    )


def _parse_variable(
    raw: Any,
    *,
    name_override: str | None = None,
) -> Variable:
    """Parse one modern ``Variable`` object (omitted ``value`` -> null).

    Args:
        raw: Decoded JSON variable mapping.
        name_override: Optional override name for the variable.

    Returns:
        Parsed ``Variable`` record.

    Raises:
        TraceParseError: If ``raw`` is not a valid variable mapping.
    """
    if not isinstance(raw, Mapping):
        raise errors.TraceParseError(
            f"Expected variable object; got {type(raw).__name__}."
        )
    raw_name = raw.get("name")
    if name_override is not None:
        name = name_override
    elif isinstance(raw_name, str):
        name = raw_name
    else:
        raise errors.TraceParseError("Variable entry missing string 'name'.")
    raw_type = raw.get("type")
    type_name = str(raw_type) if raw_type is not None else None
    value = _decode_value(raw.get("value", None), declared_type=type_name)
    is_final = bool(raw.get("final", False))
    return Variable(
        name=name,
        type_name=type_name,
        value=value,
        is_final=is_final,
    )


def _parse_heap_object(id_str: str, raw: Any) -> HeapObject:
    """Parse one modern ``HeapObject`` entry.

    Args:
        id_str: String heap key from the step's ``heap`` object.
        raw: Decoded JSON heap object mapping.

    Returns:
        Parsed ``HeapObject`` variant.

    Raises:
        TraceParseError: If ``raw`` violates modern heap object structure.
    """
    if not isinstance(raw, Mapping):
        raise errors.TraceParseError(
            f"Heap entry {id_str!r} must be an object."
        )
    obj_id = str(raw.get("id", id_str))
    type_name = str(raw.get("type") or "Object")
    kind = str(raw.get("kind") or "object")

    if kind == "string":
        raw_text = "" if raw.get("value") is None else str(raw.get("value"))
        return StringObject(
            id=obj_id,
            type_name=type_name,
            raw=raw_text,
            display=format_java_string(raw_text),
            utf16_len=utf16_length(raw_text),
        )

    if kind == "array":
        raw_elements = raw.get("elements")
        if raw_elements is None:
            raw_elements = []
        if not isinstance(raw_elements, list):
            raise errors.TraceParseError(
                f"Heap array {obj_id!r} has non-list 'elements'."
            )
        elem_type: str | None = None
        if type_name.endswith("[]"):
            elem_type = type_name[:-2]
        elements = tuple(
            _decode_value(elem, declared_type=elem_type)
            for elem in raw_elements
        )
        if type_name.endswith("[]"):
            return ArrayObject(
                id=obj_id,
                type_name=type_name,
                elements=elements,
            )
        return CollectionObject(
            id=obj_id,
            type_name=type_name,
            elements=elements,
        )

    if kind == "box":
        val = _decode_value(raw.get("value", None), declared_type=type_name)
        return BoxObject(id=obj_id, type_name=type_name, value=val)

    if kind == "object":
        raw_fields = raw.get("fields")
        if raw_fields is None:
            raw_fields = []
        if not isinstance(raw_fields, list):
            raise errors.TraceParseError(
                f"Heap object {obj_id!r} has non-list 'fields'."
            )
        parsed_fields = tuple(_parse_variable(f) for f in raw_fields)
        if parsed_fields and all(f.type_name == "entry" for f in parsed_fields):
            return MapObject(
                id=obj_id,
                type_name=type_name,
                entries=tuple(
                    MapEntry(key_label=f.name, value=f.value)
                    for f in parsed_fields
                ),
            )
        if not parsed_fields and _is_known_empty_map_type(type_name):
            return MapObject(id=obj_id, type_name=type_name, entries=())
        return InstanceObject(
            id=obj_id,
            type_name=type_name,
            fields=parsed_fields,
        )

    # Deferred or future kinds ("color", "lambda", etc.) -> safe FallbackObject.
    summary_raw = raw.get("sam") if kind == "lambda" else raw.get("value")
    summary = (
        ""
        if summary_raw is None
        else format_java_string(str(summary_raw))[1:-1]
    )
    fallback_fields: tuple[Variable, ...] = ()
    raw_fields = raw.get("fields")
    if isinstance(raw_fields, list):
        fallback_fields = tuple(_parse_variable(f) for f in raw_fields)
    return FallbackObject(
        id=obj_id,
        type_name=type_name,
        kind=kind,
        summary=summary,
        fields=fallback_fields,
    )


def _parse_step(raw: Any, default_step_num: int) -> Step:
    """Parse one modern ``Step`` object preserving oldest-to-newest stack.

    Args:
        raw: Decoded JSON step mapping.
        default_step_num: Fallback 1-based step index when ``step`` is absent.

    Returns:
        Parsed ``Step`` snapshot.

    Raises:
        TraceParseError: If required step structures have invalid types.
    """
    if not isinstance(raw, Mapping):
        raise errors.TraceParseError(
            f"Expected step object; got {type(raw).__name__}."
        )
    step_num = int(raw.get("step", default_step_num))
    line = int(raw.get("line", 0))
    raw_file = raw.get("file")
    step_file = str(raw_file) if raw_file is not None else None
    event = str(raw.get("event") or "step_line")
    method = str(raw.get("method") or "")

    raw_heap = raw.get("heap") or {}
    if not isinstance(raw_heap, Mapping):
        raise errors.TraceParseError("Step 'heap' must be an object.")
    heap_pairs = tuple(
        (str(k), _parse_heap_object(str(k), v)) for k, v in raw_heap.items()
    )
    heap_lookup = dict(heap_pairs)

    raw_stack = raw.get("callStack") or []
    if not isinstance(raw_stack, list):
        raise errors.TraceParseError("Step 'callStack' must be a list.")
    frames: list[StackFrame] = []
    stack_len = len(raw_stack)
    for idx, raw_frame in enumerate(raw_stack):
        if not isinstance(raw_frame, Mapping):
            raise errors.TraceParseError("Stack frame must be an object.")
        raw_locals = raw_frame.get("locals") or []
        if not isinstance(raw_locals, list):
            raise errors.TraceParseError("Frame 'locals' must be a list.")
        parsed_locals: list[Variable] = []
        raw_this = raw_frame.get("this")
        receiver_id: str | None = None
        if isinstance(raw_this, Mapping) and raw_this.get("ref") is not None:
            receiver_id = str(raw_this["ref"])
            receiver_type: str | None = None
            if receiver_id in heap_lookup:
                receiver_type = heap_lookup[receiver_id].type_name
            else:
                for loc in raw_locals:
                    if isinstance(loc, Mapping) and loc.get("name") == "this":
                        loc_t = loc.get("type")
                        receiver_type = (
                            str(loc_t) if loc_t is not None else None
                        )
                        break
            parsed_locals.append(
                Variable(
                    name="this",
                    type_name=receiver_type,
                    value=ObjectRef(target_id=receiver_id),
                    is_final=False,
                )
            )
        for loc in raw_locals:
            var = _parse_variable(loc)
            if var.name == "this" and receiver_id is not None:
                continue
            parsed_locals.append(var)

        is_highlighted = raw_frame.get("isHighlighted")
        highlighted = (
            bool(is_highlighted)
            if is_highlighted is not None
            else idx == stack_len - 1
        )
        frame_file = raw_frame.get("file")
        frames.append(
            StackFrame(
                call_id=int(raw_frame.get("callId", idx)),
                method_name=str(raw_frame.get("methodName") or "main"),
                line=int(raw_frame.get("line", line)),
                file=str(frame_file) if frame_file is not None else None,
                is_highlighted=highlighted,
                locals=tuple(parsed_locals),
            )
        )

    raw_statics = raw.get("statics") or []
    if not isinstance(raw_statics, list):
        raise errors.TraceParseError("Step 'statics' must be a list.")
    statics: list[Variable] = []
    for entry in raw_statics:
        if not isinstance(entry, Mapping):
            raise errors.TraceParseError("Static entry must be an object.")
        if "name" in entry:
            statics.append(_parse_variable(entry))
        elif "className" in entry and isinstance(entry.get("fields"), list):
            cls_name = str(entry["className"])
            for field_raw in entry["fields"]:
                field_var = _parse_variable(field_raw)
                qualified = (
                    f"{cls_name}.{field_var.name}"
                    if cls_name
                    else field_var.name
                )
                statics.append(
                    Variable(
                        name=qualified,
                        type_name=field_var.type_name,
                        value=field_var.value,
                        is_final=field_var.is_final,
                    )
                )
        else:
            raise errors.TraceParseError(
                f"Unrecognized static entry shape: {entry!r}"
            )

    return Step(
        step_number=step_num,
        line=line,
        file=step_file,
        event=event,
        method=method,
        call_stack=tuple(frames),
        statics=tuple(statics),
        heap=heap_pairs,
    )


def parse_modern_trace(raw: str | Mapping[str, Any]) -> Trace:
    """Parse and validate a ``cs1302-tracer`` modern format JSON payload.

    Accepts both chronological ``steps`` payloads and ``breakpoints``-keyed
    modern payloads, ordering breakpoint keys numerically ascending. Rejects
    legacy Python Tutor traces with ``TraceParseError``.

    Args:
        raw: JSON string or already-decoded dictionary.

    Returns:
        Frozen ``Trace`` domain object.

    Raises:
        TraceParseError: If the payload is invalid JSON, uses legacy PyTutor
            format, or violates modern trace structure.
    """
    data: Any
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise errors.TraceParseError(f"Invalid trace JSON: {exc}") from exc
    elif isinstance(raw, Mapping):
        data = raw
    else:
        raise errors.TraceParseError(
            f"Expected JSON string or mapping; got {type(raw).__name__}."
        )

    if not isinstance(data, Mapping):
        raise errors.TraceParseError("Trace root must be a JSON object.")
    if "trace" in data and isinstance(data["trace"], list):
        raise errors.TraceParseError(
            "Legacy Python Tutor trace format ('trace' array) is not "
            "supported; generate a modern trace (--format=modern)."
        )

    fmt = data.get("format")
    if fmt is not None and fmt != "modern":
        raise errors.TraceParseError(
            f"Unsupported trace format {fmt!r}; expected 'modern'."
        )

    raw_steps: list[Any] = []
    if isinstance(data.get("steps"), list):
        raw_steps = list(data["steps"])
    elif isinstance(data.get("breakpoints"), Mapping):
        bp_map = data["breakpoints"]

        def _bp_sort_key(item: tuple[Any, Any]) -> tuple[int, str, int]:
            key_str = str(item[0])
            try:
                return (0, "", int(key_str))
            except ValueError:
                if ":" in key_str:
                    f_part, l_part = key_str.rsplit(":", 1)
                    try:
                        return (1, f_part, int(l_part))
                    except ValueError:
                        pass
                return (2, key_str, 0)

        for _bp_key, bp_val in sorted(bp_map.items(), key=_bp_sort_key):
            if isinstance(bp_val, list):
                raw_steps.extend(bp_val)
            elif isinstance(bp_val, Mapping):
                raw_steps.append(bp_val)
            else:
                raise errors.TraceParseError(
                    f"Invalid breakpoint value type: {type(bp_val).__name__}."
                )
        if raw_steps and all(
            isinstance(s, Mapping)
            and isinstance(s.get("step"), int)
            and not isinstance(s.get("step"), bool)
            for s in raw_steps
        ):
            raw_steps.sort(key=lambda s: int(s["step"]))
    else:
        raise errors.TraceParseError(
            "Modern trace must contain a 'steps' list or 'breakpoints' object."
        )

    parsed_steps = [
        _parse_step(step_raw, idx + 1) for idx, step_raw in enumerate(raw_steps)
    ]
    while parsed_steps and parsed_steps[-1].event in _TERMINAL_SKIP_EVENTS:
        parsed_steps.pop()

    raw_sources = data.get("sources")
    parsed_sources: tuple[tuple[str, str], ...] = ()
    if raw_sources is not None:
        if not isinstance(raw_sources, Mapping):
            raise errors.TraceParseError(
                "Trace 'sources' field must be an object mapping paths to strings."
            )
        src_pairs: list[tuple[str, str]] = []
        for s_key, s_val in raw_sources.items():
            if not isinstance(s_key, str) or not isinstance(s_val, str):
                raise errors.TraceParseError(
                    "Trace 'sources' entries must map strings to strings."
                )
            src_pairs.append((s_key, s_val))
        parsed_sources = tuple(src_pairs)

    entry_file = data.get("entryFile")
    all_trace_files: set[str] = {
        norm for key, _ in parsed_sources if (norm := _normalize_step_file(key))
    }
    if entry_file is not None and (
        entry_norm := _normalize_step_file(str(entry_file))
    ):
        all_trace_files.add(entry_norm)
    for st in parsed_steps:
        if st_norm := _normalize_step_file(st.file):
            all_trace_files.add(st_norm)
        for fr in st.call_stack:
            if fr_norm := _normalize_step_file(fr.file):
                all_trace_files.add(fr_norm)
    trace_is_multi_file = len(all_trace_files) > 1
    if trace_is_multi_file:
        parsed_steps = [
            Step(
                step_number=st.step_number,
                line=st.line,
                file=st.file,
                event=st.event,
                method=st.method,
                call_stack=st.call_stack,
                statics=st.statics,
                heap=st.heap,
                is_multi_file=True,
            )
            for st in parsed_steps
        ]

    return Trace(
        code=str(data.get("code") or ""),
        steps=tuple(parsed_steps),
        stdin=str(data.get("stdin") or ""),
        entry_file=str(entry_file) if entry_file is not None else None,
        sources=parsed_sources,
    )


def _breakpoint_matches_step(
    spec: _BreakpointSpec,
    step: Step,
    *,
    is_last_step: bool,
) -> bool:
    """Return whether ``step`` matches ``spec`` using tracer matching rules."""
    if spec.file is None and spec.line == -1:
        return is_last_step
    if step.line != spec.line:
        return False
    if spec.file is None:
        return True
    step_file = _normalize_step_file(step.file)
    if step_file is None:
        return False
    return step_file == spec.file or step_file.endswith(f"/{spec.file}")


def select_steps(
    trace: Trace,
    *,
    breakpoints: Sequence[BreakpointLike] | None = None,
    all_steps: bool = False,
) -> tuple[Step, ...]:
    """Select one or more steps from ``trace`` according to breakpoint rules.

    Mirrors ``cs1302-tracer`` matching rules:
    - Unqualified ``5`` matches line 5 in every file.
    - Bare ``"Helper.java:5"`` or suffix ``"demo/Helper.java:5"`` matches any
      canonical source path equal to or ending with ``/<spec>``.
    - Unqualified ``-1`` matches the final step.
    - Retains steps matching at least one requested breakpoint (unreached
      branch breakpoints are allowed as long as at least one matches).

    Args:
        trace: Parsed ``Trace`` document.
        breakpoints: Optional non-empty sequence of ``int`` or ``str``
            breakpoint specs.
        all_steps: When ``True``, retain every matching step (or every step in
            ``trace`` when ``breakpoints`` is ``None``). When ``False`` and
            ``breakpoints`` is specified, retain the last occurrence of each
            matched ``(file, line)`` location in execution order.

    Returns:
        Non-empty tuple of selected ``Step`` objects.

    Raises:
        TraceParseError: If ``trace`` has no steps or no steps match
            ``breakpoints``.
        ValidationError: If ``breakpoints`` is a bare ``str``/``bytes``, empty,
            or contains any invalid selector.
    """
    if not trace.steps:
        raise errors.TraceParseError("Trace contains no renderable steps.")

    if breakpoints is None:
        return trace.steps if all_steps else (trace.steps[-1],)

    normalized = normalize_breakpoints(breakpoints)
    specs = tuple(parse_breakpoint_spec(bp) for bp in normalized)

    last_idx = len(trace.steps) - 1
    if all_steps:
        matched = tuple(
            step
            for idx, step in enumerate(trace.steps)
            if any(
                _breakpoint_matches_step(
                    spec, step, is_last_step=(idx == last_idx)
                )
                for spec in specs
            )
        )
    else:
        last_by_loc: dict[tuple[str | None, int], int] = {}
        for idx, step in enumerate(trace.steps):
            is_last = idx == last_idx
            if any(
                _breakpoint_matches_step(spec, step, is_last_step=is_last)
                for spec in specs
            ):
                last_by_loc[_normalize_step_file(step.file), step.line] = idx
        matched = tuple(
            trace.steps[idx] for idx in sorted(last_by_loc.values())
        )

    if not matched:
        raise errors.TraceParseError(
            f"No trace steps matched breakpoints {list(normalized)}."
        )
    return matched


def _direct_refs_from_value(value: Value) -> tuple[str, ...]:
    """Return any direct heap reference IDs carried by ``value``."""
    if isinstance(value, ObjectRef):
        return (value.target_id,)
    return ()


def _direct_refs_from_object(obj: HeapObject) -> list[str]:
    """Return all direct outgoing heap reference IDs from ``obj``."""
    refs: list[str] = []
    if isinstance(obj, InstanceObject):
        for field in obj.fields:
            if isinstance(field.value, ObjectRef):
                refs.append(field.value.target_id)
    elif isinstance(obj, MapObject):
        for entry in obj.entries:
            if isinstance(entry.value, ObjectRef):
                refs.append(entry.value.target_id)
    elif isinstance(obj, (ArrayObject, CollectionObject)):
        for elem in obj.elements:
            if isinstance(elem, ObjectRef):
                refs.append(elem.target_id)
    elif isinstance(obj, BoxObject):
        if isinstance(obj.value, ObjectRef):
            refs.append(obj.value.target_id)
    elif isinstance(obj, FallbackObject):
        for field in obj.fields:
            if isinstance(field.value, ObjectRef):
                refs.append(field.value.target_id)
    return refs


def _collect_root_refs(
    statics: tuple[Variable, ...],
    call_stack: tuple[StackFrame, ...],
) -> list[str]:
    """Collect direct heap reference IDs from ``statics`` and ``call_stack``.

    Returns:
        List of target heap IDs referenced by ``statics`` and frame locals.
    """
    roots: list[str] = []
    for var in statics:
        if isinstance(var.value, ObjectRef):
            roots.append(var.value.target_id)
    for frame in call_stack:
        for var in frame.locals:
            if isinstance(var.value, ObjectRef):
                roots.append(var.value.target_id)
    return roots


def _reachable_from(
    roots: Sequence[str],
    heap_map: Mapping[str, HeapObject],
) -> set[str]:
    """Compute BFS reachable heap IDs starting from ``roots``.

    Args:
        roots: Starting heap object IDs.
        heap_map: Lookup mapping from heap ID to ``HeapObject``.

    Returns:
        Set of reachable heap IDs present in ``heap_map``.
    """
    visited: set[str] = set()
    queue: deque[str] = deque()
    for root in roots:
        if root in heap_map and root not in visited:
            visited.add(root)
            queue.append(root)
    while queue:
        cur = queue.popleft()
        for nxt in _direct_refs_from_object(heap_map[cur]):
            if nxt in heap_map and nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def _prune_unreachable_heap(
    statics: tuple[Variable, ...],
    call_stack: tuple[StackFrame, ...],
    heap_pairs: tuple[tuple[str, HeapObject], ...],
) -> tuple[tuple[str, HeapObject], ...]:
    """Keep only heap entries transitively reachable from visible roots.

    Reachability is defined over structured ``ObjectRef`` edges starting from
    retained ``statics`` and ``call_stack`` locals. Original heap pair order is
    preserved.

    Args:
        statics: Retained step static field declarations.
        call_stack: Step call-stack frames.
        heap_pairs: Step heap ``(id, HeapObject)`` pairs.

    Returns:
        Filtered ``heap_pairs`` tuple containing only reachable entries.
    """
    if not heap_pairs:
        return ()
    roots = _collect_root_refs(statics, call_stack)
    if not roots:
        return ()
    heap_map = dict(heap_pairs)
    reachable = _reachable_from(roots, heap_map)
    if len(reachable) == len(heap_map) and len(heap_map) == len(heap_pairs):
        return heap_pairs
    return tuple(
        (obj_id, obj) for obj_id, obj in heap_pairs if obj_id in reachable
    )


def _filter_enum_statics(
    statics: tuple[Variable, ...],
    call_stack: tuple[StackFrame, ...],
    heap_pairs: tuple[tuple[str, HeapObject], ...],
    *,
    prune_heap: bool = True,
) -> tuple[tuple[Variable, ...], tuple[tuple[str, HeapObject], ...]]:
    """Filter ``$VALUES`` and enum constants on verified enum classes.

    When ``prune_heap`` is ``True``, removes only heap objects that were
    reachable exclusively through the stripped enum statics, preserving
    unrelated unreachable heap entries. When ``prune_heap`` is ``False``,
    returns ``heap_pairs`` unchanged so a subsequent reachability pass can
    prune in a single BFS.

    Args:
        statics: Step static field declarations.
        call_stack: Step call-stack frames.
        heap_pairs: Step heap ``(id, HeapObject)`` pairs.
        prune_heap: Whether to run enum-exclusive heap pruning here.

    Returns:
        Tuple ``(filtered_statics, pruned_heap_pairs)``.
    """
    enum_owners: set[str] = set()
    for var in statics:
        if "." in var.name:
            owner, field_name = var.name.rsplit(".", 1)
            if field_name == "$VALUES":
                enum_owners.add(owner)

    if not enum_owners:
        return (statics, heap_pairs)

    heap_map = dict(heap_pairs)
    kept_statics: list[Variable] = []
    removed_roots: list[str] = []
    for var in statics:
        if "." in var.name:
            owner, field_name = var.name.rsplit(".", 1)
            if owner in enum_owners:
                if field_name == "$VALUES":
                    removed_roots.extend(_direct_refs_from_value(var.value))
                    continue
                if var.is_final and isinstance(var.value, ObjectRef):
                    target = heap_map.get(var.value.target_id)
                    if target is not None and target.type_name.endswith(
                        f".{field_name}"
                    ):
                        removed_roots.append(var.value.target_id)
                        continue
        kept_statics.append(var)

    if not prune_heap or not removed_roots:
        return (tuple(kept_statics), heap_pairs)

    kept_roots = _collect_root_refs(tuple(kept_statics), call_stack)
    still_reachable = _reachable_from(kept_roots, heap_map)
    removed_subgraph = _reachable_from(removed_roots, heap_map)
    # Keep any heap node reachable from an unrelated non-removed heap root.
    unrelated_roots = [
        obj_id
        for obj_id, _ in heap_pairs
        if obj_id not in removed_subgraph and obj_id not in still_reachable
    ]
    unrelated_reachable = _reachable_from(unrelated_roots, heap_map)
    to_prune = removed_subgraph - still_reachable - unrelated_reachable

    pruned_heap = tuple(
        (obj_id, obj) for obj_id, obj in heap_pairs if obj_id not in to_prune
    )
    return (tuple(kept_statics), pruned_heap)


def _rewrite_value_for_strings(
    value: Value,
    string_map: Mapping[str, StringObject],
    style: StringStyle,
) -> Value:
    """Rewrite references to ``StringObject`` for ``compact``/``inline``.

    Args:
        value: Decoded ``Value``.
        string_map: Mapping of String heap IDs to ``StringObject``s.
        style: Active ``StringStyle``.

    Returns:
        Rewritten ``Value`` (or unchanged ``value``).
    """
    if style == "default" or not isinstance(value, ObjectRef):
        return value
    target = string_map.get(value.target_id)
    if target is None:
        return value
    if style == "compact":
        return CompactStringRef(
            target_id=target.id,
            raw=target.raw,
            display=target.display,
        )
    return InlineStringValue(raw=target.raw, display=target.display)


def _resolve_array_orientation(
    obj: ArrayObject,
    options: ModelOptions,
    override_map: Mapping[str, ArrayOrientation],
) -> ArrayOrientation:
    """Resolve array orientation: per-ID > alternating parity > base.

    Args:
        obj: Target ``ArrayObject``.
        options: Active ``ModelOptions``.
        override_map: Per-heap-ID orientation override mapping.

    Returns:
        Resolved ``ArrayOrientation``.
    """
    override = override_map.get(obj.id)
    if override is not None:
        return override
    base = options.array_orientation
    if options.alternate_array_orientations:
        dims = _array_dimensions(obj.type_name)
        if dims > 0 and dims % 2 == 0:
            return "vertical" if base == "horizontal" else "horizontal"
    return base


def prepare_step(step: Step, options: ModelOptions) -> PreparedStep:
    """Apply filtering, string style, prefix stripping, and array orientation.

    Args:
        step: Parsed ``Step`` snapshot.
        options: Presentation and filtering ``ModelOptions``.

    Returns:
        Immutable ``PreparedStep`` ready for ``pycodevis.measure``.
    """
    statics = step.statics
    heap_pairs = step.heap
    if not options.include_enum_static_fields:
        statics, heap_pairs = _filter_enum_statics(
            statics,
            step.call_stack,
            heap_pairs,
            prune_heap=options.include_unreachable_heap_objects,
        )
    if not options.include_unreachable_heap_objects:
        heap_pairs = _prune_unreachable_heap(
            statics,
            step.call_stack,
            heap_pairs,
        )

    string_map = {
        obj_id: obj
        for obj_id, obj in heap_pairs
        if isinstance(obj, StringObject)
    }
    style = options.string_style
    prefixes = options.strip_type_prefixes
    override_map = dict(options.array_orientations)

    def _transform_var(var: Variable) -> Variable:
        t_name = (
            strip_type_prefixes(var.type_name, prefixes)
            if var.type_name is not None
            else None
        )
        return Variable(
            name=var.name,
            type_name=t_name,
            value=_rewrite_value_for_strings(var.value, string_map, style),
            is_final=var.is_final,
        )

    out_statics = tuple(_transform_var(v) for v in statics)
    out_frames = tuple(
        StackFrame(
            call_id=frame.call_id,
            method_name=frame.method_name,
            line=frame.line,
            file=frame.file,
            is_highlighted=frame.is_highlighted,
            locals=tuple(_transform_var(v) for v in frame.locals),
        )
        for frame in step.call_stack
    )

    out_heap: list[tuple[str, HeapObject]] = []
    for obj_id, obj in heap_pairs:
        if isinstance(obj, StringObject) and style in {"compact", "inline"}:
            continue
        stripped_type = strip_type_prefixes(obj.type_name, prefixes)
        if isinstance(obj, InstanceObject):
            out_heap.append((
                obj_id,
                InstanceObject(
                    id=obj.id,
                    type_name=stripped_type,
                    fields=tuple(_transform_var(f) for f in obj.fields),
                ),
            ))
        elif isinstance(obj, MapObject):
            out_heap.append((
                obj_id,
                MapObject(
                    id=obj.id,
                    type_name=stripped_type,
                    entries=tuple(
                        MapEntry(
                            key_label=e.key_label,
                            value=_rewrite_value_for_strings(
                                e.value, string_map, style
                            ),
                        )
                        for e in obj.entries
                    ),
                ),
            ))
        elif isinstance(obj, ArrayObject):
            orientation = _resolve_array_orientation(obj, options, override_map)
            out_heap.append((
                obj_id,
                ArrayObject(
                    id=obj.id,
                    type_name=stripped_type,
                    elements=tuple(
                        _rewrite_value_for_strings(e, string_map, style)
                        for e in obj.elements
                    ),
                    orientation=orientation,
                ),
            ))
        elif isinstance(obj, CollectionObject):
            out_heap.append((
                obj_id,
                CollectionObject(
                    id=obj.id,
                    type_name=stripped_type,
                    elements=tuple(
                        _rewrite_value_for_strings(e, string_map, style)
                        for e in obj.elements
                    ),
                ),
            ))
        elif isinstance(obj, StringObject):
            out_heap.append((
                obj_id,
                StringObject(
                    id=obj.id,
                    type_name=stripped_type,
                    raw=obj.raw,
                    display=obj.display,
                    utf16_len=obj.utf16_len,
                ),
            ))
        elif isinstance(obj, BoxObject):
            out_heap.append((
                obj_id,
                BoxObject(
                    id=obj.id,
                    type_name=stripped_type,
                    value=_rewrite_value_for_strings(
                        obj.value, string_map, style
                    ),
                ),
            ))
        else:
            out_heap.append((
                obj_id,
                FallbackObject(
                    id=obj.id,
                    type_name=stripped_type,
                    kind=obj.kind,
                    summary=obj.summary,
                    fields=tuple(_transform_var(f) for f in obj.fields),
                ),
            ))

    return PreparedStep(
        step_number=step.step_number,
        line=step.line,
        file=step.file,
        call_stack=out_frames,
        statics=out_statics,
        heap=tuple(out_heap),
        include_types=options.include_types,
        is_multi_file=step.is_multi_file,
    )
