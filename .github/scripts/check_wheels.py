"""Builds the locked workspace and checks fresh wheel installs outside it."""

import os
import pathlib
import platform
import subprocess
import sys
import sysconfig
import tempfile
import time

_ROOT = pathlib.Path(__file__).resolve().parents[2]
_PROBE = _ROOT / "tests/integration/installed.py"


def _check_install(wheel: pathlib.Path, constraints: pathlib.Path) -> None:
    """Installs one wheel, checks its dependencies and runs the public probe.

    Args:
        wheel: Absolute path to a newly built wheel.
        constraints: Locked third-party versions and local workspace wheels.

    Raises:
        subprocess.CalledProcessError: Installation or a required check failed.
    """
    name = wheel.name.split("-")[0]
    work = wheel.parent.parent
    env = work / name
    start_seconds = time.perf_counter()
    subprocess.run(
        ["uv", "--no-config", "venv", "--python", sys.executable, env],
        cwd=work,
        check=True,
    )
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [
            "uv",
            "--no-config",
            "pip",
            "install",
            "--python",
            python,
            "--only-binary",
            ":all:",
            "--constraint",
            constraints,
            wheel,
        ],
        cwd=work,
        check=True,
    )
    installed_seconds = time.perf_counter()
    subprocess.run(
        ["uv", "--no-config", "pip", "check", "--python", python],
        cwd=work,
        check=True,
    )
    clean = os.environ.copy()
    for key in ("JAVA_HOME", "JDK_HOME", "PYTHONPATH", "VIRTUAL_ENV"):
        clean.pop(key, None)
    clean["PATH"] = str(python.parent)
    subprocess.run(
        [python, "-I", _PROBE, name],
        cwd=work,
        env=clean,
        check=True,
    )
    print(
        f"{name} ({wheel.stat().st_size} bytes): "
        f"create + install {installed_seconds - start_seconds:.3f}s, "
        f"verify {time.perf_counter() - installed_seconds:.3f}s",
        flush=True,
    )


def main() -> None:
    """Times a fresh build and four isolated installation checks.

    Raises:
        RuntimeError: The interpreter, temporary path or build is unsuitable.
        subprocess.CalledProcessError: A build, lock or install check failed.
    """
    print(platform.platform(), platform.machine(), sys.version, flush=True)
    if (
        sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 14)
        or sysconfig.get_config_var("Py_GIL_DISABLED")
    ):
        raise RuntimeError("Use standard CPython 3.14")
    with tempfile.TemporaryDirectory() as folder:
        work = pathlib.Path(folder).resolve()
        if work.is_relative_to(_ROOT):
            raise RuntimeError("Set the temporary directory outside the repo")
        pins = work / "constraints.txt"
        subprocess.run(
            [
                "uv",
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-workspace",
                "--no-hashes",
                "--output-file",
                pins,
                "--quiet",
            ],
            cwd=_ROOT,
            check=True,
        )
        out = work / "dist"
        start_seconds = time.perf_counter()
        subprocess.run(
            ["uv", "build", "--all-packages", "--out-dir", out],
            cwd=_ROOT,
            check=True,
        )
        print(
            f"Build all packages: {time.perf_counter() - start_seconds:.3f}s",
            flush=True,
        )
        wheels = sorted(out.glob("*.whl"))
        if len(wheels) != 4 or len(list(out.glob("*.tar.gz"))) != 4:
            raise RuntimeError("Expected four wheels and four source archives")
        with pins.open("a", encoding="utf-8") as pins_stream:
            for wheel in wheels:
                print(
                    f"{wheel.name.split('-')[0]} @ {wheel.as_uri()}",
                    file=pins_stream,
                )
        for wheel in wheels:
            _check_install(wheel, pins)


if __name__ == "__main__":
    main()
