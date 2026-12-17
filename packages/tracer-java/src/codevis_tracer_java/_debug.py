"""Bind class-file locations to JDWP events and retain observations."""

import json
import time
from collections.abc import Callable
from typing import Any

from codevis_tracer_java import _frames, _model, _source, _wire

_STATES = {
    0: "TERMINATED",
    1: "RUNNABLE",
    2: "SLEEPING",
    3: "BLOCKED",
    4: "WAITING",
    5: "NEW",
}


class Recording:
    """Owns the committed history and termination facts for one guest.

    Attributes:
        steps: Retained observations by sequence number.
        captured: Number of committed observations including replacements.
        retained: Accounted bytes of retained observations.
        exception: Observed uncaught exception type.
        exit_due_seconds: Fallback expiry on the monotonic clock.
        has_started: Whether the VM start event arrived.
    """

    def __init__(
        self,
        program: _source.Program,
        options: dict[str, Any],
        visible: Callable[[], tuple[int, int]],
        input_cursor: Callable[[], _model.Cursor],
        stdin: str,
    ) -> None:
        """Creates an initially empty recording.

        Args:
            program: Compiled submitted code.
            options: Effective settings.
            visible: Measures retained output before each commit.
            input_cursor: Samples the stream offset during suspension and
                after guest cleanup while the input file is still open.
            stdin: Original standard input text for verifying reader positions.
        """
        self._program = program
        self._opts = options
        self._visible = visible
        self._byte_bound = input_cursor
        self._stdin = stdin
        self._stream_id = 0
        self._reader_watch_id = 0
        self._reader_id = 0
        self._reader_class_id = 0
        self._input_units = 0
        self._position_units = 0
        self._reader_method_by_id: dict[int, tuple[str, str]] = {}
        self._multi = options["multithread"]
        self._chrono = options["all_breakpoints"]
        self._selectors = options["breakpoints"]
        self._entry_thread = 0
        self._silent: tuple[int, int] | None = None
        self._group = 0
        self._loader: int | None = None
        self._threads: dict[int, None] = {}
        self._latest: dict[tuple[str, int | None], tuple[int, int]] = {}
        self._vm: _wire.Connection
        self._frames: _frames.Frames
        self.steps: dict[int, _model.Step] = {}
        self.captured = 0
        self.retained = 0
        self.exception: str | None = None
        self.exit_due_seconds: float | None = None
        self.has_started = False
        self._has_suspended_input = False

    def _wait(self) -> None:
        """Starts at most one exit allowance when timeout is disabled."""
        if self._opts["timeout_ms"] is None and self.exit_due_seconds is None:
            self.exit_due_seconds = time.monotonic() + 30

    def _prepare(self, event: _wire.Event) -> None:
        """Installs the first matching instruction for each selected line.

        Args:
            event: Class preparation for a submitted binary.
        """
        vm = self._vm
        class_id = event.type_id
        source = self._program.classes[_frames.typename(str(event.payload))]
        loader = vm.command(
            2, 2, _wire.integer(class_id, vm.type_id_bytes)
        ).num(vm.object_id_bytes)
        if self._loader is None:
            self._loader = loader
        if loader != self._loader or class_id in self._frames.classes:
            return
        self._frames.prepare(class_id, source, loader)
        encoded_type_id = _wire.integer(class_id, vm.type_id_bytes)
        vm.watch(40, b"\x04" + encoded_type_id)
        if source is self._program.main:
            vm.watch(41, b"\x04" + encoded_type_id)
        method_id_by_key = {}
        for method_id, key in self._frames.declared_methods(class_id).items():
            self._frames.methods[class_id, method_id] = key
            method_id_by_key[key] = method_id
        bound_lines = set()
        bound_methods = set()
        for key, rows in source.methods.items():
            if not self._chrono and not self._selectors:
                break
            for line, offset in rows:
                if line in bound_lines:
                    continue
                if (
                    self._selectors
                    and line not in self._selectors
                    and not any(
                        isinstance(selector, str)
                        and (
                            "/" + source.source_path + ":" + str(line)
                        ).endswith("/" + selector)
                        for selector in self._selectors
                    )
                ):
                    continue
                bound_lines.add(line)
                bound_methods.add(key)
                location = (
                    b"\x01"
                    + encoded_type_id
                    + _wire.integer(method_id_by_key[key], vm.method_id_bytes)
                    + _wire.integer(offset, 8)
                )
                vm.watch(2, b"\x07" + location)
        # HotSpot can skip MethodExit for a trivial empty method. Bind its
        # return instruction privately when no user breakpoint covers it.
        entry = ("main", self._program.descriptor)
        if (
            source is self._program.main
            and entry in source.empty
            and entry not in bound_methods
        ):
            self._silent = class_id, method_id_by_key[entry]
            vm.watch(
                2,
                b"\x07\x01"
                + encoded_type_id
                + _wire.integer(method_id_by_key[entry], vm.method_id_bytes)
                + _wire.integer(0, 8),
            )

    def _admit(self, thread_id: int) -> bool:
        """Checks ancestry of a new thread against the entry group.

        Args:
            thread_id: New thread ID.

        Returns:
            Whether the group or an observed submitted frame qualifies it.
        """
        if thread_id in self._threads:
            return True
        vm = self._vm
        group = vm.command(
            11, 5, _wire.integer(thread_id, vm.object_id_bytes)
        ).num(vm.object_id_bytes)
        while group:
            if group == self._group:
                return True
            group = vm.command(
                12, 2, _wire.integer(group, vm.object_id_bytes)
            ).num(vm.object_id_bytes)
        return False

    def _snapshot(self, event: _wire.Event) -> None:
        """Collects a complete stop and charges it before publication.

        Args:
            event: Suspended triggering event.
        """
        vm = self._vm
        triggering_thread_id = event.thread
        if event.kind == 41 and self._selectors and not self._chrono:
            if (
                triggering_thread_id == self._entry_thread
                and self._opts["timeout_ms"] is None
            ):
                frame_count = vm.command(
                    11,
                    7,
                    _wire.integer(triggering_thread_id, vm.object_id_bytes),
                ).num(4)
                if (
                    len(self._frames.stack(triggering_thread_id, frame_count))
                    == 1
                ):
                    self._wait()
            return
        _frames.check(
            self._opts, "max_snapshots", self.captured + 1, "snapshot_limit"
        )
        frames = self._frames
        frames.begin_snapshot()
        details_by_thread_id = {}
        threads = []
        triggering_calls = ()
        total_frames = 0
        live_threads = 0
        for thread_id in (
            self._threads if self._multi else (triggering_thread_id,)
        ):
            encoded_thread_id = _wire.integer(thread_id, vm.object_id_bytes)
            is_terminated = (
                thread_id == triggering_thread_id and event.kind == 7
            )
            if self._multi:
                state = (
                    "TERMINATED"
                    if is_terminated
                    else _STATES.get(
                        vm.command(11, 4, encoded_thread_id).num(4), "UNKNOWN"
                    )
                )
                details_by_thread_id[str(thread_id)] = (
                    _frames.text(vm.command(11, 1, encoded_thread_id)),
                    state,
                )
                is_terminated = state == "TERMINATED"
                live_threads += int(not is_terminated)
                _frames.check(
                    self._opts, "max_threads", live_threads, "thread_limit"
                )
            frame_count = (
                0
                if is_terminated
                else vm.command(11, 7, encoded_thread_id).num(4)
            )
            total_frames += frame_count
            if self._multi:
                _frames.check(
                    self._opts, "max_frames", total_frames, "frame_limit"
                )
            calls = frames.calls(
                thread_id, frames.stack(thread_id, frame_count)
            )
            if thread_id == triggering_thread_id:
                triggering_calls = calls
            threads.append((str(thread_id), calls))
        if not triggering_calls and event.kind not in (6, 7):
            return
        if event.kind == 41:
            cause = (
                "method_exit",
                triggering_calls[-1][0],
                triggering_thread_id == self._entry_thread
                and len(triggering_calls) == 1,
            )
            if cause[2]:
                self._wait()
        else:
            cause = (
                {
                    2: "line_step",
                    4: "exception",
                    6: "thread_start",
                    7: "thread_death",
                }[event.kind],
            )
        # Another thread could have advanced the reader since its last exit.
        # Only query a live reader observed in the suspended frames.
        if (
            event.kind == 2
            and self._stream_id
            and self._position_units
            and str(self._reader_id) in frames.objects
        ):
            position_units = frames.line_position(
                self._reader_id, self._reader_class_id, self._input_units
            )
            if position_units == self._position_units:
                self._has_suspended_input = True
            else:
                self._stop_reader()
        step = _model.Step(
            tuple(threads),
            frames.statics(),
            frames.objects,
            self._input_cursor(),
            self._visible(),
            cause,
            str(triggering_thread_id) if self._multi else None,
            details_by_thread_id if self._multi else None,
        )
        # Count internal data only. Output chunks are shared by prefix.
        step_json = json.dumps(step, ensure_ascii=False, separators=(",", ":"))
        utf16_units = len(step_json.encode("utf-16-le", "surrogatepass")) // 2
        snapshot_bytes = max(frames.minimum_bytes, 3 * utf16_units)
        _frames.check(
            self._opts,
            "max_snapshot_bytes",
            snapshot_bytes,
            "snapshot_byte_limit",
        )
        key = None
        if not self._chrono and (
            (not self._selectors and cause[0] == "method_exit")
            or (cause[0] == "line_step" and self._opts["keep"] == "latest")
        ):
            key = triggering_calls[-1][3], triggering_calls[-1][4]
        replaced_step, replaced_bytes = (
            self._latest.get(key, (-1, 0)) if key else (-1, 0)
        )
        retained_bytes = self.retained + snapshot_bytes - replaced_bytes
        _frames.check(
            self._opts,
            "max_trace_bytes",
            self.retained + snapshot_bytes,
            "trace_limit",
        )
        self.retained = retained_bytes
        self.captured += 1
        if key:
            self.steps.pop(replaced_step, None)
            self._latest[key] = (self.captured, snapshot_bytes)
        self.steps[self.captured] = step
        self._has_suspended_input = False

    def final_input(
        self, *, is_interrupted: bool, has_disconnected: bool
    ) -> _model.Cursor:
        """Samples input after guest cleanup while the input file is open.

        Args:
            is_interrupted: Whether tracing stopped before normal completion.
            has_disconnected: Whether losing the debugger connection could
                have resumed the guest before cleanup.

        Returns:
            The final cursor. An interrupted capture can keep an exact
            position only if a suspended line still confirms the last read.
        """
        if is_interrupted and (
            has_disconnected or not self._has_suspended_input
        ):
            return self._byte_bound()
        return self._input_cursor()

    def _input_cursor(self) -> _model.Cursor:
        """Reports a verified reader position or the underlying byte bound.

        Returns:
            Independent input evidence for a step or the end of capture.
        """
        bound = self._byte_bound()
        if (
            self._reader_id
            and self._stream_id
            and bound[0] == "upper_bound"
            and (self._position_units or bound[1] == 0)
        ):
            return "exact", self._position_units, "utf16"
        return bound

    def _stop_reader(self) -> None:
        """Stops suspending the guest once only byte bounds remain useful."""
        self._stream_id = 0
        self._vm.command(15, 2, b"\x29" + _wire.integer(self._reader_watch_id))

    def _reader_exit(self, event: _wire.Event) -> None:
        """Updates the logical cursor without recording a library step.

        Args:
            event: Method exit in java.io.BufferedReader.
        """
        if not self._stream_id:
            return
        if not self._reader_method_by_id:
            self._reader_method_by_id = self._frames.declared_methods(
                event.type_id
            )
        name, signature = self._reader_method_by_id[event.method]
        if name not in ("<init>", "readLine", "read", "skip", "reset"):
            return
        if name == "readLine" and signature != "()Ljava/lang/String;":
            return
        reader_id = self._frames.receiver(event.thread)
        if name == "<init>":
            if (
                reader_id == self._reader_id
                or not self._frames.reads_standard_input(
                    reader_id, self._stream_id
                )
            ):
                return
            if self._reader_id or self._byte_bound()[1] != 0:
                self._stop_reader()
                return
            self._reader_id = reader_id
            self._reader_class_id = event.type_id
            self._input_units = len(self._stdin.encode("utf-16-le")) // 2
        elif reader_id == self._reader_id and reader_id:
            if name != "readLine":
                self._stop_reader()
                return
            position_units = self._frames.line_position(
                reader_id, event.type_id, self._input_units
            )
            if position_units is None or position_units < self._position_units:
                self._stop_reader()
            else:
                self._position_units = position_units

    def _event(self, event: _wire.Event) -> None:
        """Dispatches one event before the enclosing set is resumed.

        Args:
            event: Current notification.
        """
        vm = self._vm
        thread_id = event.thread
        key = event.type_id, event.method
        if event.kind == 2 and key == self._silent:
            return
        if event.kind == 90:
            self.has_started = True
            self._entry_thread = thread_id
            self._threads[thread_id] = None
            if self._stdin and "\r" not in self._stdin:
                self._stream_id = self._frames.standard_input()
                if self._stream_id:
                    self._reader_watch_id = vm.watch(
                        41, b"\x05" + _wire.string("java.io.BufferedReader")
                    )
            if self._multi:
                self._group = vm.command(
                    11, 5, _wire.integer(thread_id, vm.object_id_bytes)
                ).num(vm.object_id_bytes)
                vm.watch(6)
                vm.watch(7)
            for name in self._program.classes:
                vm.watch(8, b"\x05" + _wire.string(name))
            vm.watch(
                4, b"\x08" + _wire.integer(0, vm.type_id_bytes) + b"\x00\x01"
            )
            if self._opts["timeout_ms"] is None:
                vm.watch(40, b"\x05" + _wire.string("java.lang.Runtime"))
        elif event.kind == 40 and event.type_id in self._frames.classes:
            self._frames.enter(thread_id, key)
        elif event.kind == 40:
            if self._frames.declared_methods(event.type_id).get(
                event.method
            ) == (
                "exit",
                "(I)V",
            ):
                self._wait()
        elif event.kind == 8:
            self._prepare(event)
        elif event.kind in (6, 7):
            if event.kind == 6 and self._admit(thread_id):
                self._threads[thread_id] = None
            if thread_id in self._threads:
                self._snapshot(event)
                if event.kind == 7:
                    del self._threads[thread_id]
        elif event.kind == 41 and event.type_id not in self._frames.classes:
            self._reader_exit(event)
        elif event.kind == 41:
            if self._frames.classes[
                event.type_id
            ] is self._program.main and self._frames.methods[key] == (
                "main",
                self._program.descriptor,
            ):
                self._threads[thread_id] = None
                self._snapshot(event)
        else:
            if event.kind == 4:
                self.exception = _frames.typename(
                    self._frames.reference_type(int(event.payload))[1]
                )
                if thread_id == self._entry_thread:
                    self._wait()
                if event.type_id not in self._frames.classes:
                    return
            self._threads[thread_id] = None
            self._snapshot(event)

    def run(self, vm: _wire.Connection) -> None:
        """Services notifications through VM death.

        Args:
            vm: Handshaken debugger for one guest.
        """
        self._vm = vm
        self._frames = _frames.Frames(vm, self._opts)
        while True:
            # A breakpoint can share a notification with method entry.
            for event in sorted(vm.events(), key=lambda e: e.kind != 40):
                if event.kind == 99:
                    return
                self._event(event)
            vm.command(1, 9)
