"""Reads and writes native Codevis JSON without running guest code.

Use loads and dumps for UTF-8 data, or load and save for filesystem paths.
The decoder handles only native documents. A recognized document with
unsupported features or invalid observations must never enter another reader.
"""

import dataclasses
import decimal
import hashlib
import json
import pathlib
import re
from collections.abc import Mapping
from typing import Any

from codevis_core import _json, capture, java, python, snapshots

_FORMAT = "codevis.trace"
_LAMBDA = "java.lambda"
_COLLECTIONS = "java.collections"
_STEP_CAUSE = "java.step_cause"
_MULTITHREAD = "java.multithread"
_EXIT_CODE = "guest.exit_code"
_NONZERO_EXIT = "guest.nonzero_exit"
type _Record = dict[str, Any]


class UnknownFormatError(ValueError):
    """The document has no Codevis trace identifier."""


class UnsupportedTraceError(ValueError):
    """A trace requires unsupported semantics."""


class UnsafeEditError(ValueError):
    """Rewriting a trace could invalidate unfamiliar optional data."""


def _cursor(cursor: capture.InputCursor) -> _Record:
    """Encodes only observed input facts.

    Args:
        cursor: One step's measurement or the final one.

    Returns:
        A tagged measurement with a count and unit only when known.
    """
    if cursor.kind == "unknown":
        return {"kind": "unknown"}
    return {
        "kind": cursor.kind,
        "position": cursor.position,
        "unit": cursor.unit,
    }


def _value(slot: snapshots.Value, language: str) -> _Record:
    """Encodes one guest value without converting floating-point bits.

    Args:
        slot: A recorded slot.
        language: Language of the recording.

    Returns:
        A tagged native value.

    Raises:
        ValueError: The value belongs to another language.
    """
    match slot:
        case snapshots.Reference(key):
            return {"kind": "ref", "id": key}
        case snapshots.UncertainReference(handle):
            return {"kind": "uncertain_ref", "handle": handle}
        case snapshots.Omitted(reason):
            return (
                {"kind": "omitted"}
                if reason is None
                else {"kind": "omitted", "reason": reason}
            )
        case snapshots.Unavailable():
            return {"kind": "unavailable"}
        case java.Null(name) if language == "java":
            return {"kind": "null", "type": name}
        case java.Primitive(name, payload) if language == "java":
            return {
                "kind": "primitive",
                "type": name,
                "value": str(payload) if type(payload) is int else payload,
            }
        case python.NoneValue() if language == "python":
            return {"kind": "none"}
        case _:
            raise ValueError(f"Invalid value for {language}")


def _bindings(
    slots: Mapping[str, snapshots.Value],
    language: str,
    declarations: snapshots.Declarations,
) -> _Record:
    """Encodes fields or variables in observation order.

    Args:
        slots: The observed bindings.
        declarations: Recorded Java types and modifiers, if available.
        language: Language of the recording.

    Returns:
        A JSON object with tagged slot values.

    Raises:
        ValueError: A value does not belong to this language.
    """
    result = {key: _value(binding, language) for key, binding in slots.items()}
    if declarations and language != "java":
        raise ValueError("Unexpected Java declarations")
    for key, declaration in declarations.items():
        declaration_record: _Record = {"type_name": declaration.type_name}
        if declaration.final is not None:
            declaration_record["final"] = declaration.final
        result[key]["declaration"] = declaration_record
    return result


