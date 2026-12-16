"""Regression tests for Google-style Python documentation checks."""

import json
import pathlib
import subprocess
import sys
import tempfile
import textwrap
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_CHECKER = _ROOT / ".github/scripts/check_docstrings.py"


class DocumentationChecks(unittest.TestCase):
    """Checks the same Python policy commands as the local hooks."""

    def _run(self, source: str, *, should_run_ruff: bool = False) -> str:
        """Checks a temporary module without importing it.

        Args:
            source: Python source with optional common indentation.
            should_run_ruff: Run Ruff instead of the coverage checker.

        Returns:
            Coverage messages or Ruff rule codes, empty on success.
        """
        command = (
            ["ruff", "check", "--config", "ruff.toml", "--output-format=json"]
            if should_run_ruff
            else [sys.executable, str(_CHECKER)]
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "example.py"
            path.write_text(textwrap.dedent(source), encoding="utf-8")
            result = subprocess.run(
                [*command, str(path)],
                cwd=_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        output = result.stdout + result.stderr
        self.assertIn(result.returncode, (0, 1), output)
        if result.returncode:
            self.assertTrue(output)
            if should_run_ruff:
                return "\n".join(
                    diagnostic["code"]
                    for diagnostic in json.loads(result.stdout)
                )
            return output
        return ""

    def test_missing_docstrings(self) -> None:
        """Rejects undocumented definitions even in private and nested code."""
        errors = self._run("""
            class _Example:
                def __init__(self):
                    def helper():
                        pass
        """)
        for name in ("module", "_Example", "__init__", "helper"):
            self.assertIn(f"{name} needs a docstring", errors)

    def test_missing_arguments(self) -> None:
        """Detects absent sections, missing names and empty descriptions."""
        errors = self._run('''
            """Example."""
            def _first(value):
                """Accepts a value."""

            def _second(known, missing, *, empty):
                """Checks inputs.

                Args:
                    known: Documented input.
                    empty:
                """
        ''')
        for name in ("value", "missing", "empty"):
            self.assertIn(f"needs an Args: entry for {name}", errors)
        self.assertNotIn("entry for known", errors)

    def test_complete_contract(self) -> None:
        """Accepts receivers, positional and keyword inputs and variadics."""
        source = '''
            """Example."""


            class Example:
                """Combines inputs."""

                @classmethod
                def combine(cls, first, /, *items, extra, **options):
                    """Combines all arguments in order.

                    Args:
                        first: Initial value.
                        *items: Additional values.
                        extra: Value after the items.
                        **options: Named values.

                    Returns:
                        A tuple containing the inputs and options.
                    """
                    return first, *items, extra, options
        '''
        self.assertEqual(self._run(source), "")
        self.assertEqual(self._run(source, should_run_ruff=True), "")

    def test_short_summaries(self) -> None:
        """Requires explicit result sections even with descriptive summaries."""
        errors = self._run('''
            """Example."""
            def outer():
                """Defines two helpers."""
                def compute():
                    """Returns a number."""
                    return 1
                def produce():
                    """Yields numbers."""
                    yield from range(2)
                return None

            class Example:
                """Example with a read-only property."""
                @property
                def answer(self):
                    """The answer."""
                    return 42
        ''')
        self.assertIn("compute needs a Returns: section", errors)
        self.assertIn("produce needs a Yields: section", errors)
        self.assertNotIn("outer needs", errors)
        self.assertNotIn("answer needs", errors)

    def test_typed_parameters_and_class_scope(self) -> None:
        """Accepts typed entries, conditional methods and cached attributes."""
        source = '''
            """Example."""

            import functools


            class Example:
                """Demonstrates optional methods."""

                if True:
                    def read(self, limit):
                        """Reads a bounded number of values.

                        Args:
                            limit (int): Maximum number of values.
                        """

                @functools.cached_property
                def size(self):
                    """The number of values."""
                    return 42
        '''
        for ruff in (False, True):
            self.assertEqual(self._run(source, should_run_ruff=ruff), "")
        missing = source.replace("limit (int): Maximum number of values.", "")
        self.assertIn("entry for limit", self._run(missing))
        self.assertIn("D417", self._run(missing, should_run_ruff=True))
        empty = source.replace("Maximum number of values.", "")
        self.assertIn("entry for limit", self._run(empty))

    def test_explicit_receivers(self) -> None:
        """Requires explicit arguments in static and nested functions."""
        errors = self._run('''
            """Example."""
            class Example:
                """Defines helpers."""
                @staticmethod
                def helper(self):
                    """Consumes a value."""
                    def nested(cls):
                        """Consumes a class."""
        ''')
        self.assertIn("helper needs an Args: entry for self", errors)
        self.assertIn("nested needs an Args: entry for cls", errors)

    def test_ruff_contract_sections(self) -> None:
        """Requires sections for returned values, yields and explicit raises."""
        errors = self._run(
            '''
            """Example."""
            def compute():
                """Computes a number."""
                return 1

            def produce():
                """Produces a number."""
                yield 1

            def fail():
                """Rejects the request."""
                raise ValueError
        ''',
            should_run_ruff=True,
        )
        for code in ("DOC201", "DOC402", "DOC501"):
            self.assertIn(code, errors.splitlines())
