"""Project retained observations into Java version 1 steps."""

import math
import struct
from collections.abc import Iterable, Mapping
from itertools import chain
from typing import Any, NamedTuple

from codevis_tracer_java import _model

type Row = dict[str, Any]

_PRIMITIVE_BY_WRAPPER = {
    "Boolean": "boolean",
    "Byte": "byte",
    "Character": "char",
    "Short": "short",
    "Integer": "int",
    "Long": "long",
    "Float": "float",
    "Double": "double",
}
_INTEGER_BITS = {"byte": 8, "short": 16, "int": 32, "long": 64}

_READER_TYPES = (
    "java.io.BufferedReader",
    "BufferedReader",
    "java.io.InputStreamReader",
    "InputStreamReader",
)
_THREAD_TYPES = (
    "java.lang.Thread",
    "Thread",
    "java.lang.VirtualThread",
    "VirtualThread",
)
_THREAD_STATES = (
    "NEW",
    "RUNNABLE",
    "SLEEPING",
    "BLOCKED",
    "WAITING",
    "TERMINATED",
    "UNKNOWN",
)


class Display(NamedTuple):
    """Selects how the v1 writer displays an existing recording.

    Attributes:
        format_name: Either modern or pytutor.
        should_inline_strings: Show string text in Python Tutor slots.
        should_include_primitive_bits: Include primitive bit descriptors.
    """

    format_name: str
    should_inline_strings: bool
    should_include_primitive_bits: bool


def _numbers(identities: Iterable[str]) -> dict[str, int]:
    """Preserves decimal IDs and assigns unused numbers to opaque IDs.

    Args:
        identities: One identity namespace over the whole recording.

    Returns:
        Stable nonnegative number for each distinct ID.

    Raises:
        ValueError: An identity is missing.
    """
    number_by_id = {}
    opaque_ids = []
    for identity in dict.fromkeys(identities):
        if not isinstance(identity, str) or not identity:
            raise ValueError("invalid identity")
        if (
            identity.isascii()
            and identity.isdecimal()
            and str(int(identity)) == identity
        ):
            number_by_id[identity] = int(identity)
        else:
            opaque_ids.append(identity)
    first = max(number_by_id.values(), default=-1) + 1
    for number, identity in enumerate(opaque_ids, first):
        number_by_id[identity] = number
    return number_by_id


def _prefix(chunks: tuple[str, ...], count: int) -> str:
    """Returns only output that was visible at this observation.

    Args:
        chunks: Complete retained stream.
        count: Visible chunk count.

    Returns:
        Concatenated visible chunks.

    Raises:
        ValueError: The count is outside the retained stream.
    """
    if type(count) is not int or not 0 <= count <= len(chunks):
        raise ValueError("visible_chunks")
    return "".join(chunks[:count])


def _consumed(stdin_bytes: bytes, cursor: _model.Cursor) -> str:
    """Returns the UTF-16 prefix proved by the observation.

    Args:
        stdin_bytes: Little-endian UTF-16 input without a BOM.
        cursor: Recorded input position.

    Returns:
        Input text up to the observed cursor.

    Raises:
        ValueError: The input prefix cannot be established.
    """
    kind, offset, unit = cursor
    if type(offset) is int:
        if (kind, offset, unit) == ("upper_bound", 0, "byte"):
            return ""
        if (kind, unit) == ("exact", "utf16") and 0 <= offset * 2 <= len(
            stdin_bytes
        ):
            return stdin_bytes[: offset * 2].decode(
                "utf-16-le", "surrogatepass"
            )
    raise ValueError("input requires a known UTF-16 position")