def _state(state: snapshots.ObjectState, language: str) -> _Record:
    """Encodes the local state of a single object.

    Args:
        state: Object contents or a placeholder.
        language: Language of the recording.

    Returns:
        A record that retains the guest type even for missing state.

    Raises:
        ValueError: The contents are inconsistent with the recording.
    """
    contents = state.contents
    record: _Record = {"type": state.type_name}
    if state.lambda_method is not None:
        if language != "java":
            raise ValueError("Expected a Java trace for a lambda")
        record.update(kind="lambda", sam=state.lambda_method.sam)
        if isinstance(contents, Mapping):
            record["fields"] = _bindings(contents, language, state.declarations)
    elif isinstance(contents, Mapping):
        record.update(
            kind="object",
            fields=_bindings(contents, language, state.declarations),
        )
    elif isinstance(contents, tuple):
        record.update(
            kind="array", elements=[_value(v, language) for v in contents]
        )
    elif isinstance(contents, java.Set):
        record.update(
            kind="set",
            elements=[_value(v, language) for v in contents.elements],
        )
    elif isinstance(contents, java.Map):
        record.update(
            kind="map",
            entries=[
                [_value(key, language), _value(mapped_slot, language)]
                for key, mapped_slot in contents.entries
            ],
        )
    elif isinstance(contents, java.String):
        if language != "java":
            raise ValueError("Expected a Java trace for String contents")
        record.update(kind="string", value=contents.value)
    elif isinstance(contents, java.Primitive):
        record.update(kind="box", value=_value(contents, language))
    elif isinstance(contents, python.Integer):
        if language != "python" or state.type_name != "int":
            raise ValueError("Expected a Python int object")
        record.update(
            kind="integer", value=str(decimal.Decimal(contents.value))
        )
    else:
        record.update(_value(contents, language))
    return record


def _step(
    step: snapshots.Snapshot, language: str, *, should_include_cause: bool
) -> _Record:
    """Encodes one self-contained snapshot with separate stream boundaries.

    Args:
        step: One committed observation.
        language: Language of the recording.
        should_include_cause: Whether every step must carry its cause.

    Returns:
        A record whose references use the original IDs.

    Raises:
        ValueError: A value does not belong to the recorded language.
    """
    threads = []
    for thread in step.threads:
        frames = []
        for frame in thread.frames:
            entry: _Record = {
                "id": frame.id,
                "method": frame.method,
                "locals": _bindings(frame.locals, language, frame.declarations),
            }
            if frame.file is not None:
                entry["file"] = frame.file
            if frame.line is not None:
                entry["line"] = frame.line
            frames.append(entry)
        thread_record: _Record = {"id": thread.id, "frames": frames}
        if step.triggering_thread_id is not None:
            thread_record.update(name=thread.name, state=thread.state)
        threads.append(thread_record)
    record: _Record = {
        "input": _cursor(step.input),
        "visible_chunks": {
            "stdout": step.stdout_chunks,
            "stderr": step.stderr_chunks,
        },
        "threads": threads,
        "statics": _bindings(step.statics, language, step.declarations),
        "objects": {
            key: _state(state, language) for key, state in step.objects.items()
        },
    }
    if step.triggering_thread_id is not None:
        record["triggering_thread_id"] = step.triggering_thread_id
    if should_include_cause:
        cause = step.cause
        record["cause"] = {"kind": cause[0]}
        if cause[0] == "method_exit":
            record["cause"].update(
                call_id=cause[1], is_entry_invocation=cause[2]
            )
    return record


def _features(trace: snapshots.Trace, guest: _Record) -> list[str]:
    """Finds features required by the current observations.

    Args:
        trace: Recording to read or write, including any edits.
        guest: Encoded outcome before any legacy kind normalization.

    Returns:
        The feature names a reader must understand.
    """
    required = []
    has_lambda = has_collection = False
    for step in trace.steps:
        for state in step.objects.values():
            has_lambda |= state.lambda_method is not None
            has_collection |= isinstance(state.contents, java.Set | java.Map)
    if has_lambda:
        required.append(_LAMBDA)
    if has_collection:
        required.append(_COLLECTIONS)
    if trace.multithread:
        required.append(_MULTITHREAD)
    if any(step.cause != ("unknown",) for step in trace.steps):
        required.append(_STEP_CAUSE)
    if "exit_code" in guest:
        required.append(_EXIT_CODE)
    if guest["kind"] == "nonzero_exit":
        required.append(_NONZERO_EXIT)
    return required


