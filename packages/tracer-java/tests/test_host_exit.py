"""Check forced host termination from a separate process with a real JDK.

The observer uses Java ProcessHandle through the installed JPype dependency.
Run its JVM outside both the test runner and the host under test.
"""

import concurrent.futures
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
from typing import Any, BinaryIO
from unittest import mock

import codevis_tracer_java as java
import jpype
from codevis_tracer_java import (
    _debug,
    _declarations,
    _run,
    _supervisor,
    _wire,
    _workspace,
)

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
        with mock.patch.object(tempfile, "tempdir", os.getcwd()):
            root = _workspace._root()
            (record,) = root.glob("*.owner")
            group = record.with_suffix("")
            assert len(list(group.glob("*.log"))) == 6
            with java.Session() as live:
                assert live._recovery_skips
                assert group.is_dir()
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
            with (
                mock.patch.object(tempfile, "tempdir", os.getcwd()),
                java.Session() as recovery,
            ):
                assert not recovery._recovery_skips, recovery._recovery_skips
                assert not group.exists() and not record.exists()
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


def _abandon(
    parent: pathlib.Path,
    *,
    should_hold: bool = False,
    should_fail: bool = False,
) -> pathlib.Path:
    """Exits a disposable host without running workspace finalizers.

    Args:
        parent: Isolated temporary area shared with the test.
        should_hold: Pause the supervisor with its child still running.
        should_fail: Request an executable that does not exist.

    Returns:
        Workspace path reported by the original host.
    """
    if should_hold:
        # Keep the actual control pipe and receipt writer. Only postpone kill.
        (parent / "hold.py").write_text(
            f"""
import pathlib, runpy, subprocess, time
parent = pathlib.Path({str(parent)!r})
kill = subprocess.Popen.kill
def hold(child):
    (parent / "running").write_text(str(child.pid))
    due = time.monotonic() + 20
    while not (parent / "release").exists() and time.monotonic() < due:
        time.sleep(.01)
    kill(child)
subprocess.Popen.kill = hold
runpy.run_path({_supervisor.__file__!r}, run_name="__main__")
"""
        )
    program = """
import os, pathlib, sys, tempfile, subprocess
from codevis_tracer_java import _workspace, _supervisor

parent = pathlib.Path.cwd()
tempfile.tempdir = str(parent)
with _workspace.directory() as work, _workspace.directory() as sibling:
    (sibling / "peer").write_bytes(b"preserved")
    (work / "sentinel").write_bytes(b"owned")
    print(work, flush=True)
    if sys.argv[2] == "True":
        try:
            _supervisor.Process([str(parent / "missing")], cwd=work)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("Missing child started")
    if sys.argv[1] == "True":
        _supervisor.__file__ = str(parent / "hold.py")
        process = _supervisor.Process(
            [_supervisor._INTERPRETER, "-IS", "-c",
             "import time; time.sleep(40)"],
            cwd=work, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        (parent / "supervisor").write_text(str(process.pid))
    os._exit(0)
"""
    path = subprocess.check_output(
        [
            sys.executable,
            "-I",
            "-c",
            program,
            str(should_hold),
            str(should_fail),
        ],
        cwd=parent,
        timeout=10,
        text=True,
    )
    return pathlib.Path(path.strip())


