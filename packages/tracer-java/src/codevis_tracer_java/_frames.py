"""Read submitted Java frames while every guest thread is suspended."""

from typing import Any

from ._model import Call, StopError
from ._source import ClassFile, Reader
from ._wire import Connection, ProtocolError, integer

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
type Method = tuple[int, int]
type Frame = tuple[int, int, int, int]


def text(r: Reader) -> str:
    """Reads a length-prefixed VM string including modified UTF-8.

    Args:
        r: Response at a string field.

    Returns:
        Decoded Java text with surrogate pairs combined.
    """
    raw = r.take(r.num(4)).replace(b"\xc0\x80", b"\0")
    value = raw.decode("utf-8", "surrogatepass")
    return value.encode("utf-16-le", "surrogatepass").decode(
        "utf-16-le", "surrogatepass"
    )


def typename(sig: str) -> str:
    """Converts a JVM descriptor to a Java type name.

    Args:
        sig: Field or class descriptor.

    Returns:
        Qualified Java name with array suffixes.
    """
    base = sig.lstrip("[")
    name = (
        _PRIMITIVES[base][0]
        if base in _PRIMITIVES
        else base[1:-1].replace("/", ".")
    )
    return name + "[]" * (len(sig) - len(base))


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
        raise StopError(reason)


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

    def __init__(self, vm: Connection, options: dict[str, Any]) -> None:
        """Binds metadata and identity tracking to a single VM.

        Args:
            vm: Connected debugger.
            options: Resolved inspection settings.
        """
        self._vm = vm
        self._options = options
        self.classes: dict[int, ClassFile] = {}
        self.methods: dict[Method, tuple[str, str]] = {}
        self._variables: dict[Method, list[tuple[int, int, str, str, int]]] = {}
        self._active: dict[int, list[tuple[Method, str]]] = {}
        self._next = 0
        self.objects: dict[str, tuple] = {}
        self.elements = 0
        self.string_bytes = 0

    @property
    def minimum_bytes(self) -> int:
        """Minimum accounted bytes before encoding the completed step."""
        return 256 + 128 * len(self.objects) + 64 * self.elements

    def identify(self, thread: int, stack: list[Frame]) -> list[str]:
        """Keeps a stable prefix and allocates new IDs for new invocations.

        Args:
            thread: VM thread ID.
            stack: Submitted frames in calling order.

        Returns:
            Call IDs in stack order.
        """
        active = self._active.setdefault(thread, [])
        for i, (_, cls, mid, _) in enumerate(stack):
            key = (cls, mid)
            if i < len(active) and active[i][0] != key:
                del active[i:]
            if i == len(active):
                active.append((key, str(self._next)))
                self._next += 1
        del active[len(stack) :]
        return [cid for _, cid in active]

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
            count = vm.command(11, 7, integer(thread, vm.obj)).num(4)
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
        r = vm.command(
            11, 6, integer(thread, vm.obj) + integer(0) + integer(count)
        )
        frames = []
        for _ in range(r.num(4)):
            frame = r.num(vm.frame)
            cls, mid, offset = vm.location(r)
            if cls in self.classes:
                frames.append((frame, cls, mid, offset))
        return frames[::-1]

    def signature(self, oid: int) -> str:
        """Looks up an object's actual type, including exceptions.

        Args:
            oid: Non-null guest ID.

        Returns:
            JVM reference signature.
        """
        vm = self._vm
        r = vm.command(9, 1, integer(oid, vm.obj))
        r.take(1)
        return text(vm.command(2, 1, r.take(vm.ref)))

    def _charge(self, n: int) -> None:
        """Reserves elements before fetching their payloads.

        Args:
            n: Additional elements.
        """
        self.elements += n
        check(self._options, "max_elements", self.elements, "element_limit")
        check(
            self._options,
            "max_snapshot_bytes",
            self.minimum_bytes,
            "snapshot_byte_limit",
        )

    def _value(
        self, r: Reader, tag: str, sig: str, arrays: list[tuple[int, str]]
    ) -> tuple:
        """Reads a value, reserving each new array before queuing its contents.

        Args:
            r: Response positioned after the value tag.
            tag: JDWP type character.
            sig: Declared descriptor used for null.
            arrays: Unread arrays for this stack, by object ID and descriptor.

        Returns:
            Typed slot. Unsupported object bodies remain unavailable.
        """
        if tag in _PRIMITIVES:
            name, width = _PRIMITIVES[tag]
            raw = r.take(width)
            value = int.from_bytes(raw, "big", signed=True)
            if tag == "Z":
                return ("primitive", name, bool(value))
            if tag == "C":
                return ("primitive", name, chr(int.from_bytes(raw, "big")))
            if tag in "FD":
                return ("primitive", name, raw.hex())
            return ("primitive", name, value)
        vm = self._vm
        oid = r.num(vm.obj)
        if not oid:
            return ("null", typename(sig))
        key = str(oid)
        if key not in self.objects:
            check(
                self._options,
                "max_heap_objects",
                len(self.objects) + 1,
                "heap_limit",
            )
            actual = self.signature(oid)
            kind = typename(actual)
            self.objects[key] = ("unavailable", kind)
            limit_bytes = self._options["max_snapshot_bytes"]
            if actual == "Ljava/lang/String;":
                # Each UTF-16 unit uses at most three modified UTF-8 bytes.
                # The reply includes a four-byte length before the string.
                remaining_bytes = (
                    None
                    if limit_bytes is None
                    else limit_bytes - self.string_bytes + 4
                )
                reply = vm.command(
                    10, 1, integer(oid, vm.obj), max_reply_bytes=remaining_bytes
                )
                self.string_bytes += reply.getbuffer().nbytes - 4
                self.objects[key] = ("string", kind, text(reply))
            elif actual.startswith("["):
                arrays.append((oid, actual))
        return ("ref", key)

    def _table(
        self, cls: int, mid: int
    ) -> list[tuple[int, int, str, str, int]]:
        """Caches local scopes per method, including empty synthetic methods.

        Args:
            cls: Reference type ID.
            mid: Method ID.

        Returns:
            Scope intervals, names, descriptors and local slots.

        Raises:
            ProtocolError: Debugger error other than absent debug data.
        """
        key = cls, mid
        if key not in self._variables:
            vm = self._vm
            rows = []
            try:
                r = vm.command(
                    6, 2, integer(cls, vm.ref) + integer(mid, vm.method)
                )
            except ProtocolError as exc:
                if exc.args != (101,):
                    raise
            else:
                r.take(4)
                for _ in range(r.num(4)):
                    start = r.num(8)
                    name, sig = text(r), text(r)
                    rows.append((start, start + r.num(4), name, sig, r.num(4)))
            self._variables[key] = rows
        return self._variables[key]

    def calls(self, thread: int, stack: list[Frame]) -> tuple[Call, ...]:
        """Reads each active binding at its frame's live bytecode position.

        Args:
            thread: VM thread ID.
            stack: Filtered frames in calling order.

        Returns:
            Calls with locals, debug paths and current source lines.
        """
        vm = self._vm
        calls = []
        arrays: list[tuple[int, str]] = []
        for cid, (frame, cls, mid, off) in zip(
            self.identify(thread, stack), stack, strict=True
        ):
            name, sig = self.methods[cls, mid]
            source = self.classes[cls]
            lines = source.methods[name, sig]
            line = next((n for n, at in reversed(lines) if at <= off), None)
            visible = [
                (var, desc, slot)
                for start, end, var, desc, slot in self._table(cls, mid)
                if start <= off < end
                and not (
                    name == "main"
                    and slot == 0
                    and self._options["remove_main_args"]
                )
            ]
            self._charge(1 + len(visible))
            bindings = {}
            if visible:
                data = integer(thread, vm.obj) + integer(frame, vm.frame)
                data += integer(len(visible)) + b"".join(
                    integer(slot) + desc[0].encode()
                    for _, desc, slot in visible
                )
                r = vm.command(16, 1, data)
                r.take(4)
                for var, desc, _ in visible:
                    bindings[var] = self._value(r, chr(r.num(1)), desc, arrays)
            calls.append((cid, name, bindings, source.file, line))
        while arrays:
            oid, actual = arrays.pop()
            arg = integer(oid, vm.obj)
            n = vm.command(13, 1, arg).num(4)
            self._charge(n)
            items = []
            if n:
                data = vm.command(13, 2, arg + integer(0) + integer(n))
                element = chr(data.num(1))
                for _ in range(data.num(4)):
                    code = (
                        element if element in _PRIMITIVES else chr(data.num(1))
                    )
                    items.append(self._value(data, code, actual[1:], arrays))
            self.objects[str(oid)] = ("array", typename(actual), tuple(items))
        return tuple(calls)
