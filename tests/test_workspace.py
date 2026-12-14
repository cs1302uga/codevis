"""Exercises the contributor hook on synthetic files in all four packages."""

import pathlib
import shutil
import subprocess
import tempfile
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]


class WorkspaceDocumentation(unittest.TestCase):
    """Checks that no workspace member can bypass documentation rules."""

    def test_documentation_hook(self) -> None:
        """Rejects missing docstrings and parameter entries in each member."""
        with tempfile.TemporaryDirectory() as folder:
            repo = pathlib.Path(folder)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            for path in (
                "prek.toml",
                ".python-version",
                "uv.toml",
                ".github/scripts/check_docstrings.py",
            ):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(_ROOT / path, repo / path)
            sources = (
                "src/codevis",
                "packages/core/src/codevis_core",
                "packages/tracer-java/src/codevis_tracer_java",
                "packages/renderer-memory-map/src/codevis_renderer_memory_map",
            )
            for source in sources:
                path = repo / source / "example.py"
                path.parent.mkdir(parents=True)
                path.write_text(
                    '"""Exercises the documentation hook."""\n'
                    "def missing():\n    pass\n"
                    'def partial(value):\n    """Checks a value."""\n',
                    encoding="utf-8",
                )
            subprocess.run(
                ["git", "add", "--", "src", "packages"], cwd=repo, check=True
            )
            result = subprocess.run(
                ["prek", "run", "python-docstrings", "--all-files"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            output = (result.stdout + result.stderr).replace("\\", "/")
            self.assertNotEqual(result.returncode, 0, output)
            for source in sources:
                with self.subTest(source=source):
                    self.assertIn(
                        f"{source}/example.py:2: missing needs a docstring",
                        output,
                    )
                    self.assertIn(
                        f"{source}/example.py:4: partial needs an Args: "
                        "entry for value",
                        output,
                    )
