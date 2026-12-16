"""Runs the paired Java adaptation rehearsal. See docs/java-results.md."""

import json
import platform
import statistics
import subprocess
import sys
import time
import weakref
from collections.abc import Mapping

import codevis_core as core
import java_examples as examples
from codevis_core import java

type Changes = tuple[tuple[tuple[str, str, int], ...], ...]


def observations() -> Changes:
    """Prepares common input before starting either timer.

    Returns:
        Initial observations followed by 99 changes of 50 objects each.
        Keep the first 50 objects stable, rotating through 19 other groups.
    """
    # The first two roots share a successor. The last box links to root 0.
    targets = tuple(str(3 if i < 2 else (i + 1) % 1000) for i in range(1000))
    initial = tuple((str(i), targets[i], 0) for i in range(1000))
    changes = [initial]
    for step in range(99):
        start = 50 * (1 + step % 19)
        changes.append(
            tuple(
                (str(i), targets[i], 1 + step // 19)
                for i in range(start, start + 50)
            )
        )
    return tuple(changes)


def direct(changes: Changes) -> core.Trace:
    """Constructs validated snapshots directly, sharing unchanged records.

    Args:
        changes: Initial values and subsequent mutations.

    Returns:
        The direct construction baseline.
    """
    objects = {}
    steps = []
    for updates in changes:
        for key, target, number in updates:
            contents = (
                core.Omitted("depth")
                if key == "2"
                else {
                    "next": core.Reference(target),
                    "value": java.Primitive("int", number),
                }
            )
            objects[key] = core.ObjectState("Box", contents)
        steps.append(
            core.Snapshot(
                (),
                objects,
                {f"Main.r{i}": core.Reference(str(i)) for i in range(3)},
            )
        )
    return core.Trace(
        "java",
        tuple(steps),
        completeness="complete",
        guest_outcome=core.GuestOutcome("success"),
    )


def adapted(
    changes: Changes,
    producer: type[examples.TupleResult | examples.RecordResult],
) -> tuple[core.Trace, list[weakref.ReferenceType[examples.Heap]]]:
    """Constructs an independent result and adapts it while both heaps exist.

    Args:
        changes: Initial values and subsequent mutations.
        producer: The example result class for this trial.

    Returns:
        A validated trace and weak references to all producer tables.

    Raises:
        ValueError: Adaptation lost the capture.
    """
    objects = examples.Heap()
    steps = []
    for updates in changes:
        for key, target, number in updates:
            objects[key] = (
                ("omitted", "Box", "depth")
                if key == "2"
                else (
                    "fields",
                    "Box",
                    {
                        "next": ("ref", target),
                        "value": ("primitive", "int", number),
                    },
                )
            )
        steps.append(
            examples.Step(
                examples.Heap(objects),
                {f"Main.r{i}": ("ref", str(i)) for i in range(3)},
            )
        )
    source = producer(
        examples.Recording(tuple(steps)), (), "full", ("success", None)
    )
    trace = java.adapt(source).trace
    if trace is None:
        raise ValueError("Missing capture")
    return trace, [weakref.ref(step.objects) for step in steps]


def read(trace: core.Trace) -> None:
    """Checks all 100,000 states independently of either constructor.

    Args:
        trace: A changing heap with a cycle and two equal distinct boxes.

    Raises:
        ValueError: A required observation changed or went missing.
    """
    roots = {
        "Main.r0": core.Reference("0"),
        "Main.r1": core.Reference("1"),
        "Main.r2": core.Reference("2"),
    }
    if (
        len(trace.steps) != 100
        or trace.language != "java"
        or trace.completeness != "complete"
        or trace.guest_outcome != core.GuestOutcome("success")
    ):
        raise ValueError("Unexpected trace facts")
    for index, step in enumerate(trace.steps):
        if (
            len(step.objects) != 1000
            or step.statics != roots
            or step.aliases(roots["Main.r0"], roots["Main.r1"])
            or step.objects["0"] != step.objects["1"]
        ):
            raise ValueError(f"Invalid roots or identities at {index}")
        for object_index in range(1000):
            state = step.objects[str(object_index)]
            contents = state.contents
            if state.type_name != "Box":
                raise ValueError("Object type changed")
            if object_index == 2:
                if contents != core.Omitted("depth"):
                    raise ValueError("Lost omission")
                continue
            expected = (
                0
                if object_index < 50
                else (index + 19 - object_index // 50) // 19
            )
            edge = (
                3
                if object_index in (0, 1)
                else 0
                if object_index == 999
                else object_index + 1
            )
            if (
                not isinstance(contents, Mapping)
                or tuple(contents) != ("next", "value")
                or not isinstance(contents["next"], core.Reference)
                or contents["next"].object_id != str(edge)
            ):
                raise ValueError(
                    f"Invalid fields at {index}, object {object_index}"
                )
            stored_number = contents["value"]
            if (
                not isinstance(stored_number, java.Primitive)
                or stored_number.type_name != "int"
                or stored_number.value != expected
            ):
                raise ValueError(
                    f"Incorrect value at {index}, object {object_index}"
                )


def trial(path: str) -> dict[str, int]:
    """Measures a single path in a fresh Linux or macOS interpreter.

    Args:
        path: Direct baseline or an example producer class name.

    Returns:
        Elapsed nanoseconds and process peak resident bytes.

    Raises:
        ValueError: The workload failed or retained a second heap.
    """
    import resource  # noqa: PLC0415 - scoring also runs on Windows

    changes = observations()
    producers = {cls.__name__: cls for cls in examples.PRODUCERS}
    tables = []
    start_ns = time.perf_counter_ns()
    if path == "direct":
        trace = direct(changes)
    else:
        trace, tables = adapted(changes, producers[path])
    read(trace)
    elapsed_ns = time.perf_counter_ns() - start_ns
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if any(ref() is not None for ref in tables):
        raise ValueError("Producer heap retained after adaptation")
    return {
        "ns": elapsed_ns,
        "bytes": peak if sys.platform == "darwin" else peak * 1024,
    }


def score(pairs: list[tuple[float, float]]) -> str:
    """Scores valid measured pairs for one producer, excluding warm-ups.

    Args:
        pairs: Adapted over direct ratios for time and peak memory.

    Returns:
        Verdict for the measured sample, subject to reference host approval.
    """
    if len(pairs) != 10:
        return "inconclusive"
    verdict = "pass"
    for ratios, limit in zip(zip(*pairs), (1.25, 1.5), strict=True):
        if statistics.median(ratios) > limit:
            return "fail"
        if sum(ratio <= limit for ratio in ratios) < 9:
            verdict = "inconclusive"
    return verdict


def run() -> None:
    """Writes every paired observation and verdict as JSON lines to stdout.

    Raises:
        SystemExit: A child failed or a producer missed the pass criteria.
    """
    print(json.dumps({"python": sys.version, "platform": platform.platform()}))
    has_passed = True
    for producer in examples.PRODUCERS:
        name = producer.__name__
        ratios = []
        for pair_index in range(12):
            order = (name, "direct") if pair_index % 2 else ("direct", name)
            samples = {}
            for path in order:
                child = subprocess.run(
                    [sys.executable, __file__, path],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if child.returncode:
                    print(
                        json.dumps(
                            {
                                "producer": name,
                                "pair": pair_index,
                                "path": path,
                                "prior": samples,
                                "error": child.stderr,
                            }
                        )
                    )
                    raise SystemExit(1)
                samples[path] = json.loads(child.stdout)
            time_ratio = samples[name]["ns"] / samples["direct"]["ns"]
            peak = samples[name]["bytes"] / samples["direct"]["bytes"]
            print(
                json.dumps(
                    {
                        "producer": name,
                        "pair": pair_index,
                        "warmup": pair_index < 2,
                        "samples": samples,
                        "time_ratio": time_ratio,
                        "memory_ratio": peak,
                    }
                ),
                flush=True,
            )
            if pair_index >= 2:
                ratios.append((time_ratio, peak))
        verdict = score(ratios)
        print(json.dumps({"producer": name, "verdict": verdict}), flush=True)
        has_passed &= verdict == "pass"
    if not has_passed:
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    else:
        print(json.dumps(trial(sys.argv[1])))
