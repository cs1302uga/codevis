"""Exercise persistent reuse through independent integrated requests."""

import contextlib
import dataclasses
import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import codevis_core as core
from codevis_core import native

import codevis


class _Counter:
    """Simulates a compiler that can report exactly which bytes it read.

    Attributes:
        count: Number of fresh executions.
        build: Engine version used to identify cache entries.
        adapter: Adapter version that determines cursor precision.
        is_transient: Whether to simulate a temporary analysis failure.
        should_swap: Whether to change the dependency during compilation.
        outcome: Guest outcome returned with the capture.
        is_interrupted: Whether to return an incomplete recording.
        helper: Dependency whose contents contribute to cache identity.
    """

    def __init__(self) -> None:
        """Starts with a deterministic label fallback and an old adapter."""
        self.count = 0
        self.build = "engine-1"
        self.adapter = "before"
        self.is_transient = False
        self.should_swap = False
        self.outcome = core.GuestOutcome("success")
        self.is_interrupted = False
        self.helper = pathlib.Path("Helper.java")
        self.helper.write_bytes(b"original")

    def cache_identity(self, job: codevis.Job) -> codevis.CacheIdentity:
        """Fingerprints a dependency at lookup or at the point of consumption.

        Args:
            job: Job whose only external dependency is the helper.

        Returns:
            Both build identifiers and the helper digest.
        """
        return codevis.CacheIdentity(
            self.build,
            self.adapter,
            hashlib.sha256(self.helper.read_bytes()).hexdigest(),
        )

    def __call__(self, job: codevis.Job) -> codevis.TraceResult:
        """Counts executions and reports the bytes consumed inside a swap.

        Args:
            job: One synthetic compilation.

        Returns:
            The original run number, cursor and label notice.
        """
        self.count += 1
        prior = self.helper.read_bytes()
        if self.should_swap:
            self.helper.write_bytes(b"changed")
        identity = self.cache_identity(job)
        if self.should_swap:
            self.helper.write_bytes(prior)
        cursor = core.InputCursor(
            "upper_bound" if self.adapter == "before" else "exact", 2, "byte"
        )
        trace = core.Trace(
            "java",
            (core.Snapshot((), {}, input=cursor),),
            completeness="incomplete" if self.is_interrupted else "complete",
            guest_outcome=self.outcome,
            provenance={"run": str(self.count), "version": "1.0"},
        )
        return codevis.TraceResult(
            trace,
            ("worker timeout" if self.is_transient else "fallback labels",),
            cache_identity=None if self.is_transient else identity,
        )


