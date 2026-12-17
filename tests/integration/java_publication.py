"""Tests Java cache publication with a full JDK and four installed wheels."""

import contextlib
import functools
import pathlib
import tempfile
import unittest
from unittest import mock

import codevis_core as core

import codevis
from codevis import _standalone

_PROGRAM = """import java.nio.file.*;
public class Demo {
    public static void main(String[] args) throws Exception {
        Files.writeString(Path.of(args[0]), args[1],
            StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        System.out.print(args[1]);
    }
}
"""


class Publication(unittest.TestCase):
    """Checks guest executions before and after stopping a batch drawing."""

    def test_close(self) -> None:
        """Publishes both captures when close cancels the second drawing."""
        self._exercise(should_interrupt=False)

    def test_interrupt(self) -> None:
        """Discards both pending writes and preserves the unrelated hit."""
        self._exercise(should_interrupt=True)

    def _exercise(self, *, should_interrupt: bool) -> None:
        """Stops during drawing and checks reuse from a new session.

        Args:
            should_interrupt: Raise KeyboardInterrupt instead of closing.
        """
        folder = self.enterContext(tempfile.TemporaryDirectory())
        root = pathlib.Path(folder).resolve()
        work = root / "work"
        work.mkdir()
        self.enterContext(contextlib.chdir(work))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(root)))
        cache = root / "cache"
        marker = root / "runs"
        source = work / "Demo.java"
        source.write_bytes(_PROGRAM.encode())
        saved, first, second = (
            codevis.Job.from_file(source, args=(str(marker), tag))
            for tag in "SAB"
        )
        session_factory = functools.partial(
            codevis.Session,
            tracer=_standalone.trace,
            cache="reuse",
            cache_dir=cache,
            jvm_limit=1,
        )
        with session_factory() as seed:
            original = seed.trace(saved)
        self.assertIsNotNone(original.trace)
        before = codevis.inspect_cache(cache)
        self.assertEqual(len(before), 1)
        drawings: list[core.Trace] = []

        def draw(trace: core.Trace, **options: object) -> codevis.RenderResult:
            """Stops the session after the first image has been returned.

            Args:
                trace: A completed standalone capture.
                **options: Default display settings.

            Returns:
                A real drawing for the current trace.

            Raises:
                KeyboardInterrupt: The second drawing was interrupted.
            """
            self.assertTrue(trace.cache_eligible)
            drawings.append(trace)
            if len(drawings) == 2:
                self.assertEqual(codevis.inspect_cache(cache), before)
                if should_interrupt:
                    raise KeyboardInterrupt
                session.close()
            return codevis.render(trace)

        renderer = mock.Mock()
        renderer.supports.return_value = True
        renderer.render.side_effect = draw
        with session_factory(renderer=renderer) as session:
            if should_interrupt:
                with self.assertRaises(KeyboardInterrupt):
                    session.visualize_all((first, second))
                self.assertEqual(codevis.inspect_cache(cache), before)
            else:
                image, stopped = session.visualize_all((first, second))
                self.assertIsNotNone(image.image)
                self.assertIsNone(stopped.image)
                self.assertIn("cancel", stopped.reason or "")
                self.assertEqual([image.trace, stopped.trace], drawings)
            with self.assertRaises(RuntimeError):
                session.trace(saved)
        self.assertEqual([t.output("stdout") for t in drawings], ["A", "B"])
        self.assertCountEqual(marker.read_text(), "SAB")
        self.assertEqual(list(root.rglob("*.trace.json")), [])
        with session_factory() as replay:
            hit, *results = replay.trace_all((saved, first, second))
        self.assertTrue(hit.cached)
        self.assertEqual(hit.trace, original.trace)
        self.assertEqual(
            [r.cached for r in results], [not should_interrupt] * 2
        )
        self.assertEqual([r.failure for r in results], [None, None])
        if not should_interrupt:
            self.assertEqual([r.trace for r in results], drawings)
        self.assertCountEqual(
            marker.read_text(), "SABAB" if should_interrupt else "SAB"
        )


if __name__ == "__main__":
    unittest.main()
