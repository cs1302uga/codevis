"""Check forced host termination from a separate process with a real JDK.

The observer uses Java ProcessHandle through the installed JPype dependency.
Run its JVM outside both the test runner and the host under test.
"""

import contextlib
import json
import os
import pathlib
import platform
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest import mock

import codevis_tracer_java as java
import jpype
from codevis_tracer_java import _debug, _declarations, _run, _supervisor, _wire

_SCRIPT = pathlib.Path(__file__).resolve()
_SOURCE = """public class Demo {
    public static void main(String[] args) throws Exception {
        java.nio.file.Files.writeString(java.nio.file.Path.of(args[0]),
            Long.toString(ProcessHandle.current().pid()));
        Thread.sleep(60000);
    }
}
"""


def _hold_request(*arguments: Any) -> None:
    """Holds a real request after JVM and parser startup.

    Args:
        *arguments: Parser, AST namespace and submitted source.
    """
    pathlib.Path(sys.argv[3]).write_text(str(os.getpid()))
    time.sleep(60)


def _trace(role: str) -> None:
    """Runs one independent session until the observer stops the host.

    Args:
        role: Child state to establish in this session.
    """
    source = _SOURCE
    if role in ("running", "active"):
        source = source.replace("String[]", "final String[]")
    settings = java.SessionOptions(
        max_jvms=2, timeout_ms=None, analysis_timeout_ms=60000
    )
    with java.Session(settings) as session:
        if role == "compiler":
            session.breakpoints(java.Job.from_text(source))
        else:
            session.trace(
                java.Job.from_text(
                    source,
                    args=(str(pathlib.Path(role).resolve()),),
                    options=java.TraceOptions(
                        breakpoints=(5,) if role == "suspended" else ()
                    ),
                )
            )


def _host(port: int) -> None:
    """Creates concurrent jobs and records each supervisor's identity.

    Args:
        port: Observer's loopback port for the suspended compiler.
    """
    launch = _supervisor.Process
    snapshot = _debug.Recording._snapshot

    def observe(command: list, **options: Any) -> _supervisor.Process:
        """Holds javac and one parser without changing their supervisor.

        Args:
            command: Original child command.
            **options: Launch settings supplied by the tracer.

        Returns:
            The real supervisor for this process.
        """
        role = threading.current_thread().name
        if pathlib.Path(command[0]).stem == "javac":
            if role != "compiler":
                return launch(command, **options)
            command.insert(
                1,
                "-J-agentlib:jdwp=transport=dt_socket,server=n,"
                f"suspend=y,address=127.0.0.1:{port}",
            )
        elif str(command[2]).endswith("_declarations.py"):
            if role == "running":
                role = "idle"
            else:
                command[2] = _SCRIPT
                command.append(pathlib.Path("active").resolve())
        supervisor = launch(command, **options)
        pathlib.Path(f"{role}.pid").write_text(str(supervisor.pid))
        return supervisor

    def hold(recording: _debug.Recording, event: _wire.Event) -> None:
        """Confirms the guest paused before its long wait.

        Args:
            recording: Active guest recording.
            event: Debugger event under suspension.
        """
        snapshot(recording, event)
        if event.kind == 2 and threading.current_thread().name == "suspended":
            pathlib.Path("breakpoint").touch()
            time.sleep(60)

    analyze = _run.DeclarationWorker.analyze

    def reply(worker: _run.DeclarationWorker, *arguments: Any) -> Any:
        """Confirms the running guest's worker returned a parsed unit.

        Args:
            worker: Session parser processing this request.
            *arguments: Sources, deadline and cancellation checkpoint.

        Returns:
            The unmodified analysis response.
        """
        declarations_by_path = analyze(worker, *arguments)
        if threading.current_thread().name == "running":
            assert worker.completed == 1
            assert declarations_by_path["Demo.java"] is not None
            pathlib.Path("answered").touch()
        return declarations_by_path

    with (
        mock.patch.object(_supervisor, "Process", observe),
        mock.patch.object(_debug.Recording, "_snapshot", hold),
        mock.patch.object(_run.DeclarationWorker, "analyze", reply),
    ):
        pathlib.Path("host").write_text(str(os.getpid()))
        for role in ("running", "suspended", "active", "compiler"):
            threading.Thread(target=_trace, name=role, args=(role,)).start()
        time.sleep(60)


