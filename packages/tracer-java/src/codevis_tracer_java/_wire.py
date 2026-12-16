"""Synchronous JDWP transport for a single suspended guest."""

import collections
import socket
import struct
from collections.abc import Callable
from typing import NamedTuple

from codevis_tracer_java import _model, _source


def integer(number: int, width_bytes: int = 4) -> bytes:
    """Encodes a JDWP integer or identifier.

    Args:
        number: Unsigned value.
        width_bytes: Number of bytes.

    Returns:
        Network byte order field.
    """
    return number.to_bytes(width_bytes, "big")


def string(text: str) -> bytes:
    """Encodes a length-prefixed JDWP string.

    Args:
        text: Text to transmit.

    Returns:
        Length and UTF-8 bytes.
    """
    encoded_text = text.encode()
    return integer(len(encoded_text)) + encoded_text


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
        field_id_bytes: Width of field IDs.
        method_id_bytes: Width of method IDs.
        object_id_bytes: Width of object and thread IDs.
        type_id_bytes: Width of reference type IDs.
        frame_id_bytes: Width of frame IDs.
    """

    def __init__(
        self, guest_socket: socket.socket, poll: Callable[[], None]
    ) -> None:
        """Handshakes and negotiates ID widths on a caller-owned socket.

        Args:
            guest_socket: Connected guest.
            poll: Services streams and checks cancellation and deadlines.

        Raises:
            ProtocolError: The guest cannot negotiate JDWP.
        """
        self._socket = guest_socket
        self._poll = poll
        self._events: collections.deque[_source.Reader] = collections.deque()
        self._request_id = 0
        guest_socket.settimeout(0.03)
        guest_socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        guest_socket.sendall(b"JDWP-Handshake")
        if self._receive(14) != b"JDWP-Handshake":
            raise ProtocolError("Bad handshake")
        sizes = self.command(1, 7)
        id_widths_bytes = struct.unpack(">5I", sizes.take(20))
        if not all(1 <= width_bytes <= 8 for width_bytes in id_widths_bytes):
            raise ProtocolError("Invalid ID widths")
        (
            self.field_id_bytes,
            self.method_id_bytes,
            self.object_id_bytes,
            self.type_id_bytes,
            self.frame_id_bytes,
        ) = id_widths_bytes

    def _receive(self, byte_count: int) -> bytes:
        """Reads exactly one field across short reads.

        Args:
            byte_count: Required bytes.

        Returns:
            Assembled field.

        Raises:
            EOFError: Disconnection.
        """
        buffer = bytearray()
        while len(buffer) < byte_count:
            self._poll()
            try:
                chunk = self._socket.recv(byte_count - len(buffer))
            except TimeoutError:
                continue
            if not chunk:
                raise EOFError
            buffer.extend(chunk)
        return bytes(buffer)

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
        packet_size_bytes, packet_id, flags, code = struct.unpack(
            ">IIBH", self._receive(11)
        )
        if (
            max_reply_bytes is not None
            and flags == 128
            and packet_id == self._request_id
            and code == 0
            and packet_size_bytes - 11 > max_reply_bytes
        ):
            raise _model.StopError("snapshot_byte_limit")
        if not 11 <= packet_size_bytes <= 64 * 1024 * 1024:
            raise ProtocolError("Invalid packet length")
        packet = _source.Reader(self._receive(packet_size_bytes - 11))
        if flags == 0 and code == 0x4064:
            self._events.append(packet)
            return None
        if flags != 128 or packet_id != self._request_id:
            raise ProtocolError("Unexpected JDWP reply")
        if code:
            raise ProtocolError(code)
        return packet

    def command(
        self,
        group: int,
        command_id: int,
        payload: bytes = b"",
        *,
        max_reply_bytes: int | None = None,
    ) -> _source.Reader:
        """Sends a command and reads its reply.

        Args:
            group: JDWP command set.
            command_id: Command number.
            payload: Encoded arguments.
            max_reply_bytes: Optional snapshot allowance for the reply body.

        Returns:
            Reader positioned at the first response field.

        Raises:
            StopError: Reply exceeds the snapshot allowance. Reap the guest
                before closing the socket with the unread reply.
            ProtocolError: Invalid reply or failed command.
        """
        self._request_id += 1
        self._socket.sendall(
            struct.pack(
                ">IIBBB",
                11 + len(payload),
                self._request_id,
                0,
                group,
                command_id,
            )
            + payload
        )
        while (reply := self._packet(max_reply_bytes)) is None:
            pass
        return reply

    def watch(self, kind: int, modifier: bytes = b"") -> int:
        """Requests an event with all threads suspended for observation.

        Args:
            kind: JDWP event kind.
            modifier: Optional single filter with its tag.

        Returns:
            Request ID for clearing the watch.
        """
        return self.command(
            15, 1, bytes([kind, 2]) + integer(int(bool(modifier))) + modifier
        ).num(4)

    def location(self, reader: _source.Reader) -> tuple[int, int, int]:
        """Reads a JDWP location, dropping the reference type tag.

        Args:
            reader: Packet reader.

        Returns:
            Type, method and offset.
        """
        reader.take(1)
        return (
            reader.num(self.type_id_bytes),
            reader.num(self.method_id_bytes),
            reader.num(8),
        )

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
            thread_id = event_reader.num(self.object_id_bytes)
            if kind in (90, 6, 7):
                events.append(Event(kind, thread_id))
            elif kind == 8:
                event_reader.take(1)
                type_id = event_reader.num(self.type_id_bytes)
                signature = event_reader.take(event_reader.num(4)).decode()
                event_reader.take(4)
                events.append(
                    Event(kind, thread_id, type_id, payload=signature)
                )
            elif kind in (2, 4, 40, 41):
                type_id, method_id, _ = self.location(event_reader)
                exception_id = 0
                if kind == 4:
                    event_reader.take(1)
                    exception_id = event_reader.num(self.object_id_bytes)
                    self.location(event_reader)
                events.append(
                    Event(kind, thread_id, type_id, method_id, exception_id)
                )
            else:
                raise ProtocolError(f"Unexpected event {kind}")
        return events