def _cause(
    cause: tuple, calls: tuple[_model.Call, ...], number_by_call: dict[str, int]
) -> Row:
    """Projects an observed cause without inferring returns from locations.

    Args:
        cause: Typed snapshot cause.
        calls: Stack as observed at this position.
        number_by_call: Recording-wide invocation numbers.

    Returns:
        Structured modern cause.

    Raises:
        ValueError: The cause conflicts with the stack.
    """
    match cause:
        case ("method_exit", call_id, bool(is_entry)) if (
            calls and calls[-1][0] == call_id
        ):
            return {
                "kind": "method_exit",
                "callId": number_by_call[call_id],
                "isEntry": is_entry,
            }
        case (
            "line_step"
            | "exception"
            | "unknown"
            | "thread_start"
            | "thread_death",
        ):
            return {"kind": cause[0]}
    raise ValueError("invalid cause or returning invocation")


def _literal(number: float, *, is_float32: bool) -> str:
    """Formats a finite number at the recorded Java precision.

    Args:
        number: Decoded binary32 or binary64 number.
        is_float32: Whether the guest stored a single-precision value.

    Returns:
        Decimal text for a Python Tutor number literal.

    Raises:
        ValueError: No decimal recovers the supplied floating-point number.
    """
    if not number:
        return str(number)
    magnitude = abs(number)
    sign = "-" if number < 0 else ""
    # Check the rounding interval at the original width. The spacing
    # immediately below a normal power of two can be half that above it.
    precision_bits = 24 if is_float32 else 53
    minimum_exponent = -149 if is_float32 else -1074
    fraction, exponent = math.frexp(magnitude)
    spacing = max(minimum_exponent, exponent - precision_bits)
    has_narrower_gap = fraction == 0.5 and spacing > minimum_exponent
    significand = int(math.ldexp(fraction, exponent - spacing))
    # Work in quarter units of the last place, including midpoint ties
    # only when the stored significand is even.
    center = 4 * significand
    lower = center - (1 if has_narrower_gap else 2)
    upper = center + 2
    scale = 1 << max(0, spacing)
    divisor = 4 << max(0, -spacing)
    decimal_power = int(format(magnitude, ".16e").split("e")[1]) - 1
    scale *= 10 ** max(0, -decimal_power)
    divisor *= 10 ** max(0, decimal_power)
    # Java starts with two significant digits. Nine for float and
    # seventeen for double suffice to recover the original value.
    max_digits = 9 if is_float32 else 17
    for _ in range(2, max_digits + 1):
        quotient, remainder = divmod(center * scale, divisor)
        coefficient = quotient + (
            2 * remainder > divisor
            or (2 * remainder == divisor and quotient % 2 == 1)
        )
        if coefficient * divisor < lower * scale + significand % 2:
            coefficient += 1
        if coefficient * divisor <= upper * scale - significand % 2:
            break
        scale *= 10
        decimal_power -= 1
    else:
        raise ValueError("no decimal representation for the recorded bits")
    digits = str(coefficient)
    point = len(digits) + decimal_power
    digits = digits.rstrip("0")
    if not -2 <= point <= 7:
        return f"{sign}{digits[0]}.{digits[1:] or '0'}E{point - 1}"
    if point <= 0:
        return sign + "0." + "0" * -point + digits
    return (
        sign + digits[:point].ljust(point, "0") + "." + (digits[point:] or "0")
    )


def _floating(
    label: str, bits: str, *, is_modern: bool
) -> float | str | list[str]:
    """Decodes a Java floating-point slot without nonstandard JSON numbers.

    Args:
        label: Java primitive name.
        bits: Recorded hexadecimal IEEE representation.
        is_modern: Whether to use modern numbers and string sentinels.

    Returns:
        A modern scalar or a Python Tutor literal.

    Raises:
        ValueError: Invalid hexadecimal representation.
    """
    struct_format = ">f" if label == "float" else ">d"
    raw_bytes = bytes.fromhex(bits)
    if len(raw_bytes) != struct.calcsize(struct_format) or len(bits) != 2 * len(
        raw_bytes
    ):
        raise ValueError("invalid floating-point bits")
    (number,) = struct.unpack(struct_format, raw_bytes)
    if math.isfinite(number):
        literal = _literal(number, is_float32=label == "float")
        return float(literal) if is_modern else ["NUMBER-LITERAL", literal]
    text = (
        "NaN"
        if math.isnan(number)
        else ("Infinity" if number > 0 else "-Infinity")
    )
    if is_modern:
        return text
    return ["SPECIAL_FLOAT" if label == "double" else "NUMBER-LITERAL", text]


