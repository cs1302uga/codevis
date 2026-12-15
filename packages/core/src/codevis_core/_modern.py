"""Reads the single-stack modern Java observations used by the visualizer."""

import itertools
import math
import struct
from typing import Any

from codevis_core import _json, capture, java, native, snapshots

type _Record = dict[str, Any]
_PRIMITIVES = {
    "boolean",
    "byte",
    "short",
    "int",
    "long",
    "char",
    "float",
    "double",
}


def _id(raw: Any) -> str:
    """Normalizes numeric IDs without identifying booleans with integers.

    Args:
        raw: Producer ID from a call, heap key, object or reference.

    Returns:
        The nonempty ID as text.

    Raises:
        ValueError: The ID is missing or malformed.
    """
    if type(raw) is int and raw >= 0:
        return str(raw)
    if isinstance(raw, str) and raw:
        return raw
    raise ValueError("Invalid modern ID")


def _primitive(name: str, raw: Any) -> java.Primitive:
    """Recovers Java float bits from numeric or special text payloads.

    Args:
        name: Declared primitive type.
        raw: JSON scalar, including quoted NaN or infinity.

    Returns:
        A range-checked Java primitive.

    Raises:
        ValueError: The payload is incompatible with the declared type.
    """
    if name in ("double", "float"):
        if type(raw) in (float, int):
            if not math.isfinite(raw):
                raise ValueError("Overflow in modern number")
        elif raw not in ("NaN", "Infinity", "-Infinity"):
            raise ValueError("Invalid modern floating-point value")
        raw = struct.pack(">f" if name == "float" else ">d", float(raw)).hex()
    return java.Primitive(name, raw)


