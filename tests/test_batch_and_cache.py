import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from pycodevis import errors, tracing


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


def test_trace_cache_persistence_corruption_stdin_file_and_prune(
    tmp_path: Path,
) -> None:
    tc = _fake_toolchain(tmp_path)
    stdin_file = tmp_path / "input.txt"
    stdin_file.write_text("alpha\n", encoding="utf-8")

    k1 = tracing.build_trace_cache_key(
        source="class A {}",
        toolchain=tc,
        breakpoints=None,
        all_breakpoints=True,
        accumulate_breakpoints=False,
        class_path=(),
        stdin=None,
        stdin_file=stdin_file,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="TRUSTED",
    )
    stdin_file.write_text("beta\n", encoding="utf-8")
    k2 = tracing.build_trace_cache_key(
        source="class A {}",
        toolchain=tc,
        breakpoints=None,
        all_breakpoints=True,
        accumulate_breakpoints=False,
        class_path=(),
        stdin=None,
        stdin_file=stdin_file,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="TRUSTED",
    )
    assert k1 != k2

    # Different batch/one-shot options must never cross-contaminate.
    k_fields = tracing.build_trace_cache_key(
        source="class A {}",
        toolchain=tc,
        breakpoints=None,
        all_breakpoints=True,
        accumulate_breakpoints=False,
        class_path=(),
        stdin=None,
        stdin_file=stdin_file,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="FIELDS",
    )
    assert k2 != k_fields

    cache_dir = tmp_path / "cache"
    cache = tracing.TraceCache(cache_dir=cache_dir, memory=True)
    calls = 0

    def _compute() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return {"format": "modern", "steps": [{"line": 1}]}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda _: cache.get_or_compute(k1, _compute), range(4))
        )
    assert calls == 1
    assert all(r["format"] == "modern" for r in results)

    # Fresh cache reads from disk.
    cache2 = tracing.TraceCache(cache_dir=cache_dir, memory=False)
    assert cache2.get(k1) == {"format": "modern", "steps": [{"line": 1}]}

    # Corrupt disk file is detected by SHA-256 and evicted.
    disk_file = cache_dir / f"{k1}.json"
    record = json.loads(disk_file.read_text(encoding="utf-8"))
    record["trace"]["steps"] = [{"line": 999}]
    disk_file.write_text(json.dumps(record), encoding="utf-8")
    assert cache2.get(k1) is None
    assert not disk_file.exists()

    # Re-write and prune expired entry.
    cache2.put(k1, {"format": "modern", "steps": []})
    old_time = time.time() - (40 * 86400)
    os.utime(disk_file, (old_time, old_time))
    preview = cache2.prune(max_age_days=30, dry_run=True)
    assert preview.removed == 1
    assert disk_file.exists()
    actual = cache2.prune(max_age_days=30, dry_run=False)
    assert actual.removed == 1
    assert not disk_file.exists()


def test_batch_tracer_client_multiplexing_and_fail_closed_guest_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tc = _fake_toolchain(tmp_path)
    worker_script = tmp_path / "fake_batch_worker.py"
    worker_script.write_text(
        """
import json, sys
for line in sys.stdin:
    req = json.loads(line)
    rid = req["id"]
    if "FAIL" in req["source"]:
        resp = {
            "id": rid,
            "result": {
                "status": "failed",
                "stopReason": "guest_exception",
                "stderr": "java.lang.ArithmeticException",
                "trace": {"format": "modern", "steps": [{"line": 2}]},
            },
        }
    else:
        resp = {
            "id": rid,
            "result": {
                "status": "completed",
                "trace": {"format": "modern", "steps": [{"line": 5}]},
            },
        }
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
""",
        encoding="utf-8",
    )

    real_popen = subprocess.Popen

    def _fake_popen(_cmd: Any, **kwargs: Any) -> subprocess.Popen[str]:
        return real_popen(
            [sys.executable, str(worker_script)],
            **kwargs,
        )

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    cache = tracing.TraceCache(memory=True)

    with tracing.BatchTracerClient(toolchain=tc, cache=cache) as client:
        # Two jobs with empty id="" receive distinct auto-generated IDs.
        f1 = client.submit(tracing.BatchTraceJob(source="class Ok1 {}"))
        f2 = client.submit(tracing.BatchTraceJob(source="class Ok2 {}"))
        assert f1.result(timeout=5.0)["steps"] == [{"line": 5}]
        assert f2.result(timeout=5.0)["steps"] == [{"line": 5}]

        # Cached hit resolves immediately.
        f3 = client.submit(tracing.BatchTraceJob(source="class Ok1 {}"))
        assert f3.done()

        # Fail-closed guest_exception preserves batch_result and partial_trace.
        with pytest.raises(errors.TraceError) as exc_info:
            client.execute(tracing.BatchTraceJob(source="class FAIL {}"))
        assert exc_info.value.batch_result is not None
        assert exc_info.value.batch_result["stopReason"] == "guest_exception"
        assert exc_info.value.partial_trace == {
            "format": "modern",
            "steps": [{"line": 2}],
        }