def _binary(slot: tuple) -> Row | None:
    """Describes a validated primitive slot before any display rounding.

    Args:
        slot: Recorded slot, including the raw IEEE bits for floats.

    Returns:
        A fixed-width bit descriptor or None for a reference or null.

    Raises:
        ValueError: A signed integer cannot fit its declared width.
    """
    if slot[0] != "primitive":
        return None
    _, label, payload = slot
    if label == "boolean":
        encoding = "logical"
        digits = "1" if payload else "0"
    elif label == "char":
        encoding = "utf16-code-unit"
        digits = f"{ord(payload):016b}"
    elif label in ("float", "double"):
        width = 32 if label == "float" else 64
        encoding = f"ieee754-binary{width}"
        digits = f"{int(payload, 16):0{width}b}"
    else:
        width = _INTEGER_BITS[label]
        bound = 1 << (width - 1)
        if not -bound <= payload < bound:
            raise ValueError("integer out of range")
        encoding = "twos-complement"
        digits = f"{payload % (1 << width):0{width}b}"
    return {"type": label, "encoding": encoding, "bits": digits}


def _tutor_scope(bindings: list[Row]) -> tuple[Row, Row]:
    """Separates Python Tutor binding values and declaration metadata.

    Args:
        bindings: Ordered named records with format-specific slot encodings.

    Returns:
        Encoded slots and attributes keyed by binding name.
    """
    slots = {record["name"]: record["value"] for record in bindings}
    attributes = {
        record["name"]: {
            key: record[key]
            for key in ("type", "final", "binary")
            if key in record
        }
        for record in bindings
    }
    return slots, attributes


