"""Exercise the standalone API against an installed full JDK."""

import concurrent.futures
import contextlib
import copy
import os
import pathlib
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from typing import Any
from unittest import mock

import codevis_tracer_java as java
from codevis_tracer_java import (
    _debug,
    _frames,
    _model,
    _run,
    _source,
    _supervisor,
    _wire,
)

_SOURCE = """public class Demo {
    static int twice(int value) {
        return 2 * value;
    }
    public static void main(String[] args) {
        int sum = twice(5) + twice(6);
        System.out.print(sum);
    }
}
"""
_NESTED = """public class Demo {
    public static void main(String[] args) {
        if (args.length == 0) {
            main(new String[]{"inner"});
            throw new IllegalStateException();
        }
    }
}
"""
_EXIT = """public class Exit {
    public static void main(String[] args) {
        System.out.print("same");
        if (args[0].equals("throw")) throw new IllegalArgumentException();
        if (!args[0].isEmpty()) System.exit(Integer.parseInt(args[0]));
    }
}
"""
_READ_LOOP = """import java.io.*;
import java.nio.charset.StandardCharsets;
public class ReadLoop {
    public static void main(String[] args) throws Exception {
        var reader = new BufferedReader(
            new InputStreamReader(System.in, StandardCharsets.UTF_8));
        int[] numbers = {0};
        for (int index = 1; index <= 2; index++) {
            String line = reader.readLine().repeat(32);
            numbers[0] = index;
            System.out.print(index);
            System.err.print(index);
        }
    }
}
"""
_ALL = java.TraceOptions(all_breakpoints=True)
_SCOPES = r"""public class Scopes {
    public static void main(final String[] args) {
        String text = "shared";
        {
            f\u0069nal Object view = text;
            System.out.print(view);
        }
        {
            /* final */ Object view = text;
            System.out.print(view);
        }
    }
}
"""


_REASONS_BY_BUDGET = {
    "timeout_ms": ("source_analysis_timeout", "timeout"),
    "max_snapshots": ("snapshot_limit",),
    "max_output_bytes": ("output_limit",),
    "max_heap_objects": ("heap_limit",),
    "max_elements": ("element_limit",),
    "max_trace_bytes": ("trace_limit",),
    "max_source_bytes": ("source_limit",),
    "max_source_files": ("source_file_limit",),
    "max_snapshot_bytes": ("snapshot_byte_limit",),
    "max_frames": ("frame_limit",),
    "max_threads": ("thread_limit",),
}


class Admission(unittest.TestCase):
    """Checks validation and control flow without starting a JVM."""

    def test_missing_list_sentinel(self) -> None:
        """Refuses to guess the length when the JDK marker is unavailable."""
        vm = mock.Mock()
        frames = _frames.Frames(vm, {"type_style": "simple"})
        field_by_signature = {
            ("e0", "Ljava/lang/Object;"): 3,
            ("e1", "Ljava/lang/Object;"): 4,
        }
        vm.command.return_value = _source.Reader(_wire.integer(0))
        with mock.patch.object(
            frames, "_platform_fields", return_value=field_by_signature
        ):
            frames._expand([(1, 2, "Ljava/util/ImmutableCollections$List12;")])
        self.assertEqual(
            frames.objects,
            {"1": ("unavailable", "ImmutableCollections$List12")},
        )
        self.assertEqual(frames.elements, 0)
        vm.command.assert_called_once_with(
            1, 2, _wire.string("Ljava/util/ImmutableCollections;")
        )

    def test_array_list_layout(self) -> None:
        """Leaves a list opaque for missing fields or insufficient storage."""
        vm = mock.Mock(object_id_bytes=4)
        frames = _frames.Frames(vm, {})
        frames.objects["1"] = ("unavailable", "java.util.ArrayList")
        field_by_signature = {
            ("size", "I"): 3,
            ("elementData", "[Ljava/lang/Object;"): 4,
        }
        reply = _source.Reader(struct.pack(">cIcI", b"I", 2, b"[", 5))
        vm.command.return_value = _source.Reader(_wire.integer(1))
        with (
            mock.patch.object(
                frames, "_platform_fields", side_effect=({}, field_by_signature)
            ),
            mock.patch.object(frames, "_field_values", return_value=reply),
            mock.patch.object(
                frames,
                "reference_type",
                return_value=(6, "[Ljava/lang/Object;"),
            ),
        ):
            for _ in range(2):
                frames._expand([(1, 2, "Ljava/util/ArrayList;")])
                self.assertEqual(
                    frames.objects,
                    {"1": ("unavailable", "java.util.ArrayList")},
                )
        vm.command.assert_called_once_with(13, 1, _wire.integer(5))

    def test_input_bound_unavailable(self) -> None:
        """Reports missing evidence and rejects nonsequential offsets."""
        submission = mock.Mock(options=java.SessionOptions().resolve(None))
        for invalid_offset_bytes in (1, 6):
            guest = _run.Guest(submission, mock.Mock(), mock.Mock(), 0.0)
            stream = mock.Mock()
            stream.tell.side_effect = [2, OSError(), 3, invalid_offset_bytes, 5]
            guest._stdin = stream
            guest._stdin_size_bytes = 5
            self.assertEqual(guest._input_cursor(), ("upper_bound", 2, "byte"))
            self.assertEqual(guest._input_cursor(), ("unknown", None, None))
            self.assertEqual(guest._input_cursor(), ("upper_bound", 3, "byte"))
            self.assertEqual(guest._input_cursor(), ("unknown", None, None))
            self.assertEqual(guest._input_cursor(), ("unknown", None, None))

    def test_incomplete_map(self) -> None:
        """An inconsistent entry chain retains no members or slot charges."""
        connection = mock.Mock(
            spec=_wire.Connection, object_id_bytes=4, field_id_bytes=4
        )
        options = java.SessionOptions(max_elements=5).resolve(None)
        frames = _frames.Frames(connection, options)
        frames.elements = 1
        frames._platform_layouts[1] = {
            ("head", _frames._ENTRY): 1,
            ("size", "I"): 2,
        }
        frames._platform_layouts[2] = {
            ("after", _frames._ENTRY): 3,
            ("key", _frames._OBJECT): 4,
            ("value", _frames._OBJECT): 5,
        }
        # The map reports two entries, but the first node has no successor.
        connection.command.side_effect = [
            _source.Reader(struct.pack(">IcIcI", 2, b"L", 10, b"I", 2)),
            _source.Reader(
                struct.pack(">IcIcIcI", 3, b"L", 0, b"s", 11, b"L", 12)
            ),
        ]
        previous_bytes = frames.minimum_bytes
        pending = []
        with mock.patch.object(
            frames, "reference_type", return_value=(2, _frames._ENTRY)
        ):
            record = frames._collection(9, 1, _frames._LINKED_MAP, pending)
        self.assertEqual(record, ("unavailable", "java.util.LinkedHashMap"))
        self.assertEqual(pending, [])
        self.assertEqual(frames.objects, {})
        self.assertEqual(frames.elements, 1)
        self.assertEqual(frames.minimum_bytes, previous_bytes)
        frames._charge(4)
        self.assertEqual(frames.elements, 5)

    def test_inheritance(self) -> None:
        """Keeps omission, explicit disabling and defaults distinct."""
        builtins = java.SessionOptions().resolve(None)
        for key, default in builtins.items():
            if key == "max_jvms" or not (
                key.startswith("max_") or key == "timeout_ms"
            ):
                continue
            opts = java.SessionOptions(**{key: default * 2})
            self.assertEqual(opts.resolve(None)[key], default * 2)
            for limit in (None, default):
                resolved = opts.resolve(java.TraceOptions(**{key: limit}))
                self.assertEqual(resolved, builtins | {key: limit})
            for bad in (0, -1, True, 0.5):
                with self.assertRaises((ValueError, TypeError)):
                    java.TraceOptions(**{key: bad})
        with self.assertRaises(TypeError):
            java.TraceOptions(max_jvms=1)

    def test_retention_options(self) -> None:
        """Rejects ambiguous retention modes before the job starts."""
        for settings in (
            {"keep": "last", "breakpoints": (3,)},
            {"keep": "latest"},
            {"keep": "latest", "all_breakpoints": True, "breakpoints": (3,)},
            {"keep": "latest", "multithread": True, "breakpoints": (3,)},
        ):
            with self.assertRaisesRegex(ValueError, "keep"):
                java.TraceOptions(**settings)
        with self.assertRaisesRegex(TypeError, "keep"):
            java.TraceOptions(accumulate_breakpoints=False)

    def test_heap_options(self) -> None:
        """Rejects invalid heap limits and directs callers to named roles."""
        names = ("compiler_heap_mib", "worker_heap_mib", "guest_heap_mib")
        for name in names:
            for invalid in (None, True, 1.5):
                with self.assertRaisesRegex(TypeError, name):
                    java.SessionOptions(**{name: invalid})
            for invalid_mib in (0, -1):
                with self.assertRaisesRegex(ValueError, name):
                    java.SessionOptions(**{name: invalid_mib})
        for name in ("compiler_heap_mib", "worker_heap_mib"):
            with self.assertRaisesRegex(TypeError, name):
                java.SessionOptions(**{name: "jvm-default"})
        with self.assertRaisesRegex(TypeError, "compiler_heap_mib"):
            java.TraceOptions(compiler_heap_mib="jvm-default")
        for overrides in ({}, {"guest_heap_mib": 256}):
            with self.assertRaises(TypeError) as rejected:
                java.TraceOptions(heap_mib=512, **overrides)
            for name in names:
                self.assertIn(name, str(rejected.exception))

    def test_disable_one_budget(self) -> None:
        """Disabling one budget leaves every other finite limit intact."""
        defaults = java.SessionOptions().resolve(None)
        self.assertEqual(set(_REASONS_BY_BUDGET), set(_model.LIMITS))
        for name in _REASONS_BY_BUDGET:
            disabled = java.TraceOptions(**{name: None})
            restored = java.TraceOptions(**{name: 3})
            other = (
                "max_output_bytes"
                if name == "max_snapshots"
                else "max_snapshots"
            )
            changes = {name: None, other: 1}
            for overrides in ({}, {name: 2}, {name: None}):
                with self.subTest(name=name, overrides=overrides):
                    settings = java.SessionOptions(**overrides)
                    self.assertEqual(
                        settings.resolve(None), defaults | overrides
                    )
                    self.assertEqual(
                        settings.resolve(java.TraceOptions(**changes)),
                        defaults | changes,
                    )
                    self.assertEqual(
                        settings.resolve(disabled), defaults | {name: None}
                    )
                    self.assertEqual(
                        settings.resolve(restored), defaults | {name: 3}
                    )
            for option_type in (java.SessionOptions, java.TraceOptions):
                for invalid in (0, -1, False, True, 1.5, "1"):
                    error_type = (
                        ValueError if type(invalid) is int else TypeError
                    )
                    with self.assertRaisesRegex(error_type, name):
                        option_type(**{name: invalid})

    def test_oversized_string_header(self) -> None:
        """Stops on a valid oversized string header without reading its body."""
        transport = mock.Mock()
        transport.recv.side_effect = [
            b"JDWP-Handshake",
            struct.pack(">IIBH", 31, 1, 128, 0),
            struct.pack(">5I", 8, 8, 8, 8, 8),
            struct.pack(">IIBH", 70_000_015, 2, 128, 0),
        ]
        connection = _wire.Connection(transport, lambda: None)
        frames = _frames.Frames(connection, java.SessionOptions().resolve(None))
        with (
            mock.patch.object(
                frames, "reference_type", return_value=(2, "Ljava/lang/String;")
            ),
            self.assertRaisesRegex(_model.StopError, "snapshot_byte_limit"),
        ):
            frames._value(
                _source.Reader(struct.pack(">Q", 1)),
                "s",
                "Ljava/lang/String;",
                [],
            )
        self.assertEqual(transport.recv.call_count, 4)

    def test_validation(self) -> None:
        """Rejects an entire batch before compilation if a file vanished."""
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            java.Session() as session,
        ):
            path = pathlib.Path(temp_dir) / "Demo.java"
            path.write_text(_SOURCE, encoding="utf-8")
            job = java.Job.from_file(path)
            path.unlink()
            with mock.patch.object(_supervisor, "Process") as launch:
                with self.assertRaises(FileNotFoundError):
                    session.trace_all([java.Job.from_text(_SOURCE), job])
                with self.assertRaises(ValueError):
                    session.breakpoints(
                        java.Job.from_text(
                            _SOURCE,
                            options=java.TraceOptions(all_breakpoints=False),
                        )
                    )
                with self.assertRaises(java.DiscoveryError) as failed:
                    session.breakpoints(
                        java.Job.from_text("// --- ../Out.java ---\n" + _SOURCE)
                    )
                self.assertEqual(
                    failed.exception.result.reason, "compile_error"
                )
                launch.assert_not_called()
        session.close()
        with self.assertRaises(RuntimeError):
            session.trace(java.Job.from_text(_SOURCE))


