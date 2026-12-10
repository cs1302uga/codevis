import json
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest

from pycodevis import errors, tracing
from pycodevis.tracing import _env, _provision


def _fake_toolchain(tmp_path: Path) -> tracing.Toolchain:
    jdk = tmp_path / "jdk"
    (jdk / "bin").mkdir(parents=True)
    jar = tmp_path / "code-tracer.jar"
    jar.write_bytes(b"fake-jar")
    return tracing.Toolchain(
        jdk_home=jdk,
        jdk_version=25,
        tracer_jar=jar,
        tracer_commit="087ff44ff5e3dd2d92d78d1cfc5e9a6671963a07",
        tracer_jar_sha256=tracing.sha256_file(jar),
    )


def test_sanitize_java_env_posix_and_windows(tmp_path: Path) -> None:
    jdk = tmp_path / "jdk25"
    jdk.mkdir()
    posix_env = _env.sanitize_java_env(
        {
            "PATH": "/usr/bin",
            "JAVA_HOME": "/old/jdk",
            "JAVA_TOOL_OPTIONS": "-Djava.awt.headless=true",
            "_JAVA_OPTIONS": "-Xmx512m -Djava.awt.headless=false",
        },
        selected_java_home=jdk,
        is_windows=False,
    )
    assert "JAVA_TOOL_OPTIONS" not in posix_env
    assert posix_env["_JAVA_OPTIONS"] == "-Xmx512m"
    assert posix_env["JAVA_HOME"] == str(jdk.resolve())
    assert posix_env["PATH"].startswith(f"{jdk.resolve() / 'bin'}:")

    win_env = _env.sanitize_java_env(
        {"Path": r"C:\Windows\System32", "java_home": r"C:\Old"},
        selected_java_home=jdk,
        is_windows=True,
    )
    assert "Path" not in win_env
    assert "java_home" not in win_env
    assert win_env["JAVA_HOME"] == str(jdk.resolve())
    assert ";" in win_env["PATH"]
    assert _env.jdk_executable(jdk, "java", is_windows=True).name == "java.exe"
    assert _env.jdk_executable(jdk, "javac", is_windows=False).name == "javac"


def test_extract_archive_safely_rejects_zip_slip_and_symlink(
    tmp_path: Path,
) -> None:
    bad_zip = tmp_path / "slip.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
    with pytest.raises(errors.ProvisioningError):
        _provision.extract_archive_safely(bad_zip, tmp_path / "out1")

    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(errors.ProvisioningError):
        _provision.extract_archive_safely(sym_zip, tmp_path / "out2")

    good_tar = tmp_path / "good.tar.gz"
    src_file = tmp_path / "hello.txt"
    src_file.write_text("hi", encoding="utf-8")
    with tarfile.open(good_tar, "w:gz") as tf:
        tf.add(src_file, arcname="sub/hello.txt")
    _provision.extract_archive_safely(good_tar, tmp_path / "out3")
    assert (tmp_path / "out3" / "sub" / "hello.txt").read_text() == "hi"


def test_validate_timeout_secs() -> None:
    assert tracing.validate_timeout_secs(None) is None
    assert tracing.validate_timeout_secs(0.0001) == 1
    assert tracing.validate_timeout_secs(2.5) == 2500
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            tracing.validate_timeout_secs(bad)


def test_trace_java_raw_success_and_fail_closed_guest_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tc = _fake_toolchain(tmp_path)
    expected_trace = {"format": "modern", "code": "", "steps": [{"line": 3}]}

    def _fake_ok(
        *_args: Any, **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        envelope = {
            "status": "completed",
            "stdout": "hello\n",
            "stderr": "",
            "trace": expected_trace,
        }
        return subprocess.CompletedProcess(
            args=["java"],
            returncode=0,
            stdout=json.dumps(envelope),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_ok)
    got = tracing.trace_java_raw("class A {}", toolchain=tc)
    assert got == expected_trace

    def _fake_guest_exc(
        *_args: Any, **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        envelope = {
            "status": "failed",
            "stopReason": "guest_exception",
            "diagnostics": ["NullPointerException"],
            "stdout": "",
            "stderr": "java.lang.NullPointerException",
            "trace": expected_trace,
        }
        return subprocess.CompletedProcess(
            args=["java"],
            returncode=1,
            stdout=json.dumps(envelope),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_guest_exc)
    with pytest.raises(errors.TraceError) as exc_info:
        tracing.trace_java_raw("class A {}", toolchain=tc)
    assert exc_info.value.batch_result is not None
    assert exc_info.value.batch_result["stopReason"] == "guest_exception"
    assert exc_info.value.partial_trace == expected_trace

    def _fake_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["java"], timeout=1.0)

    monkeypatch.setattr(subprocess, "run", _fake_timeout)
    with pytest.raises(errors.TraceError):
        tracing.trace_java_raw("class A {}", toolchain=tc, timeout_secs=1.0)


def test_list_breakpoints_parses_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tc = _fake_toolchain(tmp_path)

    def _fake_run(
        *_args: Any, **_kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        payload = [
            {
                "lineNumber": 2,
                "validBreakpoint": False,
                "lineContent": "void main()",
                "file": "Main.java",
            },
            {
                "lineNumber": 3,
                "validBreakpoint": True,
                "lineContent": "int x = 1;",
                "file": "Main.java",
            },
            {
                "lineNumber": 4,
                "validBreakpoint": True,
                "lineContent": "System.out.println(x);",
                "file": "Main.java",
            },
        ]
        return subprocess.CompletedProcess(
            args=["java"],
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    bps = tracing.list_breakpoints("class Main {}", toolchain=tc)
    assert [bp.line for bp in bps] == [3, 4]
    assert bps[0].file == "Main.java"