class _Snapshot:
    """Encodes a snapshot without following references into other snapshots."""

    def __init__(
        self,
        objects: Mapping[str, tuple],
        number_by_object: dict[str, int],
        display: Display,
        is_multithread: bool,
    ) -> None:
        """Keeps only the object table visible at this step.

        Args:
            objects: Snapshot object records by original ID.
            number_by_object: Recording-wide heap numbers.
            display: Output format and optional primitive and string displays.
            is_multithread: Whether the recording includes thread context.
        """
        self._objects = objects
        self._number_by_object = number_by_object
        self._is_modern = display.format_name == "modern"
        self._is_multithread = is_multithread
        self._should_inline_strings = (
            display.should_inline_strings and not self._is_modern
        )
        self._should_include_primitive_bits = (
            display.should_include_primitive_bits
        )

    def _slot(self, slot: tuple) -> Any:
        """Encodes a slot, optionally replacing a string reference with text.

        Args:
            slot: Observed value without declaration metadata.

        Returns:
            Format-specific JSON representation.

        Raises:
            ValueError: The slot is unsupported or dangling.
        """
        match slot:
            case ("ref", object_id) if object_id in self._objects:
                if self._should_inline_strings:
                    match self._objects[object_id]:
                        case ("string", _, str(text)):
                            return text
                number = self._number_by_object[object_id]
                return {"ref": number} if self._is_modern else ["REF", number]
            case ("null", str()):
                return None
            case ("primitive", "boolean", bool(flag)):
                return flag
            case ("primitive", ("float" | "double") as label, str(bits)):
                return _floating(label, bits, is_modern=self._is_modern)
            case ("primitive", "byte" | "short" | "int" | "long", integer) if (
                type(integer) is int
            ):
                return integer
            case ("primitive", "char", str(letter)) if (
                len(letter) == 1 and ord(letter) <= 65535
            ):
                return letter if self._is_modern else ["CHAR-LITERAL", letter]
        raise ValueError("unsupported slot or dangling reference")

    def _bindings(self, binding_by_name: Mapping[str, tuple]) -> list[Row]:
        """Preserves declaration order and the label of each alias.

        Args:
            binding_by_name: Observed bindings for a scope.

        Returns:
            One record for each supplied name.

        Raises:
            ValueError: A declaration or its observed slot is invalid.
        """
        records = []
        for name, binding in binding_by_name.items():
            match binding:
                case ("declared", str(label), bool() | None, slot):
                    encoded = self._slot(slot)
                    if slot[0] in ("primitive", "null") and label != slot[1]:
                        raise ValueError("binding type")
                    record: Row = {
                        "name": name,
                        "type": label,
                        "final": binding[2],
                        "value": encoded,
                    }
                    if (
                        self._should_include_primitive_bits
                        and slot[0] == "primitive"
                    ):
                        record["binary"] = _binary(slot)
                    records.append(record)
                case _:
                    raise ValueError("missing declaration for " + name)
        return records

    def _member(self, slot: tuple) -> Any:
        """Encodes a collection member without following a possible cycle.

        Args:
            slot: Recorded set element, map key or map value.

        Returns:
            The format's reference or null.

        Raises:
            ValueError: The member is neither a known reference nor null.
        """
        match slot:
            case ("ref" | "null", str()):
                return self._slot(slot)
        raise ValueError("invalid collection member")

    def _map_entries(self, pairs: tuple) -> list[tuple[Any, Any]]:
        """Preserves association order without looking up a key in the guest.

        Args:
            pairs: Recorded key and value slots.

        Returns:
            Pairs of encoded references or nulls.

        Raises:
            ValueError: A pair is malformed or contains an invalid slot.
        """
        entries = []
        for pair in pairs:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("invalid map entry")
            key_slot, member_slot = pair
            entries.append((self._member(key_slot), self._member(member_slot)))
        return entries

    def _heap(self) -> Row:
        """Builds the heap and Python Tutor metadata for this step.

        Returns:
            Heap properties for the requested format.

        Raises:
            ValueError: An object or one of its slots cannot be represented.
        """
        heap: Row = {}
        attributes: Row = {}
        for object_id, record in self._objects.items():
            number = self._number_by_object[object_id]
            key = str(number)
            # The v1 formats show opaque readers and threads without fields.
            if len(record) == 2 and record[0] == "unavailable":
                label = record[1]
                if label in _READER_TYPES or (
                    self._is_multithread and label in _THREAD_TYPES
                ):
                    record = ("fields", label, {})
            method = None
            if len(record) == 4 and record[0] == "lambda":
                kind, label, method, contents = record
            elif len(record) == 3:
                kind, label, contents = record
            else:
                raise ValueError("unsupported heap record")
            fields = elements = payload = None
            metadata: Row = {}
            match kind:
                case "lambda":
                    if not isinstance(label, str) or not label.strip():
                        raise ValueError("missing lambda type")
                    if not isinstance(method, str) or not method.strip():
                        raise ValueError("missing lambda method")
                    if not self._is_modern:
                        if contents is not None:
                            raise ValueError("JAVA_LAMBDA cannot carry fields")
                        heap[key] = ["JAVA_LAMBDA", method]
                        attributes[key] = {"type": label}
                        continue
                    if contents is not None:
                        if not isinstance(contents, Mapping):
                            raise ValueError("invalid lambda fields")
                        fields = self._bindings(contents)
                case "array" if isinstance(contents, tuple):
                    elements = [self._slot(slot) for slot in contents]
                case "set" if isinstance(contents, tuple):
                    elements = [self._member(slot) for slot in contents]
                    if self._is_modern:
                        kind = "array"
                case "map" if isinstance(contents, tuple):
                    entries = self._map_entries(contents)
                    if not self._is_modern:
                        heap[key] = ["DICT", *entries]
                        attributes[key] = {"type": label}
                        continue
                    fields = [
                        {
                            "name": "null"
                            if map_key is None
                            else f"Reference[ref={map_key['ref']}]",
                            "type": "entry",
                            "value": member,
                            "final": False,
                        }
                        for map_key, member in entries
                    ]
                    kind = "object"
                case "string" if isinstance(contents, str):
                    payload = contents
                case "box" if isinstance(label, str):
                    primitive = _PRIMITIVE_BY_WRAPPER.get(
                        label.removeprefix("java.lang.")
                    )
                    if primitive is None:
                        raise ValueError("unknown wrapper type")
                    slot = ("primitive", primitive, contents)
                    payload = self._slot(slot)
                    if primitive in _INTEGER_BITS:
                        bound = 1 << (_INTEGER_BITS[primitive] - 1)
                        if not -bound <= payload < bound:
                            raise ValueError("boxed integer out of range")
                    if self._should_include_primitive_bits:
                        metadata["binary"] = _binary(slot)
                    if not self._is_modern:
                        heap[key] = ["INSTANCE", label, ["value", payload]]
                        attributes[key] = {"type": [primitive], **metadata}
                        continue
                case "fields":
                    fields = self._bindings(contents)
                    kind = "object"
                case _:
                    raise ValueError("unsupported heap record")
            if self._should_include_primitive_bits and elements is not None:
                metadata["elementBinary"] = [_binary(slot) for slot in contents]
            if self._is_modern:
                heap[key] = {
                    "id": number,
                    "type": label,
                    "kind": kind,
                    "fields": fields,
                    "elements": elements,
                    "value": payload,
                    "sam": method,
                    **metadata,
                }
            else:
                attributes[key] = {"type": label, **metadata}
                if elements is not None:
                    heap[key] = ["SET" if kind == "set" else "LIST", *elements]
                elif fields is not None:
                    heap[key] = [
                        "INSTANCE",
                        label,
                        *([field["name"], field["value"]] for field in fields),
                    ]
                    attributes[key] = {
                        "type": [field["type"] for field in fields]
                    }
                    if self._should_include_primitive_bits:
                        attributes[key]["fieldBinary"] = [
                            field.get("binary") for field in fields
                        ]
                elif not self._should_inline_strings:
                    heap[key] = [
                        "INSTANCE",
                        "String",
                        ["___NO_LABEL!___", payload],
                    ]
        if self._is_modern:
            return {"heap": heap}
        return {"heap": heap, "heap_attrs": attributes}

    def _frame(self, call: _model.Call, number: int, is_top: bool) -> Row:
        """Encodes one invocation with its original location.

        Args:
            call: Recorded invocation.
            number: Stable invocation number.
            is_top: Whether this frame is highlighted.

        Returns:
            A modern or Python Tutor frame.

        Raises:
            ValueError: A receiver or local cannot be represented.
        """
        _, method, locals_by_name, source_path, line = call
        bindings = self._bindings(
            {
                name: slot
                for name, slot in locals_by_name.items()
                if name != "this"
            }
        )
        receiver = None
        if "this" in locals_by_name:
            match locals_by_name["this"]:
                case ("ref", str(object_id)) if object_id in self._objects:
                    receiver = self._slot(locals_by_name["this"])
                case _:
                    raise ValueError("invalid receiver reference")
        if self._is_modern:
            return {
                "methodName": method,
                "callId": number,
                "line": line,
                "file": source_path,
                "this": receiver,
                "locals": bindings,
                "isHighlighted": is_top,
            }
        if receiver is not None:
            receiver_type = self._objects[locals_by_name["this"][1]][1]
            bindings.insert(
                0,
                {
                    "name": "this",
                    "type": receiver_type,
                    "value": receiver,
                    "final": True,
                },
            )
        slots, attributes = _tutor_scope(bindings)
        return {
            "func_name": f"{method}:{line or 0}",
            "file": source_path,
            "frame_id": number,
            "unique_hash": str(number),
            "encoded_locals": slots,
            "ordered_varnames": list(slots),
            "locals_attrs": attributes,
            "is_highlighted": is_top,
            "parent_frame_id_list": [],
            "is_parent": False,
            "is_zombie": False,
        }

    def _stack(
        self, calls: tuple[_model.Call, ...], number_by_call: dict[str, int]
    ) -> list[Row]:
        """Encodes one observed stack in calling order.

        Args:
            calls: Invocations from oldest to newest.
            number_by_call: Recording-wide invocation numbers.

        Returns:
            Frames with only the newest invocation highlighted.

        Raises:
            ValueError: A frame cannot be represented.
        """
        return [
            self._frame(call, number_by_call[call[0]], index == len(calls))
            for index, call in enumerate(calls, 1)
        ]

    def _threads(
        self, step: _model.Step, number_by_call: dict[str, int], position: int
    ) -> tuple[tuple[_model.Call, ...], list[Row], Row]:
        """Encodes all stacks in observation order and identifies the trigger.

        Args:
            step: One multithread observation.
            number_by_call: Recording-wide invocation numbers.
            position: One-based position in the retained sequence.

        Returns:
            Triggering calls, ordered threads and the triggering row.

        Raises:
            ValueError: Thread context is inconsistent or a frame is invalid.
        """
        triggering_thread_id = getattr(step, "triggering_thread_id", None)
        details_by_thread = getattr(step, "thread_details", None)
        calls_by_thread = dict(step.threads)
        if (
            len(calls_by_thread) != len(step.threads)
            or not isinstance(triggering_thread_id, str)
            or triggering_thread_id not in calls_by_thread
            or not isinstance(details_by_thread, Mapping)
            or details_by_thread.keys() != calls_by_thread.keys()
        ):
            raise ValueError(f"invalid multithread context at step {position}")
        thread_by_id = {}
        for thread_id, calls in step.threads:
            match details_by_thread[thread_id]:
                case (str(name), str(state)) if state in _THREAD_STATES:
                    thread_by_id[thread_id] = {
                        "id": self._number_by_object[thread_id],
                        "name": name,
                        "state": state,
                        "callStack": self._stack(calls, number_by_call),
                    }
                case _:
                    raise ValueError(
                        f"invalid thread details at step {position}"
                    )
            if state == "TERMINATED" and calls:
                raise ValueError(
                    f"terminated thread has frames at step {position}"
                )
        if (
            step.cause == ("thread_death",)
            and details_by_thread[triggering_thread_id][1] != "TERMINATED"
        ):
            raise ValueError(f"invalid thread death at step {position}")
        return (
            calls_by_thread[triggering_thread_id],
            list(thread_by_id.values()),
            thread_by_id[triggering_thread_id],
        )

    def state(
        self, step: _model.Step, number_by_call: dict[str, int], position: int
    ) -> Row:
        """Writes the observed stack, bindings, heap and event.

        Args:
            step: One committed observation.
            number_by_call: Stable invocation numbers.
            position: One-based position in the retained sequence.

        Returns:
            Step fields other than input and output.

        Raises:
            ValueError: Invalid thread, cause, frame or heap evidence.
        """
        threads = None
        trigger_number = None
        event = "step_line"
        if not self._is_multithread:
            if len(step.threads) != 1:
                raise ValueError("single-stack step requires one thread")
            ((_, calls),) = step.threads
            stack = self._stack(calls, number_by_call)
        else:
            calls, threads, triggering_thread = self._threads(
                step, number_by_call, position
            )
            stack = triggering_thread["callStack"]
            trigger_number = triggering_thread["id"]
        cause = _cause(step.cause, calls, number_by_call)
        if threads is not None:
            if cause.get("isEntry"):
                event = "main_exit"
            elif cause["kind"] in ("exception", "thread_start", "thread_death"):
                event = cause["kind"]
        method, source_path, line = (
            (calls[-1][1], calls[-1][3], calls[-1][4])
            if calls
            else ("", None, 0)
        )
        row: Row = {
            "file": source_path,
            "line": line,
            "event": event,
            **self._heap(),
        }
        statics = self._bindings(step.statics)
        if self._is_modern:
            row.update(
                step=position,
                method=method,
                callStack=stack,
                statics=statics,
                cause=cause,
                threads=threads,
                triggeringThreadId=trigger_number,
            )
        else:
            slots, attributes = _tutor_scope(statics)
            row.update(
                func_name=method,
                stack_to_render=stack,
                globals=slots,
                ordered_globals=list(slots),
                globals_attrs=attributes,
            )
        return row