def _encode(trace: snapshots.Trace) -> bytes:
    """Serializes the fields understood by this codec in version 1.0.

    Args:
        trace: Validated recording.

    Returns:
        The UTF-8 representation of the known observations.

    Raises:
        ValueError: The recording mixes incompatible language values.
    """
    if "extensions" in trace.provenance:
        raise ValueError("The provenance key 'extensions' is reserved")
    guest: _Record = {"kind": trace.guest_outcome.kind}
    if trace.guest_outcome.exception_type is not None:
        guest["type"] = trace.guest_outcome.exception_type
    if trace.guest_outcome.exit_code is not None:
        guest["exit_code"] = trace.guest_outcome.exit_code
    facts: _Record = {
        "completeness": trace.completeness,
        "final_input": _cursor(trace.final_input),
    }
    if trace.stop_reason is not None:
        facts["stop_reason"] = trace.stop_reason
    if trace.multithread:
        facts["multithread"] = True
    features = _features(trace, guest)
    document = {
        "format": _FORMAT,
        "version": {"major": 1, "minor": 0},
        "required_features": features,
        "language": trace.language,
        "provenance": dict(trace.provenance),
        "streams": {
            "stdout": dataclasses.asdict(trace.stdout),
            "stderr": dataclasses.asdict(trace.stderr),
        },
        "steps": [
            _step(
                step,
                trace.language,
                should_include_cause=_STEP_CAUSE in features,
            )
            for step in trace.steps
        ],
        "capture": facts,
        "guest_outcome": guest,
    }
    return json.dumps(document, separators=(",", ":"), allow_nan=False).encode()


def dumps(trace: snapshots.Trace, *, discard_extensions: bool = False) -> bytes:
    """Encodes a trace, retaining compatible source data on unchanged resave.

    Args:
        trace: A constructed or loaded recording.
        discard_extensions: Explicit permission to drop all opaque extensions
            and write the known fields as version 1.0 after editing.

    Returns:
        A single UTF-8 JSON document.

    Raises:
        UnsafeEditError: Changed observations may invalidate opaque fields.
        ValueError: The trace contains incompatible guest values.
        TypeError: The discard flag is not a boolean.
    """
    if type(discard_extensions) is not bool:
        raise TypeError("Expected boolean discard permission")
    encoded_trace = _encode(trace)
    if trace._native_source is not None:
        original, digest = trace._native_source
        if hashlib.sha256(encoded_trace).digest() == digest:
            return original
        if not discard_extensions:
            raise UnsafeEditError(
                "Editing this trace requires discarding optional data"
            )
    return encoded_trace


def save(
    trace: snapshots.Trace,
    path: str | pathlib.Path,
    *,
    discard_extensions: bool = False,
) -> None:
    """Writes a new native file after validating the entire recording.

    Args:
        trace: Recording to save.
        path: New file to create. Existing files are never replaced.
        discard_extensions: Permit losing all optional data on edit.

    Raises:
        FileExistsError: The path already exists.
        OSError: The file could not be created or written.
        ValueError: The trace is incompatible or an edit would lose data.
        TypeError: The discard flag is not a boolean.
    """
    encoded_trace = dumps(trace, discard_extensions=discard_extensions)
    with pathlib.Path(path).open("xb") as output:
        output.write(encoded_trace)


def _integer(raw: Any) -> int:
    """Reads a signed decimal payload without changing Python's digit limit.

    Args:
        raw: An integer encoded as text.

    Returns:
        Its exact integer value.

    Raises:
        ValueError: The payload is not a decimal integer string.
    """
    if not isinstance(raw, str) or not re.fullmatch(r"-?(0|[1-9][0-9]*)", raw):
        raise ValueError("Expected a decimal integer string")
    return int(decimal.Decimal(raw))


