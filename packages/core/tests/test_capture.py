"""Checks the boundary between committed snapshots and final evidence."""

import dataclasses
import itertools
import unittest

import codevis_core as core
import trace_comparison
from codevis_core import java


def interrupted() -> core.Trace:
    """Constructs the three committed steps before a capture deadline.

    Returns:
        An incomplete trace with output after its last valid snapshot.
    """
    heap = {"A": core.ObjectState("int[]", (java.Primitive("int", 10),))}
    steps = tuple(
        core.Snapshot(
            (),
            heap,
            {"Main.a": core.Reference("A")},
            input=core.InputCursor("exact", position, "byte"),
            stdout_chunks=int(position == 2),
            stderr_chunks=int(position >= 1),
        )
        for position in range(3)
    )
    # A pending mutation never became a fourth snapshot.
    heap["A"] = core.ObjectState("int[]", (java.Primitive("int", 20),))
    return core.Trace(
        "java",
        steps,
        stdout=core.OutputStream(("A", "B")),
        stderr=core.OutputStream(("warning", "!"), truncated=True),
        completeness="incomplete",
        stop_reason="deadline",
    )


class CaptureTest(unittest.TestCase):
    """Checks capture facts and their independent effects on consumers."""

    def test_stopped_capture(self) -> None:
        """Preserves all evidence before and after an unfinished step."""
        original = interrupted()
        cursors = (
            core.InputCursor("exact", 5, "byte"),
            core.InputCursor("upper_bound", 5, "byte"),
            core.InputCursor(),
        )
        outcomes = (
            core.GuestOutcome(),
            core.GuestOutcome("success"),
            core.GuestOutcome("uncaught_exception", "java.lang.Error"),
        )
        stops = ("deadline", "cancelled", "tracer_failure")
        for stop, cursor, outcome in itertools.product(
            stops, cursors, outcomes
        ):
            with self.subTest(stop=stop, cursor=cursor, outcome=outcome):
                trace = dataclasses.replace(
                    original,
                    stop_reason=stop,
                    final_input=cursor,
                    guest_outcome=outcome,
                )
                self.assertEqual(trace.stop_reason, stop)
                self.assertEqual(trace.completeness, "incomplete")
                self.assertEqual(trace.guest_outcome, outcome)
                self.assertEqual(trace.final_input, cursor)
                self.assertEqual(len(trace.steps), 3)
                with self.assertRaises(IndexError):
                    trace.snapshot(4)
                self.assertEqual(
                    trace.snapshot(3).input,
                    core.InputCursor("exact", 2, "byte"),
                )
                last = trace.snapshot(3)
                self.assertEqual(
                    last.resolve(last.statics["Main.a"]).contents,
                    (java.Primitive("int", 10),),
                )
                self.assertEqual(trace.output("stdout", 3), "A")
                self.assertEqual(trace.output("stdout"), "AB")
                self.assertEqual(trace.output("stderr", 1), "")
                self.assertEqual(trace.output("stderr", 3), "warning")
                self.assertEqual(trace.output("stderr"), "warning!")
                self.assertTrue(trace.stderr.truncated)
                self.assertFalse(trace.stdout.truncated)
                self.assertEqual(
                    trace.render_decision(),
                    core.RenderDecision.NEEDS_PERMISSION,
                )
                self.assertEqual(
                    trace.render_decision(allow_incomplete=True),
                    core.RenderDecision.MARKED,
                )
                self.assertFalse(trace.cache_eligible)

    def test_complete_exception(self) -> None:
        """Guards a complete capture of a guest exception."""
        trace = core.Trace(
            "java",
            (core.Snapshot((), {}),),
            completeness="complete",
            guest_outcome=core.GuestOutcome("uncaught_exception", "Error"),
        )
        self.assertEqual(
            trace.render_decision(), core.RenderDecision.NEEDS_PERMISSION
        )
        self.assertEqual(
            trace.render_decision(allow_incomplete=True),
            core.RenderDecision.MARKED,
        )
        self.assertFalse(trace.cache_eligible)

    def test_success_and_unknown(self) -> None:
        """Renders legacy traces but requires proven success for reuse."""
        step = core.Snapshot((), {}, {"C.n": core.Omitted("limit")})
        legacy = core.Trace("java", (step,))
        complete = dataclasses.replace(legacy, completeness="complete")
        success = dataclasses.replace(
            complete, guest_outcome=core.GuestOutcome("success")
        )
        for trace in (legacy, complete, success):
            self.assertEqual(
                trace.render_decision(), core.RenderDecision.RENDER
            )
        self.assertFalse(legacy.cache_eligible)
        self.assertFalse(complete.cache_eligible)
        self.assertTrue(success.cache_eligible)
        incomplete = dataclasses.replace(success, completeness="incomplete")
        self.assertFalse(incomplete.cache_eligible)
        self.assertEqual(
            incomplete.render_decision(), core.RenderDecision.NEEDS_PERMISSION
        )

    def test_no_drawable_steps(self) -> None:
        """An override cannot create a step or supply missing capabilities."""
        partial = interrupted()
        empty = dataclasses.replace(partial, steps=())
        self.assertEqual(empty.output("stdout"), "AB")
        for override in (False, True):
            self.assertEqual(
                empty.render_decision(
                    supported=False, allow_incomplete=override
                ),
                core.RenderDecision.NO_STEPS,
            )
            self.assertEqual(
                partial.render_decision(
                    supported=False, allow_incomplete=override
                ),
                core.RenderDecision.UNSUPPORTED,
            )

    def test_invalid_observations(self) -> None:
        """Rejects unsupported claims and invalid stream boundaries."""
        trace = interrupted()
        self.assertEqual(trace.final_input.kind, "unknown")
        self.assertIsNone(trace.final_input.position)
        self.assertIsNone(trace.final_input.unit)
        with self.assertRaises(ValueError):
            core.InputCursor("unknown", 0, "byte")
        for position in (-1, True, None):
            with self.assertRaises(ValueError):
                core.InputCursor("exact", position, "byte")
        with self.assertRaises(ValueError):
            core.InputCursor("upper_bound", 5)
        with self.assertRaises(ValueError):
            core.GuestOutcome("success", "Error")
        with self.assertRaises(ValueError):
            dataclasses.replace(trace, completeness="complete")
        for field in ("stdout_chunks", "stderr_chunks"):
            for count in (-1, True, 3):
                with (
                    self.subTest(field=field, count=count),
                    self.assertRaises(ValueError),
                ):
                    bad = dataclasses.replace(trace.steps[0], **{field: count})
                    dataclasses.replace(trace, steps=(bad,))
            with self.assertRaises(ValueError):
                last = dataclasses.replace(trace.steps[2], **{field: 0})
                dataclasses.replace(trace, steps=(trace.steps[2], last))