def sequence(
    capture: _model.Capture,
    stdin: str,
    display: Display,
) -> list[Row]:
    """Writes each retained position once, including identical neighbors.

    Args:
        capture: Original recording with complete stream chunks.
        stdin: Submitted standard input text.
        display: Output format and optional primitive and string displays.

    Returns:
        Steps in retained order.

    Raises:
        ValueError: Unsupported or inconsistent history, stream or input.
    """
    steps = capture.steps
    if not steps:
        return []
    thread_ids: Iterable[str] = ()
    if capture.multithread:
        for position, step in enumerate(steps, 1):
            match getattr(step, "cause", None):
                case None | ("unknown",):
                    raise ValueError(f"unknown cause at step {position}")
        thread_ids = (
            thread_id for step in steps for thread_id, _ in step.threads
        )
    number_by_call = _numbers(
        call[0] for step in steps for _, calls in step.threads for call in calls
    )
    number_by_object = _numbers(
        chain((key for step in steps for key in step.objects), thread_ids)
    )
    stdin_bytes = stdin.encode("utf-16-le", "surrogatepass")
    rows = []
    returned_ids = set()
    ended_threads = set()
    has_entry_returned = False
    previous_stdout_count = previous_stderr_count = 0
    for position, step in enumerate(steps, 1):
        snapshot = _Snapshot(
            step.objects,
            number_by_object,
            display,
            capture.multithread,
        )
        row = snapshot.state(step, number_by_call, position)
        active_ids = set()
        for thread_id, calls in step.threads:
            if thread_id in ended_threads:
                raise ValueError(f"dead thread reused at step {position}")
            for call_id, *_ in calls:
                if call_id in returned_ids:
                    raise ValueError(
                        f"returned invocation reused at step {position}"
                    )
                if capture.multithread and call_id in active_ids:
                    raise ValueError(f"duplicate invocation at step {position}")
                active_ids.add(call_id)
        if capture.multithread and step.cause == ("thread_death",):
            ended_threads.add(step.triggering_thread_id)
        if step.cause[0] == "method_exit":
            returned_ids.add(step.cause[1])
            if capture.multithread and step.cause[2]:
                if has_entry_returned:
                    raise ValueError(
                        f"repeated entry return at step {position}"
                    )
                has_entry_returned = True
        stdout_count, stderr_count = step.visible_chunks
        try:
            consumed = _consumed(stdin_bytes, step.input)
        except ValueError as error:
            raise ValueError(
                f"Cannot display input at step {position} ({error})"
            ) from error
        row.update(
            stdout=_prefix(capture.stdout[0], stdout_count),
            stderr=_prefix(capture.stderr[0], stderr_count),
            stdinConsumed=consumed,
            stdinOffset=step.input[1],
        )
        if (
            stdout_count < previous_stdout_count
            or stderr_count < previous_stderr_count
        ):
            raise ValueError(f"visible_chunks decreased at step {position}")
        previous_stdout_count, previous_stderr_count = step.visible_chunks
        rows.append(row)
    return rows