class Live(unittest.TestCase):
    """Checks independent trusted guest runs and suspended observations."""

    def test_missing_class_path(self) -> None:
        """Reports the first missing dependency even if the guest ignores it."""
        with (
            tempfile.TemporaryDirectory() as folder,
            contextlib.chdir(folder),
            java.Session(java.SessionOptions(max_jvms=1)) as session,
        ):
            entries = (pathlib.Path.cwd(), "./absent.jar", "later.jar")
            library = pathlib.Path("lib")
            library.touch()
            wildcard = java.Job.from_text(
                _SOURCE, options=java.TraceOptions(class_path=("lib/*",))
            )
            missing = java.Job.from_text(
                _SOURCE, options=java.TraceOptions(class_path=entries)
            )
            oversized = java.Job.from_text(
                _SOURCE,
                options=java.TraceOptions(
                    class_path=entries, max_source_bytes=1
                ),
            )
            with mock.patch.object(
                _supervisor, "Process", side_effect=AssertionError("launch")
            ) as launch:
                with self.assertRaises(java.DiscoveryError) as failure:
                    session.breakpoints(missing)
                single = session.trace(missing)
                batched, stopped = session.trace_all((missing, oversized))
                self.assertEqual(
                    session.trace(wildcard).reason, "class_path_error"
                )
                launch.assert_not_called()
            self.assertEqual(stopped.reason, "source_limit")
            self.assertIsNone(stopped.context.class_path_error)
            self.assertEqual(batched, single)
            library.unlink()
            library.mkdir()
            failed, completed = session.trace_all((missing, wildcard))
            for result in (failure.exception.result, single, failed):
                self.assertEqual(result.status, "failed")
                self.assertEqual(result.phase, "compile")
                self.assertEqual(result.reason, "class_path_error")
                self.assertIn("./absent.jar", " ".join(result.diagnostics))
                self.assertIsNone(result.capture)
                self.assertEqual(result.context.uncaptured_output, ("", ""))
                self.assertIsNone(result.guest_outcome)
                self.assertIsNone(result.guest_exit_code)
                self.assertEqual(
                    result.context.class_path_error,
                    {
                        "entry": "./absent.jar",
                        "path": str(pathlib.Path.cwd() / "absent.jar"),
                        "reason": "not_found",
                    },
                )
                self.assertEqual(result.context.limits, _model.LIMITS)
                self.assertEqual(
                    result.context.counters,
                    {
                        "snapshotsCaptured": 0,
                        "snapshotsRetained": 0,
                        "retainedBytes": 0,
                        "droppedSnapshots": 0,
                        "elapsedMillis": 0,
                        "stdoutBytes": None,
                        "stderrBytes": None,
                    },
                )
            self.assertEqual(completed.status, "completed")
            self.assertIsNone(completed.context.class_path_error)
            assert completed.capture
            self.assertEqual("".join(completed.capture.stdout[0]), "22")

    def test_discovery(self) -> None:
        """Discovers line tables without loading submitted classes."""
        source = """public class Probe {
    static {
        try {
            java.nio.file.Files.writeString(
                java.nio.file.Path.of(System.getProperty("marker")), "hit");
        } catch (Exception e) { throw new RuntimeException(e); }
    }
    public static void main(String[] args) { }
}
"""
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            java.Session() as session,
        ):
            marker = pathlib.Path(temp_dir) / "written"
            job = java.Job.from_text(source)
            with mock.patch.dict(
                os.environ, {"JAVA_TOOL_OPTIONS": f'-Dmarker="{marker}"'}
            ):
                with mock.patch.object(
                    _supervisor, "Process", wraps=_supervisor.Process
                ) as launch:
                    locs = session.breakpoints(job)
                self.assertEqual(launch.call_count, 1)
                args = launch.call_args.args[0]
                self.assertEqual(pathlib.Path(args[0]).stem, "javac")
                self.assertIn("-proc:none", args)
                self.assertEqual(args[args.index("-processorpath") + 1], "")
                self.assertIn(("Probe.java", 8), locs)
                self.assertFalse(marker.exists())
                self.assertEqual(session.trace(job).status, "completed")
                self.assertEqual(marker.read_bytes(), b"hit")

    def test_selected_history(self) -> None:
        """Keeps committed hits in execution order across source files."""
        source = """// --- A.java ---
public class A {
    static void print() {
        System.out.print("a");
    }
    public static void main(String[] args) {
        print(); B.print(); print(); System.out.print("!");
    }
}
// --- B.java ---
class B {
    static void print() {
        System.out.print("b");
    }
}
"""
        jobs = [
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(3, "A.java:3"), **settings
                ),
            )
            for settings in (
                {"max_snapshots": 3},
                {"keep": "latest"},
                {"keep": "latest", "max_snapshots": 2},
            )
        ]
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            history, latest, limited = session.trace_all(jobs)
        self.assertEqual(history.context.selection, "accumulated")
        self.assertEqual(latest.context.selection, "latest")
        self.assertEqual(limited.reason, "snapshot_limit")
        for result, expected_files, prefixes in (
            (history, ["A.java", "B.java", "A.java"], ["", "a", "ab"]),
            (latest, ["B.java", "A.java"], ["a", "ab"]),
            (limited, ["A.java", "B.java"], ["", "a"]),
        ):
            with self.subTest(status=result.status, files=expected_files):
                capture = result.capture
                assert capture
                counters = result.context.counters
                is_limited = result is limited
                self.assertEqual(
                    result.status, "stopped" if is_limited else "completed"
                )
                self.assertEqual(
                    counters["snapshotsCaptured"], 2 if is_limited else 3
                )
                self.assertEqual(counters["snapshotsRetained"], len(prefixes))
                self.assertEqual(
                    "".join(capture.stdout[0]), "ab" if is_limited else "aba!"
                )
                for step, path, prefix in zip(
                    capture.steps, expected_files, prefixes, strict=True
                ):
                    self.assertEqual(step.cause, ("line_step",))
                    self.assertEqual(step.threads[0][1][-1][3:], (path, 3))
                    self.assertEqual(
                        "".join(capture.stdout[0][: step.visible_chunks[0]]),
                        prefix,
                    )

    def test_selected_throw(self) -> None:
        """An exception preserves the breakpoint on the throwing line."""
        source = """public class Fail {
    public static void main(String[] args) {
        throw new IllegalStateException();
    }
}
"""
        for settings in ({}, {"keep": "latest"}):
            result = java.trace(
                source,
                options=java.TraceOptions(breakpoints=(3,), **settings),
            )
            self.assertEqual(result.reason, "guest_exception")
            assert result.capture
            self.assertEqual(
                [step.cause for step in result.capture.steps],
                [("line_step",), ("exception",)],
            )

    def test_order(self) -> None:
        """Separates invocation lifetimes, local values and output prefixes."""
        result = java.trace(_SOURCE, options=_ALL)
        self.assertEqual(result.status, "completed", result.diagnostics)
        capture = result.capture
        assert capture
        calls = [step.threads[0][1] for step in capture.steps]
        self.assertEqual([f[-1][4] for f in calls], [6, 3, 3, 7, 8, 8])
        self.assertEqual(len({f[0][0] for f in calls}), 1)
        self.assertNotEqual(calls[1][-1][0], calls[2][-1][0])
        self.assertEqual(
            calls[2][-1][2]["value"],
            ("declared", "int", False, ("primitive", "int", 6)),
        )
        self.assertEqual(
            calls[3][-1][2]["sum"],
            ("declared", "int", False, ("primitive", "int", 22)),
        )
        self.assertEqual(
            capture.steps[-1].cause, ("method_exit", calls[0][0][0], True)
        )
        self.assertEqual(
            [
                "".join(capture.stdout[0][: s.visible_chunks[0]])
                for s in capture.steps
            ],
            [""] * 4 + ["22", "22"],
        )
        self.assertEqual(result.guest_exit_code, 0)

    def test_worker_retirement(self) -> None:
        """Counts analyzed jobs and preserves the last worker result."""
        bundle = (
            "// --- Scopes.java ---\n"
            + _SCOPES
            + "// --- Extra.java ---\nfinal class Extra {}"
        )
        first = java.Job.from_text(
            bundle, options=java.TraceOptions(breakpoints=(6,))
        )
        changed = java.Job.from_text(
            _SCOPES.replace(r"f\u0069nal Object", "Object"),
            options=java.TraceOptions(breakpoints=(6,), compiler_heap_mib=256),
        )
        plain = java.Job.from_text(_SOURCE)
        settings = java.SessionOptions(max_jvms=2, worker_max_requests=2)
        workers = []
        launch = _supervisor.Process

        def observe(command: list, **options: Any) -> subprocess.Popen:
            """Tracks the parser processes launched by this session.

            Args:
                command: Process arguments.
                **options: Original launch settings.

            Returns:
                The live child process.
            """
            process = launch(command, **options)
            if any(str(arg).endswith("_declarations.py") for arg in command):
                workers.append(process)
            return process

        with (
            mock.patch.object(_supervisor, "Process", observe),
            java.Session(settings) as session,
        ):
            original = session.trace(first)
            (worker,) = workers
            self.assertIsNone(worker.poll())
            self.assertTrue(session.breakpoints(java.Job.from_text(_SCOPES)))
            self.assertEqual(session.trace(plain).status, "completed")
            self.assertIsNone(worker.poll())
            (updated,) = session.trace_all([changed])
            self.assertEqual(workers, [worker])
            self.assertIsNotNone(worker.returncode)
            replacement = session.trace(first)
            self.assertEqual(len(workers), 2)
            self.assertIsNone(workers[1].poll())
        self.assertIsNotNone(workers[1].returncode)
        for result in (original, updated, replacement):
            self.assertEqual(result.status, "completed", result.diagnostics)
            self.assertEqual(result.label_quality, "resolved")
            assert result.capture
            (step,) = result.capture.steps
            binding_by_name = step.threads[0][1][-1][2]
            self.assertIs(binding_by_name["view"][2], result is not updated)
            self.assertEqual("".join(result.capture.stdout[0]), "sharedshared")

    def test_heap_limits(self) -> None:
        """Measures independent JVM maxima for discovery and tracing."""
        launch = _supervisor.Process
        option_names = {
            "JAVA_TOOL_OPTIONS",
            "_JAVA_OPTIONS",
            "JDK_JAVA_OPTIONS",
        }

        def observe(command: list, **options: Any) -> subprocess.Popen:
            """Logs the configured maximum without changing heap selection.

            Args:
                command: Original compiler, parser or guest arguments.
                **options: Settings for this child process.

            Returns:
                The live process with a private HotSpot diagnostic log.
            """
            role = pathlib.Path(command[0]).stem
            if any(
                str(argument).endswith("_declarations.py")
                for argument in command
            ):
                role = "parser"
            log = pathlib.Path(directory) / f"{len(logs)}.log"
            logs.append((role, log))
            diagnostic = f"-Xlog:gc+heap=debug:file={log}"
            environment = options.get("env", os.environ)
            if role == "java":
                self.assertTrue(option_names.isdisjoint(environment))
                guest_flags.append(
                    [
                        argument
                        for argument in command
                        if str(argument).startswith(
                            ("-Xmx", "-XX:MaxHeap", "-XX:MaxRAM")
                        )
                    ]
                )
                command = [command[0], diagnostic, *command[1:]]
            else:
                options["env"] = {
                    **environment,
                    "JAVA_TOOL_OPTIONS": f'"{diagnostic}"',
                }
            return launch(command, **options)

        inherited = java.TraceOptions()
        larger = java.TraceOptions(compiler_heap_mib=1024)
        automatic = java.TraceOptions(guest_heap_mib="jvm-default")
        capped = java.TraceOptions(guest_heap_mib=256)
        # The first two compiler maxima cover inherited and overridden
        # discovery. The remaining maxima correspond to the trace jobs.
        # A guest maximum of None means the JVM chooses its own limit.
        cases = (
            (
                {},
                (inherited, larger, inherited),
                (512, 1024, 512, 1024, 512),
                512,
                (512, 512, 512),
            ),
            (
                {"worker_heap_mib": 256},
                (inherited,),
                (512, 1024, 512),
                256,
                (512,),
            ),
            (
                {"compiler_heap_mib": 768, "worker_heap_mib": 384},
                (inherited, larger, inherited),
                (768, 1024, 768, 1024, 768),
                384,
                (512, 512, 512),
            ),
            (
                {"guest_heap_mib": 768},
                (inherited, automatic, inherited),
                (512, 1024, 512, 512, 512),
                512,
                (768, None, 768),
            ),
            (
                {"guest_heap_mib": "jvm-default"},
                (inherited, capped, inherited),
                (512, 1024, 512, 512, 512),
                512,
                (None, 256, None),
            ),
        )
        for settings, overrides, compilers_mib, worker_mib, guests_mib in cases:
            logs = []
            guest_flags = []
            with (
                self.subTest(settings=settings),
                tempfile.TemporaryDirectory() as directory,
                mock.patch.dict(os.environ),
            ):
                for name in option_names:
                    os.environ.pop(name, None)
                defaults = java.SessionOptions(max_jvms=2, **settings)
                with (
                    java.Session(defaults) as session,
                    mock.patch.object(_supervisor, "Process", observe),
                ):
                    for discovery_options in (inherited, larger):
                        discovery = java.Job.from_text(
                            _SCOPES, options=discovery_options
                        )
                        self.assertIn(
                            ("Scopes.java", 6), session.breakpoints(discovery)
                        )
                    for options in overrides:
                        result = session.trace(
                            java.Job.from_text(_SCOPES, options=options)
                        )
                        self.assertEqual(
                            result.status, "completed", result.diagnostics
                        )
                        self.assertEqual(result.label_quality, "resolved")
                self.assertEqual(
                    guest_flags,
                    [
                        [] if cap_mib is None else [f"-Xmx{cap_mib}m"]
                        for cap_mib in guests_mib
                    ],
                )
                bytes_by_role = {"javac": [], "parser": [], "java": []}
                for role, log in logs:
                    heap_match = re.search(
                        rb"Maximum heap (\d+)", log.read_bytes()
                    )
                    self.assertIsNotNone(heap_match, role)
                    assert heap_match
                    bytes_by_role[role].append(int(heap_match[1]))
                self.assertEqual(
                    bytes_by_role["parser"], [worker_mib * 1024**2]
                )
                self.assertEqual(
                    bytes_by_role["javac"],
                    [cap_mib * 1024**2 for cap_mib in compilers_mib],
                )
                for maximum_bytes, cap_mib in zip(
                    bytes_by_role["java"], guests_mib, strict=True
                ):
                    if cap_mib is None:
                        self.assertGreater(maximum_bytes, 0)
                    else:
                        self.assertEqual(maximum_bytes, cap_mib * 1024**2)

    def test_single_slot(self) -> None:
        """Discovery and a batch both progress after a suspended guest."""
        settings = java.SessionOptions(max_jvms=1, timeout_ms=60_000)
        labelled = java.Job.from_text(
            _SCOPES, options=java.TraceOptions(breakpoints=(6,))
        )
        plain = java.Job.from_text(_SOURCE)
        guest_ready = threading.Event()
        contention_seen = threading.Event()
        barrier = threading.Barrier(3, action=contention_seen.set, timeout=15)
        snapshot = _debug.Recording._snapshot
        launch = _supervisor.Process
        launch_lock = threading.Lock()
        children = []
        roles = []

        def hold(recording: _debug.Recording, event: _wire.Event) -> None:
            """Keeps the first guest suspended until both callers contend.

            Args:
                recording: Guest recording at a debugger stop.
                event: Event that triggered the snapshot.
            """
            snapshot(recording, event)
            if event.kind == 2 and not contention_seen.is_set():
                guest_ready.set()
                barrier.wait()

        def enter() -> None:
            """Acquires the slot after both contenders find it occupied."""
            if guest_ready.is_set() and not contention_seen.is_set():
                self.assertFalse(slots.acquire(blocking=False))
                self.assertEqual(roles, ["javac", "parser", "java"])
                self.assertIsNone(children[-1].poll())
                barrier.wait()
            self.assertTrue(slots.acquire(timeout=30))

        def observe(command: list, **options: Any) -> subprocess.Popen:
            """Requires the previous child to be reaped before each launch.

            Args:
                command: Process arguments.
                **options: Original launch settings.

            Returns:
                The live child process.
            """
            with launch_lock:
                if children:
                    self.assertIsNotNone(children[-1].returncode, roles)
                role = pathlib.Path(command[0]).stem
                if any(
                    str(arg).endswith("_declarations.py") for arg in command
                ):
                    role = "parser"
                roles.append(role)
                child = launch(command, **options)
                children.append(child)
                return child

        session = java.Session(settings)
        slots = session._slots
        with (
            session,
            mock.patch.object(_supervisor, "Process", observe),
            mock.patch.object(_debug.Recording, "_snapshot", hold),
            mock.patch.object(session, "_slots") as admission,
            concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool,
        ):
            admission.__enter__.side_effect = enter
            admission.__exit__.side_effect = slots.__exit__
            single = pool.submit(session.trace, labelled)
            self.assertTrue(guest_ready.wait(15))
            discovery = pool.submit(
                session.breakpoints, java.Job.from_text(_SCOPES)
            )
            batch = pool.submit(session.trace_all, [plain, labelled])
            single_result = single.result(timeout=30)
            self.assertIn(("Scopes.java", 6), discovery.result(timeout=30))
            plain_result, labelled_result = batch.result(timeout=30)
            self.assertIsNotNone(children[-1].returncode)
            self.assertCountEqual(
                roles, ["javac"] * 4 + ["parser"] * 2 + ["java"] * 3
            )
        for result, quality, output in (
            (single_result, "resolved", "sharedshared"),
            (plain_result, None, "22"),
            (labelled_result, "resolved", "sharedshared"),
        ):
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            self.assertEqual(result.label_quality, quality)
            self.assertEqual("".join(result.capture.stdout[0]), output)

    def test_concurrent_workers(self) -> None:
        """Each concurrent worker retires after its own second request."""
        settings = java.SessionOptions(max_jvms=4, worker_max_requests=2)
        job = java.Job.from_text(
            _SCOPES, options=java.TraceOptions(breakpoints=(6,))
        )
        exchange = _run.DeclarationWorker._exchange
        barrier = threading.Barrier(2, timeout=15)
        processes = []

        def overlap(worker: _run.DeclarationWorker, request: bytes) -> bytes:
            """Holds both workers until each owns a different request.

            Args:
                worker: Parser assigned to this request.
                request: Encoded source map.

            Returns:
                The actual worker response.
            """
            processes.append(worker._process)
            barrier.wait()
            return exchange(worker, request)

        with (
            java.Session(settings) as session,
            mock.patch.object(_run.DeclarationWorker, "_exchange", overlap),
        ):
            first = session.trace_all([job, job])
            self.assertEqual(len(set(processes)), 2)
            self.assertTrue(all(child.poll() is None for child in processes))
            second = session.trace_all([job, job])
            self.assertCountEqual(processes[:2], processes[2:])
            self.assertTrue(
                all(child.returncode is not None for child in processes)
            )
        for result in (*first, *second):
            self.assertEqual(result.status, "completed", result.diagnostics)
            self.assertEqual(result.label_quality, "resolved")

    def test_label_allowance(self) -> None:
        """Four simultaneous analyses resolve on fresh and reused workers."""
        bundle = """// --- Names.java ---
import java.util.List;
public class Names {
    public static void main(String[] args) {
        List<String> names = List.of("book");
        Show.print(names);
    }
}
// --- Show.java ---
class Show {
    static void print(final Object view) {
        System.out.print(view);
    }
}
"""
        resource = """public class Reads {
    public static void main(String[] args) {
        try (var input = new java.io.StringReader("A")) {
            System.out.print(input.read());
            throw new IllegalArgumentException();
        } catch (java.io.IOException | IllegalArgumentException problem) {
            System.out.print("!");
        }
    }
}
"""
        expression = """public class Points {
    public static void main(String[] args) {
        java.util.function.IntUnaryOperator score = n -> n + 3;
        System.out.print(score.applyAsInt(5));
    }
}
"""
        cases = (
            (_SCOPES, (6, 10), "sharedshared"),
            (bundle, (3,), "[book]"),
            (resource, (4, 7), "65!"),
            (expression, (4,), "8"),
        )
        jobs = [
            java.Job.from_text(
                source, options=java.TraceOptions(breakpoints=lines)
            )
            for source, lines, _ in cases
        ]
        settings = java.SessionOptions(max_jvms=2)
        compiled = threading.Barrier(len(jobs), timeout=20)
        exchanges = threading.Barrier(len(jobs), timeout=5)
        analyze = _run.analyze_locals
        exchange = _run.DeclarationWorker._exchange

        def together(submission: _source.Submission, *args: Any) -> str | None:
            """Rendezvous after compilation, before the analysis timer starts.

            Args:
                submission: Prepared job with its resolved limits.
                *args: Remaining arguments to the real analysis.

            Returns:
                The unmodified analysis quality.
            """
            self.assertEqual(submission.options["analysis_timeout_ms"], 5000)
            compiled.wait()
            return analyze(submission, *args)

        def overlap(worker: _run.DeclarationWorker, request: bytes) -> bytes:
            """Requires four in-flight exchanges within the original allowance.

            Args:
                worker: Parser assigned to this job.
                request: Encoded source map.

            Returns:
                The actual parser response.

            Raises:
                threading.BrokenBarrierError: The requests did not overlap.
            """
            exchanges.wait()
            return exchange(worker, request)

        with (
            contextlib.ExitStack() as stack,
            concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool,
            mock.patch.object(_run, "analyze_locals", together),
            mock.patch.object(_run.DeclarationWorker, "_exchange", overlap),
        ):
            sessions = [
                stack.enter_context(java.Session(settings)) for _ in jobs
            ]
            for request_count in (1, 2):
                if request_count == 2:
                    sessions.reverse()
                futures = [
                    pool.submit(session.trace, job)
                    for session, job in zip(sessions, jobs, strict=True)
                ]
                results = [future.result() for future in futures]
                captures = []
                for result, (_, _, output) in zip(results, cases, strict=True):
                    self.assertEqual(
                        result.status, "completed", result.diagnostics
                    )
                    self.assertEqual(result.guest_exit_code, 0)
                    self.assertEqual(
                        result.label_quality, "resolved", result.diagnostics
                    )
                    assert result.capture
                    self.assertEqual("".join(result.capture.stdout[0]), output)
                    captures.append(result.capture)
                for session in sessions:
                    (worker,) = session._idle_workers
                    self.assertEqual(worker.completed, request_count)
                scopes, names, reads, points = captures
                first, second = scopes.steps
                self.assertIs(first.threads[0][1][-1][2]["view"][2], True)
                self.assertIs(second.threads[0][1][-1][2]["view"][2], False)
                (printing,) = names.steps
                caller, callee = printing.threads[0][1]
                declared = caller[2]["names"]
                self.assertEqual(
                    declared[1], "java.util.List<java.lang.String>"
                )
                self.assertEqual(
                    callee[2]["view"],
                    ("declared", "java.lang.Object", True, declared[3]),
                )
                reading, caught = reads.steps
                self.assertIs(reading.threads[0][1][-1][2]["input"][2], True)
                self.assertIs(caught.threads[0][1][-1][2]["problem"][2], True)
                (applying,) = points.steps
                score = applying.threads[0][1][-1][2]["score"][3]
                method = applying.objects[score[1]]
                self.assertEqual(method[0], "lambda")
                self.assertEqual(
                    " ".join(method[2].split()),
                    "int applyAsInt(int n) { return n + 3; }",
                )

    def test_worker_timeout_recovery(self) -> None:
        """A blocked reply cannot leak into the next analysis."""
        settings = java.SessionOptions(max_jvms=2)
        job = java.Job.from_text(
            _SCOPES, options=java.TraceOptions(breakpoints=(6,))
        )
        limited = java.Job.from_text(
            _SCOPES,
            options=java.TraceOptions(
                breakpoints=(6,), analysis_timeout_ms=100, timeout_ms=None
            ),
        )
        with java.Session(settings) as session:
            original = session.trace(job)
            (worker,) = session._idle_workers
            # Withhold the request. The real pipe read blocks until cleanup.
            replies = worker._process.stdout
            assert replies
            with mock.patch.object(
                worker, "_exchange", side_effect=lambda _: replies.readline()
            ) as exchange:
                fallback = session.trace(limited)
            exchange.assert_called_once()
            self.assertIsNotNone(worker._process.returncode)
            self.assertFalse(session._idle_workers)
            replacement = session.trace(job)
            self.assertEqual(len(session._idle_workers), 1)
            self.assertIsNot(session._idle_workers[0], worker)
        self.assertTrue(fallback.diagnostics)
        self.assertIsNone(fallback.context.limits["timeout_ms"])
        for result in (original, fallback, replacement):
            self.assertEqual(result.status, "completed", result.diagnostics)
            self.assertEqual(result.guest_exit_code, 0)
            is_fallback = result is fallback
            self.assertEqual(
                result.label_quality, "timeout" if is_fallback else "resolved"
            )
            assert result.capture
            (step,) = result.capture.steps
            self.assertIs(
                step.threads[0][1][-1][2]["view"][2],
                None if is_fallback else True,
            )
            self.assertEqual("".join(result.capture.stdout[0]), "sharedshared")

    def test_worker_deadlines(self) -> None:
        """Trace expiry wins ties. Only worker expiry permits fallback."""
        for is_reused in (False, True):
            for trace_ms in (125, 250, 1000, None):
                with self.subTest(reused=is_reused, trace_ms=trace_ms):
                    self._check_worker_deadline(is_reused, trace_ms)

    def _check_worker_deadline(
        self, is_reused: bool, trace_ms: int | None
    ) -> None:
        """Run a real parser and guest against a controlled tracing clock.

        Args:
            is_reused: Warm the parser before timing the request.
            trace_ms: Trace limit in milliseconds, or None to disable it.
        """
        source = """// --- Prints.java ---
public class Prints {
    public static void main(final String[] args) {
        System.out.print(17);
        System.out.print(23);
        System.out.print(41);
    }
}
// --- Extra.java ---
final class Extra {}
"""
        job = java.Job.from_text(
            source,
            options=java.TraceOptions(
                breakpoints=(3, 4, 5),
                analysis_timeout_ms=250,
                timeout_ms=trace_ms,
            ),
        )
        settings = java.SessionOptions(max_jvms=2)
        clock = mock.Mock(wraps=time)
        clock.monotonic.return_value = 0.0
        worker_type = _run.DeclarationWorker
        analyze = worker_type.analyze
        visible = _run.Guest.visible
        workers = []
        is_analysis_stop = trace_ms in (125, 250)

        def startup(*args: Any) -> _run.DeclarationWorker:
            """Charge 125 ms of the 250 ms allowance for cold startup.

            Args:
                *args: JDK and worker heap settings.

            Returns:
                A real parser process.
            """
            worker = worker_type(*args)
            clock.monotonic.return_value += 0.125
            return worker

        def timed_analysis(
            worker: _run.DeclarationWorker,
            sources: dict[str, str],
            due_seconds: float,
            checkpoint: Callable[[], None],
        ) -> dict[str, list | None]:
            """Deliver the reply at the first deadline before polling.

            Args:
                worker: Exclusive parser for this job.
                sources: Source text by file name.
                due_seconds: Absolute worker deadline.
                checkpoint: Tracing deadline check.

            Returns:
                Parsed declarations if accepted.

            Raises:
                StopError: Tracing expired.
                TimeoutError: Only analysis expired.
            """
            workers.append(worker)
            submit = worker._exchange_thread.submit

            def finish(*args: Any) -> concurrent.futures.Future:
                """Advance time on the polling thread to avoid a reply race.

                Args:
                    *args: Exchange callable and request bytes.

                Returns:
                    The completed exchange.
                """
                reply = submit(*args)
                try:
                    reply.result(timeout=15)
                except TimeoutError:
                    self.fail("Parser did not respond within 15 real seconds")
                clock.monotonic.return_value += analysis_seconds
                return reply

            with mock.patch.object(worker._exchange_thread, "submit", finish):
                try:
                    return analyze(worker, sources, due_seconds, checkpoint)
                except TimeoutError:
                    # A later checkpoint could hide a worker-first tie.
                    if is_analysis_stop:
                        self.fail("Worker fallback preceded trace expiry")
                    raise

        def expire(guest: _run.Guest) -> tuple[int, int]:
            """Reach the original tracing deadline at the third print.

            Args:
                guest: Suspended guest.

            Returns:
                Visible stdout and stderr chunk counts.
            """
            if guest.recording.captured == 2:
                clock.monotonic.return_value = start_seconds + 1
            return visible(guest)

        with (
            java.Session(settings) as session,
            mock.patch.object(java, "time", clock),
            mock.patch.object(_run, "time", clock),
            mock.patch.object(worker_type, "analyze", timed_analysis),
            mock.patch.object(_run, "DeclarationWorker", startup),
        ):
            if is_reused:
                analysis_seconds = 0.0625
                warm_job = java.Job.from_text(
                    source,
                    options=java.TraceOptions(
                        breakpoints=(3,), analysis_timeout_ms=250
                    ),
                )
                warm = session.trace(warm_job)
                self.assertEqual(warm.label_quality, "resolved")
                assert warm.capture
                self.assertIs(
                    warm.capture.steps[0].threads[0][1][-1][2]["args"][2], True
                )
                # The next request gets a fresh budget even after a long idle.
                clock.monotonic.return_value = 10.0
                analysis_seconds = 0.125
                self.assertEqual(
                    session.trace(warm_job).label_quality, "resolved"
                )
                self.assertIs(workers[0], workers[1])
            start_seconds = clock.monotonic.return_value
            first_deadline_seconds = 0.125 if trace_ms == 125 else 0.25
            startup_seconds = 0.0 if is_reused else 0.125
            analysis_seconds = first_deadline_seconds - startup_seconds
            with (
                mock.patch.object(_run.Guest, "visible", expire),
                mock.patch.object(
                    _run, "Guest", wraps=_run.Guest
                ) as guest_type,
            ):
                if is_reused:
                    (result,) = session.trace_all([job])
                else:
                    result = session.trace(job)
            self.assertEqual(len(workers), 3 if is_reused else 1)
            self.assertIs(workers[0], workers[-1])
            worker = workers[-1]
            self.assertEqual(worker.completed, 2 if is_reused else 0)
            self.assertIsNotNone(worker._process.returncode)
            self.assertFalse(session._idle_workers)
        if is_analysis_stop:
            guest_type.assert_not_called()
            self.assertEqual(
                (result.status, result.phase, result.reason),
                ("stopped", "trace", "source_analysis_timeout"),
            )
            self.assertIsNone(result.capture)
            self.assertIsNone(result.guest_outcome)
            self.assertIsNone(result.guest_exit_code)
            self.assertIn("2 compilation units", " ".join(result.diagnostics))
            self.assertEqual(result.context.counters["elapsedMillis"], trace_ms)
            return
        self.assertEqual(result.label_quality, "timeout")
        self.assertIn("analysis reported timeout", " ".join(result.diagnostics))
        self.assertEqual(result.phase, "trace")
        self.assertEqual(result.context.counters["elapsedMillis"], 1000)
        assert result.capture
        frames = [step.threads[0][1][-1] for step in result.capture.steps]
        for frame in frames:
            self.assertIsNone(frame[2]["args"][2])
        lines = [frame[4] for frame in frames]
        stdout = "".join(result.capture.stdout[0])
        if trace_ms is None:
            self.assertEqual(
                (result.status, result.reason), ("completed", None)
            )
            self.assertEqual(result.guest_exit_code, 0)
            self.assertEqual(result.guest_outcome, ("success", None))
            self.assertEqual(result.capture.completeness, "complete")
            self.assertIsNone(result.capture.stop_reason)
            self.assertEqual(lines, [3, 4, 5])
            self.assertEqual(stdout, "172341")
        else:
            self.assertEqual(
                (result.status, result.reason), ("stopped", "timeout")
            )
            self.assertIsNone(result.guest_exit_code)
            self.assertEqual(result.guest_outcome, ("unknown", None))
            self.assertEqual(result.capture.completeness, "incomplete")
            self.assertEqual(result.capture.stop_reason, "deadline")
            self.assertEqual(lines, [3, 4])
            self.assertEqual(stdout, "1723")

    def test_worker_batch_interrupt(self) -> None:
        """A batch interrupted during preparation releases idle workers."""
        jobs = mock.MagicMock()
        jobs.__iter__.side_effect = KeyboardInterrupt
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            session.trace(java.Job.from_text(_SCOPES))
            (worker,) = session._idle_workers
            with self.assertRaises(KeyboardInterrupt):
                session.trace_all(jobs)
            self.assertIsNotNone(worker._process.returncode)

    def test_lambda_methods(self) -> None:
        """Separates expression text from observed method reference fields."""
        source = """import java.util.function.*;
public class Actions {
    public static void main(String[] args) {
        String title = new String("piano");
        IntSupplier bound = title::length;
        IntSupplier count = () -> title.length();
        Object copy = count;
        ToIntFunction<String> length = String::length;
        int bonus = 7;
        IntUnaryOperator score = points -> points + bonus;
        System.out.print(bound.getAsInt() + count.getAsInt());
        System.out.print(score.applyAsInt(length.applyAsInt(title)));
    }
}
"""
        job = java.Job.from_text(
            source,
            options=java.TraceOptions(breakpoints=(11, 12), max_elements=10),
        )
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            cold = session.trace(job)
            (worker,) = session._idle_workers
            (reused,) = session.trace_all([job])
            self.assertEqual(worker.completed, 2)
            # A frame, eight locals and one bound receiver cost ten.
            limited = session.trace(
                java.Job.from_text(
                    source,
                    options=java.TraceOptions(
                        breakpoints=(5, 11), max_elements=9
                    ),
                )
            )
        self.assertEqual(limited.reason, "element_limit")
        assert limited.capture
        (retained,) = limited.capture.steps
        self.assertEqual(retained.threads[0][1][-1][4], 5)
        with (
            java.Session() as session,
            mock.patch.object(sys, "executable", "missing-worker-python"),
        ):
            fallback = session.trace(job)
        for result in (cold, reused, fallback):
            self.assertEqual(result.status, "completed", result.diagnostics)
            self.assertEqual(
                result.label_quality,
                "unavailable" if result is fallback else "resolved",
            )
            assert result.capture
            self.assertEqual("".join(result.capture.stdout[0]), "1012")
            first, second = result.capture.steps
            self.assertEqual(
                [step.threads[0][1][-1][4] for step in (first, second)],
                [11, 12],
            )
            locals_by_name = first.threads[0][1][-1][2]
            self.assertEqual(locals_by_name, second.threads[0][1][-1][2])
            self.assertEqual(first.objects, second.objects)
            references = [
                locals_by_name[name][3]
                for name in ("title", "bound", "count", "length", "score")
            ]
            self.assertTrue(all(tag == "ref" for tag, _ in references))
            self.assertEqual(len(set(references)), 5)
            title, bound, count, length, score = references
            self.assertEqual(locals_by_name["copy"][3], count)
            self.assertEqual(
                first.objects[title[1]], ("string", "java.lang.String", "piano")
            )
            self.assertEqual(
                first.objects[bound[1]][:2],
                ("fields", "java.util.function.IntSupplierλ"),
            )
            self.assertEqual(
                first.objects[bound[1]][2],
                {"arg$1": ("declared", "java.lang.String", True, title)},
            )
            self.assertEqual(
                first.objects[length[1]],
                ("fields", "java.util.function.ToIntFunctionλ", {}),
            )
            for reference, expected in (
                (count, "int getAsInt() { return title.length(); }"),
                (
                    score,
                    "int applyAsInt(int points) { return points + bonus; }",
                ),
            ):
                record = first.objects[reference[1]]
                if result is fallback:
                    self.assertEqual(record, ("unavailable", "lambda"))
                else:
                    self.assertEqual(record[:2], ("lambda", "lambda"))
                    self.assertEqual(" ".join(record[2].split()), expected)
                    self.assertIsNone(record[3])

    def test_lambda_reachability(self) -> None:
        """Only an observed receiver adds its target to the snapshot."""
        source = """import java.util.function.IntSupplier;
public class Kept {
    static IntSupplier action() {
        String hidden = new String("extra");
        return () -> hidden.length();
    }
    public static void main(String[] args) {
        IntSupplier bound = new String("abc")::length;
        IntSupplier count = action();
        System.out.print(bound.getAsInt() + count.getAsInt());
    }
}
"""
        options = java.TraceOptions(breakpoints=(10,))
        result = java.trace(source, options=options)
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.label_quality, "resolved")
        assert result.capture
        (step,) = result.capture.steps
        locals_by_name = step.threads[0][1][-1][2]
        bound = locals_by_name["bound"][3]
        count = locals_by_name["count"][3]
        receiver = step.objects[bound[1]][2]["arg$1"][3]
        self.assertEqual(receiver[0], "ref")
        self.assertEqual(
            step.objects[receiver[1]], ("string", "java.lang.String", "abc")
        )
        method = step.objects[count[1]]
        self.assertEqual(method[:2], ("lambda", "lambda"))
        self.assertIn("hidden.length()", method[2])
        self.assertIsNone(method[3])
        self.assertEqual(
            set(step.objects),
            {locals_by_name["args"][3][1], bound[1], count[1], receiver[1]},
        )

        command = _wire.Connection.command

        def missing_pool(
            connection: _wire.Connection,
            group: int,
            command_id: int,
            *args: Any,
            **kwargs: Any,
        ) -> _source.Reader:
            """Simulates absent constant pool metadata on a live connection.

            Args:
                connection: Guest debugger connection.
                group: Command set number.
                command_id: Command within the set.
                *args: Original command payload.
                **kwargs: Reply limits.

            Returns:
                The real reply for all other commands.

            Raises:
                ProtocolError: The pool is absent or another command failed.
            """
            if (group, command_id) == (2, 18):
                raise _wire.ProtocolError(101)
            return command(connection, group, command_id, *args, **kwargs)

        with mock.patch.object(_wire.Connection, "command", missing_pool):
            fallback = java.trace(source, options=options)
        self.assertEqual(fallback.status, "completed", fallback.diagnostics)
        assert fallback.capture
        self.assertEqual("".join(fallback.capture.stdout[0]), "8")
        (step,) = fallback.capture.steps
        for name in ("bound", "count"):
            reference = step.threads[0][1][-1][2][name][3]
            self.assertEqual(
                step.objects[reference[1]], ("unavailable", "lambda")
            )

    def test_lambda_ambiguity(self) -> None:
        """Rejects a shared line and keeps a real lambda$ method's receiver."""
        source = """import java.util.function.IntUnaryOperator;
public class Choices {
    static int sum(int... numbers) { return numbers[0]; }
    int lambda$adjust(int n) { return n - 2; }
    public static void main(String[] args) {
        Choices owner = new Choices();
        IntUnaryOperator first = Choices::sum, second = n -> n + 1;
        IntUnaryOperator adjust = owner::lambda$adjust;
        IntUnaryOperator last = n -> n * 3;
        System.out.print(first.applyAsInt(8) + second.applyAsInt(2));
        System.out.print(adjust.applyAsInt(8) + last.applyAsInt(2));
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(breakpoints=(10,), type_style="simple"),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.label_quality, "resolved")
        self.assertNotIn("analysis reported", " ".join(result.diagnostics))
        assert result.capture
        self.assertEqual("".join(result.capture.stdout[0]), "1112")
        (step,) = result.capture.steps
        locals_by_name = step.threads[0][1][-1][2]
        for name in ("first", "second"):
            self.assertEqual(
                step.objects[locals_by_name[name][3][1]],
                ("unavailable", "lambda"),
            )
        receiver = locals_by_name["owner"][3]
        self.assertEqual(
            step.objects[locals_by_name["adjust"][3][1]],
            (
                "fields",
                "IntUnaryOperatorλ",
                {"arg$1": ("declared", "Choices", True, receiver)},
            ),
        )
        method = step.objects[locals_by_name["last"][3][1]]
        self.assertEqual(method[0], "lambda")
        self.assertEqual(
            " ".join(method[2].split()),
            "int applyAsInt(int n) { return n * 3; }",
        )

    def test_generic_declarations(self) -> None:
        """Signatures survive aliases, worker reuse and missing analysis."""
        source = """import java.util.*;