def _observe() -> None:
    """Tracks five real children and their supervisors across host death.

    Raises:
        AssertionError: Setup, ownership, timing or control checks failed.
        TimeoutError: The expected process states could not be established.
    """
    jdk_home = java._jdk(None).parent
    library = next(
        jdk_home / path
        for path in _run._JVM_PATHS
        if (jdk_home / path).is_file()
    )
    jpype.startJVM(str(library))
    handles = jpype.JClass("java.lang.ProcessHandle")
    print(
        platform.platform(), platform.machine(), sys.version, jpype.__version__
    )
    print(jpype.JClass("java.lang.Runtime").version())
    roles = ("running", "suspended", "active", "idle", "compiler")
    environment = dict(
        os.environ, TMPDIR=os.getcwd(), TMP=os.getcwd(), TEMP=os.getcwd()
    )
    with socket.socket() as server, contextlib.ExitStack() as resources:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(30)
        port = server.getsockname()[1]
        control = resources.enter_context(
            subprocess.Popen(
                [sys.executable, "-IS", "-c", "import time; time.sleep(90)"]
            )
        )
        resources.callback(control.kill)
        launcher = resources.enter_context(
            subprocess.Popen(
                [sys.executable, "-I", _SCRIPT, "host", str(port)],
                env=environment,
            )
        )
        resources.callback(launcher.kill)
        compiler_socket, _ = server.accept()
        resources.enter_context(compiler_socket)
        due_seconds = time.monotonic() + 30
        markers = [
            "host",
            "running",
            "suspended",
            "active",
            *(f"{role}.pid" for role in roles),
        ]
        while not (
            pathlib.Path("breakpoint").exists()
            and pathlib.Path("answered").exists()
        ) or not all(
            pathlib.Path(name).exists() and pathlib.Path(name).stat().st_size
            for name in markers
        ):
            if time.monotonic() >= due_seconds or launcher.poll() is not None:
                raise TimeoutError(
                    "Host never reached the five required states"
                )
            time.sleep(0.01)
        host = handles.of(int(pathlib.Path("host").read_text())).orElseThrow()
        assert (
            host.pid() == launcher.pid
            or host.parent().orElseThrow().pid() == launcher.pid
        )
        owned_by_role = {}
        for role in roles:
            supervisor_pid = int(pathlib.Path(f"{role}.pid").read_text())
            supervisor = handles.of(supervisor_pid).orElseThrow()
            assert supervisor.parent().orElseThrow() == host
            owned_by_role[f"{role} supervisor"] = supervisor
            descendants = list(supervisor.descendants().toArray())
            assert descendants
            for index, child in enumerate(descendants):
                owned_by_role[f"{role} {index}"] = child
            if role in ("running", "suspended", "active"):
                assert int(pathlib.Path(role).read_text()) in {
                    child.pid() for child in descendants
                }
        assert {child.pid() for child in host.descendants().toArray()} == {
            child.pid() for child in owned_by_role.values()
        }
        print("Host PID", host.pid(), "control PID", control.pid)
        print(
            "Owned PIDs",
            {role: child.pid() for role, child in owned_by_role.items()},
        )
        assert all(child.isAlive() for child in owned_by_role.values())
        start_seconds = time.monotonic()
        assert host.destroyForcibly()
        try:
            launcher.wait(timeout=5)
            assert not host.isAlive()
            host_exit_seconds = time.monotonic()
            elapsed_by_role = {}
            while len(elapsed_by_role) < len(owned_by_role):
                for role, child in owned_by_role.items():
                    if role not in elapsed_by_role and not child.isAlive():
                        elapsed_by_role[role] = time.monotonic() - start_seconds
                if time.monotonic() - start_seconds > 5:
                    break
                time.sleep(0.005)
            print(
                "Host exit upper bound (s)", host_exit_seconds - start_seconds
            )
            print("Owned exit upper bounds (s)", json.dumps(elapsed_by_role))
            assert elapsed_by_role.keys() == owned_by_role.keys()
            assert max(elapsed_by_role.values()) <= 5
            assert control.poll() is None
        finally:
            for role, child in reversed(owned_by_role.items()):
                if child.isAlive():
                    print("Harness cleanup", role, child.pid())
                    child.destroyForcibly()
            cleanup_due_seconds = time.monotonic() + 5
            while any(child.isAlive() for child in owned_by_role.values()):
                if time.monotonic() >= cleanup_due_seconds:
                    raise TimeoutError(
                        "Harness could not stop surviving children"
                    )
                time.sleep(0.01)


class HostExit(unittest.TestCase):
    """Exercises the installed tracer independently of normal session close."""

    def test_host_exit(self) -> None:
        """All owned processes exit within one five-second interval."""
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(
                [sys.executable, "-I", _SCRIPT, "observe"],
                cwd=directory,
                check=True,
                timeout=85,
            )

    def test_closed_stdin(self) -> None:
        """Redirecting a closed descriptor cannot replace a control pipe."""
        program = """
import os
import subprocess
import sys
from codevis_tracer_java import _supervisor

os.close(0)
program = "import time; time.sleep(.2); raise SystemExit(37)"
with _supervisor.Process(
    [sys.executable, "-IS", "-c", program],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
) as child:
    assert child.wait(timeout=5) == 37
"""
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(
                [sys.executable, "-I", "-c", program],
                cwd=directory,
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=10,
            )

    def test_missing_executable(self) -> None:
        """Separates an exec failure from a compiler returning status two."""
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                _supervisor.Process(
                    [pathlib.Path(directory) / "missing"],
                    cwd=directory,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            with _supervisor.Process(
                [sys.executable, "-IS", "-c", "raise SystemExit(2)"],
                cwd=directory,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as process:
                self.assertEqual(process.wait(timeout=5), 2)

    def test_stop_with_duplicate_writer(self) -> None:
        """An explicit stop reaches the child even if EOF is delayed."""
        with (
            tempfile.TemporaryDirectory() as directory,
            _supervisor.Process(
                [sys.executable, "-IS", "-c", "import time; time.sleep(15)"],
                cwd=directory,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as process,
            os.fdopen(os.dup(process._control.fileno()), "wb"),
        ):
            process.kill()
            self.assertNotEqual(process.wait(timeout=5), 0)


if __name__ == "__main__":
    if sys.argv[1] == "observe":
        _observe()
    elif sys.argv[1] == "host":
        _host(int(sys.argv[2]))
    else:
        with mock.patch.object(_declarations, "_declarations", _hold_request):
            _declarations._main()