class ComparisonTest(unittest.TestCase):
    """Detects one changed observation at a time with the same comparator."""

    def test_final_evidence(self) -> None:
        """Catches moved or duplicated output, changed cursors and outcomes."""
        trace = dataclasses.replace(
            interrupted(), final_input=core.InputCursor("exact", 5, "byte")
        )
        step = trace.snapshot(3)
        earlier = trace.steps[:2]
        changes = (
            dataclasses.replace(
                trace,
                steps=earlier + (dataclasses.replace(step, stdout_chunks=2),),
            ),
            dataclasses.replace(
                trace,
                steps=earlier
                + (dataclasses.replace(step, input=trace.final_input),),
            ),
            dataclasses.replace(
                trace, stdout=core.OutputStream(("A", "B", "B"))
            ),
            dataclasses.replace(trace, stdout=core.OutputStream(("B", "A"))),
            dataclasses.replace(
                trace, stderr=dataclasses.replace(trace.stderr, truncated=False)
            ),
            dataclasses.replace(
                trace, final_input=core.InputCursor("upper_bound", 5, "byte")
            ),
            dataclasses.replace(
                trace, final_input=core.InputCursor("exact", 5, "character")
            ),
            dataclasses.replace(trace, final_input=core.InputCursor()),
            dataclasses.replace(
                trace, guest_outcome=core.GuestOutcome("success")
            ),
            dataclasses.replace(trace, stop_reason="cancelled"),
            dataclasses.replace(trace, completeness="unknown"),
        )
        for changed in changes:
            with self.subTest(trace=changed):
                self.assertNotEqual(
                    trace_comparison.observations(trace),
                    trace_comparison.observations(changed),
                )

    def test_consistent_renaming(self) -> None:
        """Accepts renamed aliases and detects changed lifetimes."""

        def step(
            thread: str, call: str, node: str, other: str
        ) -> core.Snapshot:
            """Builds two aliases, a cycle and a distinguishable third binding.

            Args:
                thread: ID of the observed thread.
                call: Active invocation ID.
                node: Shared node ID.
                other: Distinct target reached from the node.

            Returns:
                A snapshot with one active frame.
            """
            first_ref = core.Reference(node)
            second_ref = core.Reference(other)
            frame = core.Frame(
                call, "run", {"a": first_ref, "b": first_ref, "c": second_ref}
            )
            heap = {
                node: core.ObjectState(
                    "Node", {"next": first_ref, "child": second_ref}
                ),
                other: core.ObjectState("Node", core.Omitted("depth")),
            }
            return core.Snapshot((core.Thread(thread, (frame,)),), heap)

        first = step("T", "F", "A", "B")
        second = step("T", "F", "A", "B")
        expected = trace_comparison.observations(
            core.Trace("java", (first, second))
        )
        renamed = step("1", "1", "B", "A")
        renamed = dataclasses.replace(
            renamed, objects=dict(reversed(tuple(renamed.objects.items())))
        )
        self.assertEqual(
            expected,
            trace_comparison.observations(
                core.Trace("java", (renamed, renamed))
            ),
        )
        frame = second.threads[0].frames[0]
        first_ref, second_ref = core.Reference("A"), core.Reference("B")
        for names in (
            {"a": first_ref, "b": second_ref, "c": second_ref},
            {"a": second_ref, "b": second_ref, "c": first_ref},
            {"b": first_ref, "a": first_ref, "c": second_ref},
        ):
            changed = dataclasses.replace(frame, locals=names)
            last = dataclasses.replace(
                second, threads=(core.Thread("T", (changed,)),)
            )
            self.assertNotEqual(
                expected,
                trace_comparison.observations(
                    core.Trace("java", (first, last))
                ),
            )
        for last in (
            step("T", "new", "A", "B"),
            step("new", "new", "A", "B"),
            step("T", "F", "new", "B"),
            step("T", "F", "A", "new"),
            step("T", "F", "B", "A"),
        ):
            self.assertNotEqual(
                expected,
                trace_comparison.observations(
                    core.Trace("java", (first, last))
                ),
            )
        for missing in (core.Omitted("limit"), core.Unavailable()):
            heap = dict(second.objects, B=core.ObjectState("Node", missing))
            last = dataclasses.replace(second, objects=heap)
            self.assertNotEqual(
                expected,
                trace_comparison.observations(
                    core.Trace("java", (first, last))
                ),
            )

    def test_heap_table_order(self) -> None:
        """Visits both children through their parent in element order."""
        heap = {
            "a": core.ObjectState(
                "Node[]", (core.Reference("b"), core.Reference("c"))
            ),
            "b": core.ObjectState("Node", core.Omitted("depth")),
            "c": core.ObjectState("Node", core.Unavailable()),
        }
        step = core.Snapshot((), heap, {"root": core.Reference("a")})
        reordered = dataclasses.replace(
            step, objects=dict(reversed(heap.items()))
        )
        self.assertEqual(
            trace_comparison.observations(core.Trace("java", (step,))),
            trace_comparison.observations(core.Trace("java", (reordered,))),
        )

    def test_order(self) -> None:
        """Detects swapped steps and reordered calls."""
        outer = core.Frame("x", "outer", {})
        inner = core.Frame("y", "inner", {})
        outer_only = core.Snapshot((core.Thread("T", (outer,)),), {})
        nested = core.Snapshot((core.Thread("T", (outer, inner)),), {})
        reversed_frames = core.Snapshot((core.Thread("T", (inner, outer)),), {})
        self.assertNotEqual(
            trace_comparison.observations(
                core.Trace("java", (outer_only, nested))
            ),
            trace_comparison.observations(
                core.Trace("java", (nested, outer_only))
            ),
        )
        self.assertNotEqual(
            trace_comparison.observations(core.Trace("java", (nested,))),
            trace_comparison.observations(
                core.Trace("java", (reversed_frames,))
            ),
        )