class _Reader:
    """Validates known records and tracks opaque extensions for one document."""

    def __init__(self, language: str) -> None:
        """Sets the guest language and starts with no extensions seen.

        Args:
            language: Document's declared language.
        """
        self._language = language
        self._has_extensions = False

    def _take_extensions(self, record: _Record) -> None:
        """Marks opaque data for retention outside the typed observations.

        Args:
            record: A schema record, never a guest binding or object table.

        Raises:
            TypeError: Extensions are not a JSON object.
            ValueError: An extension name is empty.
        """
        if "extensions" in record:
            extensions = _json.record(record.pop("extensions"))
            if any(not namespace.strip() for namespace in extensions):
                raise ValueError("Empty extension name")
            self._has_extensions = True

    def _record(self, raw: Any, required: str, optional: str = "") -> _Record:
        """Validates a record before constructing its typed counterpart.

        Args:
            raw: Parsed record to consume.
            required: Space-separated mandatory field names.
            optional: Space-separated optional field names.

        Returns:
            The record's known fields.

        Raises:
            ValueError: A field is missing, unexpected, null or malformed.
        """
        record = _json.record(raw)
        self._take_extensions(record)
        keys = set(required.split())
        missing = keys - record.keys()
        extra = record.keys() - keys - set(optional.split())
        if missing:
            raise ValueError(f"Missing fields {sorted(missing)}")
        if extra:
            raise ValueError(f"Unexpected fields {sorted(extra)}")
        for field, field_payload in record.items():
            if field_payload is None:
                raise ValueError(f"Unexpected null in {field}")
        return record

    def _cursor(self, raw: Any) -> capture.InputCursor:
        """Reads a cursor without guessing missing measurements.

        Args:
            raw: A cursor record.

        Returns:
            The exact, bounded or unknown observation.

        Raises:
            ValueError: The supplied kind and measurement disagree.
        """
        if _json.record(raw).get("kind") == "unknown":
            self._record(raw, "kind")
            return capture.InputCursor()
        cursor_record = self._record(raw, "kind position unit")
        return capture.InputCursor(
            cursor_record["kind"],
            cursor_record["position"],
            cursor_record["unit"],
        )

    def _value(self, raw: Any) -> snapshots.Value:
        """Reads one tagged value, enforcing guest-specific representations.

        Args:
            raw: A binding or array element.

        Returns:
            A typed value preserving reference and omission information.

        Raises:
            ValueError: The tag, fields or payload are invalid.
        """
        kind = _json.record(raw).get("kind")
        match kind:
            case "ref":
                return snapshots.Reference(self._record(raw, "kind id")["id"])
            case "uncertain_ref":
                return snapshots.UncertainReference(
                    self._record(raw, "kind handle")["handle"]
                )
            case "omitted":
                return snapshots.Omitted(
                    self._record(raw, "kind", "reason").get("reason")
                )
            case "unavailable":
                self._record(raw, "kind")
                return snapshots.Unavailable()
            case "null" if self._language == "java":
                return java.Null(self._record(raw, "kind type")["type"])
            case "none" if self._language == "python":
                self._record(raw, "kind")
                return python.NoneValue()
            case "primitive" if self._language == "java":
                slot_record = self._record(raw, "kind type value")
                name, payload = slot_record["type"], slot_record["value"]
                if name in ("byte", "short", "int", "long"):
                    payload = _integer(payload)
                return java.Primitive(name, payload)
            case _:
                raise ValueError(
                    f"Invalid {self._language} value kind {kind!r}"
                )

    def _bindings(
        self, raw: Any
    ) -> tuple[snapshots.Bindings, snapshots.Declarations]:
        """Reads named slots in their original order.

        Args:
            raw: Named value records.

        Returns:
            Typed bindings and optional Java declarations.

        Raises:
            ValueError: A binding is malformed.
        """
        values = {}
        declarations = {}
        for key, raw_slot in _json.record(raw).items():
            if self._language == "java" and "declaration" in _json.record(
                raw_slot
            ):
                declaration_record = self._record(
                    raw_slot.pop("declaration"), "type_name", "final"
                )
                declarations[key] = java.Declaration(
                    declaration_record["type_name"],
                    declaration_record.get("final"),
                )
            values[key] = self._value(raw_slot)
        return values, declarations

    def _state(self, raw: Any) -> snapshots.ObjectState:
        """Reads a typed object state or an explicit placeholder.

        Args:
            raw: A member of one snapshot's object table.

        Returns:
            The recorded contents for this step alone.

        Raises:
            ValueError: The object representation is invalid.
            TypeError: A boxed payload is not a primitive.
        """
        object_record = _json.record(raw)
        name = object_record.get("type")
        if not isinstance(name, str) or not name:
            raise ValueError("Missing object type")
        declarations = {}
        method = None
        match object_record.get("kind"):
            case "lambda" if self._language == "java":
                self._record(object_record, "type kind sam", "fields")
                method = java.Lambda(object_record["sam"])
                if "fields" in object_record:
                    contents, declarations = self._bindings(
                        object_record["fields"]
                    )
                else:
                    contents = snapshots.Unavailable()
            case "object":
                self._record(object_record, "type kind fields")
                contents, declarations = self._bindings(object_record["fields"])
            case "array" | "set" if (
                object_record["kind"] == "array" or self._language == "java"
            ):
                self._record(object_record, "type kind elements")
                elements = tuple(
                    self._value(v)
                    for v in _json.array(object_record["elements"])
                )
                contents = (
                    java.Set(elements)
                    if object_record["kind"] == "set"
                    else elements
                )
            case "map" if self._language == "java":
                self._record(object_record, "type kind entries")
                entries = []
                for pair in _json.array(object_record["entries"]):
                    key, mapped_slot = _json.array(pair)
                    entries.append((self._value(key), self._value(mapped_slot)))
                contents = java.Map(tuple(entries))
            case "string" if self._language == "java":
                self._record(object_record, "type kind value")
                contents = java.String(object_record["value"])
            case "box" if self._language == "java":
                self._record(object_record, "type kind value")
                contents = self._value(object_record["value"])
                if not isinstance(contents, java.Primitive):
                    raise TypeError("Expected a boxed Java primitive")
            case "integer" if self._language == "python" and name == "int":
                self._record(object_record, "type kind value")
                contents = python.Integer(_integer(object_record["value"]))
            case "omitted":
                self._record(object_record, "type kind", "reason")
                contents = snapshots.Omitted(object_record.get("reason"))
            case "unavailable":
                self._record(object_record, "type kind")
                contents = snapshots.Unavailable()
            case _:
                raise ValueError(f"Invalid object state for {name}")
        return snapshots.ObjectState(
            name, contents, declarations=declarations, lambda_method=method
        )

    def _step(self, raw: Any, *, features: list[str]) -> snapshots.Snapshot:
        """Builds one snapshot without consulting another step.

        Args:
            raw: A step from the ordered steps array.
            features: Required features declared by the recording.

        Returns:
            An independently validated snapshot.

        Raises:
            ValueError: A step is malformed or contains a dangling reference.
        """
        required = "input visible_chunks threads objects"
        if _STEP_CAUSE in features:
            required += " cause"
        if _MULTITHREAD in features:
            required += " triggering_thread_id"
        step_record = self._record(raw, required, "statics")
        cause: java.Cause = ("unknown",)
        if _STEP_CAUSE in features:
            event = _json.record(step_record["cause"])
            if event.get("kind") == "method_exit":
                self._record(event, "kind call_id is_entry_invocation")
                cause = (
                    "method_exit",
                    event["call_id"],
                    event["is_entry_invocation"],
                )
            else:
                self._record(event, "kind")
                cause = (event["kind"],)
        counts = self._record(step_record["visible_chunks"], "stdout stderr")
        threads = []
        for thread in _json.array(step_record["threads"]):
            self._record(
                thread,
                "id frames name state"
                if _MULTITHREAD in features
                else "id frames",
            )
            frames = []
            for frame in _json.array(thread["frames"]):
                self._record(frame, "id method locals", "file line")
                local, declarations = self._bindings(frame["locals"])
                frames.append(
                    snapshots.Frame(
                        frame["id"],
                        frame["method"],
                        local,
                        frame.get("file"),
                        frame.get("line"),
                        declarations=declarations,
                    )
                )
            threads.append(
                snapshots.Thread(
                    thread["id"],
                    tuple(frames),
                    name=thread.get("name"),
                    state=thread.get("state"),
                )
            )
        statics, declarations = self._bindings(step_record.get("statics", {}))
        return snapshots.Snapshot(
            tuple(threads),
            {
                key: self._state(v)
                for key, v in _json.record(step_record["objects"]).items()
            },
            statics,
            declarations=declarations,
            input=self._cursor(step_record["input"]),
            stdout_chunks=counts["stdout"],
            stderr_chunks=counts["stderr"],
            cause=cause,
            triggering_thread_id=step_record.get("triggering_thread_id"),
        )

    def _stream(self, raw: Any) -> capture.OutputStream:
        """Reads one retained stream without combining it with another.

        Args:
            raw: The stream record.

        Returns:
            Chunks in capture order with the original truncation flag.

        Raises:
            ValueError: The stream structure is malformed.
            TypeError: A chunk or truncation flag has the wrong type.
        """
        stream_record = self._record(raw, "chunks truncated")
        return capture.OutputStream(
            tuple(_json.array(stream_record["chunks"])),
            stream_record["truncated"],
        )

    def read(self, doc: _Record, original: bytes) -> snapshots.Trace:
        """Checks the version before interpreting any guest observations.

        Args:
            doc: Parsed native object.
            original: Immutable input for lossless compatible resaves.

        Returns:
            The validated recording.

        Raises:
            UnsupportedTraceError: A major version or feature is unsupported.
            ValueError: A record or cross-step relationship is invalid.
            TypeError: A field has the wrong type.
        """
        version = self._record(doc.get("version"), "major minor")
        if any(
            type(version[k]) is not int or version[k] < 0
            for k in ("major", "minor")
        ):
            raise ValueError("Invalid native trace version")
        if version["major"] != 1:
            raise UnsupportedTraceError(
                f"Unsupported trace major {version['major']}"
            )
        features = _json.array(doc.get("required_features"))
        if any(not isinstance(f, str) or not f for f in features):
            raise ValueError("Invalid required feature")
        if any(
            f
            not in (
                _LAMBDA,
                _COLLECTIONS,
                _STEP_CAUSE,
                _MULTITHREAD,
                _EXIT_CODE,
                _NONZERO_EXIT,
            )
            for f in features
        ):
            raise UnsupportedTraceError(
                f"Unsupported required features {features}"
            )
        self._record(
            doc,
            "format version required_features language provenance "
            "streams steps capture guest_outcome",
        )
        streams = self._record(doc["streams"], "stdout stderr")
        required = "completeness final_input"
        if _MULTITHREAD in features:
            required += " multithread"
        facts = self._record(doc["capture"], required, "stop_reason")
        outcome = self._record(doc["guest_outcome"], "kind", "type exit_code")
        provenance = _json.record(doc["provenance"])
        self._take_extensions(provenance)
        trace = snapshots.Trace(
            doc["language"],
            tuple(
                self._step(step, features=features)
                for step in _json.array(doc["steps"])
            ),
            stdout=self._stream(streams["stdout"]),
            stderr=self._stream(streams["stderr"]),
            final_input=self._cursor(facts["final_input"]),
            completeness=facts["completeness"],
            multithread=facts.get("multithread", False),
            stop_reason=facts.get("stop_reason"),
            guest_outcome=capture.GuestOutcome(
                outcome["kind"], outcome.get("type"), outcome.get("exit_code")
            ),
            provenance=provenance,
        )
        if sorted(features) != sorted(_features(trace, outcome)):
            raise ValueError("Required features disagree with trace contents")
        if self._has_extensions or version["minor"] > 0:
            digest = hashlib.sha256(_encode(trace)).digest()
            return dataclasses.replace(trace, _native_source=(original, digest))
        return trace


