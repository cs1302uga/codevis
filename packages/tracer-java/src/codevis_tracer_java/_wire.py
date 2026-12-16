"""Synchronous JDWP transport for a single suspended guest."""

import collections
import socket
import struct
from collections.abc import Callable
from typing import NamedTuple

from codevis_tracer_java import _model, _source


def integer(number: int, width: int = 4) -> bytes:
    """Encodes a JDWP integer or identifier.

    Args:
        number: Unsigned value.
        width: Number of bytes.

    Returns:
        Network byte order field.
    """
    return number.to_bytes(width, "big")


def string(text: str) -> bytes:
    """Encodes a length-prefixed JDWP string.

    Args:
        text: Text to transmit.

    Returns:
        Length and UTF-8 bytes.
    """
    raw = text.encode()
    return integer(len(raw)) + raw


class ProtocolError(Exception):
    """A debugger returned an error code for the current command."""


class Event(NamedTuple):
    """Notification from a composite packet.

    Attributes:
        kind: JDWP event kind.
        thread: Triggering thread ID.
        type_id: Prepared or executing type.
        method: Executing method ID.
        payload: Prepared signature or exception object ID.
    """

    kind: int
    thread: int = 0
    type_id: int = 0
    method: int = 0
    payload: str | int = 0


class Connection:
    """Exchanges one outstanding request at a time, queuing intervening events.

    Attributes:
        field: Width of field IDs.
        method: Width of method IDs.
        obj: Width of object and thread IDs.
        ref: Width of reference type IDs.
        frame: Width of frame IDs.
    """

    def __init__(self, sock: socket.socket, poll: Callable[[], None]) -> None:
        """Handshakes and negotiates ID widths on a caller-owned socket.

        Args:
            sock: Connected guest.
            poll: Services streams and checks cancellation and deadlines.

        Raises:
            ProtocolError: The guest cannot negotiate JDWP.
        """
        self._sock = sock
        self._poll = poll
        self._events: collections.deque[_source.Reader] = collections.deque()
        self._seq = 0
        sock.settimeout(0.03)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.sendall(b"JDWP-Handshake")
        if self._receive(14) != b"JDWP-Handshake":
            raise ProtocolError("Bad handshake")
        sizes = self.command(1, 7)
        self.field, self.method, self.obj, self.ref, self.frame = struct.unpack(
            ">5I", sizes.take(20)
        )
        if not all(
            1 <= n <= 8
            for n in (self.field, self.method, self.obj, self.ref, self.frame)
        ):
            raise ProtocolError("Invalid ID widths")

    def _receive(self, byte_count: int) -> bytes:
        """Reads exactly one field across short reads.

        Args:
            byte_count: Required bytes.

        Returns:
            Assembled field.

        Raises:
            EOFError: Disconnection.
        """
        buf = bytearray()
        while len(buf) < byte_count:
            self._poll()
            try:
                chunk = self._sock.recv(byte_count - len(buf))
            except TimeoutError:
                continue
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    def _packet(
        self, max_reply_bytes: int | None = None
    ) -> _source.Reader | None:
        """Queues a VM event or returns a matching reply.

        Args:
            max_reply_bytes: Snapshot allowance for a successful reply body.

        Returns:
            Reply data or None after queuing an event.

        Raises:
            ProtocolError: Invalid or unexpected packet or failed command.
            StopError: A successful reply would overflow the snapshot.
        """
        length, seq, flags, code = struct.unpack(">IIBH", self._receive(11))
        if (
            max_reply_bytes is not None
            and flags == 128
            and seq == self._seq
            and code == 0
            and length - 11 > max_reply_bytes
        ):
            raise _model.StopError("snapshot_byte_limit")
        if not 11 <= length <= 64 * 1024 * 1024:
            raise ProtocolError("Invalid packet length")
        packet = _source.Reader(self._receive(length - 11))
        if flags == 0 and code == 0x4064:
            self._events.append(packet)
            return None
        if flags != 128 or seq != self._seq:
            raise ProtocolError("Unexpected JDWP reply")
        if code:
            raise ProtocolError(code)
        return packet

    def command(
        self,
        group: int,
        cmd: int,
        payload: bytes = b"",
        *,
        max_reply_bytes: int | None = None,
    ) -> _source.Reader:
        """Sends a command and reads its reply.

        Args:
            group: JDWP command set.
            cmd: Command number.
            payload: Encoded arguments.
            max_reply_bytes: Optional snapshot allowance for the reply body.

        Returns:
            Reader positioned at the first response field.

        Raises:
            StopError: Reply exceeds the snapshot allowance. Close the socket.
            ProtocolError: Invalid reply or failed command.
        """
        self._seq += 1
        self._sock.sendall(
            struct.pack(">IIBBB", 11 + len(payload), self._seq, 0, group, cmd)
            + payload
        )
        while (reply := self._packet(max_reply_bytes)) is None:
            pass
        return reply

    def watch(self, kind: int, modifier: bytes = b"") -> None:
        """Requests an event with all threads suspended for observation.

        Args:
            kind: JDWP event kind.
            modifier: Optional single filter with its tag.
        """
        self.command(
            15, 1, bytes([kind, 2]) + integer(int(bool(modifier))) + modifier
        )

    def location(self, reader: _source.Reader) -> tuple[int, int, int]:
        """Reads a JDWP location, dropping the reference type tag.

        Args:
            reader: Packet reader.

        Returns:
            Type, method and offset.
        """
        reader.take(1)
        return reader.num(self.ref), reader.num(self.method), reader.num(8)

    def events(self) -> list[Event]:
        """Decodes a complete notification before resuming the guest.

        Returns:
            Events in the order sent by the VM.

        Raises:
            ProtocolError: Unexpected reply or unrequested event.
        """
        while not self._events:
            if self._packet() is not None:
                raise ProtocolError("Unsolicited reply")
        event_reader = self._events.popleft()
        event_reader.take(1)
        events = []
        for _ in range(event_reader.num(4)):
            kind = event_reader.num(1)
            event_reader.take(4)
            if kind == 99:
                events.append(Event(kind))
                continue
            tid = event_reader.num(self.obj)
            if kind in (90, 6, 7):
                events.append(Event(kind, tid))
            elif kind == 8:
                event_reader.take(1)
                cls = event_reader.num(self.ref)
                sig = event_reader.take(event_reader.num(4)).decode()
                event_reader.take(4)
                events.append(Event(kind, tid, cls, payload=sig))
            elif kind in (2, 4, 40, 41):
                cls, mid, _ = self.location(event_reader)
                exc = 0
                if kind == 4:
                    event_reader.take(1)
                    exc = event_reader.num(self.obj)
                    self.location(event_reader)
                events.append(Event(kind, tid, cls, mid, exc))
            else:
                raise ProtocolError(f"Unexpected event {kind}")
        return events
