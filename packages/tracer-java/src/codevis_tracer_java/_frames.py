"""Read submitted Java frames while every guest thread is suspended."""

import itertools
import re
from typing import Any

from codevis_tracer_java import _model, _source, _wire

_ELEMENT_BYTES = 64
_LAMBDA_MARKER = "$$Lambda.0x"
_ARRAY_LIST = "Ljava/util/ArrayList;"
_ARRAY_VIEW = "Ljava/util/Arrays$ArrayList;"
_LIST12 = "Ljava/util/ImmutableCollections$List12;"
_STORAGE_BY_LIST = {
    _ARRAY_LIST: "elementData",
    _ARRAY_VIEW: "a",
    "Ljava/util/ImmutableCollections$ListN;": "elements",
}
_LINKED_MAP = "Ljava/util/LinkedHashMap;"
_LINKED_SET = "Ljava/util/LinkedHashSet;"
_COLLECTIONS = (*_STORAGE_BY_LIST, _LIST12, _LINKED_MAP, _LINKED_SET)
_ENTRY = "Ljava/util/LinkedHashMap$Entry;"
_OBJECT = "Ljava/lang/Object;"
_TAG_BY_WRAPPER = {
    "Ljava/lang/Boolean;": "Z",
    "Ljava/lang/Byte;": "B",
    "Ljava/lang/Character;": "C",
    "Ljava/lang/Short;": "S",
    "Ljava/lang/Integer;": "I",
    "Ljava/lang/Long;": "J",
    "Ljava/lang/Float;": "F",
    "Ljava/lang/Double;": "D",
}
_PRIMITIVES = {
    "B": ("byte", 1),
    "Z": ("boolean", 1),
    "C": ("char", 2),
    "S": ("short", 2),
    "I": ("int", 4),
    "J": ("long", 8),
    "F": ("float", 4),
    "D": ("double", 8),
}
type Field = tuple[int, str, str, bool]
type Pending = list[tuple[int, int, str]]
type Method = tuple[int, int]
type Frame = tuple[int, int, int, int]
type Local = tuple[int, int, str, str, str, int, bool | None]


def text(reader: _source.Reader) -> str:
    """Reads a length-prefixed VM string including modified UTF-8.

    Args:
        reader: Response at a string field.

    Returns:
        Decoded Java text with surrogate pairs combined.
    """
    raw = reader.take(reader.num(4)).replace(b"\xc0\x80", b"\0")
    decoded_text = raw.decode("utf-8", "surrogatepass")
    return decoded_text.encode("utf-16-le", "surrogatepass").decode(
        "utf-16-le", "surrogatepass"
    )


def typename(signature: str) -> str:
    """Converts a JVM descriptor to a Java type name.

    Args:
        signature: Field or class descriptor.

    Returns:
        Qualified Java name with array suffixes.
    """
    base = signature.lstrip("[")
    name = (
        _PRIMITIVES[base][0]
        if base in _PRIMITIVES
        else base[1:-1].replace("/", ".")
    )
    return name + "[]" * (len(signature) - len(base))


def _generic_name(
    signature: str,
    source: _source.ClassFile,
    *,
    is_simple: bool,
    is_field: bool,
) -> str | None:
    """Formats a JVM variable signature without guessing type arguments.

    Args:
        signature: Generic signature from the debugger, possibly empty.
        source: Compiled class with member names for nested types.
        is_simple: Shorten each class name separately.
        is_field: Fall back when a field needs an owner's type bindings.

    Returns:
        The declaration label, or None to use the erased descriptor.
    """
    if not signature:
        return None
    position = 0

    def read_type() -> str:
        """Consumes one type or wildcard argument at the current position.

        Returns:
            The formatted type including its array dimensions.

        Raises:
            ValueError: A field depends on an unresolved type variable.
        """
        nonlocal position
        marker = signature[position]
        position += 1
        if marker == "*":
            return "?"
        if marker in "+-":
            bound = "extends" if marker == "+" else "super"
            return f"? {bound} {read_type()}"
        if marker == "[":
            return read_type() + "[]"
        if marker in _PRIMITIVES:
            return _PRIMITIVES[marker][0]
        if marker == "T":
            if is_field:
                raise ValueError
            end = signature.index(";", position)
            variable = signature[position:end]
            position = end + 1
            return variable
        if marker != "L":
            raise ValueError
        names = []
        while True:
            start = position
            while signature[position] not in "<.;":
                position += 1
            binary_name = signature[start:position]
            # A dollar sign alone does not establish a nested class.
            members = []
            while binary_name in source.member_by_binary_name:
                binary_name, member = source.member_by_binary_name[binary_name]
                members.append(member)
            names.append(binary_name.replace("/", "."))
            names.extend(reversed(members))
            arguments = []
            if signature[position] == "<":
                position += 1
                while signature[position] != ">":
                    arguments.append(read_type())
                position += 1
            separator = signature[position]
            position += 1
            if separator == ";":
                break
            if separator != ".":
                raise ValueError
        name = ".".join(names)
        if is_simple:
            name = name.rsplit(".", 1)[-1]
        return f"{name}<{', '.join(arguments)}>" if arguments else name

    try:
        label = read_type()
    except IndexError, ValueError, RecursionError:
        return None
    return label if position == len(signature) else None


