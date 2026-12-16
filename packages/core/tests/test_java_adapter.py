"""Checks the Java adapter against independent producer and file examples."""

import dataclasses
import pathlib
import unittest
import weakref
from collections.abc import Mapping

import benchmark_java
import codevis_core as core
import java_examples as examples
import trace_comparison
from codevis_core import java, native


def _interrupted() -> examples.Recording:
    """Builds the observations in interrupted.json with different opaque IDs.

    Returns:
        An incomplete capture with a shared array and a later output suffix.
    """
    steps = []
    for index in range(3):
        objects = examples.Heap()
        local = {}
        if index:
            local["a"] = ("ref", "array")
            objects["array"] = ("array", "int[]", (("primitive", "int", 10),))
        if index == 2:
            local.update(
                b=("ref", "array"),
                c=("null", "java.lang.Object"),
                d=("unavailable",),
            )
            objects["array"] = ("omitted", "int[]", "capture_limit")
        call = ("call", "Main.main", local, "Main.java", 4 + index)
        steps.append(
            examples.Step(
                objects,
                {},
                (("thread", (call,)),),
                ("exact", index, "byte"),
                (int(index == 2), 0),
            )
        )
    return examples.Recording(
        tuple(steps),
        stdout=(("A", "B"), False),
        stderr=(("warning",), True),
        completeness="incomplete",
        stop_reason="deadline",
        provenance={"producer": "hand-authored-example", "version": "1"},
    )


