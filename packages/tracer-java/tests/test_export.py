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
