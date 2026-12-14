"""Checks public snapshot inspection on hand-built Java and Python traces."""

import dataclasses
import typing
import unittest

import codevis_core as core
from codevis_core import java, python


def _inspect_pair(
    trace: core.Trace, step: int
) -> tuple[bool, core.ObjectState, core.ObjectState]:
    """Inspects two locals at one step without replay or heap traversal.

    Args:
        trace: Recording whose first thread has locals a and b.
        step: One-based observation number.

    Returns:
        Whether the locals alias and the state reached through each.
    """
    snapshot = trace.snapshot(step)
    names = snapshot.threads[0].frames[-1].locals
    a, b = names["a"], names["b"]
    return snapshot.aliases(a, b), snapshot.resolve(a), snapshot.resolve(b)


class SnapshotTest(unittest.TestCase):
    """Checks identity separately from the contents of each object."""

    def test_java_mutation_then_reassignment(self) -> None:
        """Keeps the old array unchanged when aliases mutate and separate."""
        a = core.Reference("A")
        b = core.Reference("B")
        steps = []
        for line, target, number in [(4, a, 10), (5, a, 20), (6, b, 20)]:
            value = java.Primitive("int", number)
            objects = {"A": core.ObjectState("int[]", (value,))}
            if target == b:
                objects["B"] = core.ObjectState("int[]", (value,))
            frame = core.Frame(
                "f1",
                "Main.main",
                {"a": target, "b": core.Reference("A"), "n": value},
                file="Main.java",
                line=line,
            )
            steps.append(core.Snapshot((core.Thread("t", (frame,)),), objects))
        trace = core.Trace("java", tuple(steps))
        # Start at the last step. Equal array contents do not imply aliasing.
        shared, left, right = _inspect_pair(trace, 3)
        self.assertFalse(shared)
        self.assertEqual(left.contents, right.contents)
        self.assertEqual(right.contents, (java.Primitive("int", 20),))
        shared, left, right = _inspect_pair(trace, 2)
        self.assertTrue(shared)
        self.assertEqual(left.contents, (java.Primitive("int", 20),))
        self.assertEqual(right.contents, left.contents)
        old = trace.snapshot(1)
        n = old.threads[0].frames[0].locals["n"]
        self.assertEqual(n, java.Primitive("int", 10))
        self.assertEqual(old.resolve(a).contents, (n,))
        self.assertEqual(trace.snapshot(2).resolve(a).contents, left.contents)
        with self.assertRaises(TypeError):
            old.resolve(n)

    def test_primitive_payloads(self) -> None:
        """Rejects coercion, integer overflow and imprecise floating values."""
        for name, value in (
            ("byte", -128),
            ("short", 32767),
            ("int", 0),
            ("long", 2**63 - 1),
            ("boolean", False),
            ("char", "A"),
            ("float", "80000000"),
            ("double", "7ff8000000000042"),
        ):
            with self.subTest(name=name):
                self.assertEqual(java.Primitive(name, value).value, value)
        for name, value in (
            ("int", True),
            ("boolean", 1),
            ("long", 2**63),
            ("byte", -129),
            ("float", "1.5"),
            ("double", "7ff80000"),
            ("char", "ab"),
            ("Object", 42),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                java.Primitive(name, value)
        with self.assertRaises(ValueError):
            python.Integer(True)

    def test_python_recursion_and_cycle(self) -> None:
        """Distinguishes repeated calls, a shared list and an integer object."""
        items = core.Reference("list")
        number = core.Reference("number")
        outer = core.Frame("call1", "visit", {"a": items, "b": items})
        inner = core.Frame(
            "call2", "visit", {"a": items, "b": items, "n": number}
        )
        again = dataclasses.replace(inner, id="call3")
        heap = {
            "list": core.ObjectState("list", (number, items)),
            "number": core.ObjectState("int", python.Integer(10)),
        }
        steps = tuple(
            core.Snapshot((core.Thread("worker", stack),), heap)
            for stack in ((outer,), (outer, inner), (outer,), (outer, again))
        )
        trace = core.Trace("python", steps)
        shared, left, right = _inspect_pair(trace, 4)
        self.assertTrue(shared)
        self.assertEqual(left.contents, (number, items))
        self.assertEqual(right.contents, left.contents)
        self.assertEqual(
            [[f.id for f in s.threads[0].frames] for s in trace.steps],
            [["call1"], ["call1", "call2"], ["call1"], ["call1", "call3"]],
        )
        snapshot = trace.snapshot(2)
        n = snapshot.threads[0].frames[-1].locals["n"]
        self.assertEqual(snapshot.resolve(n).contents, python.Integer(10))
        if not isinstance(left.contents, tuple):
            self.fail("Expected list elements")
        self.assertEqual(snapshot.resolve(left.contents[1]), left)
        with self.assertRaisesRegex(ValueError, "call2"):
            core.Trace("python", (*steps[:3], steps[1]))

    def test_omitted_contents(self) -> None:
        """Resolves a known identity without borrowing an earlier value."""
        ref = core.Reference("o1")
        frame = core.Frame("f", "main", {"a": ref, "b": ref})
        threads = (core.Thread("t", (frame,)),)
        trace = core.Trace(
            "java",
            (
                core.Snapshot(threads, {"o1": core.ObjectState("int[]", ())}),
                core.Snapshot(
                    threads,
                    {
                        "o1": core.ObjectState(
                            "int[]", core.Omitted("capture_limit")
                        )
                    },
                ),
            ),
        )
        shared, a, b = _inspect_pair(trace, 2)
        self.assertTrue(shared)
        self.assertEqual(a.contents, core.Omitted("capture_limit"))
        self.assertEqual(b.contents, a.contents)
        with self.assertRaisesRegex(ValueError, "o1"):
            core.Snapshot(threads, {})

    def test_handle_after_gap(self) -> None:
        """Distinguishes confirmed handle reuse from an observation gap."""
        first = core.Reference.from_handle("42", generation=0)
        value = core.ObjectState("Cell", {"n": java.Primitive("int", 7)})

        def recorded(ref: core.Reference) -> core.Snapshot:
            """Records two aliases to a cell.

            Args:
                ref: Producer-confirmed identity for this observation.

            Returns:
                A snapshot with equal contents across all generations.
            """
            frame = core.Frame("main", "main", {"a": ref, "b": ref})
            return core.Snapshot(
                (core.Thread("t", (frame,)),), {ref.object_id: value}
            )

        start = recorded(first)
        gap = core.Snapshot((), {})
        with self.assertRaises(KeyError):
            gap.resolve(first)
        # Collection without confirmed reassignment keeps generation zero.
        for generation, same in ((0, True), (1, False)):
            with self.subTest(generation=generation):
                later = core.Reference.from_handle("42", generation)
                trace = core.Trace("java", (start, gap, recorded(later)))
                self.assertEqual(_inspect_pair(trace, 3), (True, value, value))
                self.assertEqual(first == later, same)
                if same:
                    self.assertEqual(trace.snapshot(3).resolve(first), value)
                else:
                    with self.assertRaises(KeyError):
                        trace.snapshot(3).resolve(first)

        ambiguous = core.UncertainReference("42")
        frame = core.Frame("main", "main", {"a": ambiguous, "b": ambiguous})
        legacy = core.Snapshot((core.Thread("t", (frame,)),), {})
        trace = core.Trace("java", (start, gap, legacy))
        with self.assertRaisesRegex(core.UncertainIdentityError, "42"):
            _inspect_pair(trace, 3)
        with self.assertRaises(core.UncertainIdentityError):
            legacy.resolve(ambiguous)

    def test_nested_immutability(self) -> None:
        """Detaches every mapping and prevents edits through public views."""
        ref = core.Reference("node")
        fields = {"next": ref}
        names = {"head": ref}
        statics = {"Nodes.first": ref}
        heap = {"node": core.ObjectState("Node", fields)}
        frame = core.Frame("f", "walk", names)
        snapshot = core.Snapshot((core.Thread("t", (frame,)),), heap, statics)
        fields.clear()
        names.clear()
        statics.clear()
        heap.clear()
        head = snapshot.statics["Nodes.first"]
        self.assertTrue(snapshot.aliases(frame.locals["head"], head))
        contents = snapshot.resolve(head).contents
        self.assertEqual(contents, {"next": ref})
        for mapping in (
            contents,
            snapshot.objects,
            frame.locals,
            snapshot.statics,
        ):
            with self.assertRaises(TypeError):
                typing.cast(typing.Any, mapping)["other"] = ref
        with self.assertRaises(dataclasses.FrozenInstanceError):
            typing.cast(typing.Any, ref).object_id = "other"

    def test_dangling_edges(self) -> None:
        """Rejects dangling references even outside the visible local roots."""
        ref = core.Reference("missing")
        with self.assertRaisesRegex(ValueError, "missing"):
            core.Snapshot((), {}, {"Main.head": ref})
        for state in (
            core.ObjectState("Node", {"next": ref}),
            core.ObjectState("Node[]", (ref,)),
        ):
            with self.assertRaisesRegex(ValueError, "missing"):
                core.Snapshot((), {"root": state})

    def test_threads_and_steps(self) -> None:
        """Preserves thread order and rejects duplicate or moved calls."""
        a = core.Thread("a", (core.Frame("x", "run", {}),))
        b = core.Thread("b", (core.Frame("y", "run", {}),))
        start = core.Snapshot((a, b), {})
        end = core.Snapshot((b, a), {})
        trace = core.Trace("java", (start, end))
        self.assertEqual(trace.snapshot(2).threads, (b, a))
        for invalid in (-1, 0, 3):
            with self.assertRaises(IndexError):
                trace.snapshot(invalid)
        with self.assertRaisesRegex(ValueError, "thread"):
            core.Snapshot((a, a), {})
        moved = core.Thread("b", a.frames)
        with self.assertRaisesRegex(ValueError, "invocation"):
            core.Snapshot((a, moved), {})
        with self.assertRaisesRegex(ValueError, "invocation"):
            core.Trace("java", (start, core.Snapshot((moved,), {})))


if __name__ == "__main__":
    unittest.main()