class Recovery(unittest.TestCase):
    """Exercises startup recovery only inside disposable private roots."""

    def setUp(self) -> None:
        """Redirects both normal jobs and recovering sessions into the trial."""
        parent = self.enterContext(tempfile.TemporaryDirectory())
        self.parent = pathlib.Path(parent).resolve()
        self.enterContext(
            mock.patch.object(tempfile, "tempdir", str(self.parent))
        )
        self.root = _workspace._root()

    def test_setup_failure(self) -> None:
        """A failed record write leaves no unfinished group or workspace."""
        header = _workspace._header

        def fail_log(folder: pathlib.Path, record: pathlib.Path) -> bytes:
            """Fails after the workspace and its log both exist.

            Args:
                folder: Directory being registered.
                record: Owner record or workspace log.

            Returns:
                The original header for the group.

            Raises:
                OSError: The workspace log cannot be initialized.
            """
            if record.suffix == ".log":
                raise OSError("log failure")
            return header(folder, record)

        for failure in (OSError("owner failure"), fail_log):
            with (
                self.subTest(failure=failure),
                mock.patch.object(_workspace, "_header", side_effect=failure),
                self.assertRaisesRegex(OSError, "failure"),
                _workspace.directory(),
            ):
                self.fail("Unregistered directory was returned")
            self.assertFalse(list(self.root.iterdir()))

    def test_failed_launch(self) -> None:
        """A confirmed failed exec leaves no unaccounted child."""
        work = _abandon(self.parent, should_fail=True)
        with java.Session() as session:
            self.assertFalse(session._recovery_skips)
            self.assertFalse(work.parent.exists())

    def test_removal_retry(self) -> None:
        """A failed removal restores the claim for a later session."""
        work = _abandon(self.parent)
        unlink = pathlib.Path.unlink

        def deny(entry: pathlib.Path, **options: Any) -> None:
            """Denies removal of one verified workspace file.

            Args:
                entry: File selected for removal.
                **options: Ordinary unlink options.

            Raises:
                PermissionError: The protected file is still in use.
            """
            if entry.name == "sentinel":
                raise PermissionError
            unlink(entry, **options)

        with (
            mock.patch.object(pathlib.Path, "unlink", deny),
            java.Session() as session,
        ):
            self.assertTrue(session._recovery_skips)
            self.assertEqual((work / "sentinel").read_bytes(), b"owned")
        with java.Session():
            self.assertFalse(list(self.root.iterdir()))

    def test_surviving_child(self) -> None:
        """All work stays until a real surviving child is reaped."""
        work = _abandon(self.parent, should_hold=True)
        marker = self.parent / "running"
        try:
            due_seconds = time.monotonic() + 10
            while not marker.exists() or not marker.stat().st_size:
                self.assertLess(time.monotonic(), due_seconds)
                time.sleep(0.01)
            child_pid = int(marker.read_text())
            with java.Session() as session:
                self.assertTrue(session._recovery_skips)
                self.assertEqual((work / "sentinel").read_bytes(), b"owned")
                self.assertFalse(_workspace._exited(child_pid))
        finally:
            (self.parent / "release").touch()
            supervisor_pid = int((self.parent / "supervisor").read_text())
            due_seconds = time.monotonic() + 10
            while not _workspace._exited(supervisor_pid):
                self.assertLess(time.monotonic(), due_seconds)
                time.sleep(0.01)
        self.assertTrue(_workspace._exited(child_pid))
        with java.Session():
            self.assertFalse(work.parent.exists())

    def test_racing_sessions(self) -> None:
        """Only one of two simultaneous claimants can remove the group."""
        work = _abandon(self.parent)
        barrier = threading.Barrier(2, timeout=10)
        lock = _workspace._lock
        claims = []

        def contend(owner: BinaryIO) -> None:
            """Races opened handles for the same record.

            Args:
                owner: Independent handle held by one of the sessions.
            """
            barrier.wait()
            try:
                lock(owner)
                claims.append(owner.name)
            finally:
                barrier.wait()

        def recover() -> None:
            """Starts a session with independent ownership checks."""
            with java.Session():
                pass

        with (
            mock.patch.object(_workspace, "_lock", contend),
            concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool,
        ):
            attempts = [pool.submit(recover) for _ in range(2)]
            for attempt in attempts:
                attempt.result(timeout=15)
        self.assertEqual(len(claims), 1)
        self.assertFalse(work.parent.exists())
        with java.Session():
            self.assertFalse(list(self.root.iterdir()))

    def test_uncertain_groups(self) -> None:
        """Preserves unrelated bytes and reports skipped recovery privately."""
        protected = [
            self.parent / name
            for name in ("Source.java", "output", "cache", "codevis-old")
        ]
        for path in protected:
            path.write_bytes(b"caller")
        lookalike = self.root / "123-00000000000000000000000000000000"
        lookalike.mkdir()
        (lookalike / "sentinel").write_bytes(b"owned")
        missing, malformed, reused, linked, inaccessible, pending = [
            _abandon(self.parent) for _ in range(6)
        ]
        missing.parent.with_suffix(".owner").unlink()
        malformed.parent.with_suffix(".owner").write_bytes(b"ambiguous")
        with pending.with_suffix(".log").open("ab") as log:
            log.write(b"start\n")
        if os.name == "nt":
            subprocess.run(
                [
                    "cmd",
                    "/c",
                    "mklink",
                    "/J",
                    str(linked / "link"),
                    str(lookalike),
                ],
                check=True,
            )
        else:
            (linked / "link").symlink_to(lookalike, target_is_directory=True)
        original_exit = _workspace._exited
        reused_pid = int(reused.parent.name.split("-")[0])
        original_entries = pathlib.Path.iterdir

        def exited(pid: int) -> bool:
            """Simulates PID reuse even though the original host exited.

            Args:
                pid: Candidate process ID.

            Returns:
                Whether the process is definitely gone.
            """
            return pid != reused_pid and original_exit(pid)

        def entries(folder: pathlib.Path) -> Any:
            """Simulates access denial independently of account privileges.

            Args:
                folder: Directory to enumerate.

            Returns:
                The ordinary directory iterator.

            Raises:
                PermissionError: The trial deliberately denies access.
            """
            if folder == inaccessible:
                raise PermissionError
            return original_entries(folder)

        with (
            _workspace.directory() as live,
            mock.patch.object(_workspace, "_exited", exited),
            mock.patch.object(pathlib.Path, "iterdir", entries),
        ):
            os.utime(live, (1, 1))
            with java.Session() as session:
                self.assertGreaterEqual(len(session._recovery_skips), 8)
                result = session.trace(
                    java.Job.from_text(
                        "public class Plain {"
                        " public static void main(String[] args) {"
                        " System.out.print(17); } }"
                    )
                )
                self.assertEqual(result.status, "completed")
                self.assertFalse(result.diagnostics)
                assert result.capture is not None
                self.assertEqual("".join(result.capture.stdout[0]), "17")
                self.assertFalse(result.capture.stderr[0])
            self.assertTrue(live.is_dir())
        for work in (
            missing,
            malformed,
            reused,
            linked,
            inaccessible,
            pending,
            lookalike,
        ):
            self.assertEqual((work / "sentinel").read_bytes(), b"owned")
        for path in protected:
            self.assertEqual(path.read_bytes(), b"caller")

    def test_transplanted_log(self) -> None:
        """Workspace logs are bound to their original host group."""
        first = _abandon(self.parent)
        second = _abandon(self.parent)
        (peer,) = first.parent.glob("*/peer")
        moved = first.rename(second.parent / first.name)
        first.with_suffix(".log").rename(moved.with_suffix(".log"))
        with java.Session() as session:
            self.assertTrue(session._recovery_skips)
        self.assertEqual(peer.read_bytes(), b"preserved")
        self.assertEqual((moved / "sentinel").read_bytes(), b"owned")
        self.assertEqual((second / "sentinel").read_bytes(), b"owned")

    def test_replaced_group(self) -> None:
        """A directory exchanged just before the claim survives intact."""
        work = _abandon(self.parent)
        group = work.parent
        original = self.parent / "original"
        rename = pathlib.Path.rename

        def replace(folder: pathlib.Path, target: pathlib.Path) -> pathlib.Path:
            """Exchanges the source after inspection but before rename.

            Args:
                folder: Source of the claim or restoration.
                target: Destination selected by the recovery code.

            Returns:
                Destination of the real rename.
            """
            if folder == group:
                rename(group, original)
                group.mkdir()
                (group / "caller").write_bytes(b"protected")
            return rename(folder, target)

        with (
            mock.patch.object(pathlib.Path, "rename", replace),
            java.Session() as session,
        ):
            self.assertTrue(session._recovery_skips)
        self.assertEqual((group / "caller").read_bytes(), b"protected")
        self.assertEqual(
            (original / work.name / "sentinel").read_bytes(), b"owned"
        )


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
