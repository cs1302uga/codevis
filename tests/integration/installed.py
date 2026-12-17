"""Probes one installed distribution from an isolated Python process."""

import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
import unittest

_CORE = "codevis_core"
_RENDERER = "codevis_renderer_memory_map"
_JAVA = "codevis_tracer_java"
_IMPORTS = {
    _CORE: {_CORE},
    _RENDERER: {_RENDERER, _CORE},
    _JAVA: {_JAVA},
    "codevis": {"codevis", _CORE, _RENDERER, _JAVA},
}


class InstalledWheel(unittest.TestCase):
    """Checks imports, dependency boundaries and CLI ownership."""

    def test_project_metadata(self) -> None:
        """Verifies project contacts, licenses and the bundled parser."""
        distribution = importlib.metadata.distribution(sys.argv[1])
        metadata = distribution.metadata
        contact = "Michael E. Cotterell <mepcotterell@gmail.com>"
        self.assertEqual(metadata["Author-email"], contact)
        self.assertEqual(metadata["Maintainer-email"], contact)
        is_tracer = sys.argv[1] == _JAVA
        self.assertEqual(
            metadata["License-Expression"],
            "MIT AND Apache-2.0" if is_tracer else "MIT",
        )
        self.assertCountEqual(
            metadata.get_all("License-File") or (),
            ["LICENSE", "LICENSE-APACHE"] if is_tracer else ["LICENSE"],
        )
        license_path = pathlib.Path(__file__).resolve().parents[2] / "LICENSE"
        self.assertEqual(
            distribution.read_text("licenses/LICENSE"),
            license_path.read_text(encoding="utf-8"),
        )
        if is_tracer:
            license_file = (
                license_path.parent / "packages/tracer-java/LICENSE-APACHE"
            )
            self.assertEqual(
                distribution.read_text("licenses/LICENSE-APACHE"),
                license_file.read_text(encoding="utf-8"),
            )
            parser = distribution.locate_file(
                "codevis_tracer_java/javaparser-core-3.28.2.jar"
            )
            self.assertEqual(
                hashlib.sha256(parser.read_bytes()).hexdigest(),
                "b5499a3b1c40b16c0671fabe478c9aafeab38160c6fde74a6c13f42d86716ecd",
            )

    def test_installation(self) -> None:
        """Checks only the expected libraries and root command are present."""
        name = sys.argv[1]
        expected = _IMPORTS[name]
        self.assertIsNone(shutil.which("java"))
        self.assertIsNone(shutil.which("javac"))
        installed = {
            dist.name.lower().replace("-", "_")
            for dist in importlib.metadata.distributions()
        }
        dependencies = {"jpype1", "packaging"} if _JAVA in expected else set()
        if _RENDERER in expected:
            dependencies.update({"pillow", "resvg_py"})
        self.assertEqual(installed, expected | dependencies)
        for module in _IMPORTS:
            with self.subTest(module=module):
                if module not in expected:
                    self.assertIsNone(importlib.util.find_spec(module))
                    continue
                package = importlib.import_module(module)
                if package.__file__ is None:
                    self.fail(f"{module} has no package file")
                self.assertTrue(
                    pathlib.Path(package.__file__)
                    .resolve()
                    .is_relative_to(pathlib.Path(sys.prefix).resolve())
                )
                self.assertEqual(
                    importlib.metadata.version(module),
                    importlib.metadata.version(name),
                )
        if _JAVA in expected:
            tracer = importlib.import_module(_JAVA)
            job = tracer.Job.from_text("public class Example {}")
            self.assertEqual(job.source, "public class Example {}")
            self.assertTrue(callable(tracer.breakpoints))
            self.assertTrue(callable(tracer.trace))
            self.assertTrue(callable(tracer.dumps))
            self.assertTrue(issubclass(tracer.ExportError, ValueError))
            jpype = importlib.import_module("jpype")
            self.assertFalse(jpype.isJVMStarted())
            print(f"JPype {jpype.__version__}")
        else:
            self.assertIsNone(importlib.util.find_spec("jpype"))
        cli = shutil.which("codevis")
        if name != "codevis":
            self.assertIsNone(cli)
            return
        self.assertIsNotNone(cli)
        result = subprocess.run(
            ["codevis", "--version"], check=True, capture_output=True, text=True
        )
        self.assertEqual(
            result.stdout.strip(), f"codevis {importlib.metadata.version(name)}"
        )
        result = subprocess.run(
            ["codevis", "trace", "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("--source-root", result.stdout)
        result = subprocess.run(
            ["codevis", "list", "--json"],
            check=True,
            capture_output=True,
        )
        self.assertEqual(
            json.loads(result.stdout),
            {"tracers": ["java"], "renderers": ["memory-map"]},
        )
        self.assertFalse(result.stderr)
        result = subprocess.run(
            ["codevis", "breakpoints", "--help"],
            check=True,
            capture_output=True,
        )
        self.assertIn(b"--source-root", result.stdout)
        for command in ("render", "visualize"):
            with self.subTest(command=command):
                result = subprocess.run(
                    ["codevis", command, "--help"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0)
                self.assertIn("--allow-incomplete", result.stdout)
                self.assertFalse(result.stderr)
        result = subprocess.run(
            ["codevis", "render", "-", "--format", "png"],
            check=False,
            input=b'{"format":"modern","steps":[{"callStack":[]}]}',
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith(b"\x89PNG"))


if __name__ == "__main__":
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromTestCase(InstalledWheel)
    package = {_CORE: "core", _RENDERER: "renderer-memory-map"}.get(sys.argv[1])
    if sys.argv[1] == "codevis":
        root = pathlib.Path(__file__).resolve().parents[2]
        tests = loader.discover(str(root / "tests"), pattern="test_preview*.py")
        if not tests.countTestCases():
            sys.exit("Missing integrated preview wheel tests")
        suite.addTests(tests)
    if package:
        root = pathlib.Path(__file__).resolve().parents[2]
        tests = loader.discover(str(root / "packages" / package / "tests"))
        if not tests.countTestCases():
            sys.exit(f"Missing {package} wheel tests")
        suite.addTests(tests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped or not result.wasSuccessful():
        sys.exit("Required wheel checks must run and pass")