class JavaAdapterTest(unittest.TestCase):
    """Exercises both producers through the same public adapter."""

    def test_interrupted_capture(self) -> None:
        """Compares every recorded fact with an independently authored file."""
        expected = native.loads(
            pathlib.Path(__file__).with_name("interrupted.json").read_bytes()
        )
        for producer in examples.PRODUCERS:
            with self.subTest(producer=producer):
                source = _interrupted()
                table = weakref.ref(source.steps[-1].objects)
                result = java.adapt(
                    producer(source, ("late",), "fallback", ("unknown", None))
                )
                del source
                self.assertIsNone(table())
                self.assertEqual(result.diagnostics, ("late",))
                self.assertEqual(result.label_quality, "fallback")
                self.assertEqual(result.guest_outcome, expected.guest_outcome)
                trace = result.trace
                assert trace is not None
                self.assertEqual(
                    trace_comparison.observations(trace),
                    trace_comparison.observations(expected),
                )
                self.assertTrue(trace_comparison.inspect_pair(trace, 3)[0])
                self.assertEqual(trace.output("stdout", 3), "A")
                self.assertEqual(trace.output("stdout"), "AB")
                reloaded = native.loads(native.dumps(trace))
                self.assertEqual(
                    trace_comparison.observations(reloaded),
                    trace_comparison.observations(expected),
                )

    def test_object_lifetimes(self) -> None:
        """Preserves a returning object, a reused handle and uncertainty."""
        steps = []
        for object_id in ("17.1", None, "17.1", "17.2"):
            objects = examples.Heap()
            binding_by_name: dict[str, tuple] = {
                "Demo.maybe": ("uncertain", "17")
            }
            if object_id is not None:
                objects[object_id] = ("box", "Integer", 4)
                reference = ("ref", object_id)
                binding_by_name["Demo.left"] = reference
                binding_by_name["Demo.right"] = reference
            steps.append(examples.Step(objects, binding_by_name))

        capture = examples.Recording(tuple(steps))
        for producer in examples.PRODUCERS:
            with self.subTest(producer=producer):
                result = producer(capture, (), None, ("success", None))
                trace = java.adapt(result).trace
                assert trace is not None
                for recording in (trace, native.loads(native.dumps(trace))):
                    first, gap, returned, replacement = recording.steps
                    self.assertEqual(gap.objects, {})
                    self.assertEqual(set(gap.statics), {"Demo.maybe"})
                    for step in recording.steps:
                        uncertain = step.statics["Demo.maybe"]
                        self.assertEqual(
                            uncertain, core.UncertainReference("17")
                        )
                        with self.assertRaises(core.UncertainIdentityError):
                            step.resolve(uncertain)
                    for step, expected_id in (
                        (first, "17.1"),
                        (returned, "17.1"),
                        (replacement, "17.2"),
                    ):
                        self.assertEqual(set(step.objects), {expected_id})
                        left = step.statics["Demo.left"]
                        self.assertEqual(left, core.Reference(expected_id))
                        self.assertTrue(
                            step.aliases(left, step.statics["Demo.right"])
                        )
                        self.assertEqual(
                            step.resolve(left).contents,
                            java.Primitive("int", 4),
                        )

    def test_changed_cursor_meaning(self) -> None:
        """Detects semantic drift even when the field and count survive."""
        exact = ("exact", 5, "byte")
        bounded = ("upper_bound", 5, "byte")
        for producer in examples.PRODUCERS:
            traces = []
            for cursor in (exact, bounded):
                step = examples.Step(examples.Heap(), {}, input=cursor)
                source = examples.Recording((step,), final_input=bounded)
                trace = java.adapt(
                    producer(source, (), None, ("success", None))
                ).trace
                assert trace is not None
                self.assertEqual(trace.final_input.kind, "upper_bound")
                self.assertEqual(trace.final_input.position, 5)
                self.assertEqual(trace.snapshot(1).input.kind, cursor[0])
                self.assertEqual(trace.snapshot(1).input.position, 5)
                traces.append(trace_comparison.observations(trace))
            self.assertNotEqual(*traces)

    def test_fields_statics_and_exception(self) -> None:
        """Preserves cycles, missing values, uncertain IDs and outcomes."""
        edge = ("ref", "box")
        fields = {
            "self": edge,
            "missing": ("omitted", "limit"),
            "unknown": ("uncertain", "token"),
            "other": ("ref", "other"),
        }
        objects = examples.Heap(
            box=("fields", "Box", fields), other=("unavailable", "Box")
        )
        step = examples.Step(objects, {"Main.box": edge})
        for producer in examples.PRODUCERS:
            result = java.adapt(
                producer(
                    examples.Recording((step,)),
                    (),
                    "full",
                    ("uncaught_exception", "Error"),
                )
            )
            trace = result.trace
            assert trace is not None
            self.assertEqual(trace.guest_outcome, result.guest_outcome)
            self.assertEqual(trace.guest_outcome.exception_type, "Error")
            snapshot = trace.snapshot(1)
            box = snapshot.statics["Main.box"]
            contents = snapshot.resolve(box).contents
            assert isinstance(contents, Mapping)
            self.assertTrue(snapshot.aliases(box, contents["self"]))
            self.assertEqual(contents["missing"], core.Omitted("limit"))
            self.assertEqual(
                contents["unknown"], core.UncertainReference("token")
            )
            self.assertEqual(
                snapshot.resolve(contents["other"]).contents, core.Unavailable()
            )

    def test_declarations_belong_to_bindings(self) -> None:
        """Keeps distinct declarations on aliases through native reload."""
        edge = ("ref", "items")
        bindings = {
            "view": ("declared", "Object", True, edge),
            "holder": ("ref", "box"),
            "array": ("declared", "int[]", False, edge),
        }
        fields = {"data": ("declared", "int[]", None, edge)}
        objects = examples.Heap(
            box=("fields", "Box", fields),
            items=("array", "int[]", (("primitive", "int", 7),)),
        )
        statics = {"Main.items": ("declared", "Object", False, edge)}
        call = ("0", "main", bindings, "Main.java", 4)
        step = examples.Step(objects, statics, (("thread", (call,)),))
        for producer in examples.PRODUCERS:
            result = producer(
                examples.Recording((step,)), (), None, ("success", None)
            )
            trace = java.adapt(result).trace
            assert trace is not None
            for saved in (trace, native.loads(native.dumps(trace))):
                snapshot = saved.snapshot(1)
                frame = snapshot.threads[0].frames[0]
                self.assertEqual(
                    tuple(frame.locals), ("view", "holder", "array")
                )
                self.assertEqual(
                    frame.declarations,
                    {
                        "view": java.Declaration("Object", True),
                        "array": java.Declaration("int[]", False),
                    },
                )
                self.assertEqual(
                    snapshot.declarations,
                    {"Main.items": java.Declaration("Object", False)},
                )
                box = snapshot.resolve(frame.locals["holder"])
                self.assertEqual(
                    box.declarations, {"data": java.Declaration("int[]")}
                )
                assert isinstance(box.contents, Mapping)
                for alias in (
                    frame.locals["array"],
                    box.contents["data"],
                    snapshot.statics["Main.items"],
                ):
                    self.assertTrue(
                        snapshot.aliases(frame.locals["view"], alias)
                    )

    def test_invalid_declarations(self) -> None:
        """Rejects malformed, contradictory and misplaced declarations."""
        counter = ("primitive", "int", 7)
        for binding, message in (
            (("declared", " ", None, counter), "declared Java type"),
            (("declared", "int", 1, counter), "boolean final flag"),
            (("declared", "long", False, counter), "Declared type disagrees"),
            (
                ("declared", "Box", None, ("null", "Other")),
                "Declared type disagrees",
            ),
            (("declared", "int", None), "Invalid Java slot"),
        ):
            step = examples.Step(examples.Heap(), {"Main.x": binding})
            result = examples.RecordResult(
                examples.Recording((step,)), (), None, ("success", None)
            )
            with (
                self.subTest(binding=binding),
                self.assertRaisesRegex(ValueError, message),
            ):
                java.adapt(result)
        element = ("declared", "int", True, counter)
        heap = examples.Heap(items=("array", "int[]", (element,)))
        source = examples.Recording((examples.Step(heap, {}),))
        with self.assertRaisesRegex(ValueError, "Invalid Java slot"):
            java.adapt(
                examples.TupleResult(source, (), None, ("success", None))
            )

    def test_invocation_ids(self) -> None:
        """Distinguishes initialization, main and repeated helper calls."""
        init = ("0", "<clinit>", {}, "Main.java", 2)
        helper = ("1", "begin", {}, "Main.java", 3)
        main = ("2", "main", {}, "Main.java", 5)
        first = ("3", "again", {}, "Main.java", 8)
        second = ("4", "again", {}, "Main.java", 8)
        stacks = (
            (init,),
            (init, helper),
            (init,),
            (main,),
            (main, first),
            (main,),
            (main, second),
        )
        steps = tuple(
            examples.Step(examples.Heap(), {}, (("thread", stack),))
            for stack in stacks
        )
        for producer in examples.PRODUCERS:
            result = producer(
                examples.Recording(steps), (), None, ("success", None)
            )
            trace = java.adapt(result).trace
            assert trace is not None
            saved = native.loads(native.dumps(trace))
            for step, stack in zip(saved.steps, stacks, strict=True):
                self.assertEqual(
                    [(f.id, f.method) for f in step.threads[0].frames],
                    [(call[0], call[1]) for call in stack],
                )
            reused = ("0", *main[1:])
            collision = examples.Step(
                examples.Heap(), {}, (("thread", (reused,)),)
            )
            broken = examples.Recording((steps[0], collision))
            with self.assertRaisesRegex(ValueError, "Reused invocation ID"):
                java.adapt(producer(broken, (), None, ("success", None)))

    def test_string_identity(self) -> None:
        """Preserves String identities and unpaired UTF-16 units."""
        text = "A\0\U0001f680\ud800"
        record = ("string", "java.lang.String", text)
        heap = examples.Heap(a=record, b=record)
        fields = {
            "C.first": ("ref", "a"),
            "C.alias": ("ref", "a"),
            "C.other": ("ref", "b"),
        }
        source = examples.Recording((examples.Step(heap, fields),))
        for producer in examples.PRODUCERS:
            trace = java.adapt(
                producer(source, (), None, ("success", None))
            ).trace
            assert trace is not None
            for saved in (trace, native.loads(native.dumps(trace))):
                step = saved.snapshot(1)
                first, alias, other = step.statics.values()
                self.assertTrue(step.aliases(first, alias))
                self.assertFalse(step.aliases(first, other))
                for ref in (first, other):
                    resolved_object = step.resolve(ref)
                    self.assertEqual(
                        resolved_object.type_name, "java.lang.String"
                    )
                    self.assertEqual(
                        resolved_object.contents, java.String(text)
                    )

    def test_boxed_primitives(self) -> None:
        """Preserves wrapper identities and exact payloads through reload."""
        cases = (
            ("Boolean", "boolean", False),
            ("Byte", "byte", -128),
            ("Short", "short", 32767),
            ("java.lang.Integer", "int", 42),
            ("Long", "long", 2**63 - 1),
            ("Character", "char", "\udfff"),
            ("Float", "float", "80000000"),
            ("Double", "double", "7ff8000000000042"),
        )
        heap = examples.Heap(
            {
                key: ("box", wrapper, primitive)
                for wrapper, key, primitive in cases
            }
        )
        fields: dict[str, java.Slot] = {
            f"C.{key}Value": ("ref", key) for key in heap
        }
        fields["C.amount"] = ("primitive", "int", 42)
        source = examples.Recording((examples.Step(heap, fields),))
        for producer in examples.PRODUCERS:
            trace = java.adapt(
                producer(source, (), None, ("success", None))
            ).trace
            assert trace is not None
            for saved in (trace, native.loads(native.dumps(trace))):
                step = saved.snapshot(1)
                self.assertEqual(
                    step.statics["C.amount"], java.Primitive("int", 42)
                )
                for wrapper, key, primitive in cases:
                    ref = step.statics[f"C.{key}Value"]
                    self.assertEqual(ref, core.Reference(key))
                    boxed_object = step.resolve(ref)
                    self.assertEqual(boxed_object.type_name, wrapper)
                    self.assertEqual(
                        boxed_object.contents, java.Primitive(key, primitive)
                    )

    def test_invalid_scalar_objects(self) -> None:
        """Rejects incompatible types and lossy scalar payloads."""
        for record, error in (
            (("string", "String", 1), TypeError),
            (("string", "Other", "x"), ValueError),
            (("box", "Number", 1), ValueError),
            (("box", None, 1), ValueError),
            (("box", "Integer", True), ValueError),
            (("box", "Boolean", 1), ValueError),
            (("box", "Byte", 128), ValueError),
            (("box", "Float", "1.0"), ValueError),
        ):
            step = examples.Step(examples.Heap(a=record), {})
            source = examples.Recording((step,))
            with self.subTest(record=record), self.assertRaises(error):
                java.adapt(
                    examples.RecordResult(source, (), None, ("success", None))
                )

    def test_shared_state_then_mutation(self) -> None:
        """Keeps old snapshots stable even if producer storage changes."""
        fields = {"x": ("primitive", "int", 1)}
        first = examples.Step(examples.Heap(a=("fields", "Box", fields)), {})
        changed = examples.Step(
            examples.Heap(a=("fields", "Box", {"x": ("primitive", "int", 2)})),
            {},
        )
        recording = examples.Recording((first, first, changed))
        result = examples.RecordResult(recording, (), None, ("success", None))
        trace = java.adapt(result).trace
        assert trace is not None
        fields.clear()
        for step, expected in zip(trace.steps, (1, 1, 2), strict=True):
            self.assertEqual(
                step.objects["a"].contents,
                {"x": java.Primitive("int", expected)},
            )

    def test_truncated_records(self) -> None:
        """Requires explicit unknown observations even for an empty capture."""
        recording = examples.Recording(())
        for field in ("stdout", "stderr", "final_input"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                broken = dataclasses.replace(recording, **{field: ()})
                java.adapt(
                    examples.TupleResult(broken, (), None, ("unknown", None))
                )

    def test_invalid_relationships(self) -> None:
        """Rejects absent targets and captures without a guest."""
        source = _interrupted()
        for producer in examples.PRODUCERS:
            with self.assertRaisesRegex(ValueError, "guest outcome"):
                java.adapt(producer(source, (), None, None))
            broken = dataclasses.replace(
                source,
                steps=(source.steps[-1]._replace(objects=examples.Heap()),),
            )
            with self.assertRaisesRegex(ValueError, "Dangling reference"):
                java.adapt(producer(broken, (), None, ("unknown", None)))

    def test_compilation_failure(self) -> None:
        """Retains compilation diagnostics without inventing an execution."""
        messages = ("Main.java:3: cannot find symbol",)
        for producer in examples.PRODUCERS:
            result = java.adapt(producer(None, messages, None, None))
            self.assertEqual(result.diagnostics, messages)
            self.assertIsNone(result.trace)
            self.assertIsNone(result.guest_outcome)
            self.assertIsNone(result.label_quality)


class AdaptationBudgetTest(unittest.TestCase):
    """Checks the paired decision rules without measuring on CI runners."""

    def test_separate_outliers(self) -> None:
        """Allows one outlier per metric, including different pairs."""
        pairs = [(1.25, 1.50)] * 8 + [(1.26, 1.50), (1.25, 1.51)]
        self.assertEqual(benchmark_java.score(pairs), "pass")

    def test_insufficient_evidence(self) -> None:
        """Blocks missing pairs and mixed results below nine successes."""
        pairs = [(1.0, 1.0)] * 8
        self.assertEqual(benchmark_java.score(pairs), "inconclusive")
        self.assertEqual(
            benchmark_java.score(pairs + [(1.4, 1.0)] * 2), "inconclusive"
        )

    def test_failed_median(self) -> None:
        """A failed median takes precedence over an inconclusive metric."""
        pairs = [(1.4, 1.0)] * 2 + [(1.0, 1.6)] * 8
        self.assertEqual(benchmark_java.score(pairs), "fail")