class ReuseTest(unittest.TestCase):
    """Checks persistence without inspecting the cache format."""

    def setUp(self) -> None:
        """Isolates source inputs, saved traces and the cache."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(folder))
        self.cache = pathlib.Path("cache")
        self.tracer = _Counter()
        self.job = codevis.Job.from_text("example", stdin="ab")

    def _request(
        self, mode: codevis.CacheMode = "reuse"
    ) -> codevis.TraceResult:
        """Runs a fresh one-call session sharing storage with earlier calls.

        Args:
            mode: Requested reuse policy.

        Returns:
            The integrated result.
        """
        return codevis.trace(
            self.job, tracer=self.tracer, cache=mode, cache_dir=self.cache
        )

    def test_modes(self) -> None:
        """Distinguishes skipped lookup, retained provenance and replacement."""
        for _ in range(2):
            self.assertFalse(self._request("off").cached)
        self.assertFalse(self.cache.exists())
        first = self._request()
        self.assertFalse(first.cached)
        self.assertEqual(self.tracer.count, 3)
        hit = self._request()
        self.assertTrue(hit.cached)
        self.assertEqual(hit.trace, first.trace)
        self.assertEqual(hit.diagnostics, ("fallback labels",))
        self.assertFalse(self._request("off").cached)
        self.assertEqual(self._request().trace, first.trace)
        fresh = self._request("refresh")
        self.assertFalse(fresh.cached)
        self.assertNotEqual(fresh.trace, first.trace)
        self.assertEqual(self._request().trace, fresh.trace)
        self.assertEqual(self.tracer.count, 5)
        if os.name != "nt":
            for entry_path in self.cache.rglob("*.entry"):
                self.assertEqual(entry_path.stat().st_mode & 0o077, 0)

    def test_builds(self) -> None:
        """Reinterprets a cursor without breaking the original saved file."""
        first = self._request()
        assert first.trace
        saved = pathlib.Path("saved.json")
        saved.write_bytes(native.dumps(first.trace))
        self.tracer.adapter = "corrected"
        corrected = self._request()
        assert corrected.trace
        self.assertFalse(corrected.cached)
        self.assertEqual(corrected.trace.steps[0].input.kind, "exact")
        self.assertEqual(core.load(saved).steps[0].input.kind, "upper_bound")
        self.assertTrue(self._request().cached)
        self.tracer.build = "engine-2"
        self.assertFalse(self._request().cached)
        self.tracer.helper.write_bytes(b"new dependency")
        self.assertFalse(self._request().cached)
        self.assertEqual(self.tracer.count, 4)

    def test_settings(self) -> None:
        """Includes inputs, arguments, limits, roots and working directory."""
        self._request()
        base = self.job
        for job in [
            dataclasses.replace(base, text="new source"),
            dataclasses.replace(base, stdin="ac"),
            dataclasses.replace(base, args=("a", "b")),
            dataclasses.replace(
                base, options=codevis.TraceOptions(timeout_ms=90)
            ),
            dataclasses.replace(
                base, options=codevis.TraceOptions(source_roots=["a", "b"])
            ),
            dataclasses.replace(
                base, options=codevis.TraceOptions(source_roots=["b", "a"])
            ),
        ]:
            with self.subTest(job=job):
                self.job = job
                self.assertFalse(self._request().cached)
                self.assertTrue(self._request().cached)
        self.job = dataclasses.replace(
            base, options=codevis.TraceOptions(timeout_ms=30000)
        )
        self.assertTrue(self._request().cached)
        self.tracer.helper = self.tracer.helper.absolute()
        self.cache = self.cache.absolute()
        pathlib.Path("other").mkdir()
        with contextlib.chdir("other"):
            self.assertFalse(self._request().cached)

    def test_quality(self) -> None:
        """Rejects an unknown build, a transient worker and restored bytes."""
        for flag, option_argument in [
            ("build", ""),
            ("adapter", ""),
            ("is_transient", True),
            ("should_swap", True),
        ]:
            with self.subTest(flag=flag):
                prior = getattr(self.tracer, flag)
                setattr(self.tracer, flag, option_argument)
                for _ in range(2):
                    result = self._request()
                    self.assertFalse(result.cached)
                    self.assertIn("Cache", result.diagnostics[-1])
                setattr(self.tracer, flag, prior)
        self.assertEqual(self.tracer.helper.read_bytes(), b"original")
        self.assertFalse(self._request().cached)
        self.assertTrue(self._request().cached)
        self.assertEqual(self.tracer.count, 9)

    def test_ineligible_refresh(self) -> None:
        """Keeps the previous hit when a refresh cannot be published."""
        previous = self._request()
        for flag, option_argument in [
            ("outcome", core.GuestOutcome("uncaught_exception", "Example")),
            ("is_interrupted", True),
            ("is_transient", True),
            ("should_swap", True),
        ]:
            with self.subTest(flag=flag):
                prior = getattr(self.tracer, flag)
                setattr(self.tracer, flag, option_argument)
                self.assertFalse(self._request("refresh").cached)
                setattr(self.tracer, flag, prior)
                retained = self._request()
                self.assertTrue(retained.cached)
                self.assertEqual(retained.trace, previous.trace)
        self.assertEqual(self.tracer.count, 5)

    def test_drawing(self) -> None:
        """Reuses after a skipped drawing and across theme changes."""
        for step, dark, cached in [
            (2, False, False),
            (1, True, True),
            (1, False, True),
        ]:
            result = codevis.visualize(
                self.job,
                tracer=self.tracer,
                cache="reuse",
                cache_dir=self.cache,
                theme="dark" if dark else "light",
                step=step,
            )
            assert result.trace_result
            self.assertEqual(result.trace_result.cached, cached)
            self.assertEqual(result.image is None, step == 2)
        self.assertEqual(self.tracer.count, 1)

    def test_unidentified(self) -> None:
        """Keeps plain callables usable and refuses invalid cache requests."""
        with self.assertRaises(ValueError):
            codevis.trace(self.job, tracer=self.tracer, cache="reuse")
        self.assertEqual(self.tracer.count, 0)
        for _ in range(2):
            result = codevis.trace(
                self.job,
                tracer=self.tracer.__call__,
                cache="reuse",
                cache_dir=self.cache,
            )
            self.assertFalse(result.cached)
            self.assertIn("Cache bypassed", result.diagnostics[-1])
        self.assertEqual(self.tracer.count, 2)
        self.assertFalse(self.cache.exists())

    def test_maintenance(self) -> None:
        """Removes selected entries while keeping other hits and saved data."""
        self.assertEqual(codevis.inspect_cache(self.cache), ())
        first = self._request()
        assert first.trace
        (entry,) = codevis.inspect_cache(self.cache)
        self.assertEqual(entry.status, "valid")
        self.tracer.build = "new"
        self._request()
        root = self.cache / "codevis-v1"
        saved = root / "saved.json"
        saved.write_bytes(native.dumps(first.trace))
        other = root / "unrelated.entry"
        other.write_bytes(b"other")
        folder = root / ("a" * 64 + ".entry")
        folder.mkdir()
        link = root / ("b" * 64 + ".entry")
        if os.name != "nt":
            link.symlink_to(saved.absolute())
        entries = codevis.inspect_cache(self.cache)
        self.assertEqual(len(entries), 2)
        self.assertEqual(
            sum(e.size_bytes for e in entries),
            sum((root / f"{e.key}.entry").stat().st_size for e in entries),
        )
        for bad in ("", "../unrelated", entry.key[:10], entry.key + ".entry"):
            with self.assertRaises(ValueError):
                codevis.remove_cache_entry(self.cache, bad)
        self.assertTrue(codevis.remove_cache_entry(self.cache, entry.key))
        self.assertFalse(codevis.remove_cache_entry(self.cache, entry.key))
        self.assertTrue(self._request().cached)
        self.tracer.build = "engine-1"
        self.assertFalse(self._request().cached)
        self.assertEqual(codevis.clear_cache(self.cache), 2)
        self.assertEqual(codevis.clear_cache(self.cache), 0)
        self.assertEqual(codevis.inspect_cache(self.cache), ())
        self.assertEqual(core.load(saved), first.trace)
        self.assertEqual(other.read_bytes(), b"other")
        self.assertTrue(folder.is_dir())
        if os.name != "nt":
            self.assertTrue(link.is_symlink())

    def test_damaged(self) -> None:
        """Reports truncated and incompatible entries before fresh execution."""
        self._request()
        path = next(self.cache.rglob("*.entry"))
        for damage in ("truncated", "incompatible"):
            with self.subTest(damage=damage):
                raw = path.read_bytes()
                if damage == "truncated":
                    path.write_bytes(raw[:20])
                else:
                    entry_record = json.loads(raw.split(b"\n", 1)[1])
                    doc = json.loads(entry_record["trace"])
                    doc["version"]["major"] = 99
                    entry_record["trace"] = json.dumps(doc)
                    payload = json.dumps(entry_record).encode()
                    digest = hashlib.sha256(path.name.encode() + payload)
                    path.write_bytes(
                        digest.hexdigest().encode() + b"\n" + payload
                    )
                (entry,) = codevis.inspect_cache(self.cache)
                self.assertEqual(entry.status, "invalid")
                result = self._request()
                self.assertFalse(result.cached)
                self.assertIn("Cache read failed", result.diagnostics[-1])
                self.assertTrue(self._request().cached)
        self.assertEqual(self.tracer.count, 3)

    def test_unreadable(self) -> None:
        """Includes inaccessible data in usage and reruns on read failure."""
        self._request()
        with mock.patch.object(
            pathlib.Path, "read_bytes", side_effect=PermissionError("denied")
        ):
            (entry,) = codevis.inspect_cache(self.cache)
        self.assertEqual(entry.status, "unreadable")
        self.assertGreater(entry.size_bytes, 0)
        with mock.patch("codevis._cache._read", side_effect=OSError("denied")):
            result = self._request()
        self.assertFalse(result.cached)
        self.assertIn("Cache read failed", result.diagnostics[-1])
        self.assertEqual(self.tracer.count, 2)

    def test_publication_failure(self) -> None:
        """Keeps the old complete hit if replacing it with a new one fails."""
        previous = self._request()
        path = next(self.cache.rglob("*.entry"))
        before = path.read_bytes()
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            fresh = self._request("refresh")
        self.assertFalse(fresh.cached)
        self.assertIsNotNone(fresh.trace)
        self.assertNotEqual(fresh.trace, previous.trace)
        self.assertIn("Cache write failed", fresh.diagnostics[-1])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self._request().trace, previous.trace)
        self.assertEqual(self.tracer.count, 2)

    def test_commands(self) -> None:
        """Lists, removes and clears entries from separate CLI processes."""
        self._request()
        (entry,) = codevis.inspect_cache(self.cache)
        self.tracer.build = "other"
        self._request()
        for args, count in [
            (["list", "--json"], 2),
            (["remove", entry.key], 1),
            (["clear"], 0),
        ]:
            result = subprocess.run(
                ["codevis", "cache", *args, "--cache-dir", str(self.cache)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            entries = codevis.inspect_cache(self.cache)
            self.assertEqual(len(entries), count)
            if args[0] == "list":
                self.assertEqual(
                    json.loads(result.stdout),
                    {
                        "entries": [dataclasses.asdict(e) for e in entries],
                        "total_bytes": sum(e.size_bytes for e in entries),
                    },
                )
        self.assertEqual(self.tracer.count, 2)
