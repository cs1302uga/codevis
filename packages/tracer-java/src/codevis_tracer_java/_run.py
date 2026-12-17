"""Own compiler, parser and guest processes for standalone tracing."""

import codecs
import concurrent.futures
import contextlib
import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from typing import IO

from codevis_tracer_java import (
    _debug,
    _model,
    _source,
    _supervisor,
    _wire,
    _workspace,
)

_JVM_PATHS = (
    "lib/server/libjvm.dylib",
    "lib/server/libjvm.so",
    "bin/server/jvm.dll",
)


class Cancellation:
    """Observes both owners without closing either session."""

    def __init__(self, local: threading.Event, parent: threading.Event) -> None:
        """Combines the session and caller stop signals for polling.

        Args:
            local: Closed by the standalone session.
            parent: Closed by the owning integration.
        """
        self._local = local
        self._parent = parent

    def is_set(self) -> bool:
        """Checks for cancellation at a compiler, analysis or guest poll.

        Returns:
            Whether either owner has requested cancellation.
        """
        return self._local.is_set() or self._parent.is_set()


def _finish(proc: subprocess.Popen) -> None:
    """Reaps a process on every exit path.

    Args:
        proc: Owned compiler or guest.
    """
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def compile_java(
    sub: _source.Submission,
    work: pathlib.Path,
    java: pathlib.Path,
    closed: threading.Event | Cancellation,
) -> pathlib.Path:
    """Runs javac with private output and disabled annotation processing.

    Args:
        sub: Prepared source bundle.
        work: Empty temporary workspace.
        java: Selected JDK bin directory.
        closed: Session cancellation flag.

    Returns:
        Directory containing javac output.

    Raises:
        StopError: Compilation failed, was cancelled or exhausted the heap.
    """
    output = work / "classes"
    output.mkdir()
    src = work / "src"
    for name, body in sub.files.items():
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode())
    opts = sub.options
    heap = opts["compiler_heap_mib"]
    roots = os.pathsep.join(map(str, opts["source_roots"])) or str(output)
    args = [
        java / "javac",
        f"-J-Xmx{heap}m",
        "-g",
        "-encoding",
        "UTF-8",
        "-proc:none",
        "-processorpath",
        "",
        "-classpath",
        _source.classpath(sub, output),
        "-sourcepath",
        roots,
        "-Xprefer:source",
        "-d",
        output,
        *(src / p for p in sub.files),
    ]
    with _supervisor.Process(
        args,
        cwd=work,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as compiler:
        try:
            while True:
                if closed.is_set():
                    raise _model.StopError("cancelled")
                try:
                    compiler_output = compiler.communicate(timeout=0.1)[0]
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            _finish(compiler)
    if compiler.returncode:
        message = compiler_output.decode("utf-8", "replace").replace(
            str(src) + os.sep, ""
        )
        lines = message.splitlines()
        exhaustion = "java.lang.OutOfMemoryError: Java heap space"
        if (
            any(
                line in (exhaustion, 'Exception in thread "main" ' + exhaustion)
                for line in lines
            )
            and any(line.startswith("\tat jdk.compiler/") for line in lines)
            and "error:" not in message
        ):
            raise _model.StopError(
                "compiler_heap_limit",
                f"Compiler heap limit {heap} MiB reached before "
                "source validity could be established.",
            )
        raise _model.StopError(
            "compile_error",
            message.strip()
            or f"javac exited with status {compiler.returncode}",
        )
    return output


class DeclarationWorker:
    """Owns one private parser JVM and exchanges one request at a time.

    Attributes:
        completed: Number of jobs successfully answered by this process.
    """

    def __init__(self, java: pathlib.Path, heap_mib: int) -> None:
        """Starts an isolated worker outside the guest workspace.

        Args:
            java: Selected JDK bin directory.
            heap_mib: Maximum Java heap in MiB.

        Raises:
            FileNotFoundError: The JVM library is unavailable.
            OSError: The worker could not start.
        """
        library = next(
            (
                java.parent / path
                for path in _JVM_PATHS
                if (java.parent / path).is_file()
            ),
            None,
        )
        if library is None:
            raise FileNotFoundError("Missing JVM library")
        environment = os.environ.copy()
        for name in (
            "CLASSPATH",
            "JAVA_TOOL_OPTIONS",
            "_JAVA_OPTIONS",
            "JDK_JAVA_OPTIONS",
        ):
            environment.pop(name, None)
        command = [
            sys.executable,
            "-IB",
            pathlib.Path(__file__).with_name("_declarations.py"),
            library,
            str(heap_mib),
        ]
        self.completed = 0
        with contextlib.ExitStack() as resources:
            directory = resources.enter_context(_workspace.directory())
            self._exchange_thread = resources.enter_context(
                concurrent.futures.ThreadPoolExecutor(max_workers=1)
            )
            self._process = resources.enter_context(
                _supervisor.Process(
                    command,
                    cwd=directory,
                    env=environment,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
            )
            # Kill before joining so a blocked pipe write or read can finish.
            resources.callback(_finish, self._process)
            self._resources = resources.pop_all()

    def close(self) -> None:
        """Reaps the worker, joins its I/O thread and removes its directory."""
        # Closing stdin may retry a buffered write after the worker exited.
        with contextlib.suppress(BrokenPipeError):
            self._resources.close()

    def is_alive(self) -> bool:
        """Checks for a worker that exited between requests.

        Returns:
            Whether the worker process is still running.
        """
        return self._process.poll() is None

    def _exchange(self, request: bytes) -> bytes:
        """Writes a complete request and reads its single reply.

        Args:
            request: One newline-terminated JSON source map.

        Returns:
            The declaration map encoded by the worker.

        Raises:
            OSError: The worker rejected its parser or pipe I/O failed.
            EOFError: The worker exited without a complete response.
        """
        process = self._process
        assert process.stdin and process.stdout
        # A failed parser check can close stdin before a large request fits.
        # Still read the exit status to distinguish it from a worker crash.
        with contextlib.suppress(BrokenPipeError):
            process.stdin.write(request)
            process.stdin.flush()
        reply = process.stdout.readline()
        if not reply.endswith(b"\n"):
            if process.wait() == 2:
                raise OSError("Parser unavailable")
            raise EOFError
        return reply

    def analyze(
        self,
        sources: dict[str, str],
        due_seconds: float,
        checkpoint: Callable[[], None],
    ) -> dict[str, list | None]:
        """Analyzes a job within the allowance remaining after startup.

        Args:
            sources: Source text by submitted path.
            due_seconds: Absolute monotonic deadline for this request.
            checkpoint: Checks cancellation and the original trace deadline.

        Returns:
            Declaration rows by source path, or None for an unsupported unit.

        Raises:
            StopError: The job was cancelled or tracing time expired.
            TimeoutError: The optional analysis allowance expired.
            OSError: Communication failed.
            EOFError: The worker exited early.
            ValueError: The worker response was invalid.
        """
        request = json.dumps(sources).encode() + b"\n"
        reply = self._exchange_thread.submit(self._exchange, request)
        while True:
            checkpoint()
            remaining_seconds = due_seconds - time.monotonic()
            if remaining_seconds <= 0:
                raise TimeoutError
            if reply.done():
                break
            concurrent.futures.wait(
                [reply], timeout=min(remaining_seconds, 0.05)
            )
        declarations = json.loads(reply.result())
        if (
            not isinstance(declarations, dict)
            or declarations.keys() != sources.keys()
        ):
            raise ValueError("Unexpected declaration response")
        self.completed += 1
        return declarations


def analyze_locals(
    submission: _source.Submission,
    program: _source.Program,
    acquire: Callable[[], contextlib.AbstractContextManager[DeclarationWorker]],
    checkpoint: Callable[[], None],
) -> str | None:
    """Attaches modifiers and expressions while the compiler slot is free.

    Args:
        submission: Frozen inputs and job settings.
        program: Compiled submitted classes to annotate.
        acquire: Leases a session worker for one source map.
        checkpoint: Enforces cancellation and the original tracing deadline.

    Returns:
        Optional analysis outcome, or None when no parser was needed.

    Raises:
        StopError: The session closed or the tracing deadline expired.
    """
    # Without a final keyword, Unicode escape or try construct there is
    # no explicit modifier, resource variable or multi-catch parameter.
    modifier_paths = {
        path
        for path, source in submission.sources.items()
        if "\\u" in source
        or re.search(r"(?<![\w$])(?:final|try)(?![\w$])", source)
    }
    sources = {}
    for compiled in program.classes.values():
        path = compiled.source_path
        compiled.is_plain = path not in modifier_paths
        if (
            not compiled.is_plain
            or compiled.has_generic_locals
            or compiled.lambda_methods
        ):
            sources[path] = submission.sources[path]
    if not sources:
        return None
    timeout_ms = submission.options["analysis_timeout_ms"]
    due_seconds = time.monotonic() + timeout_ms / 1000
    try:
        with acquire() as worker:
            declarations = worker.analyze(sources, due_seconds, checkpoint)
    except TimeoutError:
        return "timeout"
    except EOFError, BrokenPipeError:
        return "crash"
    except OSError, ValueError:
        return "unavailable"
    quality = "resolved"
    for path, analysis in declarations.items():
        if analysis is None:
            quality = "unsupported"
            continue
        modifier_rows, expressions = analysis
        expression_by_line = {
            line: (names, body) for line, names, body in expressions
        }
        modifiers_by_binding = {}
        for method, name, is_parameter, first, last, is_final in modifier_rows:
            modifiers_by_binding.setdefault(
                (method, name, is_parameter), []
            ).append((first, last, is_final))
        for compiled in program.classes.values():
            if compiled.source_path == path:
                compiled.modifiers = modifiers_by_binding
                compiled.expression_by_line = expression_by_line
    return quality


class _Output:
    """Collects a bounded stream as text chunks without newline translation.

    Attributes:
        limit_bytes: Maximum raw bytes to retain, or None for no limit.
        chunks: Decoded text in arrival order.
        byte_count: Number of retained bytes before decoding.
        is_truncated: Whether the stream exceeded its byte limit.
    """

    def __init__(self, limit: int | None) -> None:
        """Creates an empty stream.

        Args:
            limit: Maximum retained raw bytes or None.
        """
        self.limit_bytes = limit
        self.chunks: list[str] = []
        self.byte_count = 0
        self.is_truncated = False
        self._decode = codecs.getincrementaldecoder("utf-8")("replace")

    def drain(self, pipe: IO[bytes], *, is_startup: bool = False) -> None:
        """Consumes currently available bytes without waiting on the guest.

        Args:
            pipe: Nonblocking stdout or stderr.
            is_startup: Check JVM option notices before guest code runs.
        """
        for _ in range(32):
            chunk_bytes = pipe.read(65536)
            if not chunk_bytes:
                break
            if is_startup:
                for name in (
                    "JDK_JAVA_OPTIONS",
                    "JAVA_TOOL_OPTIONS",
                    "_JAVA_OPTIONS",
                ):
                    option_text = os.environ.get(name)
                    if option_text is not None:
                        prefix = "NOTE: " if name == "JDK_JAVA_OPTIONS" else ""
                        notice = (
                            f"{prefix}Picked up {name}: {option_text}".encode()
                        )
                        for ending in (b"\r\n", b"\n"):
                            chunk_bytes = chunk_bytes.removeprefix(
                                notice + ending
                            )
            if (
                self.limit_bytes is not None
                and self.byte_count + len(chunk_bytes) > self.limit_bytes
            ):
                self.is_truncated = True
                chunk_bytes = chunk_bytes[: self.limit_bytes - self.byte_count]
            self.byte_count += len(chunk_bytes)
            if chunk := self._decode.decode(chunk_bytes):
                self.chunks.append(chunk)
            if self.is_truncated:
                break

    def finish(self) -> _model.Stream:
        """Flushes a possible incomplete final UTF-8 character.

        Returns:
            Final chunks and evidence of truncation.
        """
        if tail := self._decode.decode(b"", final=True):
            self.chunks.append(tail)
        return tuple(self.chunks), self.is_truncated


class Guest:
    """Coordinates the event loop with deadlines, streams and cleanup.

    Attributes:
        submission: Inputs fixed before compilation.
        program: Compiled classes and selected entry point.
        closed: Shared session cancellation signal.
        start_seconds: Monotonic clock reading at trace entry.
        timeout_ms: Tracing deadline interval, or None when disabled.
        stdout: Bounded output from the guest.
        stderr: Bounded error stream from the guest.
        recording: Observations collected by the debugger.
        process: Guest process available after launch and cleaned up by run.
        exit_code: Observed process exit status, or None if unknown.
    """

    def __init__(
        self,
        sub: _source.Submission,
        compiled: _source.Program,
        closed: threading.Event | Cancellation,
        start_seconds: float,
    ) -> None:
        """Initializes the tracing clock and recording.

        Args:
            sub: Fixed request.
            compiled: Submitted classes and entry.
            closed: Session cancellation flag.
            start_seconds: Monotonic trace phase start.
        """
        self.submission = sub
        self.program = compiled
        self.closed = closed
        self.start_seconds = start_seconds
        opts = sub.options
        self.timeout_ms = opts["timeout_ms"]
        self.stdout = _Output(opts["max_output_bytes"])
        self.stderr = _Output(opts["max_output_bytes"])
        self._stdin: IO[bytes]
        self._stdin_size_bytes: int
        self._last_input_bytes: int | None = 0
        self.recording = _debug.Recording(
            compiled, opts, self.visible, self._input_cursor, sub.job.stdin
        )
        self.process: subprocess.Popen[bytes]
        self.exit_code: int | None = None

    def poll(self) -> None:
        """Services both pipes and checks for an interrupted request.

        Raises:
            StopError: Cancellation, timeout or excess output.
        """
        process = self.process
        assert process.stdout and process.stderr
        self.stdout.drain(process.stdout)
        self.stderr.drain(
            process.stderr, is_startup=not self.recording.has_started
        )
        if self.closed.is_set():
            raise _model.StopError("cancelled")
        if self.stdout.is_truncated or self.stderr.is_truncated:
            raise _model.StopError("output_limit")
        now_seconds = time.monotonic()
        if (
            self.timeout_ms
            and (now_seconds - self.start_seconds) * 1000 >= self.timeout_ms
        ):
            raise _model.StopError("timeout")
        if (
            self.recording.exit_due_seconds
            and now_seconds >= self.recording.exit_due_seconds
            and process.poll() is None
        ):
            raise _model.StopError(
                "guest_exit", "Guest exit status unavailable after 30 s"
            )

    def _input_cursor(self) -> _model.Cursor:
        """Samples the shared file offset for sequential guest input.

        Returns:
            A byte upper bound including read-ahead, or an unknown cursor
            if the position is unavailable or no longer sequential.
        """
        if self._last_input_bytes is None:
            return _model.UNKNOWN
        try:
            offset_bytes = self._stdin.tell()
        except OSError, ValueError:
            return _model.UNKNOWN
        if not self._last_input_bytes <= offset_bytes <= self._stdin_size_bytes:
            self._last_input_bytes = None
            return _model.UNKNOWN
        self._last_input_bytes = offset_bytes
        return "upper_bound", offset_bytes, "byte"

    def visible(self) -> tuple[int, int]:
        """Measures output before resuming a suspended event.

        Returns:
            Visible chunk counts for both streams.
        """
        self.poll()
        return len(self.stdout.chunks), len(self.stderr.chunks)

    def _listen(
        self, server: socket.socket, socket_scope: contextlib.ExitStack
    ) -> None:
        """Accepts the private debugger connection and waits for guest exit.

        Args:
            server: Local listening socket.
            socket_scope: Owns the accepted socket until VM death or cleanup.

        Raises:
            StopError: Startup failed or no exit status could be collected.
        """
        server.settimeout(0.03)
        while True:
            self.poll()
            try:
                guest_socket, _ = server.accept()
                break
            except TimeoutError:
                if self.process.poll() is not None:
                    raise _model.StopError(
                        "tracer_error", "Guest failed before JDWP startup"
                    ) from None
        # Disconnecting can resume a suspended guest. Reap it first.
        socket_scope.enter_context(guest_socket)
        server.close()
        self.recording.run(_wire.Connection(guest_socket, self.poll))
        socket_scope.close()  # Normal return means the VM has died.
        while self.process.poll() is None:
            self.poll()
            time.sleep(0.005)
        self.exit_code = self.process.returncode
        self.poll()

    def run(
        self, work: pathlib.Path, java: pathlib.Path, context: _model.Context
    ) -> _model.Result:
        """Starts one dedicated guest and returns only fully committed steps.

        Args:
            work: Owned temporary directory.
            java: Selected JDK bin directory.
            context: Original request metadata.

        Returns:
            Typed success, stop or failure after process cleanup.
        """
        options = self.submission.options
        job = self.submission.job
        guest_heap_mib = options["guest_heap_mib"]
        flags = (
            []
            if guest_heap_mib == "jvm-default"
            else [f"-Xmx{guest_heap_mib}m"]
        )
        recording = self.recording
        reason = None
        has_disconnected = False
        messages = ()
        with (
            socket.socket() as server,
            tempfile.TemporaryFile() as stdin,
            contextlib.ExitStack() as socket_scope,
        ):
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            port = server.getsockname()[1]
            debug_flag = (
                "-agentlib:jdwp=transport=dt_socket,server=n,suspend=y,"
                f"address=127.0.0.1:{port}"
            )
            self._stdin = stdin
            self._stdin_size_bytes = stdin.write(job.stdin.encode())
            stdin.seek(0)
            args = [
                java / "java",
                *flags,
                debug_flag,
                "-cp",
                _source.classpath(self.submission, work / "classes"),
                self.program.main.name,
                *job.args,
            ]
            with _supervisor.Process(
                args,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=work,
                bufsize=0,
            ) as process:
                self.process = process
                assert process.stdout and process.stderr
                try:
                    os.set_blocking(process.stdout.fileno(), False)
                    os.set_blocking(process.stderr.fileno(), False)
                    self._listen(server, socket_scope)
                except _model.StopError as stop:
                    reason = stop.args[0]
                    messages = (str(stop.args[-1]),)
                except (
                    EOFError,
                    _wire.ProtocolError,
                    ConnectionError,
                    TimeoutError,
                ) as error:
                    has_disconnected = not isinstance(
                        error, _wire.ProtocolError
                    )
                    reason = "tracer_error"
                    messages = (f"Debugger disconnected or failed ({error!r})",)
                finally:
                    elapsed_ms = int(
                        (time.monotonic() - self.start_seconds) * 1000
                    )
                    _finish(process)
                    self.stdout.drain(process.stdout)
                    self.stderr.drain(process.stderr)
            final_input = recording.final_input(
                is_interrupted=reason is not None,
                has_disconnected=has_disconnected,
            )
        stdout = self.stdout.finish()
        stderr = self.stderr.finish()
        status = "completed"
        stop_tag = None
        outcome = ("unknown", None) if recording.has_started else None
        if recording.exception:
            outcome = ("uncaught_exception", recording.exception)
        elif self.exit_code is not None:
            outcome = (
                "success" if self.exit_code == 0 else "nonzero_exit",
                None,
            )
        if reason == "cancelled":
            status = stop_tag = "cancelled"
        elif reason == "tracer_error":
            status, stop_tag = "failed", "tracer_failure"
        elif reason and reason != "guest_exit":
            status = "stopped"
            stop_tag = "deadline" if reason == "timeout" else "limit"
        elif recording.exception:
            status, reason = "failed", "guest_exception"
            messages += (f"Uncaught guest exception: {recording.exception}",)
        elif self.exit_code != 0:
            status, reason = "failed", "guest_exit"
        counts = context.counters
        counts.update(
            elapsedMillis=elapsed_ms,
            snapshotsCaptured=recording.captured,
            snapshotsRetained=len(recording.steps),
            retainedBytes=recording.retained,
            stdoutBytes=self.stdout.byte_count,
            stderrBytes=self.stderr.byte_count,
        )
        if reason in (
            "snapshot_byte_limit",
            "trace_limit",
            "thread_limit",
            "frame_limit",
            "heap_limit",
            "element_limit",
        ):
            counts["droppedSnapshots"] = 1
        capture = None
        if recording.has_started:
            capture = _model.Capture(
                tuple(recording.steps.values()),
                stdout,
                stderr,
                final_input,
                "complete" if status == "completed" else "incomplete",
                stop_tag,
                {"engine": "codevis-tracer-java"},
                options["multithread"],
            )
            context = context._replace(
                code=self.submission.code,
                sources=self.submission.sources,
                entry_file=self.program.main.source_path,
                stdin=job.stdin,
                uncaptured_output=None,
            )
        else:
            context = context._replace(
                uncaptured_output=("".join(stdout[0]), "".join(stderr[0]))
            )
        return _model.Result(
            status,
            reason,
            "trace",
            capture,
            messages,
            None,
            outcome,
            self.exit_code,
            context,
        )
