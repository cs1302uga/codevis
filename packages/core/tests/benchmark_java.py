"""Runs the paired Java adaptation rehearsal. See docs/java-results.md."""

import functools
import json
import platform
import statistics
import subprocess
import sys
import time
import weakref
from collections.abc import Callable, Iterator, Mapping

import codevis_core as core
import java_examples as examples
from codevis_core import java

type Changes = tuple[tuple[tuple[str, str, int], ...], ...]

type Heaps = Iterator[tuple[examples.Heap, dict[str, tuple]]]
type Producer = Callable[[Heaps], java.Result]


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


def heaps(changes: Changes) -> Heaps:
    """Builds the same changing Java heap for every producer.

    Args:
        changes: Initial values and subsequent mutations.

    Yields:
        An independent table and its static roots for each snapshot.
    """
    objects = examples.Heap()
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
        yield (
            examples.Heap(objects),
            {f"Main.r{i}": ("ref", str(i)) for i in range(3)},
        )


def _example(
    result_type: type[examples.TupleResult | examples.RecordResult],
    snapshots: Heaps,
) -> java.Result:
    """Wraps the benchmark heaps in one independent example result.

    Args:
        result_type: Independent producer under test.
        snapshots: Changing tables and their static roots.

    Returns:
        A completed example recording in its original result type.
    """
    steps = tuple(examples.Step(table, roots) for table, roots in snapshots)
    return result_type(examples.Recording(steps), (), "full", ("success", None))


def adapted(
    changes: Changes, producer: Producer
) -> tuple[core.Trace, list[weakref.ReferenceType[Mapping[str, tuple]]]]:
    """Builds and adapts a result while both representations coexist.

    Args:
        changes: Initial values and subsequent mutations.
        producer: Builds the typed result from the common heap sequence.

    Returns:
        A validated trace and weak references to all producer tables.

    Raises:
        ValueError: The producer or adapter lost the capture.
    """
    source = producer(heaps(changes))
    capture = source.capture
    if capture is None or len(capture.steps) != len(changes):
        raise ValueError("Missing producer observations")
    trace = java.adapt(source).trace
    if trace is None:
        raise ValueError("Missing capture")
    return trace, [weakref.ref(step.objects) for step in capture.steps]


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


def trial(producer: Producer | None) -> dict[str, int]:
    """Measures a single path in a fresh Linux or macOS interpreter.

    Args:
        producer: Typed result constructor, or None for direct construction.

    Returns:
        Elapsed nanoseconds and process peak resident bytes.

    Raises:
        ValueError: The workload failed or retained a second heap.
    """
    import resource  # noqa: PLC0415 - scoring also runs on Windows

    changes = observations()
    tables = []
    start_ns = time.perf_counter_ns()
    if producer is None:
        trace = direct(changes)
    else:
        trace, tables = adapted(changes, producer)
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


def run(script: str, producer_by_name: Mapping[str, Producer]) -> None:
    """Writes every paired observation and verdict as JSON lines to stdout.

    Args:
        script: Entry point shared by the parent and every fresh child.
        producer_by_name: Result constructors keyed by sample name.

    Raises:
        SystemExit: A child failed or a producer missed the pass criteria.
    """
    if len(sys.argv) > 1:
        path = sys.argv[1]
        producer = None if path == "direct" else producer_by_name[path]
        print(json.dumps(trial(producer)))
        return
    print(json.dumps({"python": sys.version, "platform": platform.platform()}))
    has_passed = True
    for name in producer_by_name:
        ratios = []
        for pair_index in range(12):
            order = (name, "direct") if pair_index % 2 else ("direct", name)
            samples = {}
            for path in order:
                child = subprocess.run(
                    [sys.executable, script, path],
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
    run(
        __file__,
        {
            result_type.__name__: functools.partial(_example, result_type)
            for result_type in examples.PRODUCERS
        },
    )
