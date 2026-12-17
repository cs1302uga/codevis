"""Keep each standalone child under a parent that survives host loss.

The host owns the only writer of a private control pipe. Run this module
as an isolated script to watch its read end independently of guest I/O.
"""

import contextlib
import errno
import os
import pathlib
import signal
import subprocess
import sys
import threading
import types
from typing import Any

if __name__ != "__main__":
    from codevis_tracer_java import _workspace

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

# The isolated supervisor needs no site packages. On Windows this also
# avoids forwarding the control handle through a venv redirector.
_INTERPRETER = getattr(sys, "_base_executable", sys.executable)


def _pipe() -> tuple[int, int]:
    """Keeps private pipes out of slots replaced by stdio redirection.

    Returns:
        Non-inheritable read and write descriptors.

    Raises:
        OSError: The pipe or a spare descriptor could not be allocated.
    """
    descriptors = list(os.pipe())
    try:
        if sys.platform != "win32":
            for index, descriptor in enumerate(descriptors):
                if descriptor < 3:
                    descriptors[index] = fcntl.fcntl(
                        descriptor, fcntl.F_DUPFD_CLOEXEC, 3
                    )
                    os.close(descriptor)
        return descriptors[0], descriptors[1]
    except BaseException:
        for descriptor in descriptors:
            os.close(descriptor)
        raise


def _inherit(
    descriptors: tuple[int, ...], options: dict[str, Any]
) -> tuple[int, ...]:
    """Passes only the supervisor's descriptors alongside the standard streams.

    Args:
        descriptors: Control reader, launch reporter and optional workspace log.
        options: Launch options to update in place.

    Returns:
        Windows handles or POSIX file descriptors for the supervisor.

    Raises:
        OSError: A Windows handle could not be shared.
    """
    if sys.platform == "win32":
        handles = tuple(map(msvcrt.get_osfhandle, descriptors))
        for handle in handles:
            os.set_handle_inheritable(handle, True)
        options["startupinfo"] = subprocess.STARTUPINFO(
            lpAttributeList={"handle_list": list(handles)}
        )
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        return handles
    options["pass_fds"] = descriptors
    options["start_new_session"] = True
    return descriptors


class Process(subprocess.Popen[bytes]):
    """Supervises one compiler, declaration worker or guest until reaped.

    Use as a context manager. The exposed PID belongs to the supervisor.
    The standard streams and normal return code belong to its child.
    """

    def __init__(self, command: list, **options: Any) -> None:
        """Starts a private supervisor with the requested child streams.

        Args:
            command: Executable and arguments for the owned child.
            **options: Working directory, environment and stream settings.

        Raises:
            OSError: A pipe, the supervisor or its child could not start.
        """
        reader, writer = _pipe()
        self._control = os.fdopen(writer, "wb", buffering=0)
        try:
            with contextlib.ExitStack() as pipes:
                pipes.callback(os.close, reader)
                response, reporter = _pipe()
                pipes.callback(os.close, response)
                with os.fdopen(reporter, "wb"):
                    log = _workspace.begin(options.get("cwd"))
                    descriptors = (reader, reporter)
                    if log >= 0:
                        pipes.callback(os.close, log)
                        descriptors += (log,)
                    handles = _inherit(descriptors, options)
                    super().__init__(
                        [
                            _INTERPRETER,
                            "-IS",
                            pathlib.Path(__file__).resolve(),
                            str(os.getpid()),
                            *map(str, handles),
                            *([] if log >= 0 else ["-1"]),
                            *command,
                        ],
                        **options,
                    )
                # A failed exec must not look like a compiler diagnostic.
                launch_error = int(os.read(response, 32) or errno.EIO)
                if launch_error:
                    raise OSError(
                        launch_error, os.strerror(launch_error), command[0]
                    )
        except BaseException:
            self.kill()
            if hasattr(self, "pid"):
                super().__exit__(*sys.exc_info())
            raise

    def kill(self) -> None:
        """Requests child termination without killing its waiting parent."""
        if not self._control.closed:
            # A fork can keep another writer open past normal session close.
            with contextlib.suppress(OSError):
                self._control.write(b"x")
            self._control.close()

    terminate = kill

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        value: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        """Stops the child before closing pipes and waiting for its parent.

        Args:
            exc_type: Exception class on exceptional exit.
            value: Exception being propagated.
            traceback: Traceback associated with the exception.
        """
        self.kill()
        super().__exit__(exc_type, value, traceback)


def _watch(reader: int, stopped: threading.Event) -> None:
    """Signals termination when the control pipe closes or fails.

    Args:
        reader: Private control pipe descriptor.
        stopped: Event shared with the supervisor's only child owner.
    """
    with contextlib.suppress(OSError):
        os.read(reader, 1)
    stopped.set()


def _receipt(log: int, outcome: str) -> None:
    """Reports a reaped child or a launch known to have started no child.

    Args:
        log: Workspace descriptor, or -1 for an unregistered workspace.
        outcome: Confirmed supervisor outcome for this launch.
    """
    if log >= 0:
        # An incomplete receipt prevents later startup recovery.
        with contextlib.suppress(OSError):
            os.write(log, f"{outcome} {os.getpid()}\n".encode())


def _run(
    host_pid: int, reader: int, reporter: int, log: int, command: list[str]
) -> int:
    """Launches and reaps one child, including when the host disappears.

    Args:
        host_pid: Original parent process ID on POSIX.
        reader: Read end of the host's private control pipe.
        reporter: Write end of the launch acknowledgment pipe.
        log: Workspace launch log, or -1 outside a registered workspace.
        command: Complete compiler, parser or guest command.

    Returns:
        The child exit status, or 1 if the host already left.
    """
    stopped = threading.Event()
    threading.Thread(target=_watch, args=(reader, stopped), daemon=True).start()
    if stopped.is_set() or (os.name != "nt" and os.getppid() != host_pid):
        _receipt(log, "not_started")
        return 1
    try:
        child = subprocess.Popen(command, stdin=0, stdout=1, stderr=2)
    except OSError as error:
        _receipt(log, "not_started")
        os.write(reporter, str(error.errno or errno.EIO).encode())
        return 1
    # Only this thread signals and waits, so a reaped PID is never targeted.
    with child:
        try:
            os.write(reporter, b"0")
            os.close(reporter)
            while child.poll() is None:
                # A fork of the host can retain the writer even after death.
                if os.name != "nt" and os.getppid() != host_pid:
                    break
                if stopped.wait(0.025):
                    break
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            _receipt(log, "reaped")
        return child.returncode


if __name__ == "__main__":
    control_reader, launch_reporter, launch_log = map(int, sys.argv[2:5])
    if sys.platform == "win32":
        control_reader = msvcrt.open_osfhandle(control_reader, os.O_RDONLY)
        launch_reporter = msvcrt.open_osfhandle(launch_reporter, os.O_WRONLY)
        if launch_log >= 0:
            launch_log = msvcrt.open_osfhandle(
                launch_log, os.O_WRONLY | os.O_BINARY
            )
    with contextlib.suppress(OSError):
        exit_code = _run(
            int(sys.argv[1]),
            control_reader,
            launch_reporter,
            launch_log,
            sys.argv[5:],
        )
        if exit_code < 0:
            # Reflect termination by signal as a negative Popen return code.
            with contextlib.suppress(OSError, ValueError):
                signal.signal(-exit_code, signal.SIG_DFL)
            os.kill(os.getpid(), -exit_code)
        # Windows can return an unsigned 32-bit exception status.
        sys.exit(exit_code - (1 << 32) if exit_code >= 1 << 31 else exit_code)
    sys.exit(1)
