"""Exercise overlapping public session calls with one simulated JVM slot."""

import concurrent.futures
import contextlib
import pathlib
import queue
import tempfile
import threading
import unittest
from unittest import mock

import codevis_core as core
import codevis_tracer_java as java
from codevis_tracer_java import _model, _source

import codevis
from codevis import _standalone


class _OneSlot:
    """Models a compiler, a paused guest and deferred label analysis.

    Attributes:
        slot: The single permit shared by all simulated processes.
        compiling: Discovery has acquired the permit.
        release: The test allows discovery to finish.
        requests: Fresh calls entering the adapter, before admission.
        stages: Starts in admission order with the corresponding job.
    """

    def __init__(self) -> None:
        """Starts with capacity for one process and no pending requests."""
        self.slot = threading.BoundedSemaphore(1)
        self.compiling = threading.Event()
        self.release = threading.Event()
        self.requests: queue.Queue[str] = queue.Queue()
        self.stages: list[tuple[str, str]] = []

    def cache_identity(self, job: codevis.Job) -> codevis.CacheIdentity:
        """Provides independent build evidence for a text job.

        Args:
            job: Source already included in the cache key.

        Returns:
            Fixed synthetic adapter and engine builds.
        """
        return codevis.CacheIdentity("one-slot", "1", "test")

    def breakpoints(self, job: codevis.Job) -> codevis.BreakpointResult:
        """Holds the compiler while the test submits competing work.

        Args:
            job: Program to inspect.

        Returns:
            One executable location.

        Raises:
            AssertionError: Discovery was never released.
        """
        with self.slot:
            self.stages.append(("discovery", job.text or ""))
            self.compiling.set()
            if not self.release.wait(10):
                raise AssertionError("Discovery stalled")
        return codevis.BreakpointResult((codevis.Breakpoint(None, 1),))

    def __call__(self, job: codevis.Job) -> codevis.TraceResult:
        """Defers analysis when a paused guest occupies the last slot.

        Args:
            job: One fresh execution.

        Returns:
            A complete observation identifying the guest.

        Raises:
            AssertionError: A stage stalled or analysis oversubscribed.
        """
        name = job.text or ""
        self.requests.put(name)
        guest = 0
        for stage in ("compiler", "guest", "analysis"):
            if not self.slot.acquire(timeout=10):
                raise AssertionError(f"Blocked {stage}")
            try:
                self.stages.append((stage, name))
                if stage == "guest":
                    guest = len(self.stages)
                    # Analysis cannot start here. Resume and retire the
                    # guest before attempting to acquire its slot again.
                    if self.slot.acquire(blocking=False):
                        raise AssertionError("Worker ran beside paused guest")
            finally:
                self.slot.release()
        trace = core.Trace(
            "java",
            (core.Snapshot((), {}),),
            completeness="complete",
            guest_outcome=core.GuestOutcome("success"),
            provenance={"guest": str(guest), "job": name},
        )
        return codevis.TraceResult(
            trace, cache_identity=self.cache_identity(job)
        )


