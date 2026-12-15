"""Exercise persistent reuse through independent integrated requests."""

import contextlib
import dataclasses
import hashlib
import os
import pathlib
import tempfile
import unittest

import codevis_core as core
from codevis_core import native

import codevis


class _Counter:
    """Simulates a compiler that can report exactly which bytes it read."""

    def __init__(self) -> None:
        """Starts with a deterministic label fallback and an old adapter."""
        self.count = 0
        self.build = "engine-1"
        self.adapter = "before"
        self.transient = False
        self.swap = False
        self.outcome = core.GuestOutcome("success")
        self.interrupted = False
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
        if self.swap:
            self.helper.write_bytes(b"changed")
        identity = self.cache_identity(job)
        if self.swap:
            self.helper.write_bytes(prior)
        cursor = core.InputCursor(
            "upper_bound" if self.adapter == "before" else "exact", 2, "byte"
        )
        trace = core.Trace(
            "java",
            (core.Snapshot((), {}, input=cursor),),
            completeness="incomplete" if self.interrupted else "complete",
            guest_outcome=self.outcome,
            provenance={"run": str(self.count), "version": "1.0"},
        )
        return codevis.TraceResult(
            trace,
            ("worker timeout" if self.transient else "fallback labels",),
            cache_identity=None if self.transient else identity,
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
            for file in self.cache.rglob("*.entry"):
                self.assertEqual(file.stat().st_mode & 0o077, 0)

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
        for flag, value in [
            ("build", ""),
            ("adapter", ""),
            ("transient", True),
            ("swap", True),
        ]:
            with self.subTest(flag=flag):
                prior = getattr(self.tracer, flag)
                setattr(self.tracer, flag, value)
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
        for flag, value in [
            ("outcome", core.GuestOutcome("uncaught_exception", "Example")),
            ("interrupted", True),
            ("transient", True),
            ("swap", True),
        ]:
            with self.subTest(flag=flag):
                prior = getattr(self.tracer, flag)
                setattr(self.tracer, flag, value)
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
