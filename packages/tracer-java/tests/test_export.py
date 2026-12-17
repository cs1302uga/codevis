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
            "name": ("declared", "String", True, ("ref", "7")),
        }
        bindings = {
            "this": ("ref", "self"),
            "alias": ("declared", "Object", False, ("ref", "7")),
            "missing": ("declared", "Run", None, ("null", "Run")),
        }
        objects = {
            "self": ("fields", "Run", fields),
            "7": ("string", "String", "shared"),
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
            row["heap_attrs"][str(owner)]["type"], ["Run", "String"]
        )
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
            objects["7"] = ("unavailable", "String")
            with self.assertRaisesRegex(ValueError, "heap record"):
                _export.envelope(result, format_name=format_name)
            objects["7"] = ("string", "String", "shared")
        dangling = copy.copy(result.capture.steps[0])
        dangling.objects = {"self": objects["self"]}
        result.capture.steps += (dangling,)
        result.context.counters.update(snapshotsCaptured=2, snapshotsRetained=2)
        for format_name in _FORMATS:
            with self.assertRaisesRegex(ValueError, "reference"):
                _export.envelope(result, format_name=format_name)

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
                    accumulate_breakpoints=should_accumulate,
                ),
            )
            for should_accumulate in (False, True)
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
                {"breakpoints": (4,), "accumulate_breakpoints": True},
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
