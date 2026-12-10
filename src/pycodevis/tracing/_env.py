"""Environment sanitization and cross-platform subprocess helpers for Java."""

import contextlib
import os
import platform
import re
import signal
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_HEADLESS_PROP_RE = re.compile(
    r"(?<!\S)-Djava\.awt\.headless=[\"']?(?:true|false)[\"']?(?=\s|$)"
)


def is_windows_platform() -> bool:
    """Return whether the current host OS is Windows.

    Returns:
        ``True`` on Windows, ``False`` on POSIX platforms.
    """
    return platform.system() == "Windows"


def jdk_executable(
    jdk_home: Path,
    name: str,
    *,
    is_windows: bool | None = None,
) -> Path:
    """Resolve a binary inside ``jdk_home/bin`` for the target platform.

    Args:
        jdk_home: Root directory of a JDK installation.
        name: Executable base name such as ``"java"`` or ``"javac"``.
        is_windows: Optional override for Windows executable suffixing.

    Returns:
        Path to the platform-appropriate executable inside ``bin``.
    """
    win = is_windows_platform() if is_windows is None else is_windows
    filename = f"{name}.exe" if win and not name.endswith(".exe") else name
    return jdk_home / "bin" / filename


def sanitize_java_env(
    env: Mapping[str, str] | None = None,
    *,
    selected_java_home: Path | None = None,
    is_windows: bool | None = None,
) -> dict[str, str]:
    """Build a sanitized child environment for Java and Maven subprocesses.

    Strips ``-Djava.awt.headless=...`` from ``JAVA_TOOL_OPTIONS`` and
    ``_JAVA_OPTIONS`` (deleting empty variables so the JVM does not emit
    ``Picked up ...`` stderr banners) and aligns ``JAVA_HOME`` and the leading
    ``PATH`` entry with ``selected_java_home``.

    Args:
        env: Base environment mapping, or ``None`` to copy ``os.environ``.
        selected_java_home: Optional JDK home directory to place first on
            ``PATH`` and set as ``JAVA_HOME``.
        is_windows: Optional platform override for case-insensitive ``PATH``
            normalization and path separator selection.

    Returns:
        New environment dictionary safe to pass to ``subprocess``.
    """
    win = is_windows_platform() if is_windows is None else is_windows
    clean: dict[str, str] = dict(os.environ if env is None else env)
    for var in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS"):
        if var in clean:
            stripped = _HEADLESS_PROP_RE.sub(" ", clean[var]).strip()
            if stripped:
                clean[var] = stripped
            else:
                del clean[var]

    if selected_java_home is not None:
        sep = ";" if win else ":"
        if win:
            path_key = next(
                (key for key in clean if key.upper() == "PATH"),
                "PATH",
            )
            inherited_path = clean.get(path_key, "")
            clean = {
                key: value
                for key, value in clean.items()
                if key.upper() not in {"JAVA_HOME", "PATH"}
            }
        else:
            inherited_path = clean.get("PATH", "")

        resolved_home = selected_java_home.resolve()
        clean["JAVA_HOME"] = str(resolved_home)
        bin_dir = str(resolved_home / "bin")
        clean["PATH"] = (
            f"{bin_dir}{sep}{inherited_path}" if inherited_path else bin_dir
        )

    return clean


def popen_process_group_kwargs(
    *,
    is_windows: bool | None = None,
) -> dict[str, Any]:
    """Return ``subprocess.Popen`` kwargs isolating child process groups.

    Args:
        is_windows: Optional override for platform selection.

    Returns:
        Dictionary of keyword arguments to merge into ``subprocess.Popen``.
    """
    win = is_windows_platform() if is_windows is None else is_windows
    if win:
        flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        return {"creationflags": flag}
    return {"start_new_session": True}


def terminate_process_tree(
    process: subprocess.Popen[Any],
    *,
    grace_secs: float = 2.0,
    is_windows: bool | None = None,
) -> None:
    """Terminate a subprocess and its descendant JVM processes.

    On POSIX, signals the process group via ``os.killpg`` with ``SIGTERM`` and
    escalates to ``SIGKILL`` after ``grace_secs``. On Windows, sends
    ``CTRL_BREAK_EVENT`` and falls back to ``taskkill /T /F``.

    Args:
        process: Active or exited ``subprocess.Popen`` instance.
        grace_secs: Seconds to wait for graceful exit before force-killing.
        is_windows: Optional override for platform selection.
    """
    if process.poll() is not None:
        return

    win = is_windows_platform() if is_windows is None else is_windows
    if win:
        ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
        if ctrl_break is not None:
            with contextlib.suppress(OSError):
                process.send_signal(ctrl_break)
        try:
            process.wait(timeout=grace_secs)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=5.0,
            )
        except OSError:
            process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2.0)
        return

    killpg = getattr(os, "killpg", None)
    sigterm = getattr(signal, "SIGTERM", None)
    sigkill = getattr(signal, "SIGKILL", None)
    if killpg is not None and sigterm is not None:
        try:
            killpg(process.pid, sigterm)
        except ProcessLookupError:
            return
        except OSError:
            process.terminate()
    else:
        process.terminate()

    try:
        process.wait(timeout=grace_secs)
        return
    except subprocess.TimeoutExpired:
        pass

    if killpg is not None and sigkill is not None:
        try:
            killpg(process.pid, sigkill)
        except ProcessLookupError:
            return
        except OSError:
            process.kill()
    else:
        process.kill()

    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=2.0)