def check(options: dict[str, Any], name: str, count: int, reason: str) -> None:
    """Enforces a finite inclusive limit.

    Args:
        options: Resolved settings.
        name: Limit key.
        count: Proposed usage including the new data.
        reason: StopError reason for an excess.

    Raises:
        StopError: The new observation exceeds the budget.
    """
    limit = options[name]
    if limit is not None and count > limit:
        raise _model.StopError(reason)


class Frames:
    """Tracks per-thread invocations independently of visible selections.

    Attributes:
        classes: Prepared submitted types.
        methods: Method names and signatures indexed by VM IDs.
        objects: Objects for the current observation.
        elements: Number of observed frames, locals and elements.
        string_bytes: Modified UTF-8 bytes of strings read in this snapshot.
        minimum_bytes: Lower bound on the accounted size of the snapshot.
    """

    def __init__(self, vm: _wire.Connection, options: dict[str, Any]) -> None:
        """Binds metadata and identity tracking to a single VM.

        Args:
            vm: Connected debugger.
            options: Resolved inspection settings.
        """
        self._vm = vm
        self._options = options
        self.classes: dict[int, _source.ClassFile] = {}
        self.methods: dict[Method, tuple[str, str]] = {}
        self._loader_id: int | None = None
        self._can_read_pool: bool | None = None
        self._list_sentinel_id: int | None = None
        self._host_by_name: dict[str, _source.ClassFile] = {}
        self._functional_by_class: dict[
            int, tuple[str, str | None, list[Field] | None]
        ] = {}
        self._statics: dict[int, list[Field]] = {}
        self._instances: dict[int, list[Field]] = {}
        self._layouts: dict[int, list[Field]] = {}
        self._platform_layouts: dict[int, dict[tuple[str, str], int]] = {}
        self._variables: dict[Method, list[Local]] = {}
        self._active: dict[int, list[tuple[Method, str]]] = {}
        self._next = 0
        self.begin_snapshot()

    def begin_snapshot(self) -> None:
        """Starts a fresh heap and budget counts for all threads and statics.

        Retained steps keep their own heap. Invocation IDs and VM metadata
        persist across snapshots.
        """
        self.objects: dict[str, tuple] = {}
        self.elements = 0
        self.string_bytes = 0

    @property
    def minimum_bytes(self) -> int:
        """Minimum accounted bytes before encoding the completed step."""
        return 256 + 128 * len(self.objects) + _ELEMENT_BYTES * self.elements

    def identify(self, thread: int, stack: list[Frame]) -> list[str]:
        """Keeps a stable prefix and allocates new IDs for new invocations.

        Args:
            thread: VM thread ID.
            stack: Submitted frames in calling order.

        Returns:
            Call IDs in stack order.
        """
        active = self._active.setdefault(thread, [])
        for depth, (_, class_id, method_id, _) in enumerate(stack):
            key = (class_id, method_id)
            if depth < len(active) and active[depth][0] != key:
                del active[depth:]
            if depth == len(active):
                active.append((key, str(self._next)))
                self._next += 1
        del active[len(stack) :]
        return [call_id for _, call_id in active]

    def enter(self, thread: int, key: Method) -> None:
        """Discards stale invocations at or below the new call's depth.

        A caught exception can unwind frames without method exit events.
        Only a re-entry into a previously observed method can look like
        the same invocation at the next sparse stop.

        Args:
            thread: VM thread ID.
            key: Entering class and method IDs.
        """
        active = self._active.get(thread, [])
        if any(method == key for method, _ in active):
            vm = self._vm
            count = vm.command(
                11, 7, _wire.integer(thread, vm.object_id_bytes)
            ).num(4)
            stack = self.stack(thread, count)
            del active[len(stack) - 1 :]

    def stack(self, thread: int, count: int) -> list[Frame]:
        """Filters library frames after the caller has counted them.

        Args:
            thread: VM thread ID.
            count: Total observed frame count.

        Returns:
            Submitted frames, oldest first.
        """
        if not count:
            return []
        vm = self._vm
        frame_reply = vm.command(
            11,
            6,
            _wire.integer(thread, vm.object_id_bytes)
            + _wire.integer(0)
            + _wire.integer(count),
        )
        frames = []
        for _ in range(frame_reply.num(4)):
            frame = frame_reply.num(vm.frame_id_bytes)
            class_id, method_id, offset = vm.location(frame_reply)
            if class_id in self.classes:
                frames.append((frame, class_id, method_id, offset))
        return frames[::-1]

    def declared_methods(
        self, type_id: int, *, is_public_only: bool = False
    ) -> dict[int, tuple[str, str]]:
        """Reads method names and signatures for one prepared type.

        Args:
            type_id: Runtime type ID.
            is_public_only: Select public instance methods of a generated proxy.

        Returns:
            Name and descriptor pairs keyed by method ID.

        Raises:
            ProtocolError: The VM rejected the method query.
        """
        vm = self._vm
        reply = vm.command(2, 5, _wire.integer(type_id, vm.type_id_bytes))
        method_by_id = {}
        for _ in range(reply.num(4)):
            method_id = reply.num(vm.method_id_bytes)
            name, descriptor = text(reply), text(reply)
            flags = reply.num(4)
            if is_public_only and (
                not flags & 0x0001 or flags & 0x0008 or name.startswith("<")
            ):
                continue
            method_by_id[method_id] = name, descriptor
        return method_by_id

    def _declared_fields(
        self, class_id: int
    ) -> list[tuple[int, str, str, str, int]]:
        """Reads field metadata declared directly by a class.

        Args:
            class_id: Prepared VM type ID.

        Returns:
            IDs, names, descriptors, generic signatures and access flags.
        """
        vm = self._vm
        reply = vm.command(2, 14, _wire.integer(class_id, vm.type_id_bytes))
        return [
            (
                reply.num(vm.field_id_bytes),
                text(reply),
                text(reply),
                text(reply),
                reply.num(4),
            )
            for _ in range(reply.num(4))
        ]

    def prepare(
        self, class_id: int, source: _source.ClassFile, loader_id: int
    ) -> None:
        """Records the submitted class and its fields in declaration order.

        Args:
            class_id: Prepared reference type in the submitted loader.
            source: Compiled class metadata.
            loader_id: Loader shared by submitted classes.
        """
        self._loader_id = loader_id
        self._host_by_name[source.name] = source
        self.classes[class_id] = source
        self._statics[class_id] = []
        self._instances[class_id] = []
        for field_id, name, descriptor, generic, flags in self._declared_fields(
            class_id
        ):
            label = self._type_name(descriptor)
            if flags & 0x0008:
                fields = self._statics[class_id]
                name = f"{source.name}.{name}"
            else:
                fields = self._instances[class_id]
                label = (
                    _generic_name(
                        generic,
                        source,
                        is_simple=self._options["type_style"] == "simple",
                        is_field=True,
                    )
                    or label
                )
            fields.append((field_id, name, label, bool(flags & 0x0010)))

    def _instance_fields(self, class_id: int) -> list[Field]:
        """Lists submitted fields subclass first, qualifying hidden names.

        Args:
            class_id: Runtime class of the observed instance.

        Returns:
            Ordered fields with unique binding names for this class.
        """
        if class_id not in self._layouts:
            vm = self._vm
            fields = []
            seen = set()
            owner = class_id
            while owner in self.classes:
                for field_id, name, label, is_final in self._instances[owner]:
                    if name in seen:
                        name = f"{self.classes[owner].name}.{name}"
                    seen.add(name)
                    fields.append((field_id, name, label, is_final))
                owner = vm.command(
                    3, 1, _wire.integer(owner, vm.type_id_bytes)
                ).num(vm.type_id_bytes)
            self._layouts[class_id] = fields
        return self._layouts[class_id]

    def reference_type(self, object_id: int) -> tuple[int, str]:
        """Looks up an object's actual type, including exceptions.

        Args:
            object_id: Non-null guest ID.

        Returns:
            VM type ID and JVM reference signature.
        """
        vm = self._vm
        reply = vm.command(9, 1, _wire.integer(object_id, vm.object_id_bytes))
        reply.take(1)
        class_id = reply.num(vm.type_id_bytes)
        return class_id, text(
            vm.command(2, 1, _wire.integer(class_id, vm.type_id_bytes))
        )

    def _type_name(self, descriptor: str) -> str:
        """Formats a type without changing the identity of its declaring class.

        Args:
            descriptor: JVM descriptor of a field, local or heap object.

        Returns:
            Type label in the requested style.
        """
        name = typename(descriptor)
        if self._options["type_style"] == "simple":
            return name.rsplit(".", 1)[-1]
        return name

    def _check_elements(self, count: int) -> None:
        """Checks the proposed cost before reading any element payloads.

        Args:
            count: Additional elements.

        Raises:
            StopError: The elements would exceed either snapshot budget.
        """
        check(
            self._options,
            "max_elements",
            self.elements + count,
            "element_limit",
        )
        check(
            self._options,
            "max_snapshot_bytes",
            self.minimum_bytes + _ELEMENT_BYTES * count,
            "snapshot_byte_limit",
        )

    def _charge(self, count: int) -> None:
        """Reserves elements before fetching their payloads.

        Args:
            count: Additional elements.

        Raises:
            StopError: The elements would exceed either snapshot budget.
        """
        self._check_elements(count)
        self.elements += count

    def _value(
        self, reader: _source.Reader, tag: str, null_type: str, pending: Pending
    ) -> tuple:
        """Reads a value, reserving each new ID before following its edges.

        Args:
            reader: Response positioned after the value tag.
            tag: JDWP type character.
            null_type: Formatted type for a null reference.
            pending: Unread objects with their runtime type IDs and descriptors.

        Returns:
            Typed slot. Unsupported object bodies remain unavailable.
        """
        if tag in _PRIMITIVES:
            name, width = _PRIMITIVES[tag]
            raw = reader.take(width)
            signed_number = int.from_bytes(raw, "big", signed=True)
            if tag == "Z":
                return ("primitive", name, bool(signed_number))
            if tag == "C":
                return ("primitive", name, chr(int.from_bytes(raw, "big")))
            if tag in "FD":
                return ("primitive", name, raw.hex())
            return ("primitive", name, signed_number)
        return self._reference(
            reader.num(self._vm.object_id_bytes), null_type, pending
        )

    def _reference(
        self, object_id: int, null_type: str, pending: Pending
    ) -> tuple:
        """Reserves a referenced object once, including collection members.

        Args:
            object_id: Target ID or zero for null.
            null_type: Formatted type for a null reference.
            pending: Objects awaiting inspection in this snapshot.

        Returns:
            Reference to the reserved object or a typed null.
        """
        vm = self._vm
        if not object_id:
            return ("null", null_type)
        key = str(object_id)
        if key not in self.objects:
            check(
                self._options,
                "max_heap_objects",
                len(self.objects) + 1,
                "heap_limit",
            )
            class_id, actual = self.reference_type(object_id)
            kind = self._type_name(actual)
            self.objects[key] = ("unavailable", kind)
            limit_bytes = self._options["max_snapshot_bytes"]
            if actual == _OBJECT and not self._platform_fields(class_id):
                self.objects[key] = ("fields", kind, {})
            elif actual == "Ljava/lang/String;":
                # Each UTF-16 unit uses at most three modified UTF-8 bytes.
                # The reply includes a four-byte length before the string.
                remaining_bytes = (
                    None
                    if limit_bytes is None
                    else limit_bytes - self.string_bytes + 4
                )
                reply = vm.command(
                    10,
                    1,
                    _wire.integer(object_id, vm.object_id_bytes),
                    max_reply_bytes=remaining_bytes,
                )
                self.string_bytes += reply.getbuffer().nbytes - 4
                self.objects[key] = ("string", kind, text(reply))
            elif (
                actual.startswith("[")
                or class_id in self.classes
                or _LAMBDA_MARKER in actual
                or (
                    self._options["inspection"] == "TRUSTED"
                    and (actual in _COLLECTIONS or actual in _TAG_BY_WRAPPER)
                )
            ):
                pending.append((object_id, class_id, actual))
        return ("ref", key)

    def _table(self, class_id: int, method_id: int) -> list[Local]:
        """Caches local scopes per method, including empty synthetic methods.

        Args:
            class_id: Reference type ID.
            method_id: Method ID.

        Returns:
            Scope intervals, names, debugger tags, labels, slots and finality.

        Raises:
            ProtocolError: Debugger error other than absent debug data.
        """
        key = class_id, method_id
        if key not in self._variables:
            vm = self._vm
            rows = []
            try:
                table_reply = vm.command(
                    6,
                    5,
                    _wire.integer(class_id, vm.type_id_bytes)
                    + _wire.integer(method_id, vm.method_id_bytes),
                )
            except _wire.ProtocolError as exc:
                if exc.args != (101,):
                    raise
            else:
                table_reply.take(4)
                for _ in range(table_reply.num(4)):
                    start = table_reply.num(8)
                    name, descriptor = text(table_reply), text(table_reply)
                    label = _generic_name(
                        text(table_reply),
                        self.classes[class_id],
                        is_simple=self._options["type_style"] == "simple",
                        is_field=False,
                    ) or self._type_name(descriptor)
                    is_final = self.classes[class_id].finality(
                        self.methods[key], name, start
                    )
                    rows.append(
                        (
                            start,
                            start + table_reply.num(4),
                            name,
                            descriptor[0],
                            label,
                            table_reply.num(4),
                            is_final,
                        )
                    )
            # javac can list an inner scope before its enclosing locals.
            rows.sort(key=lambda scope: (scope[0], scope[5]))
            self._variables[key] = rows
        return self._variables[key]

    def calls(self, thread: int, stack: list[Frame]) -> tuple[_model.Call, ...]:
        """Reads each active binding at its frame's live bytecode position.

        Args:
            thread: VM thread ID.
            stack: Filtered frames in calling order.

        Returns:
            Calls with locals, debug paths and current source lines.
        """
        vm = self._vm
        calls = []
        pending: Pending = []
        for call_id, (frame, class_id, method_id, offset) in zip(
            self.identify(thread, stack), stack, strict=True
        ):
            name, signature = self.methods[class_id, method_id]
            source = self.classes[class_id]
            lines = source.methods[name, signature]
            line = next(
                (
                    number
                    for number, start in reversed(lines)
                    if start <= offset
                ),
                None,
            )
            scopes = self._table(class_id, method_id)
            visible = [
                (variable, tag, label, slot, is_final)
                for start, end, variable, tag, label, slot, is_final in scopes
                if start <= offset < end
                and not (
                    name == "main"
                    and slot == 0
                    and self._options["remove_main_args"]
                )
            ]
            self._charge(1 + len(visible))
            binding_by_name = {}
            if visible:
                request_bytes = _wire.integer(
                    thread, vm.object_id_bytes
                ) + _wire.integer(frame, vm.frame_id_bytes)
                request_bytes += _wire.integer(len(visible)) + b"".join(
                    _wire.integer(slot) + tag.encode()
                    for _, tag, _, slot, _ in visible
                )
                locals_reply = vm.command(16, 1, request_bytes)
                locals_reply.take(4)
                for variable, _, label, _, is_final in visible:
                    observed = self._value(
                        locals_reply,
                        chr(locals_reply.num(1)),
                        label,
                        pending,
                    )
                    binding_by_name[variable] = (
                        observed
                        if variable == "this"
                        else (
                            "declared",
                            label,
                            is_final,
                            observed,
                        )
                    )
            calls.append(
                (call_id, name, binding_by_name, source.source_path, line)
            )
        self._expand(pending)
        return tuple(calls)

    def _field_values(
        self,
        owner_id: int,
        field_ids: tuple[int, ...],
        *,
        is_static: bool = False,
    ) -> _source.Reader:
        """Fetches tagged field values in request order.

        Args:
            owner_id: VM object or class ID.
            field_ids: Instance or static fields to read together.
            is_static: Whether the owner is a class.

        Returns:
            Reply positioned at the first tagged value.

        Raises:
            ProtocolError: The VM returned an inconsistent field count.
        """
        vm = self._vm
        request = _wire.integer(
            owner_id, vm.type_id_bytes if is_static else vm.object_id_bytes
        )
        request += _wire.integer(len(field_ids)) + b"".join(
            _wire.integer(field_id, vm.field_id_bytes) for field_id in field_ids
        )
        reply = (
            vm.command(2, 6, request)
            if is_static
            else vm.command(9, 2, request)
        )
        if reply.num(4) != len(field_ids):
            raise _wire.ProtocolError("Wrong number of field values")
        return reply

    def _bindings(
        self,
        owner_id: int,
        fields: list[Field],
        pending: Pending,
        *,
        is_static: bool,
    ) -> dict[str, tuple]:
        """Reads one group of fields directly without invoking guest methods.

        Args:
            owner_id: VM class or object ID.
            fields: Fields in the order requested.
            pending: Newly reached objects to inspect.
            is_static: Whether the owner is a class.

        Returns:
            Ordered bindings with declared types and finality.

        Raises:
            ProtocolError: The VM returned an inconsistent field count.
        """
        if not fields:
            return {}
        self._charge(len(fields))
        reply = self._field_values(
            owner_id, tuple(field[0] for field in fields), is_static=is_static
        )
        binding_by_name = {}
        for _, name, label, is_final in fields:
            slot = self._value(reply, chr(reply.num(1)), label, pending)
            binding_by_name[name] = (
                "declared",
                label,
                is_final,
                slot,
            )
        return binding_by_name

    def statics(self) -> dict[str, tuple]:
        """Reads prepared classes in binary name order, including static roots.

        Returns:
            Class-qualified static bindings for this snapshot.
        """
        pending: Pending = []
        bindings = {}
        for class_id in sorted(
            self.classes,
            key=lambda key: self.classes[key].name.encode("utf-16-be"),
        ):
            bindings.update(
                self._bindings(
                    class_id, self._statics[class_id], pending, is_static=True
                )
            )
        self._expand(pending)
        return bindings

    def standard_input(self) -> int:
        """Reads System.in at VM startup without retaining it in the heap.

        Returns:
            The original stream ID, or zero if it cannot be identified.
        """
        return self._static_reference(
            "Ljava/lang/System;", "in", "Ljava/io/InputStream;"
        )

    def _static_reference(self, owner: str, name: str, signature: str) -> int:
        """Reads a known JDK reference without adding a heap root.

        Args:
            owner: Runtime descriptor of the declaring class.
            name: Declared static field name.
            signature: Expected reference descriptor.

        Returns:
            The reference ID, or zero if the field cannot be identified.
        """
        vm = self._vm
        classes = vm.command(1, 2, _wire.string(owner))
        if classes.num(4) != 1:
            return 0
        classes.take(1)
        class_id = classes.num(vm.type_id_bytes)
        for field_id, field_name, descriptor, _, flags in self._declared_fields(
            class_id
        ):
            if flags & 0x0008 and (field_name, descriptor) == (name, signature):
                reply = self._field_values(
                    class_id, (field_id,), is_static=True
                )
                reply.take(1)
                return reply.num(vm.object_id_bytes)
        return 0

    def receiver(self, thread_id: int) -> int:
        """Reads the receiver of the returning method.

        Args:
            thread_id: Suspended thread at a method exit.

        Returns:
            The receiver ID, or zero without a current instance.
        """
        vm = self._vm
        thread = _wire.integer(thread_id, vm.object_id_bytes)
        frames = vm.command(11, 6, thread + _wire.integer(0) + _wire.integer(1))
        if frames.num(4) != 1:
            return 0
        reply = vm.command(16, 3, thread + frames.take(vm.frame_id_bytes))
        reply.take(1)
        return reply.num(vm.object_id_bytes)

    def _platform_fields(self, class_id: int) -> dict[tuple[str, str], int]:
        """Finds inherited instance fields of a known JDK class.

        Args:
            class_id: VM type ID in this recording.

        Returns:
            Field IDs keyed by name and descriptor, subclass first.
        """
        if class_id not in self._platform_layouts:
            vm = self._vm
            field_by_signature = {}
            owner = class_id
            while owner:
                for (
                    field_id,
                    name,
                    signature,
                    _,
                    flags,
                ) in self._declared_fields(owner):
                    if not flags & 0x0008:
                        field_by_signature.setdefault(
                            (name, signature), field_id
                        )
                owner = vm.command(
                    3, 1, _wire.integer(owner, vm.type_id_bytes)
                ).num(vm.type_id_bytes)
            self._platform_layouts[class_id] = field_by_signature
        return self._platform_layouts[class_id]

    def _reader_field(
        self, owner_id: int, owner_type: str, name: str, signature: str
    ) -> int:
        """Follows one reference in a known JDK reader layout.

        Args:
            owner_id: Object to inspect, possibly null.
            owner_type: Required runtime descriptor.
            name: Field name.
            signature: Declared field descriptor.

        Returns:
            Target ID, or zero for null or an unrecognized layout.
        """
        if not owner_id:
            return 0
        class_id, actual = self.reference_type(owner_id)
        if actual != owner_type:
            return 0
        field_id = self._platform_fields(class_id).get((name, signature))
        if field_id is None:
            return 0
        reply = self._field_values(owner_id, (field_id,))
        reply.take(1)
        return reply.num(self._vm.object_id_bytes)

    def reads_standard_input(self, reader_id: int, stream_id: int) -> bool:
        """Checks for a UTF-8 BufferedReader over the original System.in.

        Args:
            reader_id: Newly constructed reader.
            stream_id: Original non-null standard input stream.

        Returns:
            Whether the complete reader chain and charset match.
        """
        input_reader_id = self._reader_field(
            reader_id, "Ljava/io/BufferedReader;", "in", "Ljava/io/Reader;"
        )
        decoder_type = "Lsun/nio/cs/StreamDecoder;"
        decoder_id = self._reader_field(
            input_reader_id, "Ljava/io/InputStreamReader;", "sd", decoder_type
        )
        if (
            self._reader_field(
                decoder_id, decoder_type, "in", "Ljava/io/InputStream;"
            )
            != stream_id
        ):
            return False
        charset_id = self._reader_field(
            decoder_id, decoder_type, "cs", "Ljava/nio/charset/Charset;"
        )
        return (
            bool(charset_id)
            and self.reference_type(charset_id)[1] == "Lsun/nio/cs/UTF_8;"
        )

    def line_position(
        self, reader_id: int, class_id: int, input_units: int
    ) -> int | None:
        """Measures a line position only when one buffer holds all input.

        Args:
            reader_id: Verified standard input reader.
            class_id: BufferedReader class ID.
            input_units: Supplied length in UTF-16 units.

        Returns:
            Absolute UTF-16 position, or None for an unproven buffer origin.
        """
        field_by_signature = self._platform_fields(class_id)
        position_id = field_by_signature.get(("nextChar", "I"))
        count_id = field_by_signature.get(("nChars", "I"))
        if position_id is None or count_id is None:
            return None
        reply = self._field_values(reader_id, (position_id, count_id))
        reply.take(1)
        position = reply.num(4)
        reply.take(1)
        if reply.num(4) != input_units or position > input_units:
            return None
        return position

    def _short_list(
        self, object_id: int, class_id: int, pending: Pending
    ) -> tuple:
        """Reads one or two members by checking the JDK's empty marker.

        Args:
            object_id: Suspended list to inspect.
            class_id: Exact List12 runtime class.
            pending: Referenced objects awaiting inspection.

        Returns:
            An ordered array record or an unavailable record for an
            unrecognized layout.

        Raises:
            StopError: A snapshot budget would be exceeded.
            ProtocolError: The VM rejected a read or returned a wrong count.
        """
        label = self._type_name(_LIST12)
        unavailable = ("unavailable", label)
        field_by_signature = self._platform_fields(class_id)
        first_id = field_by_signature.get(("e0", _OBJECT))
        second_id = field_by_signature.get(("e1", _OBJECT))
        if first_id is None or second_id is None:
            return unavailable
        if self._list_sentinel_id is None:
            self._list_sentinel_id = self._static_reference(
                "Ljava/util/ImmutableCollections;", "EMPTY", _OBJECT
            )
        if not self._list_sentinel_id:
            return unavailable
        reply = self._field_values(object_id, (first_id, second_id))
        member_ids = []
        for _ in range(2):
            reply.take(1)
            member_id = reply.num(self._vm.object_id_bytes)
            if not member_id:
                return unavailable
            member_ids.append(member_id)
        if member_ids[1] == self._list_sentinel_id:
            member_ids.pop()
        self._charge(len(member_ids))
        component_type = self._type_name(_OBJECT)
        elements = tuple(
            self._reference(member_id, component_type, pending)
            for member_id in member_ids
        )
        return ("array", label, elements)

    def _list_storage(
        self, object_id: int, class_id: int, descriptor: str
    ) -> tuple[bytes, int] | None:
        """Finds the occupied prefix of a suspended array-backed JDK list.

        Args:
            object_id: List identity to keep in the snapshot.
            class_id: Runtime class of the list.
            descriptor: Exact runtime descriptor of a supported list.

        Returns:
            Encoded array ID and logical size, or None if the layout or
            capacity cannot account for the list.

        Raises:
            ProtocolError: The VM rejected a read or returned a wrong count.
        """
        field_by_signature = self._platform_fields(class_id)
        name = _STORAGE_BY_LIST[descriptor]
        storage_id = field_by_signature.get((name, "[" + _OBJECT))
        if storage_id is None:
            return None
        size = None
        if descriptor == _ARRAY_LIST:
            size_id = field_by_signature.get(("size", "I"))
            if size_id is None:
                return None
            reply = self._field_values(object_id, (size_id, storage_id))
            if reply.take(1) != b"I":
                return None
            size = reply.num(4)
        else:
            reply = self._field_values(object_id, (storage_id,))
        if reply.take(1) != b"[":
            return None
        array_id = reply.take(self._vm.object_id_bytes)
        target_id = int.from_bytes(array_id, "big")
        if not target_id:
            return None
        array_type = self.reference_type(target_id)[1]
        if descriptor == _ARRAY_VIEW:
            # Arrays.asList keeps the caller's reference array, e.g. String[].
            if not array_type.startswith(("[L", "[[")):
                return None
        elif array_type != "[" + _OBJECT:
            return None
        capacity = self._vm.command(13, 1, array_id).num(4)
        if size is None:
            return array_id, capacity
        if size > capacity:
            return None
        return array_id, size

    def _collection(
        self, object_id: int, class_id: int, descriptor: str, pending: Pending
    ) -> tuple:
        """Reads linked entries in encounter order without calling Map.get.

        Args:
            object_id: Suspended linked collection.
            class_id: Exact JDK collection class.
            descriptor: Runtime descriptor of the set or map.
            pending: Newly reached logical members to inspect.

        Returns:
            A typed collection, or unavailable for an unknown layout or
            inconsistent chain. Only a validated chain counts toward the
            retained snapshot.

        Raises:
            StopError: The snapshot would exceed a capture limit.
            ProtocolError: The VM rejected a read or returned a wrong count.
        """
        type_name = self._type_name(descriptor)
        unavailable = ("unavailable", type_name)
        is_set = descriptor == _LINKED_SET
        object_id_bytes = self._vm.object_id_bytes
        if is_set:
            map_field_id = self._platform_fields(class_id).get(
                ("map", "Ljava/util/HashMap;")
            )
            if map_field_id is None:
                return unavailable
            reply = self._field_values(object_id, (map_field_id,))
            reply.take(1)
            map_id = reply.num(object_id_bytes)
            if not map_id:
                return unavailable
            map_class_id, actual = self.reference_type(map_id)
            if actual != _LINKED_MAP:
                return unavailable
        else:
            map_id, map_class_id = object_id, class_id
        map_field_by_signature = self._platform_fields(map_class_id)
        head_field_id = map_field_by_signature.get(("head", _ENTRY))
        size_field_id = map_field_by_signature.get(("size", "I"))
        if head_field_id is None or size_field_id is None:
            return unavailable
        reply = self._field_values(map_id, (head_field_id, size_field_id))
        reply.take(1)
        node_id = reply.num(object_id_bytes)
        reply.take(1)
        entry_count = int.from_bytes(reply.take(4), "big", signed=True)
        if entry_count < 0 or bool(node_id) != bool(entry_count):
            return unavailable
        if not entry_count:
            return ("set" if is_set else "map", type_name, ())
        slot_count = entry_count if is_set else 2 * entry_count
        self._check_elements(slot_count)

        node_class_id, _ = self.reference_type(node_id)
        node_field_by_signature = self._platform_fields(node_class_id)
        after_field_id = node_field_by_signature.get(("after", _ENTRY))
        key_field_id = node_field_by_signature.get(("key", _OBJECT))
        value_field_id = node_field_by_signature.get(("value", _OBJECT))
        if (
            after_field_id is None
            or key_field_id is None
            or value_field_id is None
        ):
            return unavailable
        field_ids = (
            (after_field_id, key_field_id)
            if is_set
            else (after_field_id, key_field_id, value_field_id)
        )
        # Validate the entire chain before publishing any member IDs.
        member_ids = []
        for _ in range(entry_count):
            if not node_id:
                return unavailable
            reply = self._field_values(node_id, field_ids)
            reply.take(1)
            node_id = reply.num(object_id_bytes)
            reply.take(1)
            member_ids.append(reply.num(object_id_bytes))
            if not is_set:
                reply.take(1)
                member_ids.append(reply.num(object_id_bytes))
        if node_id:
            return unavailable
        self.elements += slot_count
        member_type = self._type_name(_OBJECT)
        slots = (
            self._reference(member_id, member_type, pending)
            for member_id in member_ids
        )
        if is_set:
            return ("set", type_name, tuple(slots))
        return (
            "map",
            type_name,
            tuple(itertools.batched(slots, 2, strict=True)),
        )

    def _functional_layout(
        self, class_id: int, host: _source.ClassFile
    ) -> tuple[str, str | None, list[Field] | None]:
        """Matches a hidden class to a submitted implementation or its fields.

        Args:
            class_id: Generated runtime class ID.
            host: Submitted class named by the proxy.

        Returns:
            Display type, optional method text and observed field layout.
            A missing layout leaves captures unreported.

        Raises:
            ProtocolError: A debugger metadata query failed.
        """
        vm = self._vm
        request = _wire.integer(class_id, vm.type_id_bytes)
        unknown = ("lambda", None, None)
        loader_id = vm.command(2, 2, request).num(vm.object_id_bytes)
        if loader_id != self._loader_id:
            return unknown
        if self._can_read_pool is None:
            # canGetConstantPool is the twentieth CapabilitiesNew flag.
            self._can_read_pool = bool(vm.command(1, 17).take(20)[19])
        if not self._can_read_pool:
            return unknown
        try:
            pool_reply = vm.command(2, 18, request)
        except _wire.ProtocolError as error:
            # NOT_IMPLEMENTED or ABSENT_INFORMATION for this optional query.
            if error.args not in ((99,), (101,)):
                raise
            return unknown
        constant_count = pool_reply.num(4)
        pool_size_bytes = pool_reply.num(4)
        try:
            _, _, targets = _source.constant_pool(
                _source.Reader(pool_reply.take(pool_size_bytes)), constant_count
            )
        except ValueError, KeyError:
            return unknown
        # User methods can also have names starting with lambda$.
        implementations = [
            (method, descriptor)
            for owner, method, descriptor in targets
            if owner.replace("/", ".") == host.name
            and (method, descriptor) in host.lambda_methods
        ]
        if implementations:
            if len(implementations) != 1:
                return unknown
            (implementation,) = implementations
            lines = {line for line, _ in host.methods[implementation]}
            if len(lines) != 1:
                return unknown
            expression = host.expression_by_line.get(lines.pop())
            if expression is None:
                return unknown
            names, body = expression
            method_by_id = self.declared_methods(class_id, is_public_only=True)
            if len(method_by_id) != 1:
                return unknown
            ((name, signature),) = method_by_id.values()
            # Only primitive signatures give the complete source types here.
            match = re.fullmatch(r"\(([ZBCSIJFD]*)\)([ZBCSIJFD])", signature)
            # Captures precede the SAM parameters in the helper descriptor.
            if (
                not match
                or len(names) != len(match[1])
                or not implementation[1].endswith(signature[1:])
            ):
                return unknown
            parameters = ", ".join(
                f"{typename(tag)} {parameter}"
                for tag, parameter in zip(match[1], names, strict=True)
            )
            header = f"{typename(match[2])} {name}({parameters})"
            return "lambda", f"{header} {{\n    return {body};\n}}", None

        interfaces = vm.command(2, 10, request)
        if not interfaces.num(4):
            return unknown
        interface_id = interfaces.take(vm.type_id_bytes)
        label = self._type_name(text(vm.command(2, 1, interface_id))) + "λ"
        fields = [
            (field_id, name, self._type_name(descriptor), bool(flags & 0x0010))
            for field_id, name, descriptor, _, flags in self._declared_fields(
                class_id
            )
            if not flags & 0x0008
        ]
        return label, None, fields

    def _expand(self, pending: Pending) -> None:
        """Follows object and array edges once per ID without recursion.

        Args:
            pending: Objects reserved in this snapshot but not yet inspected.

        Raises:
            StopError: The snapshot would exceed a capture limit.
            ProtocolError: The VM rejected a read or returned a wrong count.
        """
        vm = self._vm
        while pending:
            object_id, class_id, descriptor = pending.pop()
            if class_id in self.classes:
                fields = self._bindings(
                    object_id,
                    self._instance_fields(class_id),
                    pending,
                    is_static=False,
                )
                self.objects[str(object_id)] = (
                    "fields",
                    self._type_name(descriptor),
                    fields,
                )
                continue
            if _LAMBDA_MARKER in descriptor and not descriptor.startswith("["):
                owner = descriptor[1:].rsplit(_LAMBDA_MARKER, 1)[0]
                host = self._host_by_name.get(owner.replace("/", "."))
                if host is None:
                    continue
                if class_id not in self._functional_by_class:
                    self._functional_by_class[class_id] = (
                        self._functional_layout(class_id, host)
                    )
                label, method, layout = self._functional_by_class[class_id]
                if method is not None:
                    record = ("lambda", label, method, None)
                elif layout is None:
                    record = ("unavailable", label)
                else:
                    fields = self._bindings(
                        object_id, layout, pending, is_static=False
                    )
                    record = ("fields", label, fields)
                self.objects[str(object_id)] = record
                continue
            if descriptor in (_LINKED_SET, _LINKED_MAP):
                self.objects[str(object_id)] = self._collection(
                    object_id, class_id, descriptor, pending
                )
                continue
            if descriptor in _TAG_BY_WRAPPER:
                tag = _TAG_BY_WRAPPER[descriptor]
                value_field_id = self._platform_fields(class_id).get(
                    ("value", tag)
                )
                if value_field_id is not None:
                    self._charge(1)
                    reply = self._field_values(object_id, (value_field_id,))
                    if chr(reply.num(1)) != tag:
                        continue
                    primitive = self._value(reply, tag, tag, pending)
                    self.objects[str(object_id)] = (
                        "box",
                        self._type_name(descriptor),
                        primitive[2],
                    )
                continue
            if descriptor == _LIST12:
                self.objects[str(object_id)] = self._short_list(
                    object_id, class_id, pending
                )
                continue
            if descriptor in _STORAGE_BY_LIST:
                storage = self._list_storage(object_id, class_id, descriptor)
                if storage is None:
                    continue
                array_id, length = storage
                component = _OBJECT
            else:
                array_id = _wire.integer(object_id, vm.object_id_bytes)
                length = vm.command(13, 1, array_id).num(4)
                component = descriptor[1:]
            self._charge(length)
            elements = []
            if length:
                reply = vm.command(
                    13, 2, array_id + _wire.integer(0) + _wire.integer(length)
                )
                element_tag = chr(reply.num(1))
                component_type = self._type_name(component)
                if reply.num(4) != length:
                    raise _wire.ProtocolError("Wrong number of array elements")
                for _ in range(length):
                    tag = (
                        element_tag
                        if element_tag in _PRIMITIVES
                        else chr(reply.num(1))
                    )
                    elements.append(
                        self._value(reply, tag, component_type, pending)
                    )
            self.objects[str(object_id)] = (
                "array",
                self._type_name(descriptor),
                tuple(elements),
            )
