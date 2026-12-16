"""Exercises ordered Java collection observations and native negotiation."""

import dataclasses
import json
import unittest
from typing import Any

import codevis_core as core
import java_examples as examples
import trace_comparison
from codevis_core import java, native, python

_FEATURE = "java.collections"


def _recording(prefix: str = "") -> examples.Recording:
    """Builds two views of a set and a map whose iteration order changes.

    Args:
        prefix: Independent renaming for every heap ID.

    Returns:
        A recording with shared targets, a cycle and two equal strings.
    """
    first, second, shared, table, members = (prefix + key for key in "zavms")
    elements = (("ref", shared), ("ref", table))
    pairs = (
        (("ref", first), ("ref", shared)),
        (("ref", second), ("null", "Integer")),
        (("null", "String"), ("ref", table)),
    )
    roots = {"Main.ids": ("ref", members), "Main.first": ("ref", first)}
    steps = []
    for entries in (pairs, pairs[1:] + pairs[:1]):
        heap = examples.Heap(
            {
                first: ("string", "String", "equal"),
                second: ("string", "String", "equal"),
                shared: ("box", "Integer", 17),
                table: ("map", "IdentityHashMap", entries),
                members: ("set", "LinkedHashSet", elements),
            }
        )
        steps.append(examples.Step(heap, roots))
    return examples.Recording(tuple(steps))


def _adapt(recording: examples.Recording) -> core.Trace:
    """Adapts a test recording.

    Args:
        recording: Independent Java observations.

    Returns:
        The validated trace.
    """
    result = examples.TupleResult(recording, (), None, ("success", None))
    trace = java.adapt(result).trace
    assert trace is not None
    return trace