def loads(data: bytes | str) -> snapshots.Trace:
    """Decodes a single UTF-8 native trace without format fallback.

    Args:
        data: JSON bytes or already decoded text.

    Returns:
        A validated trace independent of the original file.

    Raises:
        UnknownFormatError: No native format identifier was found.
        UnsupportedTraceError: A required feature or major version is unknown.
        ValueError: Invalid UTF-8, JSON, fields or trace relationships.
        TypeError: Input is neither bytes nor text.
    """
    doc, original = _json.parse(data)
    return _decode(doc, original)


def _decode(doc: Any, original: bytes) -> snapshots.Trace:
    """Checks the native header before decoding the observations.

    Args:
        doc: Parsed JSON document.
        original: Exact bytes for retaining unfamiliar extensions.

    Returns:
        The validated native trace.

    Raises:
        UnknownFormatError: The native identifier is absent.
        ValueError: The native document is invalid or unsupported.
    """
    if not isinstance(doc, dict) or doc.get("format") != _FORMAT:
        raise UnknownFormatError("Expected a codevis.trace document")
    try:
        return _Reader(doc.get("language")).read(doc, original)
    except TypeError as error:
        raise ValueError(f"Invalid native record: {error}") from error


def load(path: str | pathlib.Path) -> snapshots.Trace:
    """Reads a native trace from disk and closes the file.

    Args:
        path: File containing one UTF-8 Codevis trace.

    Returns:
        A validated, independently inspectable recording.

    Raises:
        OSError: The file could not be read.
        ValueError: The file is unrecognized, unsupported or malformed.
    """
    return loads(pathlib.Path(path).read_bytes())