public class Labels {
    static List<String> shared;
    final Iterable<String> alias = shared;
    Map<String, List<? super Long[]>> nested;
    List<? extends Number>[] rows;
    static void show(final List<String> names) {
        Object view = names;
        List raw = names;
        List<?> any = names;
        Map.Entry<String, Integer> pair = null;
        Labels holder = new Labels();
        System.out.println(names.get(0));
    }
    public static void main(String[] args) {
        final List<String> names = List.of("paper");
        shared = names;
        show(names);
    }
}
"""
        settings = java.SessionOptions(max_jvms=2)
        qualified = java.Job.from_text(
            source, options=java.TraceOptions(breakpoints=(13,))
        )
        simple = java.Job.from_text(
            source,
            options=java.TraceOptions(breakpoints=(13,), type_style="simple"),
        )
        with java.Session(settings) as session:
            cold = session.trace(qualified)
            (worker,) = session._idle_workers
            (reused,) = session.trace_all([simple])
            self.assertEqual(worker.completed, 2)
        with (
            java.Session(settings) as session,
            mock.patch.object(sys, "executable", "missing-worker-python"),
        ):
            fallback = session.trace(qualified)
        for result in (cold, reused, fallback):
            is_simple = result is reused
            is_fallback = result is fallback
            self.assertEqual(result.status, "completed", result.diagnostics)
            self.assertEqual(result.guest_exit_code, 0)
            self.assertEqual(
                result.label_quality,
                "unavailable" if is_fallback else "resolved",
            )
            assert result.capture
            self.assertEqual(
                "".join(result.capture.stdout[0]), "paper" + os.linesep
            )
            (step,) = result.capture.steps
            caller, callee = step.threads[0][1]
            locals_by_name = callee[2]
            reference = caller[2]["names"][3]
            self.assertEqual(reference[0], "ref")
            util_prefix = "" if is_simple else "java.util."
            lang_prefix = "" if is_simple else "java.lang."
            list_type = f"{util_prefix}List<{lang_prefix}String>"
            for frame in (caller, callee):
                self.assertEqual(
                    frame[2]["names"],
                    (
                        "declared",
                        list_type,
                        None if is_fallback else True,
                        reference,
                    ),
                )
            for name, label in (
                ("view", f"{lang_prefix}Object"),
                ("raw", f"{util_prefix}List"),
                ("any", f"{util_prefix}List<?>"),
            ):
                self.assertEqual(
                    locals_by_name[name],
                    (
                        "declared",
                        label,
                        None if is_fallback else False,
                        reference,
                    ),
                )
            self.assertEqual(
                step.statics["Labels.shared"],
                ("declared", f"{util_prefix}List", False, reference),
            )
            holder_id = locals_by_name["holder"][3][1]
            self.assertNotEqual(reference[1], holder_id)
            fields_by_name = step.objects[holder_id][2]
            self.assertEqual(
                fields_by_name["alias"],
                (
                    "declared",
                    f"{lang_prefix}Iterable<{lang_prefix}String>",
                    True,
                    reference,
                ),
            )
            entry_type = "Entry" if is_simple else "java.util.Map.Entry"
            lower_bound = f"{util_prefix}List<? super {lang_prefix}Long[]>"
            for binding, label in (
                (
                    locals_by_name["pair"],
                    f"{entry_type}<{lang_prefix}String, {lang_prefix}Integer>",
                ),
                (
                    fields_by_name["nested"],
                    f"{util_prefix}Map<{lang_prefix}String, {lower_bound}>",
                ),
                (
                    fields_by_name["rows"],
                    f"{util_prefix}List<? extends {lang_prefix}Number>[]",
                ),
            ):
                self.assertEqual(binding[1], label)
                self.assertEqual(binding[3], ("null", label))

    def test_generic_scopes(self) -> None:
        """Separates member classes, literal dollars and type variables."""
        source = """import java.util.List;