class JavaCollectionTest(unittest.TestCase):
    """Checks collection identity, order, validation and feature scope."""

    def test_round_trip(self) -> None:
        """Keeps key and value references distinct through reordering."""
        for producer in examples.PRODUCERS:
            source = producer(_recording(), (), None, ("success", None))
            trace = java.adapt(source).trace
            assert trace is not None
            encoded = native.dumps(trace)
            doc = json.loads(encoded)
            self.assertEqual(doc["required_features"], [_FEATURE])
            heap = doc["steps"][0]["objects"]
            self.assertEqual(heap["s"]["kind"], "set")
            self.assertEqual(heap["m"]["kind"], "map")
            self.assertEqual(
                heap["m"]["entries"][0],
                [{"kind": "ref", "id": "z"}, {"kind": "ref", "id": "v"}],
            )
            loaded = core.loads(encoded)
            self.assertEqual(loaded, trace)
            first, second = loaded.steps
            members = first.resolve(first.statics["Main.ids"]).contents
            assert isinstance(members, java.Set)
            shared, owner = members.elements
            before = first.resolve(owner).contents
            after = second.resolve(owner).contents
            assert isinstance(before, java.Map) and isinstance(after, java.Map)
            (k1, set_ref), (k2, missing), (null_key, cycle) = before.entries
            self.assertTrue(first.aliases(k1, first.statics["Main.first"]))
            self.assertFalse(first.aliases(k1, k2))
            self.assertEqual(first.resolve(k1), first.resolve(k2))
            self.assertTrue(first.aliases(set_ref, shared))
            self.assertEqual(missing, java.Null("Integer"))
            self.assertEqual(null_key, java.Null("String"))
            self.assertTrue(first.aliases(owner, cycle))
            self.assertEqual(
                after.entries, before.entries[1:] + before.entries[:1]
            )

    def test_comparison(self) -> None:
        """Renames collection references together and detects broken links."""
        trace = _adapt(_recording())
        renamed = _adapt(_recording("other-"))
        self.assertEqual(
            trace_comparison.observations(trace),
            trace_comparison.observations(renamed),
        )
        first, second = trace.steps
        table = first.objects["m"].contents
        assert isinstance(table, java.Map)
        key, mapped_ref = table.entries[0]
        for pair in (
            (core.Reference("a"), mapped_ref),
            (key, core.Reference("a")),
        ):
            changed = java.Map((pair, *table.entries[1:]))
            objects = dict(first.objects)
            objects["m"] = dataclasses.replace(objects["m"], contents=changed)
            step = dataclasses.replace(first, objects=objects)
            other = dataclasses.replace(trace, steps=(step, second))
            self.assertNotEqual(
                trace_comparison.observations(trace),
                trace_comparison.observations(other),
            )
        repeated = dataclasses.replace(trace, steps=(first, first))
        self.assertNotEqual(
            trace_comparison.observations(trace),
            trace_comparison.observations(repeated),
        )

    def test_feature_scope(self) -> None:
        """Gates empty collections while preserving raw fields and arrays."""
        raw = examples.Step(
            examples.Heap(
                {"a": ("array", "Set", ()), "m": ("fields", "Map", {})}
            ),
            {},
        )
        plain = _adapt(examples.Recording((raw,)))
        self.assertEqual(
            json.loads(native.dumps(plain))["required_features"], []
        )
        for kind in ("set", "map"):
            step = examples.Step(examples.Heap(x=(kind, "Custom", ())), {})
            trace = _adapt(examples.Recording((raw, step)))
            doc = json.loads(native.dumps(trace))
            self.assertEqual(doc["required_features"], [_FEATURE])
            self.assertEqual(native.loads(json.dumps(doc)), trace)
            for flags in ([], [_FEATURE, _FEATURE]):
                doc["required_features"] = flags
                with self.assertRaises(ValueError):
                    core.loads(json.dumps(doc))
            doc["required_features"] = [_FEATURE]
            doc["steps"].pop()
            with self.assertRaises(ValueError):
                native.loads(json.dumps(doc))
            with self.assertRaises(ValueError):
                dataclasses.replace(trace, language="python")

    def test_missing_target(self) -> None:
        """Requires local targets even when a previous step had the object."""
        trace = _adapt(_recording())
        for key in ("a", "v", "m"):
            with self.subTest(key=key):
                doc = json.loads(native.dumps(trace))
                del doc["steps"][1]["objects"][key]
                with self.assertRaisesRegex(ValueError, "Dangling reference"):
                    native.loads(json.dumps(doc))

    def test_each_reference_position(self) -> None:
        """Rejects dangling elements, keys and values independently."""
        missing = core.Reference("missing")
        other = core.Unavailable()
        for contents in (
            java.Set((missing,)),
            java.Map(((missing, other),)),
            java.Map(((other, missing),)),
        ):
            with self.subTest(contents=contents):
                state = core.ObjectState("Custom", contents)
                with self.assertRaisesRegex(ValueError, "Dangling reference"):
                    core.Snapshot((), {"root": state})

    def test_malformed_entries(self) -> None:
        """Rejects untagged keys, missing values and invalid pair shapes."""
        doc = json.loads(native.dumps(_adapt(_recording())))
        table = doc["steps"][0]["objects"]["m"]
        key, mapped_record = table["entries"][0]
        for entry in (
            [],
            [key],
            [key, mapped_record, mapped_record],
            ["z", mapped_record],
            [key, None],
            {"key": key, "value": mapped_record},
        ):
            table["entries"] = [entry]
            with self.assertRaises((ValueError, TypeError)):
                native.loads(json.dumps(doc))
        for raw in (
            ("map", "Map", ((("ref", "a"),),)),
            ("map", "Map", (("Reference[ref=7]", ("unavailable",)),)),
            ("set", "Set", (("declared", "int", True, ("unavailable",)),)),
        ):
            step = examples.Step(examples.Heap(x=raw), {})
            with self.assertRaises(ValueError):
                _adapt(examples.Recording((step,)))

    def test_partial_values(self) -> None:
        """Keeps all missing observations and distinguishes sets from arrays."""
        values = (
            core.Omitted("limit"),
            core.Unavailable(),
            core.Unavailable(),
            core.UncertainReference("h"),
        )
        contents = java.Set(values)
        step = core.Snapshot((), {"s": core.ObjectState("Custom", contents)})
        trace = core.Trace("java", (step,))
        self.assertEqual(native.loads(native.dumps(trace)), trace)
        array = core.Snapshot((), {"s": core.ObjectState("Custom", values)})
        self.assertNotEqual(
            trace_comparison.observations(trace),
            trace_comparison.observations(core.Trace("java", (array,))),
        )
        invalid: Any = [core.Unavailable()]
        with self.assertRaises(TypeError):
            java.Set(invalid)
        with self.assertRaises(TypeError):
            java.Map((invalid,))
        with self.assertRaises(TypeError):
            java.Set((python.NoneValue(),))