def _value(raw: Any, name: str, heap: _Record) -> snapshots.Value:
    """Decodes a slot using its declared type and the current table.

    Args:
        raw: Value recorded for this slot.
        name: Declared Java type or array component type.
        heap: Local object records, including explicit placeholders.

    Returns:
        A typed value or an observation whose identity is uncertain.

    Raises:
        ValueError: The slot is ambiguous or contradicts its declared type.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Missing Java type")
    if isinstance(raw, dict):
        if raw.keys() == {"unavailable"} and raw["unavailable"] is True:
            return snapshots.Unavailable()
        if raw.keys() == {"omitted"}:
            return snapshots.Omitted(raw["omitted"])
        if raw.keys() != {"ref"} or name in _PRIMITIVES:
            raise ValueError("Invalid modern reference")
        if raw["ref"] is not None:
            key = _id(raw["ref"])
            if key not in heap:
                return snapshots.UncertainReference(key)
            return snapshots.Reference(key)
        raw = None
    if name in _PRIMITIVES:
        if raw is None:
            return snapshots.Unavailable()
        return _primitive(name, raw)
    if raw is None:
        return java.Null(name)
    raise ValueError(f"Expected reference or null for {name}")


def _bindings(
    raw: Any, heap: _Record
) -> tuple[dict[str, snapshots.Value], snapshots.Declarations]:
    """Reads a list of local, static or object fields in observation order.

    Args:
        raw: JSON array of named variables.
        heap: Current object table.

    Returns:
        Ordered slots and the declarations for this scope.

    Raises:
        ValueError: A name repeats or an observation is malformed.
    """
    result = {}
    declarations = {}
    for item in _json.array(raw):
        field = _json.record(item)
        key = field["name"]
        if key in result:
            raise ValueError(f"Duplicate modern binding {key!r}")
        result[key] = _value(field.get("value"), field["type"], heap)
        declarations[key] = java.Declaration(field["type"], field.get("final"))
    return result, declarations


def _state(key: str, heap: _Record) -> snapshots.ObjectState:
    """Reads one heap entry without recursively expanding references.

    Args:
        key: ID of the object being read.
        heap: All objects at this step.

    Returns:
        The recorded fields, elements, scalar or missing state.

    Raises:
        ValueError: IDs disagree or the state contradicts its kind.
        native.UnsupportedTraceError: The object kind is unsupported.
    """
    record = _json.record(heap[key])
    if _id(record.get("id", key)) != key:
        raise ValueError(f"Conflicting modern heap ID {key!r}")
    name = record["type"]
    if not isinstance(name, str) or not name:
        raise ValueError("Missing modern object type")
    kind = record["kind"]
    if kind != "lambda" and record.get("sam") is not None:
        raise ValueError("Unexpected method text on a non-lambda object")
    payload = {
        "object": "fields",
        "lambda": "fields",
        "array": "elements",
        "string": "value",
        "box": "value",
    }.get(kind)
    if kind in (
        "object",
        "lambda",
        "array",
        "string",
        "box",
        "omitted",
        "unavailable",
    ) and any(
        record.get(k) is not None and k != payload
        for k in ("fields", "elements", "value")
    ):
        raise ValueError(f"Conflicting state for modern object {key}")
    declarations = {}
    method = None
    match kind:
        case "lambda":
            method = java.Lambda(record.get("sam", ""))
            if record.get("fields") is None:
                contents = snapshots.Unavailable()
            else:
                contents, declarations = _bindings(record["fields"], heap)
        case "object":
            contents, declarations = _bindings(record["fields"], heap)
        case "array":
            # The visualizer also stores collections as ordered arrays.
            component = name[:-2] if name.endswith("[]") else "Object"
            contents = tuple(
                _value(element, component, heap)
                for element in _json.array(record["elements"])
            )
        case "string":
            contents = java.String(record["value"])
        case "box":
            contents = _primitive(java.box_type(name), record["value"])
        case "omitted":
            contents = snapshots.Omitted(record.get("reason"))
        case "unavailable":
            contents = snapshots.Unavailable()
        case _:
            raise native.UnsupportedTraceError(
                f"Unsupported modern kind {kind!r}"
            )
    return snapshots.ObjectState(
        name, contents, declarations=declarations, lambda_method=method
    )


def _frame(frame: _Record, heap: _Record, location: _Record) -> snapshots.Frame:
    """Preserves invocation IDs, merging a repeated receiver only if equal.

    Args:
        frame: One call in an oldest-first stack.
        location: Fallback step location for the current call only.
        heap: Current object table.

    Returns:
        The frame with any receiver first in its locals.

    Raises:
        ValueError: The receiver conflicts with a local or the call is invalid.
    """
    local, declarations = _bindings(frame.get("locals", []), heap)
    if frame.get("this") is not None:
        receiver = _value(frame["this"], "Object", heap)
        if (
            not isinstance(
                receiver, snapshots.Reference | snapshots.UncertainReference
            )
            or local.get("this", receiver) != receiver
        ):
            raise ValueError("Invalid modern receiver")
        local = {"this": receiver, **local}
    return snapshots.Frame(
        _id(frame["callId"]),
        frame.get("methodName", frame.get("method")),
        local,
        frame.get("file", location.get("file")),
        frame.get("line", location.get("line")),
        declarations=declarations,
    )


def _breakpoint(key: str) -> tuple[str, int]:
    """Orders numeric and file-qualified breakpoint keys.

    Args:
        key: Line number or file and line separated by a colon.

    Returns:
        File name and numeric line.

    Raises:
        ValueError: The key has no valid one-based line.
    """
    file, _, line = key.rpartition(":")
    if not line.isdecimal() or int(line) < 1:
        raise ValueError("Invalid breakpoint line")
    return file, int(line)


def _ordered(doc: _Record) -> list[_Record]:
    """Orders breakpoint groups by explicit step numbers when present.

    Args:
        doc: A single modern document.

    Returns:
        The step array or the flattened breakpoint groups.

    Raises:
        ValueError: Step numbers are inconsistent or repeat.
    """
    grouped = doc.get("steps") is None
    if grouped:
        groups = _json.record(doc["breakpoints"])
        steps = []
        for key in sorted(groups, key=_breakpoint):
            group = groups[key]
            for item in group if isinstance(group, list) else [group]:
                steps.append(_json.record(item))
    else:
        steps = [_json.record(item) for item in _json.array(doc["steps"])]
    if any("step" in step for step in steps):
        if any(type(s.get("step")) is not int or s["step"] < 1 for s in steps):
            raise ValueError("Invalid modern step number")
        if grouped:
            steps.sort(key=lambda s: s["step"])
        if any(a["step"] >= b["step"] for a, b in itertools.pairwise(steps)):
            raise ValueError("Modern step numbers must increase")
    return steps


def read(doc: _Record) -> snapshots.Trace:
    """Builds a modern trace without inferring success from its final step.

    Args:
        doc: Parsed document selected by the format router.

    Returns:
        A validated trace with unknown completeness and guest outcome.

    Raises:
        native.UnsupportedTraceError: The file needs multiple thread stacks.
        ValueError: Observations contradict each other.
        KeyError: A required observation is missing.
        TypeError: A container has the wrong type.
    """
    steps = []
    output: dict[str, list[str]] = {"stdout": [], "stderr": []}
    previous = {"stdout": "", "stderr": ""}
    for step in _ordered(doc):
        if (
            step.get("threads") is not None
            or step.get("triggeringThreadId") is not None
        ):
            raise native.UnsupportedTraceError("Unsupported modern thread data")
        heap = _json.record(step.get("heap", {}))
        frames = _json.array(step["callStack"])
        line = step.get("line")
        if line is not None and (type(line) is not int or line < 1):
            raise ValueError("Expected a positive modern line")
        stack = tuple(
            _frame(
                _json.record(frame), heap, step if i == len(frames) - 1 else {}
            )
            for i, frame in enumerate(frames)
        )
        for stream, chunks in output.items():
            text = step.get(stream, previous[stream])
            prefix = previous[stream]
            if not isinstance(text, str) or not text.startswith(prefix):
                raise ValueError(f"Invalid cumulative {stream}")
            if text != prefix:
                chunks.append(text[len(prefix) :])
                previous[stream] = text
        offset = step.get("stdinOffset")
        cursor = (
            capture.InputCursor()
            if offset is None
            else capture.InputCursor("upper_bound", offset, "stdinOffset")
        )
        statics, declarations = _bindings(step.get("statics", []), heap)
        steps.append(
            snapshots.Snapshot(
                (snapshots.Thread("main", stack),),
                {key: _state(key, heap) for key in heap},
                statics,
                cursor,
                len(output["stdout"]),
                len(output["stderr"]),
                declarations=declarations,
            )
        )
    provenance = {"format": "modern"}
    for field in ("entryFile", "mainClass"):
        if doc.get(field) is not None:
            provenance[field] = doc[field]
    return snapshots.Trace(
        "java",
        tuple(steps),
        stdout=capture.OutputStream(tuple(output["stdout"])),
        stderr=capture.OutputStream(tuple(output["stderr"])),
        provenance=provenance,
    )