class SlotTest(unittest.TestCase):
    """Checks admission through public discovery, single and batch calls."""

    def test_overlap(self) -> None:
        """Requires misses to compete with discovery and no work for hits."""
        tracer = _OneSlot()
        hit, single, miss = map(
            codevis.Job.from_text, ("hit", "single", "miss")
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            concurrent.futures.ThreadPoolExecutor(3) as pool,
            codevis.Session(
                tracer=tracer, cache="reuse", cache_dir=folder
            ) as session,
        ):
            seeded = session.trace(hit)
            self.assertEqual(tracer.requests.get(timeout=10), "hit")
            listing = pool.submit(session.breakpoints, single)
            try:
                self.assertTrue(tracer.compiling.wait(10))
                one = pool.submit(session.trace, single)
                batch = pool.submit(session.trace_all, [miss, hit, miss])
                self.assertCountEqual(
                    [tracer.requests.get(timeout=10) for _ in range(3)],
                    ["single", "miss", "miss"],
                )
                self.assertEqual(tracer.stages[-1], ("discovery", "single"))
            finally:
                tracer.release.set()
            self.assertEqual(
                listing.result(10).locations, (codevis.Breakpoint(None, 1),)
            )
            left, saved, right = batch.result(10)
            self.assertTrue(saved.cached)
            self.assertEqual(saved.trace, seeded.trace)
            self.assertEqual(session.trace(miss).trace, right.trace)
            guests = set()
            for result, name in zip(
                [seeded, one.result(10), left, right],
                ["hit", "single", "miss", "miss"],
                strict=True,
            ):
                self.assertFalse(result.cached)
                self.assertIsNone(result.failure)
                assert result.trace is not None
                self.assertEqual(result.trace.provenance["job"], name)
                guests.add(result.trace.provenance["guest"])
            self.assertEqual(len(guests), 4)
            self.assertTrue(tracer.requests.empty())
            self.assertCountEqual(
                tracer.stages,
                [("discovery", "single")]
                + [
                    (stage, name)
                    for name in ("hit", "single", "miss", "miss")
                    for stage in ("compiler", "guest", "analysis")
                ],
            )
            self.assertTrue(tracer.slot.acquire(blocking=False))
            tracer.slot.release()
        with self.assertRaises(RuntimeError):
            session.breakpoints(single)

    def test_standalone_close(self) -> None:
        """Closing one shared slot cancels the holder and all three waiters."""
        job = codevis.Job.from_text(
            "public class Main { public static void main(String[] args) {} }"
        )
        arrivals = queue.Queue[java.Session]()
        compiling = threading.Event()
        release = threading.Event()
        execute = java.Session._execute

        def observe(
            engine: java.Session,
            submission: _source.Submission | java.Result,
            is_discovery: bool = False,
        ) -> java.Result | tuple[java.Location, ...]:
            """Records which session receives each job before admission.

            Args:
                engine: Tracer session receiving the job.
                submission: Prepared source or failure.
                is_discovery: Whether the caller requested only compilation.

            Returns:
                Result or discovered locations.
            """
            arrivals.put(engine)
            return execute(engine, submission, is_discovery)

        def hold(*args: object) -> None:
            """Holds the only slot while the other jobs request admission.

            Args:
                *args: Compiler inputs.

            Raises:
                _model.StopError: The owner has cancelled compilation.
            """
            compiling.set()
            self.assertTrue(release.wait(10))
            raise _model.StopError("cancelled")

        with (
            tempfile.TemporaryDirectory() as directory,
            mock.patch.object(
                java, "_jdk", return_value=pathlib.Path(directory)
            ),
            mock.patch.object(java._workspace, "recover", return_value=()),
            mock.patch.object(
                java._workspace,
                "directory",
                return_value=contextlib.nullcontext(pathlib.Path(directory)),
            ),
            mock.patch.object(java.Session, "_execute", observe),
            mock.patch.object(
                java._run, "compile_java", side_effect=hold
            ) as compiler,
            mock.patch("subprocess.Popen", side_effect=AssertionError),
            concurrent.futures.ThreadPoolExecutor(3) as pool,
            codevis.Session(tracer=_standalone.trace, jvm_limit=1) as session,
        ):
            single = pool.submit(session.trace, job)
            try:
                self.assertTrue(compiling.wait(10))
                listing = pool.submit(session.breakpoints, job)
                batch = pool.submit(session.trace_all, (job, job))
                engine = arrivals.get(timeout=10)
                for _ in range(3):
                    self.assertIs(arrivals.get(timeout=10), engine)
                compiler.assert_called_once()
                session.close()
                self.assertFalse(engine._closed.is_set())
            finally:
                release.set()
            self.assertEqual(single.result(timeout=10).failure, "cancelled")
            self.assertEqual(listing.result(timeout=10).failure, "cancelled")
            self.assertEqual(
                [result.failure for result in batch.result(timeout=10)],
                ["cancelled", "cancelled"],
            )
            compiler.assert_called_once()
            self.assertTrue(engine._closed.is_set())

    def test_configuration(self) -> None:
        """Rejects invalid budgets and never falls back to executing a guest."""
        for limit in (0, -1, True):
            with self.assertRaises(ValueError):
                codevis.Session(jvm_limit=limit)
            with self.assertRaises(ValueError):
                codevis.Session(tracer=_standalone.trace, jvm_limit=limit)
        with self.assertRaises(ValueError):
            codevis.Session(tracer=_OneSlot(), jvm_limit=1)
        tracer = _OneSlot()
        with (
            codevis.Session(tracer=tracer.__call__) as session,
            self.assertRaisesRegex(TypeError, "breakpoints"),
        ):
            session.breakpoints(codevis.Job.from_text("discovery"))
        self.assertFalse(tracer.stages)
