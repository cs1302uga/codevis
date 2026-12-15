"""Exercise Python and CLI paths with synthetic Java envelopes."""

import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import Any
from unittest import mock

import codevis_core as core
from codevis_core import native

import codevis
from codevis import cli

_MAIN = "public class Main { public static void main(String[] a) {} }"


class PreviewTest(unittest.TestCase):
    """Checks one execution per job without requiring Java on a CI runner."""

    def setUp(self) -> None:
        """Creates a source, stub engine and one committed observation."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(folder))
        # Windows can report an 8.3 alias for the temporary directory.
        self.root = pathlib.Path(folder).resolve(strict=True)
        self.file = self.root / "Main.java"
        self.file.write_text(_MAIN, encoding="utf-8")
        jar = self.root / "preview.jar"
        jar.write_bytes(b"synthetic")
        self.enterContext(
            mock.patch.dict(os.environ, CODEVIS_PREVIEW_JAR=str(jar))
        )
        self.enterContext(mock.patch("shutil.which", return_value="java"))
        self.launch = self.enterContext(mock.patch("subprocess.run"))
        self.launch.side_effect = self._engine
        self.returncode = 0
        self.response: dict[str, Any] = {
            "schemaVersion": 1,
            "format": "modern",
            "status": "completed",
            "complete": True,
            "stopReason": None,
            "diagnostics": ["compiler note"],
            "trace": {
                "format": "modern",
                "steps": [{"callStack": [], "stdout": "A"}],
            },
            "stdout": "A",
            "stderr": "",
            "counters": {},
            "limits": {
                "timeoutMillis": 30000,
                "snapshots": 1000,
                "outputBytes": 1048576,
                "heapObjects": 10000,
                "elements": 100000,
                "traceBytes": 67108864,
                "sourceBytes": 4194304,
                "sourceFiles": 256,
                "snapshotBytes": 8388608,
                "frames": 512,
                "threads": 64,
            },
        }

    def _engine(
        self, command: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess:
        """Records guest input while the temporary file still exists.

        Args:
            command: Actual process arguments.
            **kwargs: Process settings, including the source bundle.

        Returns:
            The synthetic engine response for this case.
        """
        name = next(
            s.split("=", 1)[1] for s in command if s.startswith("--stdin-file=")
        )
        self.stdin_file = pathlib.Path(name)
        self.guest_input = self.stdin_file.read_bytes()
        return subprocess.CompletedProcess(
            command, self.returncode, json.dumps(self.response).encode(), b""
        )

    def _cli(self, *args: str) -> tuple[int, bytes, str]:
        """Runs the console entry point with isolated streams.

        Args:
            *args: Command arguments following trace.

        Returns:
            Status, exact stdout bytes and diagnostics.
        """
        buf = io.BytesIO()
        output = io.TextIOWrapper(buf)
        error = io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["codevis", "trace", *args]),
            mock.patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(b"42\n"))
            ),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(error),
        ):
            try:
                status = cli.main()
            except SystemExit as exc:
                status = int(str(exc.code))
            output.flush()
            return status, buf.getvalue(), error.getvalue()

    def test_text_file_and_job(self) -> None:
        """Never reads a filename as source and freezes caller-owned lists."""
        codevis.trace("Main.java")
        self.assertEqual(self.launch.call_args.kwargs["input"], b"Main.java")
        codevis.trace_file("Main.java")
        self.assertIn(_MAIN.encode(), self.launch.call_args.kwargs["input"])
        self.assertFalse(
            any(
                s.startswith("--source-path")
                for s in self.launch.call_args.args[0]
            )
        )
        args = ["guest"]
        files = [self.file]
        job = codevis.Job.from_files(files, args=args)
        args.clear()
        files.clear()
        tracer = mock.Mock(
            return_value=codevis.TraceResult(None, (), "compile_error")
        )
        self.assertEqual(
            codevis.trace(job, tracer=tracer).failure, "compile_error"
        )
        tracer.assert_called_once_with(job)
        self.assertEqual(job.files, (self.file,))
        self.assertEqual(job.args, ("guest",))
        with self.assertRaises(TypeError):
            codevis.trace(job, stdin="")
        with self.assertRaises(ValueError):
            codevis.Job.from_files([])
        with self.assertRaises(FileNotFoundError):
            codevis.trace_file("missing.java")
        self.assertEqual(self.launch.call_count, 2)

    def test_equivalent_requests(self) -> None:
        """Compares native bytes, budgets, source roots and guest inputs."""
        self.response["limits"]["snapshots"] = 12
        options = codevis.TraceOptions(
            source_roots=[self.root], max_snapshots=12
        )
        args = ["--max-jobs-per-worker"]
        py = codevis.trace_file(
            self.file, stdin="42\n", args=args, options=options
        )
        self.assertFalse(py.cached)
        self.assertIsNotNone(py.trace)
        assert py.trace
        command = self.launch.call_args.args[0]
        self.assertFalse(self.stdin_file.exists())
        self.assertIn("--max-snapshots=12", command)
        self.assertIn(f"--source-path={self.root}", command)
        self.assertEqual(command[-2:], ["--", *args])
        self.assertEqual(self.guest_input, b"42\n")
        status, data, err = self._cli(
            "Main.java", "--stdin", "-", "--max-snapshots", "12", "--", *args
        )
        self.assertEqual(status, 0)
        self.assertIn(py.diagnostics[0], err)
        self.assertNotIn(b"compiler note", data)
        self.assertEqual(data, native.dumps(py.trace))
        self.assertEqual(self.guest_input, b"42\n")
        self.assertEqual(self.launch.call_args.args[0][:-3], command[:-3])
        self.assertEqual(self.launch.call_count, 2)

    def test_selection(self) -> None:
        """Honors package roots, explicit overrides and multi-file selection."""
        folder = self.root / "p"
        folder.mkdir()
        entry = folder / "Main.java"
        entry.write_text(
            "/* package other; */ package p; " + _MAIN, encoding="utf-8"
        )
        helper = folder / "Helper.java"
        helper.write_text("package p; class Helper {}", encoding="utf-8")
        argv = [str(helper), str(entry), "--main-class", "p.Main"]
        self.assertEqual(self._cli(*argv)[0], 0)
        self.assertIn(
            f"--source-path={self.root}", self.launch.call_args.args[0]
        )
        self.assertTrue(
            self.launch.call_args.kwargs["input"].startswith(
                b"// --- p/Main.java"
            )
        )
        self.assertEqual(self._cli(*argv, "--source-root", "p")[0], 0)
        command = self.launch.call_args.args[0]
        self.assertIn(f"--source-path={folder}", command)
        self.assertNotIn(f"--source-path={self.root}", command)
        self.assertEqual(
            self._cli(str(helper), str(entry), "--main-class", "p.Helper")[0], 2
        )
        self.assertEqual(self.launch.call_count, 2)

    def test_stops(self) -> None:
        """Keeps later output separate and never guesses a guest result."""
        for reason, stop in [
            ("timeout", "deadline"),
            ("snapshot_limit", "limit"),
            ("guest_exception", None),
            ("unexpected", "tracer_failure"),
        ]:
            with self.subTest(reason=reason):
                self.response.update(
                    status="failed",
                    complete=False,
                    stopReason=reason,
                    stdout="AB",
                    diagnostics=["ExampleError"],
                )
                status, data, err = self._cli("Main.java", "-o", "-")
                self.assertEqual(status, 1)
                self.assertIn(reason, err)
                trace = core.loads(data)
                self.assertEqual(trace.stop_reason, stop)
                self.assertEqual(trace.output("stdout", 1), "A")
                self.assertEqual(trace.output("stdout"), "AB")
                self.assertEqual(
                    trace.guest_outcome.kind,
                    "uncaught_exception" if stop is None else "unknown",
                )
                self.assertEqual(
                    trace.render_decision(),
                    core.RenderDecision.NEEDS_PERMISSION,
                )

    def test_output(self) -> None:
        """Protects existing files, refuses loss and saves one native copy."""
        target = pathlib.Path("a file.json")
        target.write_bytes(b"original")
        argv = ["Main.java", "-o", str(target)]
        self.assertEqual(self._cli(*argv)[0], 3)
        self.assertEqual(
            self._cli("Main.java", "-o", "Main.java", "--force")[0], 3
        )
        self.assertEqual(
            self._cli("Main.java", "--max-jobs-per-worker", "2")[0], 2
        )
        self.assertEqual(self._cli("Main.java", "--timeout-ms", "0")[0], 2)
        self.launch.assert_not_called()
        self.response.update(
            status="stopped", complete=False, stopReason="timeout"
        )
        argv.extend(["--force", "--format", "modern"])
        status, data, err = self._cli(*argv)
        self.assertEqual((status, data), (3, b""))
        self.assertIn("deadline", err)
        self.assertEqual(target.read_bytes(), b"original")
        (recovery,) = self.root.glob("*.trace.json")
        self.assertEqual(core.load(recovery).stop_reason, "deadline")
        self.assertEqual(self.launch.call_count, 1)
        status, data, err = self._cli(*argv, "--allow-lossy")
        self.assertEqual((status, data), (1, b""))
        self.assertIn("deadline", err)
        self.assertEqual(
            json.loads(target.read_bytes()), self.response["trace"]
        )

    def test_failures(self) -> None:
        """Distinguishes compiler, protocol and configuration errors."""
        self.response.update(
            status="failed",
            complete=False,
            trace=None,
            stopReason="compile_error",
            diagnostics=["bad source"],
        )
        status, data, err = self._cli("Main.java", "-o", "result.json")
        self.assertEqual((status, data), (1, b""))
        self.assertIn("bad source", err)
        self.assertFalse(pathlib.Path("result.json").exists())
        self.response["limits"]["timeoutMillis"] = 0
        self.assertEqual(codevis.trace("Main.java").failure, "tracer_failure")
        with mock.patch.dict(os.environ, CODEVIS_PREVIEW_JAR=""):
            self.assertEqual(self._cli("Main.java")[0], 2)
        self.assertEqual(self.launch.call_count, 2)

    def test_conflicting_outcomes(self) -> None:
        """Rejects malformed stops and distrusts a failed engine's success."""
        self.returncode = 1
        result = codevis.trace(_MAIN)
        self.assertEqual(result.failure, "tracer_failure")
        assert result.trace
        self.assertFalse(result.trace.cache_eligible)
        self.assertEqual(result.trace.guest_outcome.kind, "unknown")
        self.response["stopReason"] = 2
        malformed = codevis.trace(_MAIN)
        self.assertIsNone(malformed.trace)
        self.assertEqual(malformed.failure, "tracer_failure")

    def test_truncated_stream(self) -> None:
        """Retains late output and excludes the JVM notice from guest text."""
        self.response.update(
            status="stopped",
            complete=False,
            stopReason="output_limit",
            stdout="AB",
            stderr="Picked up JAVA_TOOL_OPTIONS: -Xmx512m\n",
            counters={"stdoutBytes": 1048576, "stderrBytes": 38},
        )
        result = codevis.trace(_MAIN)
        assert result.trace
        self.assertTrue(result.trace.stdout.truncated)
        self.assertFalse(result.trace.stderr.truncated)
        self.assertEqual(result.trace.output("stderr"), "")
        self.assertEqual(result.trace.output("stdout", 1), "A")
        self.assertEqual(result.trace.output("stdout"), "AB")