class Dollar$Sign<T> {}
public class Owner<T> {
    class Member<U> {}
    List<T> unknown;
    static <V> void inspect(List<V> names, V[] values) {
        Dollar$Sign<String> cost = null;
        Owner<String>.Member<Integer> member = null;
        Owner raw = new Owner();
        List<int[][]> grids = null;
        System.out.println(names.get(0));
    }
    public static void main(String[] args) {
        List<String> names = List.of("ink");
        inspect(names, null);
        inspect(List.of(42), null);
    }
}
"""
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            for style in ("fqn", "simple"):
                options = java.TraceOptions(
                    breakpoints=(11,), type_style=style, keep="latest"
                )
                result = session.trace(
                    java.Job.from_text(source, options=options)
                )
                self.assertEqual(result.status, "completed", result.diagnostics)
                self.assertEqual(result.label_quality, "resolved")
                assert result.capture
                (step,) = result.capture.steps
                locals_by_name = step.threads[0][1][-1][2]
                list_type = "List" if style == "simple" else "java.util.List"
                lang_prefix = "" if style == "simple" else "java.lang."
                member_type = "Member" if style == "simple" else "Owner.Member"
                self.assertEqual(locals_by_name["names"][1], f"{list_type}<V>")
                for name, label in (
                    ("values", "V[]"),
                    ("cost", f"Dollar$Sign<{lang_prefix}String>"),
                    ("member", f"{member_type}<{lang_prefix}Integer>"),
                    ("grids", f"{list_type}<int[][]>"),
                ):
                    self.assertEqual(
                        locals_by_name[name],
                        ("declared", label, False, ("null", label)),
                    )
                owner_id = locals_by_name["raw"][3][1]
                self.assertEqual(
                    step.objects[owner_id][2]["unknown"],
                    ("declared", list_type, False, ("null", list_type)),
                )

    def test_generic_fallback(self) -> None:
        """The letters in Entry do not introduce a try statement."""
        source = """public class Pairs {
    public static void main(String[] args) {
        java.util.Map.Entry<String, Integer> pair = null;
        System.out.println(pair);
    }
}
"""
        with mock.patch.object(sys, "executable", "missing-worker-python"):
            result = java.trace(
                source, options=java.TraceOptions(breakpoints=(4,))
            )
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.label_quality, "unavailable")
        self.assertIn(
            "analysis reported unavailable. Using compiled declaration types.",
            " ".join(result.diagnostics),
        )
        assert result.capture
        (step,) = result.capture.steps
        label = "java.util.Map.Entry<java.lang.String, java.lang.Integer>"
        self.assertEqual(
            step.threads[0][1][-1][2]["pair"],
            ("declared", label, False, ("null", label)),
        )

    def test_local_declarations(self) -> None:
        """Matches reused slots to their own declaration in each block."""
        job = java.Job.from_text(
            _SCOPES, options=java.TraceOptions(breakpoints=(6, 10))
        )
        with java.Session(java.SessionOptions(max_jvms=1)) as session:
            single = session.trace(job)
            (batch,) = session.trace_all([job])
        for result in (single, batch):
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            first, second = result.capture.steps
            for step in (first, second):
                bindings = step.threads[0][1][-1][2]
                self.assertEqual(
                    bindings["args"][:3],
                    ("declared", "java.lang.String[]", True),
                )
                text_reference = bindings["text"][3]
                self.assertEqual(
                    bindings["view"],
                    (
                        "declared",
                        "java.lang.Object",
                        step is first,
                        text_reference,
                    ),
                )
                self.assertEqual(
                    step.objects[text_reference[1]],
                    ("string", "java.lang.String", "shared"),
                )

    def test_ambiguous_local_declarations(self) -> None:
        """Conflicting modifiers on a shared line cannot identify a slot."""
        source = """public class Nearby {
    public static void main(String[] args) {
        String text = "hi";
        { final Object v = text; echo(v); } { Object v = text; echo(v); }
    }
    static void echo(Object v) {
        System.out.print(v);
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(breakpoints=(7,)),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.label_quality, "resolved")
        self.assertNotIn("analysis reported", " ".join(result.diagnostics))
        assert result.capture
        self.assertEqual(len(result.capture.steps), 2)
        for step in result.capture.steps:
            caller, callee = step.threads[0][1]
            reference = caller[2]["text"][3]
            self.assertEqual(
                caller[2]["v"],
                ("declared", "java.lang.Object", None, reference),
            )
            self.assertEqual(
                callee[2]["v"],
                ("declared", "java.lang.Object", False, reference),
            )

    def test_catch_parameters(self) -> None:
        """Recognizes explicit final and implicitly final multi-catch."""
        source = """public class Handled {
    public static void main(String[] args) {
        try {
            throw new IllegalArgumentException();
        } catch (final RuntimeException problem) {
            System.out.print(problem);
        }
        try {
            throw new IllegalArgumentException();
        } catch (IllegalArgumentException | IllegalStateException problem) {
            System.out.print(problem);
        }
    }
}
"""
        result = java.trace(
            source, options=java.TraceOptions(breakpoints=(6, 11))
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        self.assertEqual(len(result.capture.steps), 2)
        for step in result.capture.steps:
            bindings = step.threads[0][1][-1][2]
            self.assertIs(bindings["problem"][2], True)

    def test_local_declaration_timeout(self) -> None:
        """A missing modifier leaves the declared type and alias intact."""
        result = java.trace(
            _SCOPES,
            options=java.TraceOptions(breakpoints=(6,), analysis_timeout_ms=1),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.label_quality, "timeout")
        self.assertTrue(result.diagnostics)
        assert result.capture
        self.assertEqual("".join(result.capture.stdout[0]), "sharedshared")
        (step,) = result.capture.steps
        bindings = step.threads[0][1][-1][2]
        self.assertEqual(
            bindings["view"],
            ("declared", "java.lang.Object", None, bindings["text"][3]),
        )

    def test_missing_worker(self) -> None:
        """Losing the parser leaves normal execution and type evidence."""
        with mock.patch.object(sys, "executable", "missing-worker-python"):
            result = java.trace(
                _SCOPES,
                options=java.TraceOptions(
                    breakpoints=(6,), type_style="simple"
                ),
            )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.guest_exit_code, 0)
        self.assertEqual(result.label_quality, "unavailable")
        self.assertTrue(result.diagnostics)
        assert result.capture
        (step,) = result.capture.steps
        bindings = step.threads[0][1][-1][2]
        self.assertEqual(
            bindings["view"],
            ("declared", "Object", None, bindings["text"][3]),
        )

    def test_label_fallback_recovery(self) -> None:
        """A rejected unit only loses its own modifiers. A crash loses both."""
        # javac accepts local enums. The pinned JavaParser 3.28.2 does not.
        source = """// --- Titles.java ---
public class Titles {
    public static void main(String[] args) {
        enum Kind { BOOK }
        final java.util.List<String> names = java.util.List.of("book");
        Show.print(names);
    }
}
// --- Show.java ---
class Show {
    static void print(final Object view) {
        System.out.print(view);
    }
}
"""
        options = java.TraceOptions(breakpoints=(3,))
        unsupported_job = java.Job.from_text(source, options=options)
        # Keep Show in the parser request after changing its parameter.
        supported_source = (
            source.replace("enum Kind { BOOK }", "")
            .replace("class Show", "final class Show")
            .replace("final Object view", "Object view")
        )
        supported_job = java.Job.from_text(supported_source, options=options)
        exchange = _run.DeclarationWorker._exchange
        killed_workers = []

        def crash(worker: _run.DeclarationWorker, request: bytes) -> bytes:
            """Kills the leased parser before the real pipe exchange.

            Args:
                worker: The session's current parser.
                request: Encoded source map for the supported job.

            Returns:
                The normal reply if the worker unexpectedly survives.

            Raises:
                EOFError: The parser exited without replying.
            """
            killed_workers.append(worker)
            worker._process.kill()
            worker._process.wait(timeout=5)
            return exchange(worker, request)

        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            fresh = session.trace(unsupported_job)
            (original_worker,) = session._idle_workers
            (repeated,) = session.trace_all([unsupported_job])
            healthy = session.trace(supported_job)
            self.assertEqual(session._idle_workers, [original_worker])
            self.assertEqual(original_worker.completed, 3)
            with mock.patch.object(_run.DeclarationWorker, "_exchange", crash):
                reused_crash = session.trace(supported_job)
                self.assertFalse(session._idle_workers)
                fresh_crash = session.trace(supported_job)
                self.assertFalse(session._idle_workers)
            reused_worker, fresh_worker = killed_workers
            self.assertIs(reused_worker, original_worker)
            self.assertIsNot(fresh_worker, original_worker)
            self.assertEqual(
                [worker.completed for worker in killed_workers], [3, 0]
            )
            for worker in killed_workers:
                self.assertIsNotNone(worker._process.returncode)
            recovered = session.trace(supported_job)
            (replacement,) = session._idle_workers
            self.assertNotIn(replacement, killed_workers)
            self.assertEqual(replacement.completed, 1)

        for phase, result, quality, is_names_final, is_view_final in (
            ("fresh", fresh, "unsupported", None, True),
            ("reused", repeated, "unsupported", None, True),
            ("changed", healthy, "resolved", True, False),
            ("reused", reused_crash, "crash", None, None),
            ("fresh", fresh_crash, "crash", None, None),
            ("replacement", recovered, "resolved", True, False),
        ):
            with self.subTest(phase=phase, quality=quality):
                self.assertEqual(result.status, "completed", result.diagnostics)
                self.assertEqual(result.guest_outcome, ("success", None))
                self.assertEqual(result.guest_exit_code, 0)
                self.assertEqual(result.label_quality, quality)
                messages = " ".join(result.diagnostics)
                if quality == "resolved":
                    self.assertNotIn("analysis reported", messages)
                else:
                    self.assertIn(f"analysis reported {quality}.", messages)
                assert result.capture
                self.assertEqual(result.capture.completeness, "complete")
                self.assertEqual("".join(result.capture.stdout[0]), "[book]")
                (step,) = result.capture.steps
                caller, callee = step.threads[0][1]
                self.assertEqual(callee[3:], ("Show.java", 3))
                names = caller[2]["names"]
                self.assertEqual(
                    names[:3],
                    (
                        "declared",
                        "java.util.List<java.lang.String>",
                        is_names_final,
                    ),
                )
                self.assertEqual(names[3][0], "ref")
                self.assertNotEqual(names[3], caller[2]["args"][3])
                self.assertIn(names[3][1], step.objects)
                self.assertEqual(
                    callee[2]["view"],
                    ("declared", "java.lang.Object", is_view_final, names[3]),
                )

    def test_worker_early_exit(self) -> None:
        """An unavailable parser can exit while a large request is in flight."""
        # Python exits with status 2 when the worker script is missing.
        with tempfile.TemporaryDirectory() as directory:
            module_path = pathlib.Path(directory) / "_run.py"
            with mock.patch.object(_run, "__file__", str(module_path)):
                result = java.trace(_SCOPES + "/*" + "x" * 300_000 + "*/")
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.label_quality, "unavailable")
        assert result.capture
        self.assertEqual("".join(result.capture.stdout[0]), "sharedshared")

    def test_caught(self) -> None:
        """A caught throw ends a call even when its caller has no line hit."""
        source = """public class Twice {
    static void fail() {
        throw new RuntimeException();
    }
    public static void main(String[] args) {
        try { fail(); } catch (RuntimeException e) {}
        try { fail(); } catch (RuntimeException e) {}
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(breakpoints=(3,)),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        first, second = result.capture.steps
        caller, one = first.threads[0][1]
        again, two = second.threads[0][1]
        self.assertEqual(caller[0], again[0])
        self.assertNotEqual(one[0], two[0])
        self.assertEqual(first.cause, ("line_step",))
        self.assertEqual(second.cause, first.cause)

    def test_changing_fields(self) -> None:
        """Keeps distinct peers, static aliases and cycles across mutation."""
        source = """public class Node {
    static Node saved;
    final int tag = 4;
    private int score = 4;
    Node peer;
    Object[] links;
    public static void main(String[] args) {
        Node first = new Node();
        Node twin = new Node();
        Node alias = first;
        first.peer = twin;
        twin.links = new Object[]{alias, twin};
        saved = alias;
        alias.score++;
        System.out.print(saved.score);
    }
}
"""
        result = java.trace(
            source, options=java.TraceOptions(breakpoints=(11, 14, 15))
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        initial, linked, changed = result.capture.steps
        bindings = initial.threads[0][1][-1][2]
        first = bindings["first"][3]
        twin = bindings["twin"][3]
        self.assertNotEqual(first, twin)
        self.assertEqual(first, bindings["alias"][3])
        self.assertEqual(
            initial.statics["Node.saved"],
            ("declared", "Node", False, ("null", "Node")),
        )
        for step in (initial, linked, changed):
            fields = step.objects[first[1]][2]
            self.assertEqual(list(fields), ["tag", "score", "peer", "links"])
            self.assertEqual(
                fields["tag"],
                ("declared", "int", True, ("primitive", "int", 4)),
            )
            self.assertEqual(fields["score"][3][2], 5 if step is changed else 4)
            other = step.objects[twin[1]][2]
            self.assertEqual(other["score"][3][2], 4)
            if step is initial:
                self.assertEqual(fields, other)
                self.assertEqual(fields["peer"][3], ("null", "Node"))
                continue
            self.assertEqual(step.statics["Node.saved"][3], first)
            self.assertEqual(fields["peer"][3], twin)
            links = other["links"][3]
            self.assertEqual(step.objects[links[1]][2], (first, twin))

    def test_static_root_limit(self) -> None:
        """Drops an over-budget graph while retaining its earlier state."""
        source = """public class Chain {
    static final Chain root = new Chain();
    Chain next;
    public static void main(String[] args) {
        root.next = new Chain();
        System.out.print(root.next);
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(
                breakpoints=(5, 6), max_heap_objects=1, remove_main_args=True
            ),
        )
        self.assertEqual(result.reason, "heap_limit", result.diagnostics)
        self.assertEqual(result.context.counters["droppedSnapshots"], 1)
        assert result.capture
        (step,) = result.capture.steps
        root = step.statics["Chain.root"]
        self.assertEqual(root[:3], ("declared", "Chain", True))
        self.assertEqual(list(step.objects), [root[3][1]])
        self.assertEqual(
            step.objects[root[3][1]][2]["next"][3], ("null", "Chain")
        )

    def test_inherited_fields(self) -> None:
        """Preserves hidden fields and qualifies statics by declaring class."""
        source = """package sample;
public class Child extends Parent {
    static int last = 6;
    int mark = 7;
    public static void main(String[] args) {
        Child child = new Child();
        System.out.print(child.mark);
    }
}
class Parent {
    static int first = 5;
    int mark = 1;
    int shared = 2;
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(breakpoints=(7,), type_style="simple"),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        (step,) = result.capture.steps
        self.assertEqual(
            list(step.statics), ["sample.Child.last", "sample.Parent.first"]
        )
        child_id = step.threads[0][1][-1][2]["child"][3][1]
        kind, name, fields = step.objects[child_id]
        self.assertEqual((kind, name), ("fields", "Child"))
        self.assertEqual(list(fields), ["mark", "sample.Parent.mark", "shared"])
        self.assertEqual(
            [binding[3][2] for binding in fields.values()], [7, 1, 2]
        )

    def test_short_list_identity(self) -> None:
        """Distinguishes a second Object member from the JDK sentinel."""
        source = """import java.util.List;
public class Pair {
    public static void main(String[] args) {
        Object member = new Object();
        List<Object> single = List.of(member);
        List<Object> pair = List.of(single, member);
        System.out.print(pair.size());
    }
}
"""
        for inspection in ("TRUSTED", "FIELDS"):
            result = java.trace(
                source,
                options=java.TraceOptions(
                    inspection=inspection,
                    breakpoints=(7,),
                    remove_main_args=True,
                    max_elements=7,
                    max_heap_objects=3,
                    type_style="simple",
                ),
            )
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            (step,) = result.capture.steps
            bindings = step.threads[0][1][-1][2]
            member = bindings["member"][3]
            single = bindings["single"][3]
            pair = bindings["pair"][3]
            self.assertEqual(set(step.objects), {member[1], single[1], pair[1]})
            self.assertEqual(step.objects[member[1]], ("fields", "Object", {}))
            label = "ImmutableCollections$List12"
            for reference, members in (
                (single, (member,)),
                (pair, (single, member)),
            ):
                expected = (
                    ("array", label, members)
                    if inspection == "TRUSTED"
                    else ("unavailable", label)
                )
                self.assertEqual(step.objects[reference[1]], expected)

    def test_array_view_storage(self) -> None:
        """Keeps a list-only backing array out of the logical heap."""
        source = """import java.util.Arrays;
public class Hidden {
    public static void main(String[] args) {
        var view = Arrays.asList("a", "a");
        System.out.print(view.size());
    }
}
"""
        for inspection in ("TRUSTED", "FIELDS"):
            result = java.trace(
                source,
                options=java.TraceOptions(
                    inspection=inspection,
                    type_style="simple",
                    breakpoints=(5,),
                    remove_main_args=True,
                    max_heap_objects=2,
                ),
            )
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            (step,) = result.capture.steps
            view_id = step.threads[0][1][-1][2]["view"][3][1]
            if inspection == "FIELDS":
                self.assertEqual(
                    step.objects, {view_id: ("unavailable", "Arrays$ArrayList")}
                )
            else:
                self.assertEqual(step.objects[view_id][0], "array")
                member = step.objects[view_id][2][0]
                self.assertEqual(
                    step.objects,
                    {
                        view_id: (
                            "array",
                            "Arrays$ArrayList",
                            (member, member),
                        ),
                        member[1]: ("string", "String", "a"),
                    },
                )

    def test_array_list_limits(self) -> None:
        """Checks logical size before reading storage and skips subclasses."""
        source = """import java.util.ArrayList;
public class Shelf extends ArrayList<Object> {
    int marker = 7;
    public static void main(String[] args) {
        ArrayList<Object> entries = new ArrayList<>(50_000);
        Shelf shelf = new Shelf();
        entries.add(shelf);
        entries.add(null);
        System.out.print(entries.size());
    }
}
"""
        jobs = tuple(
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(8, 9),
                    remove_main_args=True,
                    type_style="simple",
                    **settings,
                ),
            )
            for settings in ({"max_elements": 5}, {"inspection": "FIELDS"})
        )
        with (
            java.Session(java.SessionOptions(max_jvms=1)) as session,
            mock.patch.object(
                _wire.Connection,
                "command",
                autospec=True,
                side_effect=_wire.Connection.command,
            ) as send,
        ):
            limited, raw = session.trace_all(jobs)
        self.assertEqual(limited.reason, "element_limit", limited.diagnostics)
        self.assertEqual(raw.status, "completed", raw.diagnostics)
        assert limited.capture and raw.capture
        (retained,) = limited.capture.steps
        self.assertEqual(retained.threads[0][1][-1][4], 8)
        bindings = retained.threads[0][1][-1][2]
        shelf = bindings["shelf"][3]
        self.assertEqual(
            retained.objects[bindings["entries"][3][1]],
            ("array", "ArrayList", (shelf,)),
        )
        self.assertEqual(
            retained.objects[shelf[1]],
            (
                "fields",
                "Shelf",
                {"marker": ("declared", "int", False, ("primitive", "int", 7))},
            ),
        )
        self.assertEqual(len(raw.capture.steps), 2)
        for step in raw.capture.steps:
            self.assertIn(("unavailable", "ArrayList"), step.objects.values())
        reads = [
            call.args[3][-8:]
            for call in send.call_args_list
            if call.args[1:3] == (13, 2)
        ]
        self.assertEqual(reads, [_wire.integer(0) + _wire.integer(1)])

    def test_linked_collections(self) -> None:
        """Keeps ordered pairs, aliases and cycles without exposing nodes."""
        source = """import java.util.*;
public class Shelf {
    public static void main(String[] args) {
        var ids = new LinkedHashSet<Object>();
        var labels = new LinkedHashMap<Object, Object>();
        Integer shared = 17;
        String key = "z";
        String copy = new String("z");
        ids.add(shared);
        ids.add(5);
        ids.add(copy);
        ids.add(null);
        labels.put(key, shared);
        labels.put("a", null);
        labels.put(null, labels);
        System.out.print(labels.size());
    }
}
"""
        jobs = [
            java.Job.from_text(
                source,
                options=java.TraceOptions(
                    breakpoints=(9, 16), remove_main_args=True, **settings
                ),
            )
            # One frame, five locals, two boxes, four members and six map slots.
            for settings in (
                {"max_elements": 18},
                {"inspection": "FIELDS"},
                {"max_elements": 17},
            )
        ]
        with java.Session() as session:
            single = session.trace(jobs[0])
            batch, raw, limited = session.trace_all(jobs)
        set_type = "java.util.LinkedHashSet"
        map_type = "java.util.LinkedHashMap"
        for result in (single, batch, raw):
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            empty, filled = result.capture.steps
            self.assertEqual(
                [step.threads[0][1][-1][4] for step in result.capture.steps],
                [9, 16],
            )
            if result is raw:
                for type_name in (set_type, map_type, "java.lang.Integer"):
                    self.assertIn(
                        ("unavailable", type_name), filled.objects.values()
                    )
                continue
            binding_by_name = filled.threads[0][1][-1][2]
            ids, labels, shared, key, copy = (
                binding_by_name[name][3]
                for name in ("ids", "labels", "shared", "key", "copy")
            )
            self.assertEqual(empty.objects[ids[1]], ("set", set_type, ()))
            self.assertEqual(empty.objects[labels[1]], ("map", map_type, ()))
            self.assertNotEqual(key, copy)
            for reference in (key, copy):
                self.assertEqual(
                    filled.objects[reference[1]],
                    ("string", "java.lang.String", "z"),
                )
            null = ("null", "java.lang.Object")
            _, five, _, _ = filled.objects[ids[1]][2]
            self.assertEqual(
                filled.objects[ids[1]],
                ("set", set_type, (shared, five, copy, null)),
            )
            for reference, expected in ((shared, 17), (five, 5)):
                self.assertEqual(
                    filled.objects[reference[1]],
                    ("box", "java.lang.Integer", expected),
                )
            second_key = filled.objects[labels[1]][2][1][0]
            self.assertEqual(
                filled.objects[second_key[1]],
                ("string", "java.lang.String", "a"),
            )
            pairs = ((key, shared), (second_key, null), (null, labels))
            self.assertEqual(
                filled.objects[labels[1]], ("map", map_type, pairs)
            )
            references = (ids, labels, key, copy, shared, five, second_key)
            self.assertEqual({ref[0] for ref in references}, {"ref"})
            self.assertEqual(
                set(filled.objects), {ref[1] for ref in references}
            )
            self.assertEqual(len(filled.objects), 7)
        self.assertEqual(limited.status, "stopped")
        self.assertEqual(limited.reason, "element_limit")
        assert limited.capture
        (retained,) = limited.capture.steps
        self.assertEqual(retained.threads[0][1][-1][4], 9)
        self.assertIn(("map", map_type, ()), retained.objects.values())

    def test_map_access_order(self) -> None:
        """Keeps entry identities and guest order through a later heap stop."""
        source = """import java.util.LinkedHashMap;
public class Order {
    public static void main(String[] args) {
        var entries = new LinkedHashMap<String, Integer>(
            16, .75f, Boolean.parseBoolean(args[0]));
        entries.put("z", 17);
        entries.put("a", 5);
        entries.put("n", 9);
        var iterator = entries.entrySet().iterator();
        System.out.println(entries.entrySet());
        iterator.next();
        entries.get("z");
        iterator = entries.entrySet().iterator();
        System.out.println(entries.entrySet());
        iterator.next();
        entries.put("x", 17);
        System.out.println(entries.entrySet());
    }
}
"""
        # A lookup during capture can invalidate the live iterator even if
        # subsequent lookups restore the original order. The map, iterator,
        # three keys and three boxes fit. The fourth key reuses the cached
        # Integer for 17, putting the snapshot one object over the limit.
        options = java.TraceOptions(
            breakpoints=(10, 14, 17), remove_main_args=True, max_heap_objects=8
        )
        jobs = [
            java.Job.from_text(source, args=(flag,), options=options)
            for flag in ("false", "true")
        ]
        with java.Session() as session:
            single_results = [session.trace(job) for job in jobs]
            batch_results = session.trace_all(jobs)

        initial_pairs = (("z", 17), ("a", 5), ("n", 9))
        for results in (single_results, batch_results):
            for is_access_ordered, result in zip(
                (False, True), results, strict=True
            ):
                self.assertEqual(result.status, "stopped", result.diagnostics)
                self.assertEqual(result.reason, "heap_limit")
                self.assertEqual(result.guest_outcome, ("unknown", None))
                self.assertIsNone(result.guest_exit_code)
                self.assertEqual(result.context.counters["droppedSnapshots"], 1)
                assert result.capture
                self.assertEqual(result.capture.completeness, "incomplete")
                self.assertEqual(result.capture.stop_reason, "limit")
                before, after = result.capture.steps
                map_reference = before.threads[0][1][-1][2]["entries"][3]
                self.assertEqual(map_reference[0], "ref")
                map_id = map_reference[1]
                original_entries = before.objects[map_id][2]
                expected_pairs = initial_pairs
                expected_entries = original_entries
                if is_access_ordered:
                    expected_pairs = initial_pairs[1:] + initial_pairs[:1]
                    expected_entries = (
                        original_entries[1:] + original_entries[:1]
                    )
                self.assertEqual(after.objects[map_id][2], expected_entries)
                lines = []
                for step, line, pairs in (
                    (before, 10, initial_pairs),
                    (after, 14, expected_pairs),
                ):
                    frame = step.threads[0][1][-1]
                    self.assertEqual(frame[4], line)
                    self.assertEqual(frame[2]["entries"][3], map_reference)
                    self.assertEqual(len(step.objects), 8)
                    self.assertEqual(step.objects[map_id][0], "map")
                    entries = step.objects[map_id][2]
                    observed_pairs = tuple(
                        (
                            step.objects[key[1]][2],
                            step.objects[boxed_number[1]][2],
                        )
                        for key, boxed_number in entries
                    )
                    self.assertEqual(observed_pairs, pairs)
                    content = ", ".join(
                        f"{key}={number}" for key, number in pairs
                    )
                    lines.append(f"[{content}]")
                self.assertEqual(
                    "".join(result.capture.stdout[0]).splitlines(), lines
                )

    def test_boxed_elements(self) -> None:
        """Preserves all wrapper payloads, including floating-point bits."""
        source = """import java.util.*;
public class Boxes {
    public static void main(String[] args) {
        var members = new LinkedHashSet<Object>();
        Collections.addAll(members, true, (byte)-8, 'x', (short)-3,
                           -1, 8L, 0.1f, -0.0d);
        System.out.print(members.size());
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(breakpoints=(7,), type_style="simple"),
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        (step,) = result.capture.steps
        members = step.threads[0][1][-1][2]["members"][3]
        elements = step.objects[members[1]][2]
        self.assertEqual(
            [step.objects[reference[1]] for reference in elements],
            [
                ("box", "Boolean", True),
                ("box", "Byte", -8),
                ("box", "Character", "x"),
                ("box", "Short", -3),
                ("box", "Integer", -1),
                ("box", "Long", 8),
                ("box", "Float", "3dcccccd"),
                ("box", "Double", "8000000000000000"),
            ],
        )

    def test_visibility_gap(self) -> None:
        """A returning object keeps its ID alongside an identical new one."""
        source = """import java.util.concurrent.atomic.AtomicReference;
public class Gap {
    public static void main(String[] args) {
        Gap node = new Gap();
        AtomicReference<Gap> holder = new AtomicReference<>(node);
        node = null;
        node = holder.get();
        Gap peer = new Gap();
        System.out.print(node == holder.get() && node != peer);
    }
}
"""
        result = java.trace(
            source, options=java.TraceOptions(breakpoints=(6, 7, 9))
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        self.assertEqual("".join(result.capture.stdout[0]), "true")
        before, gap, after = result.capture.steps
        frames = [step.threads[0][1][-1] for step in result.capture.steps]
        self.assertEqual([frame[4] for frame in frames], [6, 7, 9])
        original = frames[0][2]["node"][3]
        self.assertEqual(before.objects[original[1]], ("fields", "Gap", {}))
        self.assertEqual(frames[1][2]["node"][3], ("null", "Gap"))
        self.assertNotIn(original[1], gap.objects)
        binding_by_name = frames[2][2]
        returned = binding_by_name["node"][3]
        peer = binding_by_name["peer"][3]
        self.assertEqual(original[0], "ref")
        self.assertEqual(peer[0], "ref")
        self.assertEqual(returned, original)
        self.assertNotEqual(peer[1], original[1])
        self.assertEqual(
            after.objects[returned[1]], before.objects[original[1]]
        )
        self.assertEqual(after.objects[peer[1]], before.objects[original[1]])

    def test_initializer(self) -> None:
        """Separates initialization from repeated calls and tracks statics."""
        source = """public class Start {
    static int mark = begin();
    static int begin() {
        return 3;
    }
    static void again() {
        System.out.print(mark);
    }
    public static void main(String[] args) {
        again();
        again();
    }
}
"""
        result = java.trace(source, options=_ALL)
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        steps = result.capture.steps
        stacks = [step.threads[0][1] for step in steps]
        self.assertEqual(
            [stack[-1][4] for stack in stacks],
            [2, 4, 10, 7, 8, 11, 7, 8, 12, 12],
        )
        self.assertEqual(
            [step.statics["Start.mark"][3][2] for step in steps],
            [0] * 2 + [3] * 8,
        )
        roles = (
            (0,),
            (0, 1),
            (2,),
            (2, 3),
            (2, 3),
            (2,),
            (2, 4),
            (2, 4),
            (2,),
            (2,),
        )
        names = ("<clinit>", "begin", "main", "again", "again")
        calls = {}
        for stack, expected in zip(stacks, roles, strict=True):
            for frame, role in zip(stack, expected, strict=True):
                self.assertEqual(frame[1], names[role])
                self.assertEqual(calls.setdefault(role, frame[0]), frame[0])
        self.assertEqual(len(set(calls.values())), 5)

    def test_snapshot_budgets(self) -> None:
        """Each hit has its own heap, element count and string byte budget."""
        source = """public class Text {
    public static void main(String[] args) {
        String label = "界".repeat(1024);
        label = "語".repeat(1024);
        System.out.print(label.length());
    }
}
"""
        # Each string takes 3072 modified UTF-8 bytes. Only one fits at once.
        options = java.TraceOptions(
            breakpoints=(4, 5),
            remove_main_args=True,
            max_heap_objects=1,
            max_elements=2,
            max_snapshot_bytes=5120,
        )
        result = java.trace(source, options=options)
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        for step, letter in zip(result.capture.steps, "界語", strict=True):
            (record,) = step.objects.values()
            self.assertEqual(
                record, ("string", "java.lang.String", letter * 1024)
            )

    def test_large_array(self) -> None:
        """Rejects an oversized array before requesting its contents."""
        source = """public class Large {
    public static void main(String[] args) {
        int[] numbers = new int[50_000];
        System.out.print(numbers.length);
    }
}
"""
        options = java.TraceOptions(breakpoints=(4,), max_snapshot_bytes=4096)
        with mock.patch.object(
            _wire.Connection,
            "command",
            autospec=True,
            side_effect=_wire.Connection.command,
        ) as send:
            result = java.trace(source, options=options)
        self.assertEqual(result.reason, "snapshot_byte_limit")
        self.assertNotIn(
            (13, 2), [call.args[1:3] for call in send.call_args_list]
        )

    def test_deep_arrays(self) -> None:
        """Deep arrays and cycles preserve identity and batch neighbors."""
        source = """public class Deep {
    public static void main(String[] args) {
        Object[] base = new Object[1];
        base[0] = base;
        Object[] x = base;
        for (int i = 0; i < 1500; i++) x = new Object[]{x};
        System.out.print(x != null);
    }
}
"""
        jobs = [
            java.Job.from_text(
                source, options=java.TraceOptions(breakpoints=(7,), **limits)
            )
            for limits in (
                {},
                {"max_heap_objects": 10},
                {"max_elements": 10},
                {"max_snapshot_bytes": 2048},
            )
        ]
        with java.Session() as session:
            deep, objects, elements, limited, other = session.trace_all(
                [*jobs, java.Job.from_text(_SOURCE)]
            )
        self.assertEqual(other.status, "completed")
        self.assertEqual(objects.reason, "heap_limit")
        self.assertEqual(elements.reason, "element_limit")
        self.assertEqual(limited.reason, "snapshot_byte_limit")
        for stopped in (objects, elements, limited):
            self.assertEqual(stopped.status, "stopped")
            self.assertEqual(stopped.context.counters["droppedSnapshots"], 1)
            assert stopped.capture
            self.assertEqual(stopped.capture.steps, ())
        self.assertEqual(deep.status, "completed", deep.diagnostics)
        assert deep.capture
        (step,) = deep.capture.steps
        bindings = step.threads[0][1][-1][2]
        ref = bindings["x"][3]
        seen_ids = {ref[1]}
        for _ in range(1500):
            (ref,) = step.objects[ref[1]][2]
            seen_ids.add(ref[1])
        self.assertEqual(len(seen_ids), 1501)
        self.assertEqual(ref, bindings["base"][3])
        self.assertEqual(step.objects[ref[1]][2], (ref,))

    def test_nested(self) -> None:
        """Retains the inner return separately from the outer throw."""
        result = java.trace(
            _NESTED,
            options=java.TraceOptions(all_breakpoints=True, breakpoints=(4,)),
        )
        self.assertEqual(result.reason, "guest_exception")
        capture = result.capture
        assert capture
        self.assertEqual(
            [s.threads[0][1][-1][4] for s in capture.steps], [4, 7, 5]
        )
        inner = capture.steps[1].threads[0][1][-1][0]
        self.assertEqual(
            [s.cause for s in capture.steps],
            [("line_step",), ("method_exit", inner, False), ("exception",)],
        )
        self.assertEqual(capture.steps[-1].visible_chunks[1], 0)
        self.assertIn("IllegalStateException", "".join(capture.stderr[0]))

    def test_exit_wait(self) -> None:
        """Keeps the first exit wait and any earlier uncaught exception."""
        source = """public class Linger extends Thread {
    Thread owner;
    public void run() {
        try {
            if (owner != null) {
                owner.join();
                System.out.println("later");
                System.exit(0);
            }
            System.out.println("held");
            Thread.sleep(60000);
        } catch (InterruptedException e) { throw new AssertionError(e); }
    }
    public static void main(String[] args) {
        Runtime.getRuntime().addShutdownHook(new Linger());
        System.out.println("start");
        if (args[0].equals("exit")) System.exit(0);
        Linger worker = new Linger();
        worker.owner = Thread.currentThread();
        worker.start();
        if (args[0].equals("throw")) throw new IllegalStateException("entry");
    }
}
"""
        original_poll = _run.Guest.poll

        def poll(guest: _run.Guest) -> None:
            """Advances trace time at guest markers while the JVM is alive.

            Args:
                guest: Process under observation.

            Raises:
                _model.StopError: The real poll detected expiry.
            """
            start_seconds = guest.start_seconds
            self.assertLess(time.monotonic() - start_seconds, 30)
            original_poll(guest)
            markers = "".join(guest.stdout.chunks).splitlines()
            if not markers:
                return
            if markers[-1] == "start":
                clock.monotonic.return_value = start_seconds + 5
            elif markers[-1] == "later":
                self.assertEqual(
                    guest.recording.exit_due_seconds, start_seconds + 35
                )
                clock.monotonic.return_value = start_seconds + 15
            elif markers[-1] == "held":
                self.assertEqual(
                    guest.recording.exit_due_seconds,
                    start_seconds + 35 if guest.timeout_ms is None else None,
                )
                clock.monotonic.return_value = start_seconds + 34.999
                self.assertIsNone(guest.process.poll())
                original_poll(guest)
                clock.monotonic.return_value = start_seconds + 35
                self.assertIsNone(guest.process.poll())
                original_poll(guest)
                self.assertEqual(guest.timeout_ms, 45_000)
                clock.monotonic.return_value = start_seconds + 45
                original_poll(guest)
                self.fail("The tracing deadline did not stop the guest")

        for mode, timeout_ms, reason, expected_lines in (
            ("return", None, "guest_exit", [17, 22, 8, 10]),
            ("filtered", None, "guest_exit", [17, 8, 10]),
            ("throw", None, "guest_exception", [17, 21, 8, 10]),
            ("exit", None, "guest_exit", [17, 10]),
            ("exit", 45_000, "timeout", [17, 10]),
        ):
            with self.subTest(mode=mode, timeout_ms=timeout_ms):
                clock = mock.Mock(wraps=time)
                with (
                    mock.patch.object(java, "time", wraps=time) as trace_clock,
                    mock.patch.object(_run, "time", clock),
                    mock.patch.object(_debug, "time", clock),
                    mock.patch.object(_run.Guest, "poll", poll),
                ):
                    # Keep elapsed milliseconds exact across clock boundaries.
                    trace_clock.monotonic.side_effect = lambda: int(
                        time.monotonic()
                    )
                    result = java.trace(
                        source,
                        args=(mode,),
                        options=java.TraceOptions(
                            breakpoints=(17, 8, 10),
                            all_breakpoints=mode != "filtered",
                            timeout_ms=timeout_ms,
                        ),
                    )
                self.assertEqual(result.reason, reason, result.diagnostics)
                self.assertEqual(result.phase, "trace")
                self.assertEqual(
                    result.status, "stopped" if timeout_ms else "failed"
                )
                self.assertIsNone(result.guest_exit_code)
                self.assertEqual(
                    result.guest_outcome,
                    ("uncaught_exception", "java.lang.IllegalStateException")
                    if mode == "throw"
                    else ("unknown", None),
                )
                self.assertEqual(
                    result.context.counters["elapsedMillis"],
                    timeout_ms or 35_000,
                )
                if timeout_ms is None:
                    self.assertIn(
                        "Guest exit status unavailable after 30 s",
                        result.diagnostics,
                    )
                capture = result.capture
                assert capture is not None
                self.assertEqual(capture.completeness, "incomplete")
                self.assertEqual(
                    capture.stop_reason, "deadline" if timeout_ms else None
                )
                self.assertEqual(
                    [step.threads[0][1][-1][4] for step in capture.steps],
                    expected_lines,
                )
                if mode == "return":
                    entry_id = capture.steps[0].threads[0][1][-1][0]
                    self.assertEqual(
                        capture.steps[1].cause, ("method_exit", entry_id, True)
                    )
                elif mode == "throw":
                    self.assertEqual(capture.steps[1].cause, ("exception",))
                self.assertEqual(
                    "".join(capture.stdout[0]).splitlines(),
                    ["start", "held"]
                    if mode == "exit"
                    else ["start", "later", "held"],
                )

    def test_outcomes(self) -> None:
        """Distinguishes return, exit, throw and a neighbor's compile error."""
        bad = _SOURCE.replace(
            "int sum =", 'String s="java.lang.OutOfMemoryError:" '
        )
        jobs = [
            java.Job.from_text(_EXIT, args=(arg,))
            for arg in ("", "0", "1", "throw")
        ]
        jobs.insert(2, java.Job.from_text(bad))
        with java.Session(java.SessionOptions(max_jvms=2)) as session:
            results = session.trace_all(jobs)
        self.assertEqual(
            [x.reason for x in results],
            [None, None, "compile_error", "guest_exit", "guest_exception"],
        )
        self.assertEqual(
            [x.guest_exit_code for x in results], [0, 0, None, 1, 1]
        )
        self.assertEqual(
            [len(x.capture.steps) if x.capture else None for x in results],
            [1, 0, None, 0, 1],
        )
        self.assertIsNone(results[2].guest_outcome)
        self.assertTrue(results[2].diagnostics)
        for x in results:
            if x.capture:
                self.assertEqual("".join(x.capture.stdout[0]), "same")

    def test_batch_session_settings(self) -> None:
        """Rejects a session setting on the last job before dispatching any."""
        setting_by_name = {
            "jdk_home": java._jdk(None).parent,
            "max_jvms": 1,
            "worker_heap_mib": 512,
            "worker_max_requests": 100,
        }
        with java.Session(java.SessionOptions(**setting_by_name)) as session:
            for name, setting in setting_by_name.items():
                # Construct the invalid options inside trace_all.
                jobs = (
                    java.Job.from_text(
                        _SOURCE, options=java.TraceOptions(**overrides)
                    )
                    for overrides in ({}, {name: setting})
                )
                with (
                    self.subTest(name=name),
                    mock.patch.object(
                        concurrent.futures.ThreadPoolExecutor,
                        "submit",
                        side_effect=AssertionError(
                            "Dispatched before validation"
                        ),
                    ) as submit,
                    mock.patch.object(
                        _supervisor,
                        "Process",
                        side_effect=AssertionError(
                            "Launched before validation"
                        ),
                    ) as launch,
                ):
                    with self.assertRaisesRegex(TypeError, name):
                        session.trace_all(jobs)
                    submit.assert_not_called()
                    launch.assert_not_called()
            (accepted,) = session.trace_all([java.Job.from_text(_SOURCE)])
            self.assertEqual(accepted.status, "completed", accepted.diagnostics)
            assert accepted.capture
            self.assertEqual("".join(accepted.capture.stdout[0]), "22")

    def test_batch_limit_inheritance(self) -> None:
        """Reuses jobs in reverse order under finite and disabled defaults."""
        source = """public class Limits {
    public static void main(String[] args) {
        String label = args[0];
        System.out.print(label);
    }
}
"""
        overrides_by_label = {
            "disable": {"max_snapshots": None},
            "inherit": {},
            "restore": {"max_snapshots": 1},
            "defaults": {"max_snapshots": 1_000, "timeout_ms": 30_000},
            "output": {"max_snapshots": None, "max_output_bytes": 1},
        }
        jobs = tuple(
            java.Job.from_text(
                source,
                args=(label,),
                options=java.TraceOptions(breakpoints=(3, 4), **overrides),
            )
            for label, overrides in overrides_by_label.items()
        )
        for batch, snapshot_limit, timeout_ms in (
            (jobs, 1, 10_000),
            (jobs[::-1], None, 20_000),
        ):
            defaults = java.SessionOptions(
                max_jvms=1, max_snapshots=snapshot_limit, timeout_ms=timeout_ms
            )
            with java.Session(defaults) as session:
                results = session.trace_all(batch)
            self.assertEqual(
                defaults.values,
                {
                    "max_jvms": 1,
                    "max_snapshots": snapshot_limit,
                    "timeout_ms": timeout_ms,
                },
            )
            for job, result in zip(batch, results, strict=True):
                (label,) = job.args
                overrides = overrides_by_label[label]
                with self.subTest(label=label, snapshot_limit=snapshot_limit):
                    self.assertEqual(result.context.args, job.args)
                    limit_by_name = {
                        "max_snapshots": snapshot_limit,
                        "timeout_ms": timeout_ms,
                        "max_output_bytes": 1_048_576,
                    } | overrides
                    for name, limit in limit_by_name.items():
                        self.assertEqual(result.context.limits[name], limit)
                    capture = result.capture
                    assert capture is not None, result.diagnostics
                    if limit_by_name["max_snapshots"] == 1:
                        reason, lines, output = "snapshot_limit", [3], ""
                    elif label == "output":
                        reason, lines, output = "output_limit", [3, 4], "o"
                    else:
                        reason, lines, output = None, [3, 4], label
                    self.assertEqual(result.reason, reason)
                    self.assertEqual(
                        result.status, "stopped" if reason else "completed"
                    )
                    self.assertEqual(
                        [step.threads[0][1][-1][4] for step in capture.steps],
                        lines,
                    )
                    self.assertEqual("".join(capture.stdout[0]), output)
                    self.assertEqual(capture.stdout[1], label == "output")
                    assert job.options is not None
                    self.assertEqual(
                        job.options.values, {"breakpoints": (3, 4)} | overrides
                    )

    def test_budget_thresholds(self) -> None:
        """Crosses each disabled cap and still stops at a second finite cap."""
        source = """// --- Run.java ---
public class Run {
    public static void main(String[] args) throws Exception {
        Worker worker = new Worker();
        worker.start();
        worker.join();
    }
}
// --- Worker.java ---
class Worker extends Thread {
    public void run() {
        System.out.print("ok");
    }
}
"""

        def job(**limits: int | None) -> java.Job:
            """Requests the same multithreaded recording with given limits.

            Args:
                **limits: Explicit budget overrides for this job.

            Returns:
                A bounded two-file job with a joined worker.
            """
            return java.Job.from_text(
                source, options=java.TraceOptions(multithread=True, **limits)
            )

        inherited = job()
        for name, reasons in _REASONS_BY_BUDGET.items():
            other = (
                "max_output_bytes"
                if name == "max_snapshots"
                else "max_snapshots"
            )
            disabled = job(**{name: None})
            restored = job(**{name: 1})
            with self.subTest(budget=name):
                with java.Session(
                    java.SessionOptions(max_jvms=2, **{name: 1})
                ) as session:
                    capped, uncapped, repeated = session.trace_all(
                        (inherited, disabled, inherited)
                    )
                with java.Session(
                    java.SessionOptions(max_jvms=2, **{name: None})
                ) as session:
                    reset, unlimited = session.trace_all((restored, inherited))
                with java.Session(
                    java.SessionOptions(**{name: 1, other: 1})
                ) as session:
                    independent = session.trace(disabled)
                for result in (capped, repeated, reset):
                    self.assertEqual(
                        result.context.limits, _model.LIMITS | {name: 1}
                    )
                    self.assertEqual(
                        result.status, "stopped", result.diagnostics
                    )
                    self.assertIn(result.reason, reasons)
                    if name in ("max_source_files", "max_source_bytes"):
                        self.assertEqual(result.phase, "source")
                        self.assertIsNone(result.capture)
                    else:
                        self.assertEqual(result.phase, "trace")
                self.assertEqual(
                    independent.context.limits,
                    _model.LIMITS | {name: None, other: 1},
                )
                self.assertEqual(independent.status, "stopped")
                self.assertIn(independent.reason, _REASONS_BY_BUDGET[other])
                partial = independent.capture
                assert partial is not None, independent.diagnostics
                self.assertEqual(partial.stop_reason, "limit")
                if other == "max_snapshots":
                    self.assertEqual(len(partial.steps), 1)
                else:
                    self.assertEqual("".join(partial.stdout[0]), "o")
                    self.assertTrue(partial.stdout[1])
                for result in (uncapped, unlimited):
                    self.assertEqual(
                        result.context.limits, _model.LIMITS | {name: None}
                    )
                    self.assertEqual(
                        result.status, "completed", result.diagnostics
                    )
                    self.assertEqual(result.guest_exit_code, 0)
                    capture = result.capture
                    assert capture is not None
                    self.assertEqual("".join(capture.stdout[0]), "ok")
                    self.assertGreater(len(capture.steps), 1)
                    self.assertTrue(
                        any(
                            step.thread_details
                            and sum(
                                state != "TERMINATED"
                                for _, state in step.thread_details.values()
                            )
                            >= 2
                            for step in capture.steps
                        )
                    )

    def test_execution_defaults(self) -> None:
        """Checks independent and combined overrides on submitted jobs."""
        defaults = {
            "timeout_ms": 30_000,
            "max_snapshots": 1_000,
            "max_source_bytes": 4_194_304,
            "max_source_files": 256,
            "max_frames": 512,
        }
        overrides = {
            "timeout_ms": 10_000,
            "max_snapshots": 10_000,
            "max_source_bytes": 1_048_576,
            "max_source_files": 128,
            "max_frames": 4_096,
        }
        changes = [{}, *({k: v} for k, v in overrides.items()), overrides]
        jobs = [
            java.Job.from_text(_SOURCE, options=java.TraceOptions(**change))
            for change in changes
        ]
        with java.Session() as session:
            results = session.trace_all(jobs)
        for change, result in zip(changes, results, strict=True):
            self.assertEqual(result.status, "completed", result.diagnostics)
            limits = result.context.limits
            self.assertEqual(
                {k: limits[k] for k in defaults}, defaults | change
            )

    def test_same_lines(self) -> None:
        """Distinguishes a capped line stop from a filtered entry return."""
        jobs = [
            java.Job.from_text(
                _SOURCE, options=java.TraceOptions(all_breakpoints=True, **opts)
            )
            for opts in ({"max_snapshots": 5}, {"breakpoints": (3, 6, 7)})
        ]
        with java.Session() as session:
            for capped, filtered in (
                tuple(map(session.trace, jobs)),
                session.trace_all(jobs),
            ):
                self.assertEqual(
                    (capped.status, capped.reason),
                    ("stopped", "snapshot_limit"),
                )
                self.assertEqual(
                    (filtered.status, filtered.reason), ("completed", None)
                )
                for result in (capped, filtered):
                    assert result.capture
                    steps = result.capture.steps
                    frames = [step.threads[0][1][-1] for step in steps]
                    self.assertEqual([f[4] for f in frames], [6, 3, 3, 7, 8])
                    self.assertEqual(
                        result.context.counters["snapshotsCaptured"], 5
                    )
                    self.assertEqual("".join(result.capture.stdout[0]), "22")
                    expected = (
                        ("line_step",)
                        if result is capped
                        else ("method_exit", frames[0][0], True)
                    )
                    self.assertEqual(steps[-1].cause, expected)

    def test_analysis_deadline(self) -> None:
        """A deadline during source mapping leaves no guest or recording."""
        source = (
            "// --- Demo.java ---\n"
            + _SOURCE
            + "// --- Extra.java ---\nclass Extra {}"
        )
        job = java.Job.from_text(
            source, options=java.TraceOptions(timeout_ms=1000)
        )
        read = _source.read_class
        with (
            java.Session() as session,
            mock.patch.object(java, "time") as clock,
            mock.patch.object(
                _supervisor, "Process", wraps=_supervisor.Process
            ) as launch,
        ):
            clock.monotonic.return_value = 0.0

            def expire(
                path: pathlib.Path, root: pathlib.Path
            ) -> _source.ClassFile:
                """Advances to the deadline while mapping the first class.

                Args:
                    path: Actual class file.
                    root: Compilation directory.

                Returns:
                    The unmodified class metadata.
                """
                result = read(path, root)
                clock.monotonic.return_value += 1
                return result

            with mock.patch.object(_source, "read_class", side_effect=expire):
                single = session.trace(job)
                (batch,) = session.trace_all([job])
            self.assertEqual(
                [
                    pathlib.Path(c.args[0][0]).stem
                    for c in launch.call_args_list
                ],
                ["javac", "javac"],
            )
        for result in (single, batch):
            self.assertEqual(
                (result.status, result.phase, result.reason),
                ("stopped", "trace", "source_analysis_timeout"),
            )
            self.assertIsNone(result.capture)
            self.assertIsNone(result.guest_outcome)
            self.assertIsNone(result.guest_exit_code)
            self.assertIn("2 compilation units", " ".join(result.diagnostics))
            self.assertEqual(result.context.counters["elapsedMillis"], 1000)
            self.assertEqual(result.context.counters["droppedSnapshots"], 0)
            self.assertIsNone(result.context.counters["stdoutBytes"])

    def test_limits(self) -> None:
        """Retains a prefix, an empty recording or no recording by phase."""
        with java.Session() as session:
            jobs = [
                java.Job.from_text(
                    _SOURCE,
                    options=java.TraceOptions(
                        all_breakpoints=True, **{key: limit}
                    ),
                )
                for key, limit in (
                    ("max_snapshots", 5),
                    ("max_snapshot_bytes", 1),
                    ("max_source_bytes", 1),
                    ("max_output_bytes", 1),
                )
            ]
            partial, empty, absent, truncated = session.trace_all(jobs)
        self.assertEqual(partial.reason, "snapshot_limit")
        assert partial.capture and empty.capture and truncated.capture
        self.assertEqual(len(partial.capture.steps), 5)
        self.assertEqual(partial.context.counters["droppedSnapshots"], 0)
        self.assertEqual(
            (empty.status, empty.phase, empty.reason),
            ("stopped", "trace", "snapshot_byte_limit"),
        )
        self.assertEqual(empty.capture.steps, ())
        self.assertEqual(empty.context.counters["droppedSnapshots"], 1)
        self.assertIsNone(absent.capture)
        self.assertEqual(absent.phase, "source")
        self.assertEqual(truncated.capture.stdout, (("2",), True))
        self.assertEqual(truncated.reason, "output_limit")

    def test_line_input(self) -> None:
        """Tracks only completed standard input lines in UTF-16 units."""
        source = """import java.io.*;
import java.nio.charset.StandardCharsets;
public class Lines {
    public static void main(String[] args) throws Exception {
        var input = new BufferedReader(
            new InputStreamReader(System.in, StandardCharsets.UTF_8));
        var other = new BufferedReader(new StringReader("B\\n"));
        String first = input.readLine();
        other.readLine();
        String second = input.readLine();
        System.out.print(first.length() + second.length());
    }
}
"""
        jobs = [
            java.Job.from_text(
                source,
                stdin="a😀\nB\n" + tail,
                options=java.TraceOptions(breakpoints=(8, 9, 10, 11)),
            )
            for tail in ("", "C")
        ]
        with java.Session() as session:
            results = [session.trace(job) for job in jobs]
            results.extend(session.trace_all(jobs))
        for result in results:
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            self.assertEqual(
                [step.input for step in result.capture.steps],
                [("exact", units, "utf16") for units in (0, 4, 4, 6)],
            )
            self.assertEqual(result.capture.final_input, ("exact", 6, "utf16"))
            self.assertEqual("".join(result.capture.stdout[0]), "4")

        # The first read consumes the unterminated line. EOF adds nothing.
        filtered = java.trace(
            source.replace("second.length()", "(second == null ? 0 : 1)"),
            stdin="a😀",
            options=java.TraceOptions(breakpoints=(8,)),
        )
        self.assertEqual(filtered.status, "completed", filtered.diagnostics)
        assert filtered.capture
        (before,) = filtered.capture.steps
        self.assertEqual(before.input, ("exact", 0, "utf16"))
        self.assertEqual(filtered.capture.final_input, ("exact", 3, "utf16"))

        # A different position at the line stop invalidates the last read.
        with mock.patch.object(
            _frames.Frames, "line_position", side_effect=[4, 5]
        ):
            changed = java.trace(
                source,
                stdin=jobs[1].stdin,
                options=java.TraceOptions(breakpoints=(10,)),
            )
        self.assertEqual(changed.status, "completed", changed.diagnostics)
        assert changed.capture
        (unconfirmed,) = changed.capture.steps
        self.assertEqual(unconfirmed.input, ("upper_bound", 9, "byte"))
        self.assertEqual(changed.capture.final_input, unconfirmed.input)

        # Confirm the first return at the line stop, then cancel while
        # processing the second return. The earlier step keeps its position.
        with mock.patch.object(
            _frames.Frames,
            "line_position",
            side_effect=[4, 4, _model.StopError("cancelled")],
        ):
            cancelled = java.trace(
                source,
                stdin=jobs[1].stdin,
                options=java.TraceOptions(breakpoints=(10,)),
            )
        self.assertEqual(cancelled.status, "cancelled")
        assert cancelled.capture
        (retained,) = cancelled.capture.steps
        self.assertEqual(retained.input, ("exact", 4, "utf16"))
        self.assertEqual(
            cancelled.capture.final_input, ("upper_bound", 9, "byte")
        )

    def test_interrupted_line_input(self) -> None:
        """Keeps completed reads separate from the unfinished fourth step."""
        source = """import java.io.*;
import java.nio.charset.StandardCharsets;
public class Partial {
    public static void main(String[] args) throws Exception {
        int[] numbers = {1};
        var reader = new BufferedReader(
            new InputStreamReader(System.in, StandardCharsets.UTF_8));
        reader.readLine();
        System.out.print("A");
        numbers[0] = 2;
        reader.readLine();
        System.out.print("B");
        System.err.print("C");
        System.out.print("unexpected");
    }
}
"""
        exact = ("exact", 5, "utf16")
        bound = ("upper_bound", 6, "byte")
        timeout = _model.StopError("timeout")
        cancel = _model.StopError("cancelled")
        rejected = _wire.ProtocolError(25)
        for failure, status, reason, stop_reason, final_input in (
            (timeout, "stopped", "timeout", "deadline", exact),
            (cancel, "cancelled", "cancelled", "cancelled", exact),
            (rejected, "failed", "tracer_error", "tracer_failure", exact),
            (EOFError(), "failed", "tracer_error", "tracer_failure", bound),
        ):
            with self.subTest(failure=failure):
                # No static fields. Interrupt after reading the fourth set
                # of locals but before committing the snapshot.
                with mock.patch.object(
                    _frames.Frames,
                    "statics",
                    autospec=True,
                    side_effect=[{}, {}, {}, failure],
                ) as read_statics:
                    result = java.trace(
                        source,
                        stdin="a\nbc\nZ",
                        options=java.TraceOptions(
                            breakpoints=(8, 9, 10, 14), remove_main_args=True
                        ),
                    )
                self.assertEqual(
                    (result.status, result.reason), (status, reason)
                )
                self.assertEqual(result.guest_outcome, ("unknown", None))
                self.assertIsNone(result.guest_exit_code)
                capture = result.capture
                assert capture
                self.assertEqual(capture.completeness, "incomplete")
                self.assertEqual(capture.stop_reason, stop_reason)
                self.assertEqual(
                    result.context.counters["snapshotsCaptured"], 3
                )
                self.assertEqual(
                    [step.threads[0][1][-1][4] for step in capture.steps],
                    [8, 9, 10],
                )
                retained = capture.steps[-1]
                reference = retained.threads[0][1][-1][2]["numbers"][3]
                pending = read_statics.call_args.args[0]
                self.assertEqual(
                    pending.objects[reference[1]],
                    ("array", "int[]", (("primitive", "int", 2),)),
                )
                self.assertEqual(
                    retained.objects[reference[1]],
                    ("array", "int[]", (("primitive", "int", 1),)),
                )
                self.assertEqual(retained.input, ("exact", 2, "utf16"))
                self.assertEqual(retained.visible_chunks, (1, 0))
                self.assertEqual("".join(capture.stdout[0]), "AB")
                self.assertEqual("".join(capture.stderr[0]), "C")
                self.assertEqual(capture.final_input, final_input)

    def test_interrupted_resume(self) -> None:
        """A sent Resume invalidates suspension evidence before its reply."""
        command = _wire.Connection.command
        interrupt = mock.Mock(side_effect=_model.StopError("cancelled"))

        def resume(
            connection: _wire.Connection,
            group: int,
            command_id: int,
            *args: Any,
            **kwargs: Any,
        ) -> _source.Reader:
            """Interrupts the first Resume reply after the selected hit.

            Args:
                connection: Live debugger connection.
                group: JDWP command set.
                command_id: Command within the set.
                *args: Original request arguments.
                **kwargs: Original reply limits.

            Returns:
                The original reply for earlier requests.

            Raises:
                StopError: Cancelled after sending Resume.
            """
            if (group, command_id) == (1, 9) and visible.called:
                guest = visible.call_args.args[0]
                self.assertEqual(guest.recording.captured, 1)
                with mock.patch.object(connection, "_packet", interrupt):
                    return command(
                        connection, group, command_id, *args, **kwargs
                    )
            return command(connection, group, command_id, *args, **kwargs)

        with (
            mock.patch.object(
                _run.Guest,
                "visible",
                autospec=True,
                side_effect=_run.Guest.visible,
            ) as visible,
            mock.patch.object(_wire.Connection, "command", resume),
        ):
            result = java.trace(
                _READ_LOOP,
                stdin="a\nbc\nZ",
                options=java.TraceOptions(breakpoints=(12,)),
            )
        interrupt.assert_called_once()
        self.assertEqual(result.status, "cancelled", result.diagnostics)
        self.assertEqual(result.reason, "cancelled")
        self.assertEqual(result.context.counters["droppedSnapshots"], 0)
        capture = result.capture
        assert capture
        self.assertEqual(capture.completeness, "incomplete")
        self.assertEqual(capture.stop_reason, "cancelled")
        (step,) = capture.steps
        self.assertEqual(step.threads[0][1][-1][4], 12)
        self.assertEqual(step.input, ("exact", 2, "utf16"))
        self.assertEqual(capture.final_input, ("upper_bound", 6, "byte"))

    def test_interrupted_replacement(self) -> None:
        """A failed replacement keeps the first hit and its byte charge."""
        visible = _run.Guest.visible
        stdin = "a\nbc\nZ"
        completed = java.trace(
            _READ_LOOP,
            stdin=stdin,
            options=java.TraceOptions(breakpoints=(12,), keep="latest"),
        )
        self.assertEqual(completed.status, "completed", completed.diagnostics)
        assert completed.capture
        (latest,) = completed.capture.steps
        self.assertEqual(completed.context.counters["snapshotsCaptured"], 2)
        latest_array_id = latest.threads[0][1][-1][2]["numbers"][3][1]
        self.assertEqual(
            latest.objects[latest_array_id],
            ("array", "int[]", (("primitive", "int", 2),)),
        )
        self.assertEqual(latest.input, ("exact", 5, "utf16"))
        # Allow either hit alone, but not both during replacement.
        latest_bytes = completed.context.counters["retainedBytes"]
        assert latest_bytes
        options = java.TraceOptions(
            breakpoints=(12,),
            keep="latest",
            max_trace_bytes=latest_bytes + latest_bytes // 2,
        )

        def observe(guest: _run.Guest) -> tuple[int, int]:
            """Records the first hit's cost before the second can commit.

            Args:
                guest: Suspended guest at the selected line.

            Returns:
                Visible output chunk counts.

            Raises:
                StopError: Cancellation or expiry on the second hit.
            """
            if guest.recording.captured == 1:
                retained_sizes_bytes.append(guest.recording.retained)
                if reason == "cancelled":
                    assert isinstance(guest.closed, threading.Event)
                    guest.closed.set()
                if reason != "trace_limit":
                    with mock.patch.object(_run, "time", wraps=time) as clock:
                        assert guest.timeout_ms
                        clock.monotonic.return_value = (
                            guest.start_seconds + guest.timeout_ms / 1000 + 1
                        )
                        return visible(guest)
            return visible(guest)

        for reason, status, stop_reason, dropped_count in (
            ("cancelled", "cancelled", "cancelled", 0),
            ("timeout", "stopped", "deadline", 0),
            ("trace_limit", "stopped", "limit", 1),
        ):
            retained_sizes_bytes: list[int] = []
            with (
                self.subTest(reason=reason),
                mock.patch.object(_run.Guest, "visible", observe),
            ):
                result = java.trace(_READ_LOOP, stdin=stdin, options=options)
                self.assertEqual(
                    (result.status, result.reason),
                    (status, reason),
                    result.diagnostics,
                )
                self.assertEqual(result.guest_outcome, ("unknown", None))
                self.assertIsNone(result.guest_exit_code)
                capture = result.capture
                assert capture
                self.assertEqual(capture.completeness, "incomplete")
                self.assertEqual(capture.stop_reason, stop_reason)
                (step,) = capture.steps
                frame = step.threads[0][1][-1]
                self.assertEqual(frame[4], 12)
                array_id = frame[2]["numbers"][3][1]
                self.assertEqual(
                    step.objects[array_id],
                    ("array", "int[]", (("primitive", "int", 1),)),
                )
                self.assertEqual(step.input, ("exact", 2, "utf16"))
                self.assertEqual(capture.final_input, ("exact", 5, "utf16"))
                stdout_count, stderr_count = step.visible_chunks
                self.assertEqual("".join(capture.stdout[0][:stdout_count]), "1")
                self.assertEqual("".join(capture.stderr[0][:stderr_count]), "")
                self.assertEqual("".join(capture.stdout[0]), "12")
                self.assertEqual("".join(capture.stderr[0]), "1")
                counters = result.context.counters
                self.assertEqual(counters["snapshotsCaptured"], 1)
                self.assertEqual(counters["snapshotsRetained"], 1)
                self.assertEqual(counters["droppedSnapshots"], dropped_count)
                (first_bytes,) = retained_sizes_bytes
                self.assertEqual(counters["retainedBytes"], first_bytes)
                self.assertGreater(first_bytes, 0)
                self.assertLess(first_bytes, latest_bytes)

    def test_line_input_fallback(self) -> None:
        """Rejects a relative buffer index and a read after skipping bytes."""
        source = """import java.io.*;
import java.nio.charset.StandardCharsets;
public class Mixed {
    public static void main(String[] args) throws Exception {
        int size = Integer.parseInt(args[0]);
        var reader = new BufferedReader(
            new InputStreamReader(System.in, StandardCharsets.UTF_8), size);
        if (size > 2) System.in.skip(6);
        System.out.print(reader.readLine());
    }
}
"""
        for size, expected_text in (("2", "a😀"), ("32", "B")):
            result = java.trace(source, stdin="a😀\nB\nC", args=(size,))
            self.assertEqual(result.status, "completed", result.diagnostics)
            assert result.capture
            self.assertEqual("".join(result.capture.stdout[0]), expected_text)
            self.assertEqual(
                result.capture.final_input, ("upper_bound", 9, "byte")
            )

    def test_input_rewind(self) -> None:
        """A rewind after the last hit invalidates only the final cursor."""
        source = """import java.io.*;
import java.nio.charset.StandardCharsets;
public class Rewind {
    public static void main(String[] args) throws Exception {
        var reader = new BufferedReader(
            new InputStreamReader(System.in, StandardCharsets.UTF_8));
        reader.readLine();
        new FileInputStream(FileDescriptor.in).getChannel().position(0);
    }
}
"""
        result = java.trace(
            source, stdin="a\nb", options=java.TraceOptions(breakpoints=(8,))
        )
        self.assertEqual(result.status, "completed", result.diagnostics)
        assert result.capture
        (step,) = result.capture.steps
        self.assertEqual(step.input, ("exact", 2, "utf16"))
        self.assertEqual(result.capture.final_input, ("unknown", None, None))

    def test_input_bound(self) -> None:
        """Keeps buffered byte bounds separate from logical reads."""
        source = """public class Fetch {
    public static void main(String[] args) throws Exception {
        new java.io.StringReader("unused").read();
        var direct = new java.io.FileInputStream(java.io.FileDescriptor.in);
        int first = direct.read();
        int second = System.in.read();
        System.out.print(first + "," + second);
    }
}
"""
        jobs = [
            java.Job.from_text(
                source,
                stdin="ab😀\nB\nC",
                options=java.TraceOptions(breakpoints=lines),
            )
            for lines in ((5, 6, 7), (5, 6))
        ]
        with java.Session() as session:
            single_results = [session.trace(job) for job in jobs]
            batch_results = session.trace_all(jobs)

        # The direct read fetches 'a'. System.in fetches the remaining
        # nine bytes even though the program only asks for 'b'.
        before_read = ("upper_bound", 0, "byte")
        after_direct = ("upper_bound", 1, "byte")
        after_buffered = ("upper_bound", 10, "byte")
        expected_cursors = (before_read, after_direct, after_buffered)
        for results in (single_results, batch_results):
            for result, cursors in zip(
                results, (expected_cursors, expected_cursors[:2]), strict=True
            ):
                self.assertEqual(result.status, "completed", result.diagnostics)
                assert result.capture
                self.assertEqual(
                    tuple(step.input for step in result.capture.steps), cursors
                )
                self.assertEqual(result.capture.final_input, after_buffered)
                self.assertEqual("".join(result.capture.stdout[0]), "97,98")

        stopped = java.trace(
            source,
            stdin=jobs[0].stdin,
            options=java.TraceOptions(breakpoints=(6, 7), max_snapshots=1),
        )
        self.assertEqual(stopped.reason, "snapshot_limit")
        assert stopped.capture
        (retained,) = stopped.capture.steps
        self.assertEqual(retained.input, after_direct)
        self.assertEqual(stopped.capture.final_input, after_buffered)

    def test_stop_before_disconnect(self) -> None:
        """Keeps the debugger connected until the stopped guest is reaped."""
        source = """public class Stop {
    public static void main(String[] args) {
        System.out.print("before");
        System.out.print("after");
    }
}
"""
        finish = _run._finish
        socket_states = []

        def observe_cleanup(process: subprocess.Popen) -> None:
            """Checks the connected socket at the end of guest cleanup.

            Args:
                process: Owned compiler, worker or guest.
            """
            finish(process)
            if connect.called:
                self.assertIsNotNone(process.returncode)
                socket_states.append(connect.call_args.args[0].fileno() != -1)

        with (
            mock.patch.object(
                _wire, "Connection", wraps=_wire.Connection
            ) as connect,
            mock.patch.object(_run, "_finish", side_effect=observe_cleanup),
        ):
            result = java.trace(
                source,
                options=java.TraceOptions(breakpoints=(3, 4), max_snapshots=1),
            )
        self.assertEqual(socket_states, [True])
        self.assertEqual(connect.call_args.args[0].fileno(), -1)
        self.assertEqual(result.reason, "snapshot_limit")
        self.assertIsNone(result.guest_exit_code)
        assert result.capture
        self.assertEqual(len(result.capture.steps), 1)
        self.assertEqual("".join(result.capture.stdout[0]), "before")

    def test_multithread(self) -> None:
        """Keeps thread identity even across renaming and empty stacks."""
        src = """public class Child {
    static Thread saved;
    public static void main(String[] args) throws Exception {
        Thread child = new Thread(() -> {
            Thread.currentThread().setName("second");
            System.out.print("child");
        }, "main");
        saved = child;
        child.start();
        child.join();
    }
}
"""
        result = java.trace(src, options=java.TraceOptions(multithread=True))
        self.assertEqual(result.status, "completed", result.diagnostics)
        capture = result.capture
        assert capture and capture.multithread
        names = {}
        for step in capture.steps:
            assert step.thread_details
            self.assertIn(step.triggering_thread_id, step.thread_details)
            self.assertEqual(
                set(step.thread_details), dict(step.threads).keys()
            )
            for thread_id, (name, _) in step.thread_details.items():
                names.setdefault(thread_id, set()).add(name)
        (child,) = [k for k, v in names.items() if {"main", "second"} <= v]
        self.assertTrue(
            any(
                step.thread_details
                and child in step.objects
                and step.statics.get("Child.saved")
                == ("declared", "java.lang.Thread", False, ("ref", child))
                and step.thread_details.get(child, (None, None))[0] == "main"
                and sum(
                    name == "main" for name, _ in step.thread_details.values()
                )
                == 2
                for step in capture.steps
            )
        )
        self.assertTrue(
            any(
                s.cause == ("thread_death",)
                and s.triggering_thread_id == child
                and not dict(s.threads)[child]
                for s in capture.steps
            )
        )

    def test_parent_cancel(self) -> None:
        """A parent can stop an untimed guest without sharing session state."""
        source = """public class Waiting {
    public static void main(String[] args) throws Exception {
        System.out.println("ready");
        Thread.sleep(5000);
    }
}
"""
        stop = threading.Event()
        with java.Session(_cancel=stop):
            pass
        self.assertFalse(stop.is_set())
        original_poll = _run.Guest.poll

        def cancel(guest: _run.Guest) -> None:
            """Signals the parent stop after the guest writes its marker.

            Args:
                guest: Running guest under observation.

            Raises:
                _model.StopError: Cancellation or another tracing limit.
            """
            original_poll(guest)
            if "ready" in "".join(guest.stdout.chunks):
                stop.set()
                original_poll(guest)

        settings = java.SessionOptions(timeout_ms=None)
        with (
            java.Session(settings, _cancel=stop) as session,
            mock.patch.object(_run.Guest, "poll", cancel),
        ):
            result = session.trace(java.Job.from_text(source))
        self.assertEqual(result.status, "cancelled")
        self.assertIsNone(result.guest_exit_code)
        assert result.capture is not None
        self.assertEqual(result.capture.stop_reason, "cancelled")
        self.assertEqual(
            "".join(result.capture.stdout[0]).splitlines(), ["ready"]
        )

    def test_close_during_exit(self) -> None:
        """Cancels a live guest after entry return and keeps later output."""
        source = """public class AfterReturn extends Thread {
    Thread owner = Thread.currentThread();
    public void run() {
        try {
            owner.join();
            System.out.println("held");
            Thread.sleep(60000);
        } catch (InterruptedException e) { throw new AssertionError(e); }
    }
    public static void main(String[] args) {
        System.out.println("entry");
        new AfterReturn().start();
    }
}
"""
        waiting = concurrent.futures.Future[_run.Guest]()
        original_poll = _run.Guest.poll

        def observe(guest: _run.Guest) -> None:
            """Signals the caller when the worker has joined the entry thread.

            Args:
                guest: Guest whose output is being drained.

            Raises:
                _model.StopError: The session closed or a limit was reached.
            """
            original_poll(guest)
            if "held" in "".join(guest.stdout.chunks):
                waiting.set_result(guest)
                assert isinstance(guest.closed, threading.Event)
                self.assertTrue(guest.closed.wait(15))
                original_poll(guest)

        job = java.Job.from_text(
            source, options=java.TraceOptions(timeout_ms=None)
        )
        with (
            concurrent.futures.ThreadPoolExecutor(1) as pool,
            java.Session() as session,
            mock.patch.object(_run.Guest, "poll", observe),
        ):
            pending = pool.submit(session.trace, job)
            guest = waiting.result(timeout=15)
            self.assertIsNotNone(guest.recording.exit_due_seconds)
            self.assertIsNone(guest.process.poll())
            session.close()
            self.assertIsNotNone(guest.process.returncode)
            result = pending.result(timeout=15)

        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.reason, "cancelled")
        self.assertEqual(result.guest_outcome, ("unknown", None))
        self.assertIsNone(result.guest_exit_code)
        capture = result.capture
        assert capture is not None
        self.assertEqual(capture.completeness, "incomplete")
        self.assertEqual(capture.stop_reason, "cancelled")
        (entry_return,) = capture.steps
        entry_id = entry_return.threads[0][1][-1][0]
        self.assertEqual(entry_return.cause, ("method_exit", entry_id, True))
        chunks = capture.stdout[0]
        visible_count = entry_return.visible_chunks[0]
        self.assertEqual(
            "".join(chunks[:visible_count]).splitlines(), ["entry"]
        )
        self.assertEqual("".join(chunks).splitlines(), ["entry", "held"])

    def test_close_after_finalization(self) -> None:
        """Waits for workspace cleanup without changing a finalized result."""
        original_run = _run.Guest.run

        def hold_result(
            guest: _run.Guest,
            work: pathlib.Path,
            jdk_bin: pathlib.Path,
            context: _model.Context,
        ) -> _model.Result:
            """Holds the real guest result until close waits for this job.

            Args:
                guest: Dedicated guest for the current job.
                work: Temporary workspace owned by the session.
                jdk_bin: Selected JDK bin directory.
                context: Measurements for the submitted job.

            Returns:
                The original guest result before delivery.
            """
            result = original_run(guest, work, jdk_bin, context)
            finalized.set_result((work, copy.deepcopy(result)))
            self.assertTrue(allow_cleanup.wait(15))
            return result

        def release_cleanup(timeout: float | None = None) -> bool:
            """Lets the tracing thread return while close waits for cleanup.

            Args:
                timeout: Requested condition wait in seconds, if bounded.

            Returns:
                Whether a tracing thread notified the condition.
            """
            allow_cleanup.set()
            is_notified = original_wait(timeout if timeout is not None else 15)
            self.assertTrue(is_notified)
            return is_notified

        def notify_after_cleanup() -> None:
            """Checks the workspace before the caller can resume."""
            try:
                self.assertFalse(workspace.exists())
            finally:
                original_notify_all()

        for argument, expected_status in (
            ("", "completed"),
            ("throw", "failed"),
        ):
            with (
                self.subTest(argument=argument),
                concurrent.futures.ThreadPoolExecutor(1) as pool,
                java.Session() as session,
                mock.patch.object(_run.Guest, "run", hold_result),
            ):
                finalized = concurrent.futures.Future[
                    tuple[pathlib.Path, _model.Result]
                ]()
                allow_cleanup = threading.Event()
                job = java.Job.from_text(_EXIT, args=(argument,))
                pending = pool.submit(session.trace, job)
                workspace, expected_result = finalized.result(timeout=15)
                self.assertTrue(workspace.is_dir())
                self.assertEqual(expected_result.status, expected_status)
                original_wait = session._condition.wait
                original_notify_all = session._condition.notify_all
                with (
                    mock.patch.object(
                        session._condition, "wait", release_cleanup
                    ),
                    mock.patch.object(
                        session._condition, "notify_all", notify_after_cleanup
                    ),
                ):
                    session.close()
                self.assertFalse(workspace.exists())
                self.assertEqual(pending.result(timeout=15), expected_result)

    def test_cancel(self) -> None:
        """Preserves earlier results and cancels only this session's work."""
        source = """public class Batch {
    public static void main(String[] args) throws Exception {
        System.out.println(args[0]);
        if (args[0].equals("throw")) throw new IllegalStateException();
        if (args[0].equals("active")) Thread.sleep(60000);
    }
}
"""
        labels = ("ok", "limit", "throw", "active", "queued")
        selected = java.TraceOptions(breakpoints=(3,))
        limited = java.TraceOptions(breakpoints=(3, 4), max_snapshots=1)
        jobs = [
            java.Job.from_text(
                source,
                args=(label,),
                options=limited if label == "limit" else selected,
            )
            for label in labels
        ]
        control = java.Job.from_text(
            source, args=("control",), options=selected
        )
        active_ready = concurrent.futures.Future[_run.Guest]()
        control_ready = concurrent.futures.Future[_run.Guest]()
        resume_control = threading.Event()
        original_poll = _run.Guest.poll

        def observe(guest: _run.Guest) -> None:
            """Pauses the control at VM start and the active job after output.

            Args:
                guest: Running guest in either session.

            Raises:
                _model.StopError: The session closed or a limit was reached.
            """
            original_poll(guest)
            if (
                guest.submission.job.args == ("control",)
                and guest.recording.has_started
                and not control_ready.done()
            ):
                control_ready.set_result(guest)
                self.assertTrue(resume_control.wait(60))
            if not active_ready.done() and "active" in "".join(
                guest.stdout.chunks
            ):
                active_ready.set_result(guest)
                assert isinstance(guest.closed, threading.Event)
                self.assertTrue(guest.closed.wait(30))
                original_poll(guest)

        settings = java.SessionOptions(max_jvms=1, timeout_ms=None)
        with (
            concurrent.futures.ThreadPoolExecutor(2) as pool,
            java.Session(settings) as other_session,
            java.Session(settings) as session,
            mock.patch.object(_run.Guest, "poll", observe),
        ):
            independent = pool.submit(other_session.trace, control)
            try:
                other_guest = control_ready.result(timeout=15)
                with mock.patch.object(
                    _supervisor, "Process", wraps=_supervisor.Process
                ) as launch:
                    batch = pool.submit(session.trace_all, jobs)
                    active_guest = active_ready.result(timeout=30)
                    workspace = pathlib.Path(launch.call_args.kwargs["cwd"])
                    self.assertTrue(workspace.is_dir())
                    self.assertIsNone(active_guest.process.poll())
                    self.assertIsNone(other_guest.process.poll())
                    session.close()
                    self.assertIsNotNone(active_guest.process.returncode)
                    self.assertFalse(workspace.exists())
                    self.assertIsNone(other_guest.process.poll())
                    results = batch.result(timeout=15)
            finally:
                resume_control.set()
            control_result = independent.result(timeout=15)
            self.assertEqual(
                control_result.status, "completed", control_result.diagnostics
            )
            self.assertEqual(control_result.guest_exit_code, 0)
            assert control_result.capture
            self.assertEqual(
                "".join(control_result.capture.stdout[0]).splitlines(),
                ["control"],
            )

        commands = [call.args[0] for call in launch.call_args_list]
        self.assertEqual(
            [pathlib.Path(command[0]).stem for command in commands],
            ["javac", "java"] * 4,
        )
        self.assertEqual(
            tuple(command[-1] for command in commands[1::2]), labels[:-1]
        )
        self.assertEqual(
            [result.context.args for result in results],
            [(label,) for label in labels],
        )
        self.assertEqual(
            [result.status for result in results],
            ["completed", "stopped", "failed", "cancelled", "cancelled"],
        )
        self.assertEqual(
            [result.reason for result in results],
            [
                None,
                "snapshot_limit",
                "guest_exception",
                "cancelled",
                "cancelled",
            ],
        )
        self.assertEqual(
            [result.guest_exit_code for result in results],
            [0, None, 1, None, None],
        )
        self.assertEqual(
            [result.guest_outcome for result in results],
            [
                ("success", None),
                ("unknown", None),
                ("uncaught_exception", "java.lang.IllegalStateException"),
                ("unknown", None),
                None,
            ],
        )
        self.assertIsNone(results[-1].capture)
        for result, stop_reason in zip(
            results[:-1], (None, "limit", None, "cancelled"), strict=True
        ):
            capture = result.capture
            assert capture
            self.assertEqual(capture.stop_reason, stop_reason)
            self.assertEqual(
                capture.completeness,
                "complete" if result.status == "completed" else "incomplete",
            )
            self.assertEqual(
                "".join(capture.stdout[0]).splitlines(),
                list(result.context.args),
            )
            self.assertEqual(
                [step.threads[0][1][-1][4] for step in capture.steps],
                [3, 4] if result.reason == "guest_exception" else [3],
            )

    def test_notices(self) -> None:
        """Charges guest output identical to a verified startup notice."""
        source = """public class Notice {
    public static void main(String[] args) {
        System.out.print(System.getProperty("test.notice"));
        System.err.println(args[0]);
    }
}
"""
        setting = "-Dtest.notice=ok"
        for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"):
            prefix = "NOTE: " if name == "JDK_JAVA_OPTIONS" else ""
            notice = f"{prefix}Picked up {name}: {setting}"
            with (
                self.subTest(name=name),
                mock.patch.dict(os.environ, {name: setting}),
            ):
                result = java.trace(
                    source,
                    args=(notice,),
                    options=java.TraceOptions(
                        max_output_bytes=len(notice.encode()) + 2
                    ),
                )
                self.assertEqual(result.status, "completed", result.diagnostics)
                capture = result.capture
                assert capture
                self.assertEqual("".join(capture.stdout[0]), "ok")
                self.assertIn(
                    "".join(capture.stderr[0]), (notice + "\n", notice + "\r\n")
                )

    def test_empty_entry(self) -> None:
        """An empty main still returns when its line has no selected stop."""
        source = """public class Same {
    public static void main(String[] args) {
        return;
    }
}
"""
        jobs = [
            java.Job.from_text(
                source, options=java.TraceOptions(max_snapshots=1, **opts)
            )
            for opts in (
                {},
                {"all_breakpoints": True, "breakpoints": (99,)},
                {"all_breakpoints": True},
            )
        ]
        with java.Session() as session:
            final, filtered, limited = session.trace_all(jobs)
        for result in (final, filtered, limited):
            self.assertEqual(result.context.counters["snapshotsCaptured"], 1)
            assert result.capture
            (step,) = result.capture.steps
            (call,) = step.threads[0][1]
            self.assertEqual(call[4], 3)
            if result is limited:
                self.assertEqual(step.cause, ("line_step",))
                self.assertEqual(result.reason, "snapshot_limit")
            else:
                self.assertEqual(step.cause, ("method_exit", call[0], True))
                self.assertEqual(result.status, "completed")

    def test_recursion(self) -> None:
        """Keeps the latest final return per location and every timed hit."""
        jobs = []
        for body in (
            "",
            "return;",
            "System.exit(0);",
            'Integer.parseInt("x");',
        ):
            source = _NESTED.replace("throw new IllegalStateException();", body)
            jobs.append(java.Job.from_text(source))
        jobs.append(java.Job.from_text(jobs[0].source or "", options=_ALL))
        with java.Session() as session:
            results = session.trace_all(jobs)
        self.assertEqual(
            [x.reason for x in results],
            [None, None, None, "guest_exception", None],
        )
        self.assertEqual(
            [x.context.counters["snapshotsCaptured"] for x in results[:4]],
            [2, 2, 1, 1],
        )
        for result, flags in zip(
            results,
            ([True], [False, True], [False], [False], [False, True]),
            strict=True,
        ):
            capture = result.capture
            assert capture
            self.assertEqual(
                [
                    s.cause[2]
                    for s in capture.steps
                    if s.cause[0] == "method_exit"
                ],
                flags,
            )

    def test_bundle(self) -> None:
        """Preserves the first actual source line after all marker endings."""
        first = """public class Run {
    public static void main(String[] a) {
        System.out.println(Other.answer());
    }
}
"""
        other = """class Other {
    static int answer() {
        return 42;
    }
}
"""
        jobs = []
        for sep in ("\n", "\r\n", "\r", "\x85", "\u2028", "\u2029"):
            source = (
                f"// --- Run.java ---{sep}{first}// === Other.java ==={sep}"
            )
            jobs.append(
                java.Job.from_text(
                    source + "\r\n" + other,
                    options=java.TraceOptions(breakpoints=("Other.java:4",)),
                )
            )
        with java.Session() as session:
            results = session.trace_all(jobs)
        for result in results:
            self.assertEqual(result.status, "completed", result.diagnostics)
            capture = result.capture
            assert capture
            self.assertEqual(len(capture.steps), 1)
            self.assertEqual(
                capture.steps[0].threads[0][1][-1][3:], ("Other.java", 4)
            )
            self.assertEqual(capture.steps[0].visible_chunks, (0, 0))
            self.assertEqual("".join(capture.stdout[0]).strip(), "42")

    def test_timeout(self) -> None:
        """A finite tracing deadline interrupts a guest waiting for exit."""
        source = """public class Slow {
    public static void main(String[] a) throws Exception {
        Thread.sleep(15000);
    }
}
"""
        result = java.trace(
            source,
            options=java.TraceOptions(timeout_ms=750, all_breakpoints=True),
        )
        self.assertEqual(result.reason, "timeout")
        self.assertIsNone(result.guest_exit_code)
        self.assertGreaterEqual(
            result.context.counters["elapsedMillis"] or 0, 750
        )
        assert result.capture
        self.assertEqual(result.capture.stop_reason, "deadline")

    def test_compiler_evidence(self) -> None:
        """Requires a compiler stack for a heap stop, beyond a numeric exit."""
        heap = b"java.lang.OutOfMemoryError: Java heap space\n"
        for compiler_output, reason in (
            (b"", "compile_error"),
            (heap, "compile_error"),
            (
                heap
                + b"\tat jdk.compiler/com.sun.tools.javac.Main.compile()\n",
                "compiler_heap_limit",
            ),
        ):
            with (
                java.Session() as session,
                mock.patch.object(_supervisor, "Process") as launch,
            ):
                compiler = launch.return_value.__enter__.return_value
                compiler.communicate.return_value = (compiler_output, None)
                compiler.returncode = 3
                result = session.trace(java.Job.from_text(_SOURCE))
                self.assertEqual(result.reason, reason)
                if reason == "compiler_heap_limit":
                    self.assertIn("512 MiB", result.diagnostics[0])
                self.assertEqual(result.phase, "compile")
                self.assertIsNone(result.capture)
                self.assertIsNone(result.guest_outcome)
                self.assertEqual(launch.call_count, 1)

    def test_package_tokens(self) -> None:
        """Only a package declaration outside a literal sets the debug path."""
        block = r'''public class Demo {
    public static void main(String[] args) {
        String text = """
            \"""
            package fake.pkg;
            """;
        System.out.print(text.length());
    }
}
'''
        qualified = "package a /* comment */ .\n b;\n" + _SOURCE
        with java.Session() as session:
            for source, source_file, line in (
                (block, "Demo.java", 7),
                (qualified, "a/b/Demo.java", 9),
            ):
                job = java.Job.from_text(source)
                self.assertIn((source_file, line), session.breakpoints(job))
                result = session.trace(job)
                self.assertEqual(result.status, "completed", result.diagnostics)
                self.assertEqual(result.context.entry_file, source_file)
                self.assertEqual(result.context.sources, {source_file: source})

    def test_unicode_source(self) -> None:
        """Resolves escaped Java keywords without rewriting the source."""
        source = r"""public cl\u0061ss Name {
    public static void ma\u0069n(String[] args) {
        // next \u000a System.out.print(42);
    }
}
"""
        result = java.trace(source, options=_ALL)
        self.assertEqual(result.status, "completed", result.diagnostics)
        self.assertEqual(result.context.sources, {"Name.java": source})
        assert result.capture
        self.assertEqual(result.capture.steps[0].threads[0][1][-1][4], 3)
        self.assertEqual("".join(result.capture.stdout[0]), "42")
