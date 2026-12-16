"""Exercises coordinated release updates without a remote or package index."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import tomllib
import unittest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / ".github/scripts/release_versions.py"
_RENDERER = "packages/renderer-memory-map/pyproject.toml"
_PROJECTS = (
    "pyproject.toml",
    "packages/core/pyproject.toml",
    _RENDERER,
    "packages/tracer-java/pyproject.toml",
)


class ReleaseVersions(unittest.TestCase):
    """Checks release inputs against the declared consumer relationships.

    Attributes:
        root: Disposable workspace with only local dependencies.
    """

    def setUp(self) -> None:
        """Creates a four-project fixture that needs no registry metadata."""
        self.root = pathlib.Path(
            self.enterContext(tempfile.TemporaryDirectory())
        )
        for name in _PROJECTS:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tomllib.loads((_ROOT / name).read_text())
            project = source["project"]
            deps = [
                dep
                for dep in project["dependencies"]
                if dep.startswith("codevis")
            ]
            text = (
                f'[project]\nname = "{project["name"]}"\n'
                f'version = "{project["version"]}"\n'
                'requires-python = ">=3.14"\n'
                f"dependencies = {json.dumps(deps)}\n"
            )
            if name == "pyproject.toml":
                text += '[tool.uv.workspace]\nmembers = ["packages/*"]\n'
            if deps:
                text += "[tool.uv.sources]\n"
                for dep in deps:
                    text += dep.split(">=")[0] + " = { workspace = true }\n"
            target.write_text(text, encoding="utf-8")

    def _propose(self, version: str) -> None:
        """Writes the two version inputs supplied by Release Please.

        Args:
            version: Coordinated release number to exercise.
        """
        (self.root / "version.txt").write_text(version + "\n")
        (self.root / ".release-please-manifest.json").write_text(
            json.dumps({".": version})
        )

    def _run(self, *args: str, should_succeed: bool = True) -> str:
        """Runs the contributor command without workspace imports.

        Args:
            *args: Command options.
            should_succeed: Whether the command should succeed.

        Returns:
            Combined diagnostics from the command.
        """
        result = subprocess.run(
            [sys.executable, "-I", _SCRIPT, *args],
            cwd=self.root,
            env={
                **os.environ,
                "UV_OFFLINE": "1",
                "UV_CACHE_DIR": str(self.root / "empty-cache"),
                "UV_PYTHON": sys.executable,
            },
            capture_output=True,
            text=True,
            check=False,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, should_succeed, output)
        return output

    def test_patch_and_minor(self) -> None:
        """Moves the floor and ceiling and checks all four locked packages."""
        for version, ceiling in (("0.1.2", "0.2.0"), ("0.2.0", "0.3.0")):
            with self.subTest(version=version):
                self._propose(version)
                self._run("--write")
                self._run()
                expected = f">={version},<{ceiling}"
                for path in _PROJECTS:
                    project = tomllib.loads((self.root / path).read_text())[
                        "project"
                    ]
                    self.assertEqual(project["version"], version)
                    deps = project["dependencies"]
                    if path == "pyproject.toml":
                        self.assertCountEqual(
                            deps,
                            [
                                "codevis-core" + expected,
                                "codevis-renderer-memory-map" + expected,
                                "codevis-tracer-java" + expected,
                            ],
                        )
                    elif path == _RENDERER:
                        self.assertEqual(deps, ["codevis-core" + expected])
                    else:
                        self.assertFalse(
                            any(d.startswith("codevis") for d in deps)
                        )
                lock = tomllib.loads((self.root / "uv.lock").read_text())
                self.assertEqual(
                    [
                        p["version"]
                        for p in lock["package"]
                        if p["name"].startswith("codevis")
                    ],
                    [version] * 4,
                )

    def test_stale_metadata(self) -> None:
        """Rejects stale bounds independently of the workspace lock."""
        self._propose("0.1.1")
        self._run("--write")
        old_lock = (self.root / "uv.lock").read_bytes()
        self._propose("0.1.2")
        self.assertIn("pyproject.toml", self._run(should_succeed=False))
        self._run("--write")
        path = self.root / _RENDERER
        current = path.read_text()
        path.write_text(current.replace(">=0.1.2", ">=0.1.1"))
        subprocess.run(
            ["uv", "lock", "--check", "--offline"], cwd=self.root, check=True
        )
        self.assertIn(_RENDERER, self._run(should_succeed=False))
        self.assertIn(">=0.1.1", path.read_text())
        path.write_text(current)
        (self.root / "uv.lock").write_bytes(old_lock)
        self.assertIn("lock", self._run(should_succeed=False))

    def test_mismatched_proposal(self) -> None:
        """Refuses to change any file when the proposal disagrees."""
        self._propose("0.1.1")
        (self.root / "version.txt").write_text("0.1.2\n")
        before = (self.root / "pyproject.toml").read_bytes()
        self.assertIn("manifest", self._run("--write", should_succeed=False))
        self.assertEqual(before, (self.root / "pyproject.toml").read_bytes())

    def test_first_changelog_and_branch(self) -> None:
        """Keeps the import boundary and the component-free bot branch."""
        config = json.loads((_ROOT / "release-please-config.json").read_text())
        self.assertEqual(
            config.get("bootstrap-sha"),
            "2e5e1c482a8e3621dfe8522b1148e5341c4156f76e28b8666a5cde3453da0ee4",
        )
        self.assertNotIn("package-name", config["packages"]["."])
