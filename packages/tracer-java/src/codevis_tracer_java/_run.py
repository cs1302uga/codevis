"""Own compiler and guest processes for a single standalone request."""

import codecs
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

from ._debug import Recording
from ._model import UNKNOWN, Capture, Context, Result, StopError, Stream
from ._source import Program, Submission, classpath
from ._wire import Connection, ProtocolError

_JVM_PATHS = (
    "lib/server/libjvm.dylib",
    "lib/server/libjvm.so",
    "bin/server/jvm.dll",
)


def _finish(proc: subprocess.Popen) -> None:
    """Reaps a process on every exit path.

    Args:
        proc: Owned compiler or guest.
    """
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def compile_java(
    sub: Submission, work: Path, java: Path, closed: threading.Event
) -> Path:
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
        classpath(sub, output),
        "-sourcepath",
        roots,
        "-Xprefer:source",
        "-d",
        output,
        *(src / p for p in sub.files),
    ]
    with subprocess.Popen(
        args,
        cwd=work,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as p:
        try:
            while True:
                if closed.is_set():
                    raise StopError("cancelled")
                try:
                    data = p.communicate(timeout=0.1)[0]
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            _finish(p)
    if p.returncode:
        message = data.decode("utf-8", "replace").replace(str(src) + os.sep, "")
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
            raise StopError(
                "compiler_heap_limit",
                f"Compiler heap limit {heap} MiB reached before "
                "source validity could be established.",
            )
        raise StopError(
            "compile_error",
            message.strip() or f"javac exited with status {p.returncode}",
        )
    return output


def analyze_locals(
    sub: Submission,
    program: Program,
    work: Path,
    java: Path,
    checkpoint: Callable[[], None],
) -> str | None:
    """Attaches source modifiers while the compiler's JVM slot is free.

    Args:
        sub: Frozen inputs and job settings.
        program: Compiled submitted classes to annotate.
        work: Private job directory.
        java: Selected JDK bin directory.
        checkpoint: Enforces cancellation and the original tracing deadline.

    Returns:
        Optional analysis outcome, or None when no parser was needed.

    Raises:
        StopError: The session closed or the tracing deadline expired.
    """
    # Without a final keyword, Unicode escape or try construct there is
    # no explicit modifier, resource variable or multi-catch parameter.
    sources = {
        path: source
        for path, source in sub.sources.items()
        if any(token in source for token in ("final", "\\u", "try"))
    }
    for compiled in program.classes.values():
        compiled.is_plain = compiled.file not in sources
    if not sources:
        return None
    environment = os.environ.copy()
    for key in (
        "CLASSPATH",
        "JAVA_TOOL_OPTIONS",
        "_JAVA_OPTIONS",
        "JDK_JAVA_OPTIONS",
    ):
        environment.pop(key, None)
    library = next(
        (
            java.parent / path
            for path in _JVM_PATHS
            if (java.parent / path).is_file()
        ),
        None,
    )
    if library is None:
        return "unavailable"
    command = [
        sys.executable,
        "-IB",
        Path(__file__).with_name("_declarations.py"),
        library,
        str(sub.options["worker_heap_mib"]),
    ]
    try:
        with tempfile.TemporaryFile(dir=work) as request:
            request.write(json.dumps(sources).encode())
            request.seek(0)
            due = time.monotonic() + sub.options["analysis_timeout_ms"] / 1000
            with subprocess.Popen(
                command,
                cwd=work,
                env=environment,
                stdin=request,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                if os.name == "nt"
                else 0,
            ) as worker:
                try:
                    while True:
                        checkpoint()
                        remaining = due - time.monotonic()
                        if remaining <= 0:
                            return "timeout"
                        try:
                            output, _ = worker.communicate(
                                timeout=min(remaining, 0.05)
                            )
                            break
                        except subprocess.TimeoutExpired:
                            continue
                finally:
                    _finish(worker)
                if time.monotonic() >= due:
                    return "timeout"
                if worker.returncode:
                    return "unavailable" if worker.returncode == 2 else "crash"
        declarations = json.loads(output)
    except OSError, ValueError:
        return "unavailable"
    quality = "resolved"
    for path, rows in declarations.items():
        if rows is None:
            quality = "unsupported"
            continue
        modifiers = {}
        for method, name, is_parameter, first, last, is_final in rows:
            modifiers.setdefault((method, name, is_parameter), []).append(
                (first, last, is_final)
            )
        for compiled in program.classes.values():
            if compiled.file == path:
                compiled.modifiers = modifiers
    return quality


class _Output:
    """Collects a bounded stream as text chunks without newline translation."""

    def __init__(self, limit: int | None) -> None:
        """Creates an empty stream.

        Args:
            limit: Maximum retained raw bytes or None.
        """
        self.limit = limit
        self.chunks: list[str] = []
        self.count = 0
        self.truncated = False
        self._decode = codecs.getincrementaldecoder("utf-8")("replace")

    def drain(self, pipe: IO[bytes], *, startup: bool = False) -> None:
        """Consumes currently available bytes without waiting on the guest.

        Args:
            pipe: Nonblocking stdout or stderr.
            startup: Verify JVM option notices before the VM can run user code.
        """
        for _ in range(32):
            data = pipe.read(65536)
            if not data:
                break
            if startup:
                for name in (
                    "JDK_JAVA_OPTIONS",
                    "JAVA_TOOL_OPTIONS",
                    "_JAVA_OPTIONS",
                ):
                    value = os.environ.get(name)
                    if value is not None:
                        prefix = "NOTE: " if name == "JDK_JAVA_OPTIONS" else ""
                        notice = f"{prefix}Picked up {name}: {value}".encode()
                        for ending in (b"\r\n", b"\n"):
                            data = data.removeprefix(notice + ending)
            if self.limit is not None and self.count + len(data) > self.limit:
                self.truncated = True
                data = data[: self.limit - self.count]
            self.count += len(data)
            if chunk := self._decode.decode(data):
                self.chunks.append(chunk)
            if self.truncated:
                break

    def finish(self) -> Stream:
        """Flushes a possible incomplete final UTF-8 character.

        Returns:
            Final chunks and evidence of truncation.
        """
        if tail := self._decode.decode(b"", final=True):
            self.chunks.append(tail)
        return tuple(self.chunks), self.truncated


class Guest:
    """Coordinates the event loop with deadlines, streams and cleanup."""

    def __init__(
        self,
        sub: Submission,
        compiled: Program,
        closed: threading.Event,
        start: float,
    ) -> None:
        """Initializes the tracing clock and recording.

        Args:
            sub: Fixed request.
            compiled: Submitted classes and entry.
            closed: Session cancellation flag.
            start: Monotonic trace phase start.
        """
        self.sub = sub
        self.program = compiled
        self.closed = closed
        self.start = start
        opts = sub.options
        self.timeout = opts["timeout_ms"]
        self.out = _Output(opts["max_output_bytes"])
        self.err = _Output(opts["max_output_bytes"])
        self.rec = Recording(compiled, opts, self.visible)
        self.process: subprocess.Popen[bytes]
        self.code: int | None = None

    def poll(self) -> None:
        """Services both pipes and checks for an interrupted request.

        Raises:
            StopError: Cancellation, timeout or excess output.
        """
        p = self.process
        assert p.stdout and p.stderr
        self.out.drain(p.stdout)
        self.err.drain(p.stderr, startup=not self.rec.started)
        if self.closed.is_set():
            raise StopError("cancelled")
        if self.out.truncated or self.err.truncated:
            raise StopError("output_limit")
        now = time.monotonic()
        if self.timeout and (now - self.start) * 1000 >= self.timeout:
            raise StopError("timeout")
        if self.rec.exit_due and now >= self.rec.exit_due and p.poll() is None:
            raise StopError(
                "guest_exit", "Guest exit status unavailable after 30 s"
            )

    def visible(self) -> tuple[int, int]:
        """Measures output before resuming a suspended event.

        Returns:
            Visible chunk counts for both streams.
        """
        self.poll()
        return len(self.out.chunks), len(self.err.chunks)

    def _listen(self, server: socket.socket) -> None:
        """Accepts the private debugger connection and waits for guest exit.

        Args:
            server: Local listening socket.

        Raises:
            StopError: Startup failed or no exit status could be collected.
        """
        server.settimeout(0.03)
        while True:
            self.poll()
            try:
                sock, _ = server.accept()
                break
            except TimeoutError:
                if self.process.poll() is not None:
                    raise StopError(
                        "tracer_error", "Guest failed before JDWP startup"
                    ) from None
        server.close()
        with sock:
            self.rec.run(Connection(sock, self.poll))
        while self.process.poll() is None:
            self.poll()
            time.sleep(0.005)
        self.code = self.process.returncode
        self.poll()

    def run(self, work: Path, java: Path, context: Context) -> Result:
        """Starts one dedicated guest and returns only fully committed steps.

        Args:
            work: Owned temporary directory.
            java: Selected JDK bin directory.
            context: Original request metadata.

        Returns:
            Typed success, stop or failure after process cleanup.
        """
        opts = self.sub.options
        job = self.sub.job
        heap = opts["guest_heap_mib"]
        flags = [] if heap == "jvm-default" else [f"-Xmx{heap}m"]
        reason = None
        messages = ()
        with socket.socket() as server, tempfile.TemporaryFile() as stdin:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            port = server.getsockname()[1]
            debug = (
                "-agentlib:jdwp=transport=dt_socket,server=n,suspend=y,"
                f"address=127.0.0.1:{port}"
            )
            stdin.write(job.stdin.encode())
            stdin.seek(0)
            args = [
                java / "java",
                *flags,
                debug,
                "-cp",
                classpath(self.sub, work / "classes"),
                self.program.main.name,
                *job.args,
            ]
            with subprocess.Popen(
                args,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=work,
                bufsize=0,
            ) as p:
                self.process = p
                assert p.stdout and p.stderr
                try:
                    os.set_blocking(p.stdout.fileno(), False)
                    os.set_blocking(p.stderr.fileno(), False)
                    self._listen(server)
                except StopError as stop:
                    reason = stop.args[0]
                    messages = (str(stop.args[-1]),)
                except (
                    EOFError,
                    ProtocolError,
                    ConnectionError,
                    TimeoutError,
                ) as exc:
                    reason = "tracer_error"
                    messages = (f"Debugger disconnected or failed ({exc!r})",)
                finally:
                    elapsed = int((time.monotonic() - self.start) * 1000)
                    _finish(p)
                    self.out.drain(p.stdout)
                    self.err.drain(p.stderr)
        stdout = self.out.finish()
        stderr = self.err.finish()
        rec = self.rec
        status = "completed"
        stop_tag = None
        outcome = ("unknown", None) if rec.started else None
        if rec.exception:
            outcome = ("uncaught_exception", rec.exception)
        elif self.code is not None:
            outcome = ("success" if self.code == 0 else "nonzero_exit", None)
        if reason == "cancelled":
            status = stop_tag = "cancelled"
        elif reason == "tracer_error":
            status, stop_tag = "failed", "tracer_failure"
        elif reason and reason != "guest_exit":
            status = "stopped"
            stop_tag = "deadline" if reason == "timeout" else "limit"
        elif rec.exception:
            status, reason = "failed", "guest_exception"
        elif self.code != 0:
            status, reason = "failed", "guest_exit"
        counts = context.counters
        counts.update(
            elapsedMillis=elapsed,
            snapshotsCaptured=rec.captured,
            snapshotsRetained=len(rec.steps),
            retainedBytes=rec.retained,
            stdoutBytes=self.out.count,
            stderrBytes=self.err.count,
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
        if rec.started:
            capture = Capture(
                tuple(rec.steps.values()),
                stdout,
                stderr,
                UNKNOWN,
                "complete" if status == "completed" else "incomplete",
                stop_tag,
                {"engine": "codevis-tracer-java"},
                opts["multithread"],
            )
            context = context._replace(
                code=self.sub.code,
                sources=self.sub.sources,
                entry_file=self.program.main.file,
                stdin=job.stdin,
                uncaptured_output=None,
            )
        else:
            context = context._replace(
                uncaptured_output=("".join(stdout[0]), "".join(stderr[0]))
            )
        return Result(
            status,
            reason,
            "trace",
            capture,
            messages,
            None,
            outcome,
            self.code,
            context,
        )
