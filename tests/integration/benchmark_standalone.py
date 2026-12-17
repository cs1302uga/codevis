"""Measures standalone Java result adaptation using the core benchmark."""

import subprocess
import sys
from typing import cast

import codevis_tracer_java as tracer
from codevis_core import java, native

from packages.core.tests import benchmark_java


def standalone(snapshots: benchmark_java.Heaps) -> java.Result:
    """Constructs the tracer's own result from the changing benchmark heap.

    Args:
        snapshots: Fresh object tables and their observed static roots.

    Returns:
        A completed standalone result with synthetic provenance.
    """
    steps = tuple(
        tracer.Step(
            threads=(),
            statics=roots,
            objects=table,
            input=("unknown", None, None),
            visible_chunks=(0, 0),
            cause=("unknown",),
            triggering_thread_id=None,
            thread_details=None,
        )
        for table, roots in snapshots
    )
    capture = tracer.Capture(
        steps=steps,
        stdout=((), False),
        stderr=((), False),
        final_input=("unknown", None, None),
        completeness="complete",
        stop_reason=None,
        provenance={"workload": "changing-heap"},
        multithread=False,
    )
    context = tracer.Context(
        selection="accumulated",
        limits={},
        counters={
            "snapshotsCaptured": len(steps),
            "snapshotsRetained": len(steps),
        },
        args=(),
        class_path_error=None,
        code=None,
        sources=None,
        entry_file=None,
        stdin="",
        uncaptured_output=None,
    )
    result = tracer.Result(
        status="completed",
        reason=None,
        phase="trace",
        capture=capture,
        diagnostics=(),
        label_quality=None,
        guest_outcome=("success", None),
        guest_exit_code=None,
        context=context,
    )
    return cast(java.Result, result)


def check_reload() -> None:
    """Checks native provenance and observations outside the timed children.

    Raises:
        ValueError: Native reload changed the observations or their origin.
    """
    trace, _ = benchmark_java.adapted(benchmark_java.observations(), standalone)
    restored = native.loads(native.dumps(trace))
    if trace.provenance != {"workload": "changing-heap"} or restored != trace:
        raise ValueError("Native reload changed the standalone trace")
    benchmark_java.read(restored)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-reload"]:
        check_reload()
    else:
        if len(sys.argv) == 1:
            # Linux children can inherit the parent's peak RSS across exec.
            subprocess.run(
                [sys.executable, __file__, "--check-reload"], check=True
            )
        benchmark_java.run(__file__, {"StandaloneResult": standalone})
