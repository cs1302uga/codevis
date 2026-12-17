"""Check version 1 Java envelopes independently of renderer and core."""

import copy
import json
import pathlib
import tempfile
import types
import unittest
from typing import Any
from unittest import mock

import codevis_tracer_java as java
from codevis_tracer_java import _export

_SOURCE = """public class Run {
    public static void main(String[] args) {
        System.out.print("before");
        System.err.print("after");
    }
}
"""
_FORMATS = ("modern", "pytutor")
_LATER = """public class Later {
    static Thread entry;
    public static void main(String[] args) {
        if (entry != null) {
            System.out.print("worker");
            return;
        }
        entry = Thread.currentThread();
        new Thread(() -> {
            try {
                entry.join();
            } catch (InterruptedException e) {
                throw new AssertionError(e);
            }
            Thread.currentThread().setName("second");
            main(new String[0]);
        }, "main").start();
        System.out.print("entry");
    }
}
"""
_VISITS = """public class Visits {
    static Object last;
    static int bump(int[] pair) {
        return ++pair[0];
    }
    public static void main(String[] args) {
        int[] pair = {2};
        Object alias = pair;
        last = pair;
        System.out.print(bump(pair) + bump(pair));
        System.err.print("end");
    }
}
"""


def _recording() -> Any:
    """Builds a structural result with output cut inside a UTF-8 sequence.

    Returns:
        An independently supplied job with no committed snapshots.
    """
    context = types.SimpleNamespace(
        selection="latest",
        code=_SOURCE,
        sources={"Run.java": _SOURCE},
        entry_file="Run.java",
        stdin="😀\n",
        args=("", "hello"),
        uncaptured_output=None,
        class_path_error=None,
        limits={
            "timeout_ms": None,
            "max_snapshots": 2,
            "max_output_bytes": 3,
            "max_heap_objects": 4,
            "max_elements": 5,
            "max_trace_bytes": 6,
            "max_source_bytes": 700,
            "max_source_files": 8,
            "max_snapshot_bytes": 9,
            "max_frames": 10,
            "max_threads": 11,
        },
        counters={
            "snapshotsCaptured": 0,
            "snapshotsRetained": 0,
            "retainedBytes": 0,
            "droppedSnapshots": 0,
            "elapsedMillis": 27,
            "stdoutBytes": 3,
            "stderrBytes": 0,
        },
    )
    capture = types.SimpleNamespace(
        steps=(),
        stdout=(("ok", "�"), True),
        stderr=((), False),
        completeness="incomplete",
        stop_reason="limit",
        multithread=False,
    )
    return types.SimpleNamespace(
        context=context,
        capture=capture,
        status="stopped",
        phase="trace",
        reason="output_limit",
        diagnostics=("first", "second"),
        label_quality=None,
        guest_outcome=("unknown", None),
    )


class Envelope(unittest.TestCase):
    """Checks structural inputs without loading Java or running a guest."""

    def test_result_document(self) -> None:
        """Preserves facts that the display formats omit or cannot encode."""
        result = _recording()
        result.status = result.reason = "cancelled"
        result.guest_exit_code = None
        result.label_quality = "unsupported"
        result.context.counters.update(
            snapshotsCaptured=2, snapshotsRetained=1, retainedBytes=256
        )
        capture = result.capture
        capture.stop_reason = "cancelled"
        capture.final_input = ("upper_bound", 5, "byte")
        capture.provenance = {"language": "java"}
        capture.multithread = True
        capture.steps = (
            java.Step(
                threads=(("42", ()),),
                statics={},
                objects={
                    "42": ("unavailable", "Thread"),
                    "7": ("map", "Map", ((("ref", "42"), ("ref", "7")),)),
                    "8": ("string", "String", "\ud800"),
                },
                input=("unknown", None, None),
                visible_chunks=(1, 0),
                cause=("thread_start",),
                triggering_thread_id="42",
                thread_details={"42": ("worker", "RUNNABLE")},
            ),
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            encoded = java.dumps(result)
            self.assertIsInstance(encoded, bytes)
            self.assertEqual(encoded, java.dumps(result, format="result"))
            with self.assertRaisesRegex(
                java.ExportError, "pytutor.*multithread"
            ):
                java.dumps(result, format="pytutor")
            with self.assertRaisesRegex(java.ExportError, "format"):
                java.dumps(result, format="other")
        self.assertEqual(result, original)
        document = json.loads(encoded)
        self.assertEqual(document["format"], "codevis.java.result")
        self.assertEqual(document["schemaVersion"], 1)
        self.assertEqual(document["status"], "cancelled")
        self.assertEqual(document["label_quality"], "unsupported")
        self.assertIsNone(document["guest_exit_code"])
        self.assertEqual(document["guest_outcome"], ["unknown", None])
        self.assertEqual(document["diagnostics"], ["first", "second"])
        self.assertEqual(
            document["context"]["counters"], result.context.counters
        )
        self.assertEqual(document["context"]["limits"], result.context.limits)
        saved = document["capture"]
        self.assertEqual(saved["stdout"], [["ok", "�"], True])
        self.assertEqual(saved["final_input"], ["upper_bound", 5, "byte"])
        self.assertEqual(saved["provenance"], capture.provenance)
        (step,) = saved["steps"]
        self.assertEqual(step["step"], 1)
        self.assertEqual(step["input"], ["unknown", None, None])
        self.assertEqual(step["visible_chunks"], [1, 0])
        self.assertEqual(step["cause"], ["thread_start"])
        self.assertEqual(step["triggering_thread_id"], "42")
        self.assertEqual(step["thread_details"]["42"], ["worker", "RUNNABLE"])
        self.assertEqual(step["objects"]["42"], ["unavailable", "Thread"])
        self.assertEqual(step["objects"]["8"][2], "\ud800")
        self.assertEqual(
            step["objects"]["7"][2], [[["ref", "42"], ["ref", "7"]]]
        )
        del result.capture.final_input
        with self.assertRaisesRegex(java.ExportError, "final_input"):
            java.dumps(result)

    def test_repeated_steps(self) -> None:
        """Retains equal hits, sparse invocation IDs and exact input units."""
        result = _recording()
        capture = result.capture
        calls = (
            ("0", "main", {}, "Run.java", 3),
            ("7", "show", {}, "Other.java", 5),
        )
        step = types.SimpleNamespace(
            threads=(("9", calls),),
            statics={},
            objects={},
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("unknown",),
        )
        returning = copy.copy(step)
        returning.cause = ("method_exit", "7", False)
        capture.steps = (step, step, returning)
        result.context.limits["max_snapshots"] = 3
        result.context.counters.update(
            snapshotsCaptured=3, snapshotsRetained=3, retainedBytes=600
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            for format_name in (*_FORMATS, *_FORMATS[::-1]):
                document = json.loads(
                    _export.envelope(result, format_name=format_name)
                )
                self.assertEqual(result, original)
                self.assertEqual(document["stdout"], "ok�")
                is_modern = format_name == "modern"
                rows = document["trace"]["steps" if is_modern else "trace"]
                self.assertEqual(len(rows), 3)
                for position, row in enumerate(rows, 1):
                    self.assertEqual(row["event"], "step_line")
                    self.assertEqual(
                        (row["file"], row["line"]), ("Other.java", 5)
                    )
                    self.assertEqual(row["stdout"], "ok")
                    self.assertEqual(row["stdinConsumed"], "😀")
                    self.assertEqual(row["stdinOffset"], 2)
                    if is_modern:
                        self.assertEqual(row["step"], position)
                        self.assertEqual(
                            [f["callId"] for f in row["callStack"]], [0, 7]
                        )
                        self.assertEqual(
                            row["cause"],
                            {"kind": "unknown"}
                            if position < 3
                            else {
                                "kind": "method_exit",
                                "callId": 7,
                                "isEntry": False,
                            },
                        )
                    else:
                        self.assertNotIn("cause", row)
                        outer, inner = row["stack_to_render"]
                        self.assertEqual(outer["frame_id"], 0)
                        self.assertEqual(inner["unique_hash"], "7")
                        self.assertEqual(inner["func_name"], "show:5")
        for name, invalid in (
            ("visible_chunks", (3, 0)),
            ("visible_chunks", (-1, 0)),
            ("cause", ("method_exit", "0", False)),
            ("cause", ("method_exit", "7", 0)),
            ("input", ("exact", 4, "utf16")),
            ("input", ("upper_bound", 1, "byte")),
            ("input", ("unknown", None, None)),
        ):
            saved = getattr(step, name)
            setattr(step, name, invalid)
            for format_name in _FORMATS:
                with self.assertRaisesRegex(ValueError, name):
                    _export.envelope(result, format_name=format_name)
            setattr(step, name, saved)
        for format_name in _FORMATS:
            capture.steps = (step, returning, step)
            with self.assertRaisesRegex(ValueError, "returned invocation"):
                _export.envelope(result, format_name=format_name)
            capture.steps = (step, step, returning)
            returning.visible_chunks = (0, 0)
            with self.assertRaisesRegex(ValueError, "visible_chunks"):
                _export.envelope(result, format_name=format_name)
            returning.visible_chunks = (1, 0)

    def test_cyclic_fields(self) -> None:
        """Keeps shared strings, typed nulls and a receiver's self-link."""
        result = _recording()
        result.context.counters.update(
            snapshotsCaptured=1, snapshotsRetained=1, retainedBytes=640
        )
        fields = {
            "next": ("declared", "Run", False, ("ref", "self")),
            "name": ("declared", "java.lang.String", True, ("ref", "7")),
        }
        bindings = {
            "this": ("ref", "self"),
            "alias": ("declared", "Object", False, ("ref", "7")),
            "missing": ("declared", "Run", None, ("null", "Run")),
        }
        objects = {
            "self": ("fields", "Run", fields),
            "7": ("string", "java.lang.String", "shared"),
        }
        calls = (("7", "show", bindings, "Run.java", 4),)
        result.capture.steps = (
            types.SimpleNamespace(
                threads=(("1", calls),),
                statics={},
                objects=objects,
                visible_chunks=(0, 0),
                input=("upper_bound", 0, "byte"),
                cause=("exception",),
            ),
        )
        original = copy.deepcopy(result)
        modern = json.loads(_export.envelope(result, format_name="modern"))
        tutor = json.loads(_export.envelope(result, format_name="pytutor"))
        self.assertEqual(result, original)
        (row,) = modern["trace"]["steps"]
        (frame,) = row["callStack"]
        self.assertEqual(row["cause"], {"kind": "exception"})
        self.assertEqual(frame["callId"], 7)
        owner = frame["this"]["ref"]
        self.assertNotEqual(owner, 7)
        alias, missing = frame["locals"]
        self.assertEqual(alias["value"], {"ref": 7})
        self.assertEqual(alias["type"], "Object")
        self.assertIsNone(missing["value"])
        self.assertIsNone(missing["final"])
        link, name = row["heap"][str(owner)]["fields"]
        self.assertEqual(link["value"], frame["this"])
        self.assertEqual(name["value"], alias["value"])
        self.assertEqual(row["heap"]["7"]["type"], "java.lang.String")
        self.assertEqual(row["heap"]["7"]["value"], "shared")
        (row,) = tutor["trace"]["trace"]
        (frame,) = row["stack_to_render"]
        self.assertEqual(frame["encoded_locals"]["this"], ["REF", owner])
        self.assertIs(frame["locals_attrs"]["this"]["final"], True)
        self.assertEqual(frame["encoded_locals"]["alias"], ["REF", 7])
        self.assertIsNone(frame["encoded_locals"]["missing"])
        self.assertEqual(
            row["heap"][str(owner)],
            ["INSTANCE", "Run", ["next", ["REF", owner]], ["name", ["REF", 7]]],
        )
        self.assertEqual(
            row["heap_attrs"][str(owner)]["type"], ["Run", "java.lang.String"]
        )
        self.assertEqual(row["heap_attrs"]["7"], {"type": "java.lang.String"})
        self.assertEqual(
            row["heap"]["7"],
            ["INSTANCE", "String", ["___NO_LABEL!___", "shared"]],
        )
        for format_name in _FORMATS:
            for invalid in (
                ("primitive", "int", 1),
                ("null", "Run"),
                ("ref", "lost"),
            ):
                bindings["this"] = invalid
                with self.assertRaisesRegex(ValueError, "receiver"):
                    _export.envelope(result, format_name=format_name)
            bindings["this"] = ("ref", "self")
            result.capture.multithread = True
            with self.assertRaisesRegex(ValueError, "multithread"):
                _export.envelope(result, format_name=format_name)
            result.capture.multithread = False
            for label in ("String", "Object", "java.lang.Object"):
                objects["7"] = ("unavailable", label)
                with self.assertRaisesRegex(ValueError, "heap record"):
                    _export.envelope(result, format_name=format_name)
            objects["7"] = ("string", "java.lang.String", "shared")
        dangling = copy.copy(result.capture.steps[0])
        dangling.objects = {"self": objects["self"]}
        result.capture.steps += (dangling,)
        result.context.counters.update(snapshotsCaptured=2, snapshotsRetained=2)
        for format_name in _FORMATS:
            with self.assertRaisesRegex(ValueError, "reference"):
                _export.envelope(result, format_name=format_name)

    def test_primitive_bits(self) -> None:
        """Reads primitive bits from captured slots without converting text."""
        cases = (
            ("boolean", False, "logical", "0"),
            ("byte", -2, "twos-complement", "11111110"),
            ("short", 3, "twos-complement", "0" * 14 + "11"),
            ("int", -4, "twos-complement", "1" * 30 + "00"),
            ("long", 2**63 - 1, "twos-complement", "0" + "1" * 63),
            ("char", "\ud800", "utf16-code-unit", "11011" + "0" * 11),
            ("float", "80000000", "ieee754-binary32", "1" + "0" * 31),
            (
                "double",
                "7ff8000000000001",
                "ieee754-binary64",
                "0" + "1" * 12 + "0" * 50 + "1",
            ),
        )
        locals_by_name = {
            label: ("declared", label, False, ("primitive", label, payload))
            for label, payload, _, _ in cases
        }
        expected_by_name = {
            label: {"type": label, "encoding": encoding, "bits": digits}
            for label, _, encoding, digits in cases
        }
        result = _recording()
        call = ("0", "main", locals_by_name, "Run.java", 3)
        step = types.SimpleNamespace(
            threads=(("1", (call,)),),
            statics={},
            objects={},
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("line_step",),
        )
        result.capture.steps = (step,)
        result.context.counters.update(
            snapshotsCaptured=1, snapshotsRetained=1, retainedBytes=500
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            for format_name in ("modern", "pytutor"):
                default = _export.envelope(result, format_name=format_name)
                self.assertNotIn(b'"binary"', default)
                encoded = _export.envelope(
                    result,
                    format_name=format_name,
                    should_include_primitive_bits=True,
                )
                document = json.loads(encoded)
                if format_name == "modern":
                    (row,) = document["trace"]["steps"]
                    bindings = row["callStack"][0]["locals"]
                    by_name = {binding["name"]: binding for binding in bindings}
                else:
                    (row,) = document["trace"]["trace"]
                    by_name = row["stack_to_render"][0]["locals_attrs"]
                self.assertEqual(
                    {
                        name: record.pop("binary")
                        for name, record in by_name.items()
                    },
                    expected_by_name,
                )
                self.assertEqual(document, json.loads(default))
            self.assertEqual(result, original)
            invalid_flag: Any = 1
            with self.assertRaisesRegex(
                ValueError, "should_include_primitive_bits"
            ):
                _export.envelope(
                    result,
                    format_name="modern",
                    should_include_primitive_bits=invalid_flag,
                )
            locals_by_name["byte"] = (
                "declared",
                "byte",
                False,
                ("primitive", "byte", 128),
            )
            with self.assertRaisesRegex(ValueError, "integer out of range"):
                _export.envelope(
                    result,
                    format_name="modern",
                    should_include_primitive_bits=True,
                )

    def test_inline_strings(self) -> None:
        """Resolves inline text only from the current snapshot."""
        result = _recording()
        step = types.SimpleNamespace(
            threads=(("1", (("0", "main", {}, "Run.java", 3),)),),
            statics={"Run.s": ("declared", "Object", True, ("ref", "text"))},
            objects={"text": ("string", "String", "😀")},
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("line_step",),
        )
        result.capture.steps = (step,)
        result.context.counters.update(
            snapshotsCaptured=1, snapshotsRetained=1, retainedBytes=500
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            default = _export.envelope(result, format_name="pytutor")
            encoded = _export.envelope(
                result, format_name="pytutor", should_inline_strings=True
            )
            (row,) = json.loads(encoded)["trace"]["trace"]
            self.assertEqual(row["globals"], {"Run.s": "😀"})
            self.assertEqual(row["globals_attrs"]["Run.s"]["type"], "Object")
            self.assertEqual(row["heap"], {})
            (stored,) = json.loads(default)["trace"]["trace"]
            self.assertEqual(row["heap_attrs"], stored["heap_attrs"])
            self.assertEqual(
                default, _export.envelope(result, format_name="pytutor")
            )
            self.assertEqual(result, original)
            invalid_flag: Any = 1
            with self.assertRaisesRegex(ValueError, "should_inline_strings"):
                _export.envelope(
                    result,
                    format_name="pytutor",
                    should_inline_strings=invalid_flag,
                )

            missing = copy.copy(step)
            missing.objects = {}
            result.capture.steps += (missing,)
            result.context.counters.update(
                snapshotsCaptured=2, snapshotsRetained=2
            )
            with self.assertRaisesRegex(ValueError, "reference"):
                _export.envelope(
                    result, format_name="pytutor", should_inline_strings=True
                )

    def test_reader_evidence(self) -> None:
        """Reports only known input prefixes with an opaque reader."""
        result = _recording()
        step = types.SimpleNamespace(
            threads=(("1", (("0", "main", {}, "Run.java", 3),)),),
            statics={"Run.in": ("declared", "Reader", True, ("ref", "7"))},
            objects={"7": ("unavailable", "BufferedReader")},
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("line_step",),
        )
        result.capture.steps = (step,)
        result.context.counters.update(
            snapshotsCaptured=1, snapshotsRetained=1, retainedBytes=500
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            for format_name in _FORMATS:
                encoded = _export.envelope(result, format_name=format_name)
                self.assertEqual(result, original)
                trace = json.loads(encoded)["trace"]
                if format_name == "modern":
                    (row,) = trace["steps"]
                    self.assertEqual(row["statics"][0]["value"], {"ref": 7})
                    self.assertEqual(row["heap"]["7"]["fields"], [])
                else:
                    (row,) = trace["trace"]
                    self.assertEqual(row["globals"]["Run.in"], ["REF", 7])
                    self.assertEqual(
                        row["heap"]["7"], ["INSTANCE", "BufferedReader"]
                    )
                self.assertEqual(row["stdinConsumed"], "😀")
                self.assertEqual(row["stdinOffset"], 2)
            for label in ("other.BufferedReader", "java.lang.Thread"):
                step.objects["7"] = ("unavailable", label)
                for format_name in _FORMATS:
                    with self.assertRaisesRegex(ValueError, "heap record"):
                        _export.envelope(result, format_name=format_name)
            step.objects["7"] = ("unavailable", "BufferedReader")
            for cursor in (("upper_bound", 5, "byte"), ("unknown", None, None)):
                step.input = cursor
                for format_name in _FORMATS:
                    with self.assertRaisesRegex(ValueError, "UTF-16"):
                        _export.envelope(result, format_name=format_name)

    def test_lambda_fields(self) -> None:
        """Distinguishes unreported, empty and observed lambda fields."""
        result = _recording()
        method = "int getAsInt() {\n    return n;\n}"
        objects = {"7": ("lambda", "lambda", method, None)}
        step = types.SimpleNamespace(
            threads=(("1", (("0", "main", {}, "Run.java", 3),)),),
            statics={"Run.fn": ("declared", "Object", True, ("ref", "7"))},
            objects=objects,
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("line_step",),
        )
        result.capture.steps = (step,)
        result.context.counters.update(
            snapshotsCaptured=1, snapshotsRetained=1, retainedBytes=500
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            for format_name in (*_FORMATS, *_FORMATS[::-1]):
                encoded = _export.envelope(result, format_name=format_name)
                self.assertEqual(result, original)
                trace = json.loads(encoded)["trace"]
                if format_name == "modern":
                    self.assertEqual(
                        trace["steps"][0]["heap"]["7"],
                        {
                            "id": 7,
                            "kind": "lambda",
                            "type": "lambda",
                            "sam": method,
                            "fields": None,
                            "value": None,
                            "elements": None,
                        },
                    )
                else:
                    row = trace["trace"][0]
                    self.assertEqual(row["heap"]["7"], ["JAVA_LAMBDA", method])
                    self.assertEqual(row["heap_attrs"]["7"], {"type": "lambda"})

            binding = ("declared", "Object", True, ("ref", "7"))
            field = {
                "name": "self",
                "type": "Object",
                "final": True,
                "value": {"ref": 7},
            }
            for bindings, expected in (({}, []), ({"self": binding}, [field])):
                objects["7"] = ("lambda", "lambda", method, bindings)
                encoded = _export.envelope(result, format_name="modern")
                record = json.loads(encoded)["trace"]["steps"][0]["heap"]["7"]
                self.assertEqual(record["fields"], expected)
                self.assertEqual(record["sam"], method)
                with self.assertRaises(ValueError):
                    _export.envelope(result, format_name="pytutor")

            missing = ("declared", "Object", False, ("ref", "missing"))
            for invalid in (
                ("lambda", "", method, None),
                ("lambda", "lambda", " \t", None),
                ("lambda", "lambda", None, None),
                ("lambda", "lambda", method),
                ("lambda", "lambda", method, ()),
                ("lambda", "lambda", method, {"other": missing}),
                ("unavailable", "lambda"),
            ):
                objects["7"] = invalid
                for format_name in _FORMATS:
                    with self.assertRaises(ValueError):
                        _export.envelope(result, format_name=format_name)

    def test_collection_references(self) -> None:
        """Keeps cycles and key identity without interpreting display text."""
        result = _recording()
        objects = {
            "9": ("set", "LinkedHashSet", (("ref", "key"), ("ref", "map"))),
            "map": (
                "map",
                "LinkedHashMap",
                (
                    (("ref", "key"), ("ref", "map")),
                    (("null", "Object"), ("ref", "9")),
                ),
            ),
            "key": ("string", "String", "Reference[ref=9]"),
        }
        step = types.SimpleNamespace(
            threads=(("1", (("0", "main", {}, "Run.java", 3),)),),
            statics={"Run.root": ("declared", "Object", False, ("ref", "9"))},
            objects=objects,
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("line_step",),
        )
        result.capture.steps = (step,)
        result.context.counters.update(
            snapshotsCaptured=1, snapshotsRetained=1, retainedBytes=500
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            for format_name in (*_FORMATS, *_FORMATS[::-1]):
                encoded = _export.envelope(result, format_name=format_name)
                self.assertEqual(original, result)
                trace = json.loads(encoded)["trace"]
                if format_name == "modern":
                    heap = trace["steps"][0]["heap"]
                    self.assertEqual(
                        heap["9"]["elements"], [{"ref": 11}, {"ref": 10}]
                    )
                    self.assertEqual(heap["11"]["value"], "Reference[ref=9]")
                    self.assertEqual(
                        heap["10"]["fields"],
                        [
                            {
                                "name": "Reference[ref=11]",
                                "type": "entry",
                                "value": {"ref": 10},
                                "final": False,
                            },
                            {
                                "name": "null",
                                "type": "entry",
                                "value": {"ref": 9},
                                "final": False,
                            },
                        ],
                    )
                else:
                    heap = trace["trace"][0]["heap"]
                    self.assertEqual(
                        heap["9"], ["SET", ["REF", 11], ["REF", 10]]
                    )
                    self.assertEqual(
                        heap["10"],
                        [
                            "DICT",
                            [["REF", 11], ["REF", 10]],
                            [None, ["REF", 9]],
                        ],
                    )
        # A mutable key can occupy two buckets after its hash changes.
        objects["map"] = (
            "map",
            "LinkedHashMap",
            (
                (("ref", "9"), ("ref", "key")),
                (("ref", "9"), ("null", "Object")),
            ),
        )
        modern = json.loads(_export.envelope(result, format_name="modern"))
        fields = modern["trace"]["steps"][0]["heap"]["10"]["fields"]
        self.assertEqual(
            [field["name"] for field in fields], ["Reference[ref=9]"] * 2
        )
        self.assertEqual(
            [field["value"] for field in fields], [{"ref": 11}, None]
        )
        tutor = json.loads(_export.envelope(result, format_name="pytutor"))
        self.assertEqual(
            tutor["trace"]["trace"][0]["heap"]["10"],
            ["DICT", [["REF", 9], ["REF", 11]], [["REF", 9], None]],
        )
        earlier = copy.deepcopy(step)
        earlier.objects["absent"] = ("string", "String", "gone")
        result.capture.steps = (earlier, step)
        result.context.counters.update(snapshotsCaptured=2, snapshotsRetained=2)
        missing = ("ref", "absent")
        null = ("null", "Object")
        for record in (
            ("set", "LinkedHashSet", (missing,)),
            ("map", "LinkedHashMap", ((missing, null),)),
            ("map", "LinkedHashMap", ((null, missing),)),
            ("map", "LinkedHashMap", ((null,),)),
            ("map", "LinkedHashMap", ((("primitive", "int", 1), null),)),
        ):
            objects["map"] = record
            for format_name in _FORMATS:
                with self.assertRaises(ValueError):
                    _export.envelope(result, format_name=format_name)

    def test_boxed_values(self) -> None:
        """Encodes independent wrapper records without merging equal objects."""
        cases = (
            ("Boolean", "boolean", True, True, True),
            ("Byte", "byte", -128, -128, -128),
            ("Character", "char", "界", "界", ["CHAR-LITERAL", "界"]),
            ("Short", "short", -32768, -32768, -32768),
            ("Integer", "int", 42, 42, 42),
            ("Integer", "int", 42, 42, 42),
            ("Long", "long", 2**63 - 1, 2**63 - 1, 2**63 - 1),
            ("Float", "float", "3dcccccd", 0.1, ["NUMBER-LITERAL", "0.1"]),
            (
                "Float",
                "float",
                "7f800000",
                "Infinity",
                ["NUMBER-LITERAL", "Infinity"],
            ),
            (
                "Double",
                "double",
                "8000000000000000",
                -0.0,
                ["NUMBER-LITERAL", "-0.0"],
            ),
            (
                "Double",
                "double",
                "7ff8000000000000",
                "NaN",
                ["SPECIAL_FLOAT", "NaN"],
            ),
        )
        result = _recording()
        objects: dict[str, tuple] = {
            str(index): ("box", label, payload)
            for index, (label, _, payload, _, _) in enumerate(cases)
        }
        objects["20"] = (
            "array",
            "Object[]",
            tuple(("ref", key) for key in objects),
        )
        step = types.SimpleNamespace(
            threads=(("1", (("0", "main", {}, "Run.java", 3),)),),
            statics={
                "Run.boxes": ("declared", "Object[]", False, ("ref", "20"))
            },
            objects=objects,
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
            cause=("line_step",),
        )
        result.capture.steps = (step, step)
        result.context.counters.update(
            snapshotsCaptured=2, snapshotsRetained=2, retainedBytes=500
        )
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            modern = _export.envelope(result, format_name="modern")
            self.assertEqual(result, original)
            tutor = _export.envelope(result, format_name="pytutor")
            self.assertEqual(result, original)
            for format_name, encoded in (
                ("pytutor", tutor),
                ("modern", modern),
            ):
                self.assertEqual(
                    encoded, _export.envelope(result, format_name=format_name)
                )
                self.assertEqual(result, original)
        steps = json.loads(modern)["trace"]["steps"]
        tutor_steps = json.loads(tutor)["trace"]["trace"]
        self.assertEqual(len(steps), 2)
        for row, legacy in zip(steps, tutor_steps, strict=True):
            for index, case in enumerate(cases):
                label, primitive, _, scalar, literal = case
                key = str(index)
                record = row["heap"][key]
                self.assertEqual(
                    row["heap"]["20"]["elements"][index], {"ref": index}
                )
                self.assertEqual(record["kind"], "box")
                self.assertEqual(record["type"], label)
                self.assertEqual(record["id"], index)
                self.assertEqual(repr(record["value"]), repr(scalar))
                self.assertIsNone(record["fields"])
                self.assertIsNone(record["elements"])
                self.assertEqual(
                    legacy["heap"]["20"][index + 1], ["REF", index]
                )
                self.assertEqual(
                    legacy["heap"][key], ["INSTANCE", label, ["value", literal]]
                )
                self.assertEqual(
                    legacy["heap_attrs"][key], {"type": [primitive]}
                )
        for label, payload in (
            ("other.Integer", 3),
            ("Boolean", 1),
            ("Byte", 128),
            ("Float", "00"),
        ):
            objects["0"] = ("box", label, payload)
            for format_name in _FORMATS:
                with self.assertRaises(ValueError):
                    _export.envelope(result, format_name=format_name)

    def test_thread_context(self) -> None:
        """Uses the recorded trigger even when names and stacks coincide."""
        result = _recording()
        result.capture.multithread = True
        result.context.counters.update(
            snapshotsCaptured=2, snapshotsRetained=2, retainedBytes=500
        )
        caller = ("0", "waitFor", {}, "Run.java", 2)
        returning = ("7", "main", {}, "Run.java", 4)
        hit = types.SimpleNamespace(
            threads=(("7", (caller,)), ("worker", (returning,))),
            triggering_thread_id="worker",
            thread_details={
                "worker": ("same", "RUNNABLE"),
                "7": ("same", "UNKNOWN"),
            },
            cause=("method_exit", "7", False),
            statics={"Run.t": ("declared", "Thread", False, ("ref", "worker"))},
            objects={"worker": ("unavailable", "Thread")},
            visible_chunks=(1, 0),
            input=("exact", 2, "utf16"),
        )
        death = copy.copy(hit)
        death.threads = (("7", ()), ("worker", ()))
        death.thread_details = {
            "7": ("", "WAITING"),
            "worker": ("same", "TERMINATED"),
        }
        death.cause = ("thread_death",)
        result.capture.steps = (hit, death)
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            encoded = _export.envelope(result, format_name="modern")
            with self.assertRaisesRegex(ValueError, "multithread"):
                _export.envelope(result, format_name="pytutor")
            self.assertEqual(
                encoded, _export.envelope(result, format_name="modern")
            )
        self.assertEqual(original, result)
        first, last = json.loads(encoded)["trace"]["steps"]
        waiting, worker = first["threads"]
        self.assertEqual(waiting["id"], 7)
        self.assertEqual(waiting["state"], "UNKNOWN")
        self.assertEqual(waiting["callStack"][0]["callId"], 0)
        self.assertEqual(waiting["name"], worker["name"])
        worker_id = worker["id"]
        self.assertNotEqual(worker_id, 7)
        self.assertEqual(first["triggeringThreadId"], worker_id)
        self.assertEqual(first["callStack"], worker["callStack"])
        self.assertEqual(first["callStack"][0]["callId"], 7)
        self.assertEqual((first["method"], first["line"]), ("main", 4))
        self.assertEqual(first["event"], "step_line")
        self.assertEqual(first["statics"][0]["value"], {"ref": worker_id})
        self.assertEqual(list(first["heap"]), [str(worker_id)])
        self.assertEqual(first["heap"][str(worker_id)]["fields"], [])
        self.assertEqual(last["threads"][0]["name"], "")
        self.assertEqual(last["triggeringThreadId"], worker_id)
        self.assertEqual(last["event"], "thread_death")
        self.assertEqual(last["callStack"], [])
        self.assertEqual(
            (last["file"], last["line"], last["method"]), (None, 0, "")
        )
        for position in (1, 2):
            invalid = copy.deepcopy(original)
            invalid.capture.steps[position - 1].cause = ("unknown",)
            before = copy.deepcopy(invalid)
            with (
                mock.patch("subprocess.Popen", side_effect=AssertionError),
                self.assertRaisesRegex(
                    ValueError, f"unknown cause at step {position}"
                ),
            ):
                _export.envelope(invalid, format_name="modern")
            self.assertEqual(invalid, before)
        for changes in (
            {"triggering_thread_id": "missing"},
            {"threads": (("7", (returning,)), ("worker", (returning,)))},
            {"thread_details": {"worker": ("same", "RUNNABLE")}},
            {"cause": ("method_exit", "0", True)},
            {"cause": ("thread_death",)},
        ):
            invalid = copy.deepcopy(original)
            vars(invalid.capture.steps[0]).update(changes)
            with self.assertRaises(ValueError):
                _export.envelope(invalid, format_name="modern")
        result.capture.steps = (death, death)
        with self.assertRaisesRegex(ValueError, "dead thread"):
            _export.envelope(result, format_name="modern")
        result.capture.steps = (hit, death)
        death.threads = (("7", (returning,)), ("worker", ()))
        with self.assertRaisesRegex(ValueError, "returned invocation"):
            _export.envelope(result, format_name="modern")

    def test_preserve_job(self) -> None:
        """Keeps measured bytes, order and empty sequences in both formats."""
        result = _recording()
        original = copy.deepcopy(result)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            for format_name in (*_FORMATS, *_FORMATS[::-1]):
                encoded = _export.envelope(result, format_name=format_name)
                self.assertEqual(result, original)
                self.assertIsInstance(encoded, bytes)
                payload = {
                    "code": _SOURCE,
                    "sources": {"Run.java": _SOURCE},
                    "entryFile": "Run.java",
                    "stdin": "😀\n",
                    "args": ["", "hello"],
                }
                if format_name == "modern":
                    payload.update(format="modern", steps=[], breakpoints=None)
                else:
                    payload.update(userlog="", trace=[])
                self.assertEqual(
                    json.loads(encoded.decode("utf-8")),
                    {
                        "schemaVersion": 1,
                        "format": format_name,
                        "trace": payload,
                        "status": "stopped",
                        "stopReason": "output_limit",
                        "phase": "trace",
                        "complete": False,
                        "diagnostics": ["first", "second"],
                        "args": ["", "hello"],
                        "limits": {
                            "timeoutMillis": 0,
                            "snapshots": 2,
                            "outputBytes": 3,
                            "heapObjects": 4,
                            "elements": 5,
                            "traceBytes": 6,
                            "sourceBytes": 700,
                            "sourceFiles": 8,
                            "snapshotBytes": 9,
                            "frames": 10,
                            "threads": 11,
                        },
                        "counters": original.context.counters,
                        "stdout": "ok�",
                        "stderr": "",
                        "classPathError": None,
                    },
                )

    def test_absent(self) -> None:
        """A cancelled job can have measured output without a recording."""
        result = _recording()
        result.capture = result.guest_outcome = None
        result.status = result.reason = "cancelled"
        context = result.context
        context.code = context.sources = None
        context.entry_file = context.stdin = None
        context.uncaptured_output = ("bye", "")
        context.counters["stderrBytes"] = None
        original = copy.deepcopy(result)
        for format_name in _FORMATS:
            document = json.loads(
                _export.envelope(result, format_name=format_name)
            )
            self.assertEqual(result, original)
            self.assertIsNone(document["trace"])
            self.assertEqual(document["status"], "stopped")
            self.assertEqual(document["stopReason"], "cancelled")
            self.assertEqual(document["phase"], "trace")
            self.assertIs(document["complete"], False)
            self.assertEqual(document["stdout"], "bye")
            self.assertEqual(document["counters"]["stdoutBytes"], 3)
            self.assertNotIn("stderrBytes", document["counters"])
            self.assertNotIn("guestExitCode", document["counters"])

    def test_stream_counts(self) -> None:
        """Distinguishes an unmeasured stream from a measured empty one."""
        for format_name in _FORMATS:
            result = _recording()
            counters = result.context.counters
            counters["stdoutBytes"] = None
            document = json.loads(
                _export.envelope(result, format_name=format_name)
            )
            self.assertEqual(document["stdout"], "ok�")
            self.assertNotIn("stdoutBytes", document["counters"])
            self.assertEqual(document["counters"]["stderrBytes"], 0)
            counters["stdoutBytes"] = 0
            with self.assertRaisesRegex(ValueError, "stdoutBytes"):
                _export.envelope(result, format_name=format_name)
            counters["stdoutBytes"] = 3
            result.capture.stderr = (("err",), False)
            with self.assertRaisesRegex(ValueError, "stderrBytes"):
                _export.envelope(result, format_name=format_name)

    def test_capture_failure(self) -> None:
        """Keeps a recording when the debugger fails before inspection."""
        result = _recording()
        result.status, result.reason = "failed", "tracer_error"
        result.capture.stop_reason = "tracer_failure"
        result.capture.stdout = (("run",), False)
        original = copy.deepcopy(result)
        for format_name in _FORMATS:
            document = json.loads(
                _export.envelope(result, format_name=format_name)
            )
            self.assertEqual(result, original)
            self.assertEqual(document["stopReason"], "tracer_error")
            self.assertEqual(document["trace"]["code"], _SOURCE)
            self.assertEqual(document["stdout"], "run")
            self.assertEqual(document["counters"]["droppedSnapshots"], 0)
            self.assertNotIn("guestExitCode", document["counters"])

    def test_refusal(self) -> None:
        """Rejects omissions and contradictions without repairing the input."""
        result = _recording()
        context = result.context
        for record in (result, context, result.capture):
            for name in tuple(vars(record)):
                if name in (
                    "selection",
                    "guest_outcome",
                    "label_quality",
                ):
                    continue
                saved = vars(record).pop(name)
                for format_name in _FORMATS:
                    with self.assertRaisesRegex(ValueError, name):
                        _export.envelope(result, format_name=format_name)
                setattr(record, name, saved)
        for fields, name, invalid in (
            (context.limits, "timeout_ms", 0),
            (context.limits, "max_frames", True),
            (context.counters, "stdoutBytes", False),
            (context.counters, "elapsedMillis", -1),
            (context.counters, "snapshotsRetained", 1),
            (vars(context), "uncaptured_output", ("", "")),
            (vars(context), "entry_file", "Other.java"),
            (vars(result.capture), "steps", (object(),)),
            (vars(result.capture), "completeness", "complete"),
            (vars(result.capture), "stop_reason", "cancelled"),
        ):
            saved = fields.pop(name)
            with self.assertRaisesRegex(ValueError, name):
                _export.envelope(result, format_name="modern")
            fields[name] = invalid
            with self.assertRaisesRegex(ValueError, name):
                _export.envelope(result, format_name="pytutor")
            fields[name] = saved
        result.capture.multithread = True
        original = copy.deepcopy(result)
        with self.assertRaisesRegex(ValueError, "multithread"):
            _export.envelope(result, format_name="pytutor")
        modern = json.loads(_export.envelope(result, format_name="modern"))
        self.assertEqual(modern["trace"]["steps"], [])
        self.assertEqual(result, original)

    def test_pre_guest(self) -> None:
        """Rejects pre-guest measurements and success without a recording."""
        result = _recording()
        result.capture = result.guest_outcome = None
        result.phase, result.reason = "source", "source_limit"
        context = result.context
        context.code = context.sources = None
        context.entry_file = context.stdin = None
        context.uncaptured_output = ("", "")
        context.counters.update(elapsedMillis=0, stdoutBytes=None)
        with self.assertRaisesRegex(ValueError, "streams"):
            _export.envelope(result, format_name="modern")
        context.counters["stderrBytes"] = None
        result.guest_exit_code = 0
        with self.assertRaisesRegex(ValueError, "guest_exit_code"):
            _export.envelope(result, format_name="pytutor")
        result.guest_exit_code = None
        result.status, result.reason = "completed", None
        with self.assertRaisesRegex(ValueError, "phase"):
            _export.envelope(result, format_name="modern")
        result.phase = "trace"
        for format_name in _FORMATS:
            with self.assertRaisesRegex(ValueError, "capture"):
                _export.envelope(result, format_name=format_name)


class Live(unittest.TestCase):
    """Checks the recorded facts of independent standalone jobs."""

    def test_primitive_bits(self) -> None:
        """Aligns optional descriptors with fields and elements at each hit."""
        source = """public class Bits {
    static int total = -1;
    String title = "hi";
    short count = -2;
    Object empty = null;
    public static void main(String[] args) {
        Integer boxed = total;
        Bits holder = new Bits();
        int[] numbers = {total};
        Object[] many = {boxed, null};
        numbers[0] = 0;
        System.out.print(total);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(11, 12), max_snapshots=snapshot_limit
                ),
            )
            for snapshot_limit in (None, 1)
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        negative = {
            "type": "int",
            "encoding": "twos-complement",
            "bits": "1" * 32,
        }
        zero = {**negative, "bits": "0" * 32}
        count = {
            "type": "short",
            "encoding": "twos-complement",
            "bits": "1" * 15 + "0",
        }
        for result, reason in zip(
            results, (None, "snapshot_limit"), strict=True
        ):
            self.assertEqual(result.reason, reason, result.diagnostics)
            for format_name in ("modern", "pytutor"):
                encoded = _export.envelope(
                    result,
                    format_name=format_name,
                    should_inline_strings=True,
                    should_include_primitive_bits=True,
                )
                payload = json.loads(encoded)["trace"]
                is_modern = format_name == "modern"
                rows = payload["steps" if is_modern else "trace"]
                self.assertEqual(
                    [row["line"] for row in rows], [11] if reason else [11, 12]
                )
                for row in rows:
                    if is_modern:
                        bindings = row["callStack"][0]["locals"]
                        self.assertFalse(
                            any("binary" in binding for binding in bindings)
                        )
                        heap_by_name = {
                            binding["name"]: row["heap"][
                                str(binding["value"]["ref"])
                            ]
                            for binding in bindings
                        }
                        (total,) = row["statics"]
                        fields = heap_by_name["holder"]["fields"]
                        descriptors = [field.get("binary") for field in fields]
                    else:
                        frame = row["stack_to_render"][0]
                        self.assertNotIn(
                            "binary", frame["locals_attrs"]["boxed"]
                        )
                        heap_by_name = {
                            name: row["heap_attrs"][str(slot[1])]
                            for name, slot in frame["encoded_locals"].items()
                        }
                        total = row["globals_attrs"]["Bits.total"]
                        descriptors = heap_by_name["holder"]["fieldBinary"]
                    self.assertEqual(total["binary"], negative)
                    self.assertEqual(heap_by_name["boxed"]["binary"], negative)
                    self.assertEqual(descriptors, [None, count, None])
                    self.assertEqual(
                        heap_by_name["numbers"]["elementBinary"],
                        [negative if row["line"] == 11 else zero],
                    )
                    self.assertEqual(
                        heap_by_name["many"]["elementBinary"], [None, None]
                    )
                    self.assertEqual(heap_by_name["args"]["elementBinary"], [])

    def test_inline_strings(self) -> None:
        """Inlines strings through aliases and containers only on request."""
        source = """import java.util.*;
public class Words {
    static String saved = new String("same");
    String field = saved;
    public static void main(String[] args) {
        String first = saved;
        Object alias = first;
        String second = new String("same");
        Object[] both = {first, second, null, ""};
        Words holder = new Words();
        LinkedHashSet<String> set = new LinkedHashSet<>();
        set.add(first);
        LinkedHashMap<String, String> map = new LinkedHashMap<>();
        map.put(first, "value");
        map.put("", null);
        System.out.print(first == second);
        System.out.print(first == alias);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(16, 17), max_snapshots=snapshot_limit
                ),
            )
            for snapshot_limit in (None, 1)
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        for result, lines, reason in zip(
            results, ([16, 17], [16]), (None, "snapshot_limit"), strict=True
        ):
            self.assertEqual(result.reason, reason, result.diagnostics)
            original = copy.deepcopy(result)
            inline = _export.envelope(
                result, format_name="pytutor", should_inline_strings=True
            )
            default = _export.envelope(result, format_name="pytutor")
            self.assertEqual(
                _export.envelope(result, format_name="modern"),
                _export.envelope(
                    result, format_name="modern", should_inline_strings=True
                ),
            )
            self.assertEqual(result, original)
            document = json.loads(inline)
            self.assertEqual(document["stopReason"], reason)
            self.assertIs(document["complete"], reason is None)
            for line, row, stored in zip(
                lines,
                document["trace"]["trace"],
                json.loads(default)["trace"]["trace"],
                strict=True,
            ):
                self.assertEqual(row["line"], line)
                frame = row["stack_to_render"][-1]
                slots = frame["encoded_locals"]
                refs = stored["stack_to_render"][-1]["encoded_locals"]
                self.assertEqual(refs["first"], refs["alias"])
                self.assertNotEqual(refs["first"], refs["second"])
                self.assertEqual(row["globals"]["Words.saved"], "same")
                self.assertEqual(
                    frame["locals_attrs"]["alias"]["type"], "java.lang.Object"
                )
                for name in ("first", "alias", "second"):
                    self.assertEqual(slots[name], "same")
                self.assertEqual(row["heap_attrs"], stored["heap_attrs"])
                string_ids = {
                    key
                    for key, record in stored["heap"].items()
                    if record[:2] == ["INSTANCE", "String"]
                }
                self.assertEqual(len(string_ids), 4)
                self.assertEqual(
                    row["heap"].keys(), stored["heap"].keys() - string_ids
                )
                for name, expected in (
                    ("both", ["LIST", "same", "same", None, ""]),
                    ("holder", ["INSTANCE", "Words", ["field", "same"]]),
                    ("set", ["SET", "same"]),
                    ("map", ["DICT", ["same", "value"], ["", None]]),
                ):
                    self.assertEqual(slots[name], refs[name])
                    self.assertEqual(row["heap"][str(slots[name][1])], expected)

    def test_reader_aliases(self) -> None:
        """Preserves two reader identities and excludes unread input."""
        source = """import java.io.*;
public class Reading {
    public static void main(String[] args) throws IOException {
        InputStreamReader text = new InputStreamReader(System.in, "UTF-8");
        BufferedReader reader = new BufferedReader(text);
        Object alias = reader;
        String first = reader.readLine();
        System.out.print(first);
        String second = reader.readLine();
        System.out.print(second);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                stdin="😀\nB\ntail\n",
                options=java.TraceOptions(
                    breakpoints=(7, 8, 10),
                    max_snapshots=snapshot_limit,
                    type_style=style,
                ),
            )
            for snapshot_limit, style in ((None, "fqn"), (2, "simple"))
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        stops = ((7, 0, ""), (8, 3, "😀\n"), (10, 5, "😀\nB\n"))
        for result, prefix, expected, reason in zip(
            results,
            ("java.io.", ""),
            (stops, stops[:2]),
            (None, "snapshot_limit"),
            strict=True,
        ):
            self.assertEqual(result.reason, reason, result.diagnostics)
            assert result.capture is not None
            bindings = result.capture.steps[0].threads[0][1][-1][2]
            reader_id = bindings["reader"][3][1]
            text_id = bindings["text"][3][1]
            self.assertNotEqual(reader_id, text_id)
            modern = json.loads(_export.envelope(result, format_name="modern"))
            tutor = json.loads(_export.envelope(result, format_name="pytutor"))
            for document in (modern, tutor):
                self.assertIs(document["complete"], reason is None)
                self.assertEqual(document["stopReason"], reason)
                self.assertEqual(
                    document["stdout"], "😀B" if reason is None else "😀"
                )
            for (line, offset_units, consumed), step, row, legacy in zip(
                expected,
                result.capture.steps,
                modern["trace"]["steps"],
                tutor["trace"]["trace"],
                strict=True,
            ):
                for snapshot in (row, legacy):
                    self.assertEqual(snapshot["line"], line)
                    self.assertEqual(snapshot["stdinOffset"], offset_units)
                    self.assertEqual(snapshot["stdinConsumed"], consumed)
                slots = {
                    local["name"]: local["value"]
                    for local in row["callStack"][-1]["locals"]
                }
                encoded = legacy["stack_to_render"][-1]["encoded_locals"]
                for name, target in (
                    ("reader", reader_id),
                    ("alias", reader_id),
                    ("text", text_id),
                ):
                    self.assertEqual(slots[name], {"ref": int(target)})
                    self.assertEqual(encoded[name], ["REF", int(target)])
                for target, label in (
                    (reader_id, prefix + "BufferedReader"),
                    (text_id, prefix + "InputStreamReader"),
                ):
                    self.assertEqual(
                        step.objects[target], ("unavailable", label)
                    )
                    record = row["heap"][target]
                    self.assertEqual(record["type"], label)
                    self.assertEqual(record["kind"], "object")
                    self.assertEqual(record["fields"], [])
                    self.assertEqual(
                        legacy["heap"][target], ["INSTANCE", label]
                    )
                    self.assertEqual(legacy["heap_attrs"][target], {"type": []})

    def test_lambda_aliases(self) -> None:
        """Keeps method text separate from a bound receiver across stops."""
        source = """import java.util.function.*;
public class Functions {
    public static void main(String[] args) {
        int add = args.length + 3;
        IntUnaryOperator change = x -> x + add;
        Object alias = change;
        String title = "book";
        IntSupplier bound = title::length;
        System.out.print(change.applyAsInt(2));
        System.out.print(bound.getAsInt());
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(9, 10), max_snapshots=snapshot_limit
                ),
            )
            for snapshot_limit in (None, 1)
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        method = "int applyAsInt(int x) {\n    return x + add;\n}"
        for result, lines, reason in zip(
            results, ([9, 10], [9]), (None, "snapshot_limit"), strict=True
        ):
            self.assertEqual(result.reason, reason, result.diagnostics)
            assert result.capture is not None
            bindings = result.capture.steps[0].threads[0][1][-1][2]
            lambda_id = bindings["change"][3][1]
            bound_id = bindings["bound"][3][1]
            title_id = int(bindings["title"][3][1])
            modern = json.loads(_export.envelope(result, format_name="modern"))
            tutor = json.loads(_export.envelope(result, format_name="pytutor"))
            for document in (modern, tutor):
                self.assertIs(document["complete"], reason is None)
                self.assertEqual(document["stopReason"], reason)
                self.assertEqual(
                    document["stdout"], "54" if reason is None else "5"
                )
            for line, row, legacy in zip(
                lines,
                modern["trace"]["steps"],
                tutor["trace"]["trace"],
                strict=True,
            ):
                self.assertEqual((row["line"], legacy["line"]), (line, line))
                slots = {
                    local["name"]: local["value"]
                    for local in row["callStack"][-1]["locals"]
                }
                encoded = legacy["stack_to_render"][-1]["encoded_locals"]
                for name, target in (
                    ("change", int(lambda_id)),
                    ("alias", int(lambda_id)),
                    ("bound", int(bound_id)),
                    ("title", title_id),
                ):
                    self.assertEqual(slots[name], {"ref": target})
                    self.assertEqual(encoded[name], ["REF", target])
                function = row["heap"][lambda_id]
                self.assertEqual(function["kind"], "lambda")
                self.assertEqual(function["sam"], method)
                self.assertIsNone(function["fields"])
                self.assertEqual(
                    legacy["heap"][lambda_id], ["JAVA_LAMBDA", method]
                )
                receiver = row["heap"][bound_id]
                self.assertEqual(receiver["kind"], "object")
                self.assertIsNone(receiver["sam"])
                (field,) = receiver["fields"]
                self.assertEqual(field["name"], "arg$1")
                self.assertEqual(field["type"], "java.lang.String")
                self.assertIs(field["final"], True)
                self.assertEqual(field["value"], {"ref": title_id})
                self.assertEqual(
                    legacy["heap_attrs"][bound_id],
                    {"type": ["java.lang.String"]},
                )
                self.assertEqual(
                    legacy["heap"][bound_id],
                    [
                        "INSTANCE",
                        "java.util.function.IntSupplierλ",
                        ["arg$1", ["REF", title_id]],
                    ],
                )

    def test_plain_objects(self) -> None:
        """Exports distinct empty objects and preserves a subclass's fields."""
        source = """import java.util.List;
public class Plain {
    int marker = 7;
    public static void main(String[] args) {
        Object first = new Object();
        Object alias = first;
        Object second = new Object();
        List<Object> both = List.of(first, second);
        Object extra = new Plain();
        System.out.print(alias == first);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(9, 10),
                    remove_main_args=True,
                    max_heap_objects=heap_limit,
                ),
            )
            for heap_limit in (4, 3)
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            complete, limited = session.trace_all(jobs)
        self.assertEqual(complete.status, "completed", complete.diagnostics)
        self.assertEqual(limited.reason, "heap_limit", limited.diagnostics)
        assert complete.capture
        final = complete.capture.steps[-1]
        extra = final.threads[0][1][-1][2]["extra"]
        self.assertEqual(extra[1], "java.lang.Object")
        self.assertEqual(
            final.objects[extra[3][1]],
            (
                "fields",
                "Plain",
                {"marker": ("declared", "int", False, ("primitive", "int", 7))},
            ),
        )
        for result, lines in ((complete, [9, 10]), (limited, [9])):
            assert result.capture
            first_hit = result.capture.steps[0]
            bindings = first_hit.threads[0][1][-1][2]
            first = bindings["first"][3]
            second = bindings["second"][3]
            list_id = bindings["both"][3][1]
            self.assertEqual(bindings["alias"][3], first)
            self.assertNotEqual(first, second)
            for reference in (first, second):
                self.assertEqual(
                    first_hit.objects[reference[1]],
                    ("fields", "java.lang.Object", {}),
                )
            for format_name in _FORMATS:
                payload = json.loads(
                    _export.envelope(
                        result,
                        format_name=format_name,
                        should_include_primitive_bits=True,
                    )
                )["trace"]
                is_modern = format_name == "modern"
                rows = payload["steps" if is_modern else "trace"]
                self.assertEqual([row["line"] for row in rows], lines)
                for row in rows:
                    heap = row["heap"]
                    object_ids = (int(first[1]), int(second[1]))
                    if is_modern:
                        self.assertEqual(
                            heap[list_id]["elements"],
                            [{"ref": object_id} for object_id in object_ids],
                        )
                    else:
                        self.assertEqual(
                            heap[list_id],
                            [
                                "LIST",
                                *(
                                    ["REF", object_id]
                                    for object_id in object_ids
                                ),
                            ],
                        )
                    for key in (first[1], second[1]):
                        if is_modern:
                            self.assertEqual(heap[key]["kind"], "object")
                            self.assertEqual(heap[key]["fields"], [])
                        else:
                            self.assertEqual(
                                heap[key], ["INSTANCE", "java.lang.Object"]
                            )
                            self.assertEqual(
                                row["heap_attrs"][key],
                                {"type": [], "fieldBinary": []},
                            )

    def test_array_view(self) -> None:
        """Keeps separate array and list IDs through writes to either one."""
        source = """import java.util.*;
public class View {
    public static void main(String[] args) {
        String[] words = {"one", null, "one"};
        List<String> view = Arrays.asList(words);
        Object alias = view;
        words[1] = "two";
        view.set(0, null);
        int[] digits = {1, 2};
        List<int[]> nested = Arrays.asList(digits);
        System.out.print(words[1]);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(7, 8, 11),
                    remove_main_args=True,
                    max_heap_objects=6,
                    max_elements=element_limit,
                ),
            )
            for element_limit in (15, 14)
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            complete, limited = session.trace_all(jobs)
        self.assertEqual(complete.status, "completed", complete.diagnostics)
        self.assertEqual(limited.status, "stopped", limited.diagnostics)
        self.assertEqual(limited.reason, "element_limit", limited.diagnostics)
        for result, lines in ((complete, [7, 8, 11]), (limited, [7, 8])):
            assert result.capture
            initial, changed, *remaining = result.capture.steps
            bindings = initial.threads[0][1][-1][2]
            words = bindings["words"][3]
            view = bindings["view"][3]
            self.assertNotEqual(words, view)
            self.assertEqual(bindings["alias"][3], view)
            first = initial.objects[words[1]][2][0]
            self.assertEqual(
                initial.objects[words[1]][2][1], ("null", "java.lang.String")
            )
            second = changed.objects[words[1]][2][1]
            self.assertEqual(initial.objects[first[1]][2], "one")
            self.assertEqual(changed.objects[second[1]][2], "two")
            null = ("null", "java.lang.Object")
            members = (
                (first, null, first),
                (first, second, first),
                (null, second, first),
            )
            for step, expected in zip(
                result.capture.steps, members[: len(lines)], strict=True
            ):
                self.assertEqual(
                    step.objects[view[1]],
                    ("array", "java.util.Arrays$ArrayList", expected),
                )
            if remaining:
                (final,) = remaining
                locals_by_name = final.threads[0][1][-1][2]
                nested_id = locals_by_name["nested"][3][1]
                self.assertEqual(
                    final.objects[nested_id][2], (locals_by_name["digits"][3],)
                )
            for format_name in _FORMATS:
                payload = json.loads(
                    _export.envelope(result, format_name=format_name)
                )["trace"]
                is_modern = format_name == "modern"
                rows = payload["steps" if is_modern else "trace"]
                self.assertEqual([row["line"] for row in rows], lines)
                for row in rows:
                    array_record = row["heap"][words[1]]
                    view_record = row["heap"][view[1]]
                    if is_modern:
                        self.assertEqual(view_record["kind"], "array")
                        self.assertEqual(
                            view_record["elements"], array_record["elements"]
                        )
                    else:
                        self.assertEqual(view_record[0], "LIST")
                        self.assertEqual(view_record, array_record)

    def test_immutable_lists(self) -> None:
        """Preserves factory list positions, including repeated references."""
        source = """import java.util.*;
public class Factory {
    public static void main(String[] args) {
        String shared = new String("hi");
        List<String> empty = List.of();
        List<String> single = List.of(shared);
        List<String> pair = List.of(shared, shared);
        System.out.print(pair.size());
        List<String> many = List.copyOf(Arrays.asList(shared, "end", shared));
        System.out.print(many.size());
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(8, 10),
                    remove_main_args=True,
                    max_heap_objects=6,
                    max_elements=element_limit,
                ),
            )
            for element_limit in (12, 11)
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        for result, reason in zip(
            results, (None, "element_limit"), strict=True
        ):
            self.assertEqual(result.reason, reason, result.diagnostics)
            self.assertEqual(
                result.status, "stopped" if reason else "completed"
            )
            assert result.capture
            self.assertEqual(
                "".join(result.capture.stdout[0]), "2" if reason else "23"
            )
            for format_name in _FORMATS:
                payload = json.loads(
                    _export.envelope(result, format_name=format_name)
                )["trace"]
                is_modern = format_name == "modern"
                rows = payload["steps" if is_modern else "trace"]
                self.assertEqual(
                    [row["line"] for row in rows], [8] if reason else [8, 10]
                )
                for row in rows:
                    heap = row["heap"]
                    if is_modern:
                        slots = {
                            local["name"]: local["value"]
                            for local in row["callStack"][0]["locals"]
                        }
                    else:
                        slots = row["stack_to_render"][0]["encoded_locals"]
                    shared = slots["shared"]
                    for name, size in (
                        ("empty", 0),
                        ("single", 1),
                        ("pair", 2),
                        ("many", 3),
                    ):
                        if size == 3 and row["line"] == 8:
                            continue
                        slot = slots[name]
                        key = str(slot["ref"] if is_modern else slot[1])
                        if is_modern:
                            self.assertEqual(heap[key]["kind"], "array")
                            elements = heap[key]["elements"]
                        else:
                            tag, *elements = heap[key]
                            self.assertEqual(tag, "LIST")
                        if size < 3:
                            self.assertEqual(elements, [shared] * size)
                        else:
                            first, middle, last = elements
                            self.assertEqual((first, last), (shared, shared))
                            self.assertNotEqual(middle, shared)
                            middle_key = str(
                                middle["ref"] if is_modern else middle[1]
                            )
                            text = (
                                heap[middle_key]["value"]
                                if is_modern
                                else heap[middle_key][2][1]
                            )
                            self.assertEqual(text, "end")

    def test_array_list(self) -> None:
        """Keeps the same list and element IDs through removal and clear."""
        source = """import java.util.*;
public class Lists {
    public static void main(String[] args) {
        ArrayList<Object> list = new ArrayList<>(40);
        List<Object> alias = list;
        Object shared = new String("hi");
        list.add(shared);
        list.add(null);
        list.add(shared);
        list.add(list);
        list.remove(0);
        list.clear();
        System.out.print(list.size());
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(
                breakpoints=(11, 12, 13),
                remove_main_args=True,
                max_heap_objects=2,
                max_elements=8,
            ),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        filled, shorter, cleared = result.capture.steps
        bindings = filled.threads[0][1][-1][2]
        reference = bindings["list"][3]
        shared = bindings["shared"][3]
        self.assertNotEqual(reference, shared)
        self.assertEqual(bindings["alias"][3], reference)
        members = (shared, ("null", "java.lang.Object"), shared, reference)
        for step, expected in (
            (filled, members),
            (shorter, members[1:]),
            (cleared, ()),
        ):
            self.assertEqual(
                step.objects,
                {
                    reference[1]: ("array", "java.util.ArrayList", expected),
                    shared[1]: ("string", "java.lang.String", "hi"),
                },
            )
        for format_name in _FORMATS:
            encoded = _export.envelope(
                result,
                format_name=format_name,
                should_include_primitive_bits=True,
            )
            payload = json.loads(encoded)["trace"]
            is_modern = format_name == "modern"
            rows = payload["steps" if is_modern else "trace"]
            self.assertEqual([row["line"] for row in rows], [11, 12, 13])
            list_reference = None
            for row, start in zip(rows, (0, 1, 4), strict=True):
                if is_modern:
                    locals_by_name = {
                        local["name"]: local["value"]
                        for local in row["callStack"][0]["locals"]
                    }
                    record = row["heap"][str(locals_by_name["list"]["ref"])]
                    self.assertEqual(record["kind"], "array")
                    elements = record["elements"]
                else:
                    locals_by_name = row["stack_to_render"][0]["encoded_locals"]
                    key = str(locals_by_name["list"][1])
                    record = row["heap_attrs"][key]
                    tag, *elements = row["heap"][key]
                    self.assertEqual(tag, "LIST")
                if start == 0:
                    list_reference = locals_by_name["list"]
                self.assertEqual(locals_by_name["list"], list_reference)
                self.assertEqual(locals_by_name["alias"], list_reference)
                shared_slot = locals_by_name["shared"]
                self.assertEqual(
                    elements,
                    [shared_slot, None, shared_slot, list_reference][start:],
                )
                self.assertEqual(
                    record["elementBinary"], [None] * len(elements)
                )

    def test_collection_order(self) -> None:
        """Exports each set and map in the order observed at that stop."""
        source = """import java.util.*;
public class Ledger {
    public static void main(String[] args) {
        Integer shared = 17;
        LinkedHashSet<Integer> set = new LinkedHashSet<>();
        LinkedHashMap<String, Integer> map = new LinkedHashMap<>(8, .75f, true);
        set.add(shared);
        set.add(null);
        set.add(5);
        map.put("z", shared);
        map.put(null, 5);
        map.put("a", null);
        map.get("z");
        System.out.print(map);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(7, 13, 14),
                    max_snapshots=snapshot_limit,
                    type_style=style,
                ),
            )
            for snapshot_limit, style in ((None, "fqn"), (2, "simple"))
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        for result, prefix, lines in zip(
            results, ("java.util.", ""), ([7, 13, 14], [7, 13]), strict=True
        ):
            reason = None if len(lines) == 3 else "snapshot_limit"
            self.assertEqual(result.reason, reason, result.diagnostics)
            original = copy.deepcopy(result)
            tutor = json.loads(_export.envelope(result, format_name="pytutor"))
            self.assertEqual(result, original)
            modern = json.loads(_export.envelope(result, format_name="modern"))
            self.assertEqual(result, original)
            for document in (modern, tutor):
                self.assertIs(document["complete"], reason is None)
                self.assertEqual(document["stopReason"], reason)
                self.assertEqual(
                    document["stdout"],
                    "{null=5, a=null, z=17}" if reason is None else "",
                )
            assert result.capture is not None
            initial = result.capture.steps[0].threads[0][1][-1][2]
            set_id = initial["set"][3][1]
            map_id = initial["map"][3][1]
            shared_id = int(initial["shared"][3][1])
            id_by_payload = {
                record[2]: int(object_id)
                for object_id, record in result.capture.steps[1].objects.items()
                if record[0] in ("string", "box")
            }
            self.assertEqual(id_by_payload[17], shared_id)
            five_id = id_by_payload[5]
            for line, row, legacy in zip(
                lines,
                modern["trace"]["steps"],
                tutor["trace"]["trace"],
                strict=True,
            ):
                self.assertEqual((row["line"], legacy["line"]), (line, line))
                heap = row["heap"]
                for key, label in (
                    (set_id, "LinkedHashSet"),
                    (map_id, "LinkedHashMap"),
                ):
                    self.assertEqual(heap[key]["type"], prefix + label)
                    self.assertEqual(
                        legacy["heap_attrs"][key], {"type": prefix + label}
                    )
                self.assertEqual(heap[set_id]["kind"], "array")
                self.assertEqual(heap[map_id]["kind"], "object")
                if line == 7:
                    self.assertEqual(heap[set_id]["elements"], [])
                    self.assertEqual(heap[map_id]["fields"], [])
                    self.assertEqual(legacy["heap"][set_id], ["SET"])
                    self.assertEqual(legacy["heap"][map_id], ["DICT"])
                    continue
                self.assertEqual(
                    heap[set_id]["elements"],
                    [{"ref": shared_id}, None, {"ref": five_id}],
                )
                self.assertEqual(
                    legacy["heap"][set_id],
                    ["SET", ["REF", shared_id], None, ["REF", five_id]],
                )
                string_type = "java.lang.String" if prefix else "String"
                for text in ("z", "a"):
                    string_id = str(id_by_payload[text])
                    self.assertEqual(heap[string_id]["type"], string_type)
                    self.assertEqual(
                        legacy["heap_attrs"][string_id], {"type": string_type}
                    )
                    self.assertEqual(
                        legacy["heap"][string_id],
                        ["INSTANCE", "String", ["___NO_LABEL!___", text]],
                    )
                pairs = [
                    (id_by_payload["z"], shared_id),
                    (None, five_id),
                    (id_by_payload["a"], None),
                ]
                if line == 14:
                    pairs = pairs[1:] + pairs[:1]
                self.assertEqual(
                    [
                        (field["name"], field["value"])
                        for field in heap[map_id]["fields"]
                    ],
                    [
                        (
                            "null" if key is None else f"Reference[ref={key}]",
                            None if member is None else {"ref": member},
                        )
                        for key, member in pairs
                    ],
                )
                self.assertEqual(
                    legacy["heap"][map_id],
                    [
                        "DICT",
                        *[
                            [
                                None if key is None else ["REF", key],
                                None if member is None else ["REF", member],
                            ]
                            for key, member in pairs
                        ],
                    ],
                )

    def test_boxed_aliases(self) -> None:
        """Keeps wrapper aliases across complete and limited histories."""
        source = """public class Wrappers {
    public static void main(String[] args) {
        Integer n = 17;
        Number alias = n;
        Object[] all = {true, (byte)-2, 'Q', (short)-3, n, Long.MAX_VALUE,
            0.1f, -0.0, Float.POSITIVE_INFINITY, Double.NaN};
        System.out.print(alias);
        System.out.print("end");
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(7, 8),
                    max_snapshots=snapshot_limit,
                    type_style=style,
                ),
            )
            for snapshot_limit, style in ((None, "fqn"), (1, "simple"))
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        for result, prefix, reason, lines in zip(
            results,
            ("java.lang.", ""),
            (None, "snapshot_limit"),
            ([7, 8], [7]),
            strict=True,
        ):
            self.assertEqual(result.reason, reason, result.diagnostics)
            original = copy.deepcopy(result)
            tutor = json.loads(_export.envelope(result, format_name="pytutor"))
            self.assertEqual(result, original)
            modern = json.loads(_export.envelope(result, format_name="modern"))
            self.assertEqual(result, original)
            for document in (modern, tutor):
                self.assertIs(document["complete"], reason is None)
                self.assertEqual(document["stopReason"], reason)
                self.assertEqual(
                    document["status"],
                    "completed" if reason is None else "stopped",
                )
                self.assertEqual(
                    document["stdout"], "17end" if reason is None else "17"
                )
            assert result.capture is not None
            first_bindings = result.capture.steps[0].threads[0][1][-1][2]
            box_id = int(first_bindings["n"][3][1])
            array_id = first_bindings["all"][3][1]
            for line, step, row, legacy in zip(
                lines,
                result.capture.steps,
                modern["trace"]["steps"],
                tutor["trace"]["trace"],
                strict=True,
            ):
                self.assertEqual((row["line"], legacy["line"]), (line, line))
                bindings = step.threads[0][1][-1][2]
                self.assertEqual(bindings["n"][3], ("ref", str(box_id)))
                self.assertEqual(bindings["all"][3], ("ref", array_id))
                prefix_text = "" if line == 7 else "17"
                self.assertEqual(row["stdout"], prefix_text)
                self.assertEqual(legacy["stdout"], prefix_text)
                frame = legacy["stack_to_render"][-1]
                locals_by_name = {
                    binding["name"]: binding
                    for binding in row["callStack"][-1]["locals"]
                }
                for name, label in (("n", "Integer"), ("alias", "Number")):
                    self.assertEqual(
                        locals_by_name[name]["type"], prefix + label
                    )
                    self.assertEqual(
                        locals_by_name[name]["value"], {"ref": box_id}
                    )
                    self.assertEqual(
                        frame["locals_attrs"][name]["type"], prefix + label
                    )
                    self.assertEqual(
                        frame["encoded_locals"][name], ["REF", box_id]
                    )
                self.assertEqual(
                    row["heap"][array_id]["elements"][4], {"ref": box_id}
                )
                self.assertEqual(legacy["heap"][array_id][5], ["REF", box_id])
                self.assertEqual(row["heap"][str(box_id)]["value"], 17)
                self.assertEqual(
                    legacy["heap"][str(box_id)],
                    ["INSTANCE", prefix + "Integer", ["value", 17]],
                )

    def test_thread_events(self) -> None:
        """Separates the entry return from later work and abrupt termination."""
        recursive = """public class Recursive {
    public static void main(String[] args) {
        if (args.length == 0) {
            main(new String[]{"inner"});
            throw new IllegalStateException();
        }
    }
}
"""
        abrupt = """public class Abrupt {
    static Thread idle = new Thread();
    static Thread virtual = Thread.ofVirtual().unstarted(() -> {});
    public static void main(String[] args) {
        System.exit(0);
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source, options=java.TraceOptions(multithread=True, **options)
            )
            for source, options in (
                (_LATER, {}),
                (recursive, {}),
                (abrupt, {"type_style": "simple"}),
                (_LATER, {"max_snapshots": 1}),
            )
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            singles = tuple(session.trace(job) for job in jobs)
            batch = session.trace_all(jobs)
        for results in (singles, batch):
            self.assertEqual(
                [result.status for result in results],
                ["completed", "failed", "completed", "stopped"],
            )
            histories = []
            for result in results:
                assert result.capture is not None
                with self.assertRaisesRegex(ValueError, "multithread"):
                    _export.envelope(result, format_name="pytutor")
                encoded = _export.envelope(result, format_name="modern")
                rows = json.loads(encoded)["trace"]["steps"]
                histories.append(rows)
                for step, row in zip(result.capture.steps, rows, strict=True):
                    assert step.thread_details is not None
                    self.assertEqual(row["cause"]["kind"], step.cause[0])
                    self.assertEqual(
                        str(row["triggeringThreadId"]),
                        step.triggering_thread_id,
                    )
                    for (thread_id, calls), thread in zip(
                        step.threads, row["threads"], strict=True
                    ):
                        self.assertEqual(str(thread["id"]), thread_id)
                        self.assertEqual(
                            (thread["name"], thread["state"]),
                            step.thread_details[thread_id],
                        )
                        self.assertEqual(
                            [
                                str(frame["callId"])
                                for frame in thread["callStack"]
                            ],
                            [call[0] for call in calls],
                        )
                        if thread_id == step.triggering_thread_id:
                            self.assertEqual(
                                row["callStack"], thread["callStack"]
                            )
                    if step.cause[0] == "method_exit":
                        self.assertEqual(
                            row["cause"]["callId"], int(step.cause[1])
                        )
                        self.assertIs(row["cause"]["isEntry"], step.cause[2])
                    elif step.cause[0] == "line_step":
                        self.assertEqual(row["event"], "step_line")
                    else:
                        self.assertEqual(row["event"], step.cause[0])
            later, thrown, exited, limited = histories
            entry, worker = [
                row
                for row in later
                if row["cause"]["kind"] == "method_exit"
                and row["method"] == "main"
            ]
            self.assertEqual(
                [row for row in later if row["event"] == "main_exit"], [entry]
            )
            self.assertEqual(entry["stdout"], "entry")
            self.assertEqual(worker["event"], "step_line")
            self.assertEqual(worker["stdout"], "entryworker")
            self.assertNotEqual(
                entry["triggeringThreadId"], worker["triggeringThreadId"]
            )
            self.assertNotEqual(
                entry["cause"]["callId"], worker["cause"]["callId"]
            )
            entry_id = entry["triggeringThreadId"]
            self.assertEqual(worker["statics"][0]["value"], {"ref": entry_id})
            self.assertEqual(worker["heap"][str(entry_id)]["id"], entry_id)
            self.assertIn("thread_death", [row["event"] for row in later])
            self.assertIn("exception", [row["event"] for row in thrown])
            self.assertIn(
                "method_exit", [row["cause"]["kind"] for row in thrown]
            )
            abrupt_main = next(row for row in exited if row["method"] == "main")
            observed_ids = {
                thread["id"] for row in exited for thread in row["threads"]
            }
            types_by_field = {}
            for field in abrupt_main["statics"]:
                object_id = field["value"]["ref"]
                self.assertNotIn(object_id, observed_ids)
                types_by_field[field["name"]] = abrupt_main["heap"][
                    str(object_id)
                ]["type"]
            self.assertEqual(
                types_by_field,
                {"Abrupt.idle": "Thread", "Abrupt.virtual": "VirtualThread"},
            )
            self.assertEqual(results[-1].reason, "snapshot_limit")
            self.assertEqual(
                [row["event"] for row in limited], ["thread_start"]
            )
            for history in (thrown, exited, limited):
                self.assertNotIn("main_exit", [row["event"] for row in history])

    def test_receiver(self) -> None:
        """Preserves the receiver and special numbers in instance fields."""
        source = """public class Sample {
    double signed = -0.0;
    void show() {
        float[] values = {1.5f, Float.POSITIVE_INFINITY};
        double missing = Double.NaN;
        System.out.println(missing);
    }
    public static void main(String[] args) { new Sample().show(); }
}
"""
        result = java.trace(source, options=java.TraceOptions(breakpoints=(6,)))
        self.assertEqual(result.status, "completed", result.diagnostics)
        modern = json.loads(_export.envelope(result, format_name="modern"))
        tutor = json.loads(_export.envelope(result, format_name="pytutor"))
        (step,) = modern["trace"]["steps"]
        frame = step["callStack"][-1]
        owner_id = frame["this"]["ref"]
        (signed,) = step["heap"][str(owner_id)]["fields"]
        self.assertEqual(str(signed["value"]), "-0.0")
        numbers, missing = frame["locals"]
        self.assertEqual(missing["value"], "NaN")
        array_id = numbers["value"]["ref"]
        self.assertEqual(
            step["heap"][str(array_id)]["elements"], [1.5, "Infinity"]
        )
        (step,) = tutor["trace"]["trace"]
        frame = step["stack_to_render"][-1]
        slots = frame["encoded_locals"]
        self.assertEqual(slots["this"], ["REF", owner_id])
        self.assertEqual(slots["missing"], ["SPECIAL_FLOAT", "NaN"])
        self.assertEqual(
            step["heap"][str(owner_id)][2],
            ["signed", ["NUMBER-LITERAL", "-0.0"]],
        )
        self.assertEqual(
            step["heap"][str(array_id)],
            ["LIST", ["NUMBER-LITERAL", "1.5"], ["NUMBER-LITERAL", "Infinity"]],
        )

    def test_decimal_text(self) -> None:
        """Checks both decimal formats against the guest's own spelling."""
        source = """public class Decimal {
    public static void main(String[] args) {
        float[] small = {0.1f, 1e-4f, 2e7f, Float.MIN_VALUE, Float.MAX_VALUE};
        double[] wide = {-0.0, 0.001, 1e7, Double.MIN_VALUE, Double.MAX_VALUE};
        System.out.println(java.util.Arrays.toString(small));
        System.out.println(java.util.Arrays.toString(wide));
    }
}
"""
        result = java.trace(source, options=java.TraceOptions(breakpoints=(5,)))
        self.assertEqual(result.status, "completed", result.diagnostics)
        modern = json.loads(_export.envelope(result, format_name="modern"))
        (row,) = modern["trace"]["steps"]
        small = row["callStack"][0]["locals"][1]
        self.assertEqual(small["name"], "small")
        elements = row["heap"][str(small["value"]["ref"])]["elements"]
        self.assertEqual(elements, [0.1, 1e-4, 2e7, 1.4e-45, 3.4028235e38])
        document = json.loads(_export.envelope(result, format_name="pytutor"))
        (step,) = document["trace"]["trace"]
        slots = step["stack_to_render"][0]["encoded_locals"]
        for name, line in zip(
            ("small", "wide"), document["stdout"].splitlines(), strict=True
        ):
            array = step["heap"][str(slots[name][1])]
            literals = [
                ["NUMBER-LITERAL", text] for text in line[1:-1].split(", ")
            ]
            self.assertEqual(array, ["LIST", *literals])

    def test_loop_scopes(self) -> None:
        """Preserves outer locals and each selected prefix before printing."""
        source = """public class Loop {
    public static void main(String[] args) {
        String absent = null;
        int base = 8;
        for (int index = 0; index < 3; index++) {
            System.out.print(index);
            System.err.print(base + index);
        }
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(6,),
                    remove_main_args=True,
                    keep=retention,
                ),
            )
            for retention in ("latest", "all")
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            singles = tuple(session.trace(job) for job in jobs)
            batch = session.trace_all(jobs)
        names = ["absent", "base", "index"]
        for results in (singles, batch):
            for result, indices in zip(results, ((2,), (0, 1, 2)), strict=True):
                capture = result.capture
                assert capture
                for step in capture.steps:
                    self.assertEqual(list(step.threads[0][1][0][2]), names)
                for format_name in _FORMATS:
                    document = json.loads(
                        _export.envelope(result, format_name=format_name)
                    )
                    self.assertEqual(document["status"], "completed")
                    self.assertEqual(document["stdout"], "012")
                    self.assertEqual(document["stderr"], "8910")
                    counters = document["counters"]
                    self.assertEqual(counters["snapshotsCaptured"], 3)
                    self.assertEqual(
                        counters["snapshotsRetained"], len(indices)
                    )
                    is_modern = format_name == "modern"
                    rows = document["trace"]["steps" if is_modern else "trace"]
                    for row, index in zip(rows, indices, strict=True):
                        self.assertEqual(row["stdout"], "012"[:index])
                        self.assertEqual(row["stderr"], "89"[:index])
                        if is_modern:
                            bindings = row["callStack"][0]["locals"]
                            self.assertEqual(
                                [b["name"] for b in bindings], names
                            )
                            slots = [b["value"] for b in bindings]
                        else:
                            frame = row["stack_to_render"][0]
                            self.assertEqual(frame["ordered_varnames"], names)
                            slots = list(frame["encoded_locals"].values())
                        self.assertEqual(slots, [None, 8, index])

    def test_visits(self) -> None:
        """Keeps calls, aliases and visible output across partial histories."""
        jobs = tuple(
            java.Job.from_text(
                _VISITS,
                options=java.TraceOptions(
                    type_style="simple", remove_main_args=True, **options
                ),
            )
            for options in (
                {"all_breakpoints": True},
                {"all_breakpoints": True, "max_snapshots": 7},
                {"breakpoints": (4,)},
            )
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            singles = tuple(session.trace(job) for job in jobs)
            batch = session.trace_all(jobs)
        for results in (singles, batch):
            for result, lines in zip(
                results,
                (
                    [7, 8, 9, 10, 4, 4, 11, 12, 12],
                    [7, 8, 9, 10, 4, 4, 11],
                    [4, 4],
                ),
                strict=True,
            ):
                original = copy.deepcopy(result)
                for format_name in _FORMATS:
                    document = json.loads(
                        _export.envelope(result, format_name=format_name)
                    )
                    self.assertEqual(result, original)
                    self.assertEqual(document["stdout"], "7")
                    self.assertEqual(document["stderr"], "end")
                    self.assertEqual(
                        document["stopReason"],
                        "snapshot_limit" if len(lines) == 7 else None,
                    )
                    is_modern = format_name == "modern"
                    rows = document["trace"]["steps" if is_modern else "trace"]
                    self.assertEqual([row["line"] for row in rows], lines)
                    for row in rows:
                        if is_modern:
                            self.assertEqual(row["callStack"][0]["callId"], 0)
                            if row is not rows[-1] or len(lines) != 9:
                                self.assertEqual(
                                    row["cause"], {"kind": "line_step"}
                                )
                        else:
                            self.assertEqual(
                                row["stack_to_render"][0]["frame_id"], 0
                            )
                    self.assertEqual(
                        [row["stdout"] for row in rows],
                        ["7" if line >= 11 else "" for line in lines],
                    )
                    self.assertEqual(
                        [row["stderr"] for row in rows],
                        ["end" if line == 12 else "" for line in lines],
                    )
                    visits = [row for row in rows if row["line"] == 4]
                    call_ids = []
                    references = []
                    for row in visits:
                        if is_modern:
                            caller, called = row["callStack"]
                            call_ids.append(called["callId"])
                            pair, alias = caller["locals"]
                            self.assertEqual(pair["type"], "int[]")
                            self.assertEqual(alias["type"], "Object")
                            reference = pair["value"]
                            self.assertEqual(reference, alias["value"])
                            self.assertEqual(
                                reference, called["locals"][0]["value"]
                            )
                            self.assertEqual(
                                reference, row["statics"][0]["value"]
                            )
                            references.append(reference["ref"])
                        else:
                            caller, called = row["stack_to_render"]
                            call_ids.append(called["frame_id"])
                            attrs = caller["locals_attrs"]
                            self.assertEqual(attrs["pair"]["type"], "int[]")
                            self.assertEqual(attrs["alias"]["type"], "Object")
                            reference = caller["encoded_locals"]["pair"]
                            self.assertEqual(
                                reference, caller["encoded_locals"]["alias"]
                            )
                            self.assertEqual(
                                reference, called["encoded_locals"]["pair"]
                            )
                            self.assertEqual(
                                reference, row["globals"]["Visits.last"]
                            )
                            self.assertEqual(reference[0], "REF")
                            references.append(reference[1])
                    self.assertEqual(len(set(call_ids)), 2)
                    self.assertNotIn(0, call_ids)
                    self.assertEqual(len(set(references)), 1)
                    for row, count in zip(visits, (2, 3), strict=True):
                        array = row["heap"][str(references[0])]
                        self.assertEqual(
                            array["elements"] if is_modern else array,
                            [count] if is_modern else ["LIST", count],
                        )
                    if is_modern and len(lines) == 9:
                        self.assertEqual(
                            rows[-1]["cause"],
                            {
                                "kind": "method_exit",
                                "callId": 0,
                                "isEntry": True,
                            },
                        )

    def test_saved_batch(self) -> None:
        """Saves every job after close even when a projection fails."""
        source = """public class Read {
    public static void main(String[] args) throws Exception {
        int first = System.in.read();
        System.out.print(first);
    }
}
"""
        jobs = (
            java.Job.from_text("class Bad { int n = ; }"),
            java.Job.from_text(
                source, stdin="ABC", options=java.TraceOptions(breakpoints=(4,))
            ),
            java.Job.from_text(
                _SOURCE, options=java.TraceOptions(breakpoints=(99,))
            ),
            java.Job.from_text(
                _SOURCE,
                options=java.TraceOptions(
                    all_breakpoints=True, max_snapshots=1
                ),
            ),
            java.Job.from_text(
                _SOURCE, options=java.TraceOptions(breakpoints=(3, 4))
            ),
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        original = copy.deepcopy(results)
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            documents = [json.loads(java.dumps(result)) for result in results]
            for format_name in (*_FORMATS, *_FORMATS[::-1]):
                with self.assertRaisesRegex(
                    java.ExportError, f"{format_name}.*step 1.*UTF-16"
                ):
                    java.dumps(results[1], format=format_name)
                for index in (0, 2, 3, 4):
                    self.assertEqual(
                        java.dumps(results[index], format=format_name),
                        _export.envelope(
                            results[index], format_name=format_name
                        ),
                    )
            self.assertEqual(results, original)
        failed, bounded, missed, limited, completed = documents
        self.assertEqual(failed["phase"], "compile")
        self.assertIsNone(failed["capture"])
        self.assertTrue(failed["diagnostics"])
        self.assertEqual(bounded["status"], "completed")
        chunks, is_truncated = bounded["capture"]["stdout"]
        self.assertEqual("".join(chunks), "65")
        self.assertFalse(is_truncated)
        self.assertEqual(
            bounded["capture"]["steps"][0]["input"], ["upper_bound", 3, "byte"]
        )
        self.assertEqual(missed["capture"]["steps"], [])
        self.assertEqual(missed["guest_outcome"], ["success", None])
        self.assertEqual(missed["guest_exit_code"], 0)
        self.assertEqual(limited["reason"], "snapshot_limit")
        self.assertEqual(limited["capture"]["completeness"], "incomplete")
        self.assertEqual(len(limited["capture"]["steps"]), 1)
        capture = completed["capture"]
        self.assertEqual([step["step"] for step in capture["steps"]], [1, 2])
        self.assertEqual(capture["steps"][0]["visible_chunks"], [0, 0])
        self.assertEqual("".join(capture["stdout"][0]), "before")
        self.assertEqual("".join(capture["stderr"][0]), "after")

    def test_results(self) -> None:
        """Distinguishes misses, first-step stops and pre-guest failures."""
        with (
            tempfile.TemporaryDirectory() as folder,
            java.Session(java.SessionOptions(max_jvms=2)) as session,
        ):
            missing = pathlib.Path(folder) / "missing.jar"
            jobs = tuple(
                java.Job.from_text(_SOURCE, options=options)
                for options in (
                    java.TraceOptions(breakpoints=(99,)),
                    java.TraceOptions(breakpoints=(4,), max_trace_bytes=1),
                    java.TraceOptions(max_source_bytes=1),
                    java.TraceOptions(class_path=(missing,)),
                )
            )
            throwing = _SOURCE.replace(
                'System.err.print("after");', 'Integer.parseInt("bad");'
            )
            jobs += (java.Job.from_text(throwing),)
            singles = tuple(session.trace(job) for job in jobs)
            batch = session.trace_all(jobs)
        for results in (singles, batch):
            recorded = copy.deepcopy(results)
            for format_name in _FORMATS:
                empty, stopped, early, failed, exception = (
                    json.loads(
                        _export.envelope(result, format_name=format_name)
                    )
                    for result in results
                )
                self.assertEqual(results, recorded)
                sequence = "steps" if format_name == "modern" else "trace"
                for document in (empty, stopped):
                    self.assertEqual(document["trace"][sequence], [])
                    self.assertEqual(document["trace"]["code"], _SOURCE)
                    self.assertEqual(document["phase"], "trace")
                    self.assertEqual(document["stdout"], "before")
                    self.assertEqual(document["counters"]["stdoutBytes"], 6)
                self.assertIs(empty["complete"], True)
                self.assertEqual(empty["stderr"], "after")
                self.assertEqual(empty["counters"]["guestExitCode"], 0)
                self.assertIs(stopped["complete"], False)
                self.assertEqual(stopped["stopReason"], "trace_limit")
                self.assertEqual(stopped["counters"]["droppedSnapshots"], 1)
                self.assertNotIn("guestExitCode", stopped["counters"])
                self.assertEqual(stopped["stderr"], "")
                self.assertEqual(exception["status"], "failed")
                self.assertEqual(exception["stopReason"], "guest_exception")
                self.assertIs(exception["complete"], False)
                self.assertEqual(exception["trace"][sequence], [])
                self.assertEqual(exception["stdout"], "before")
                self.assertIn("NumberFormatException", exception["stderr"])
                self.assertIn(
                    "java.lang.NumberFormatException",
                    " ".join(exception["diagnostics"]),
                )
                self.assertEqual(
                    exception["diagnostics"], list(results[-1].diagnostics)
                )
                self.assertEqual(
                    exception["counters"]["guestExitCode"],
                    results[-1].guest_exit_code,
                )
                for document in (early, failed):
                    self.assertIsNone(document["trace"])
                    self.assertNotIn("stdoutBytes", document["counters"])
                    self.assertNotIn("stderrBytes", document["counters"])
                    self.assertNotIn("guestExitCode", document["counters"])
                self.assertEqual(early["phase"], "source")
                self.assertEqual(early["stopReason"], "source_limit")
                self.assertEqual(failed["phase"], "compile")
                self.assertEqual(failed["stopReason"], "class_path_error")
                self.assertEqual(
                    failed["classPathError"],
                    {
                        "entry": str(missing),
                        "path": str(missing.resolve()),
                        "reason": "not_found",
                    },
                )
