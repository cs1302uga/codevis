"""Run automation checks offline without modifying the contributor checkout."""

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".github/scripts"


class ContributorChecks(unittest.TestCase):
    """Exercises contributor tools against disposable inputs.

    Attributes:
        work: Temporary directory for the current test.
    """

    def setUp(self) -> None:
        """Creates a fresh directory and schedules cleanup after the test."""
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.work = pathlib.Path(temp_dir.name)

    def test_registry_detects_unlogged_and_missing_license(self) -> None:
        """Requires a registry entry and a license for an external asset."""

        def audit() -> subprocess.CompletedProcess[str]:
            """Runs the audit on the current temporary registry.

            Returns:
                The audit process result, including its diagnostics.
            """
            return subprocess.run(
                [sys.executable, str(SCRIPTS / "check_assets.py")],
                cwd=self.work,
                text=True,
                capture_output=True,
                check=False,
            )

        agents = self.work / ".agents"
        (agents / "licenses").mkdir(parents=True)
        registry = agents / "licenses/ATTRIBUTIONS.md"
        lines = (
            (ROOT / ".agents/licenses/ATTRIBUTIONS.md").read_text().splitlines()
        )
        header = [line for line in lines if line.startswith("|")][:2]
        registry.write_text("\n".join(header) + "\n")
        (agents / "example.md").write_text("example")
        self.assertIn("Unregistered", audit().stderr)
        with registry.open("a") as registry_stream:
            registry_stream.write(
                "| example | .agents/example.md | https://example.org/source "
                "v1 | A | MIT | .agents/licenses/example.LICENSE | None |\n"
            )
        self.assertIn(".LICENSE", audit().stderr)
        (agents / "licenses/example.LICENSE").write_text("test fixture")
        self.assertEqual(audit().returncode, 0)

    def test_label_preview(self) -> None:
        """Checks that the label preview only deletes defaults on request."""
        script = SCRIPTS / "setup-labels.sh"

        def preview(*args: str) -> str:
            """Previews label operations without contacting GitHub.

            Args:
                *args: Additional options for the label setup script.

            Returns:
                The commands the script would execute.

            Raises:
                subprocess.CalledProcessError: The preview fails.
            """
            return subprocess.check_output(
                [str(script), "--dry-run", *args], text=True
            )

        plan = preview()
        self.assertEqual(plan.count("gh label create "), 27)
        self.assertNotIn("gh label delete", plan)
        self.assertIn("gh label delete bug", preview("--prune-defaults"))

    def test_label_updates_and_pruning(self) -> None:
        """Checks fork targeting and preservation of custom labels."""
        fake = self.work / "gh"
        fake.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$*" >> calls\n'
            'if [ "$2" = list ]; then\n'
            '  printf "bug\\ngood first issue\\ncustom\\n"\n'
            "fi\n"
        )
        fake.chmod(0o755)
        subprocess.run(
            [
                str(SCRIPTS / "setup-labels.sh"),
                "--repo",
                "example/fork",
                "--prune-defaults",
            ],
            cwd=self.work,
            env={
                **os.environ,
                "PATH": f"{self.work}{os.pathsep}{os.environ['PATH']}",
            },
            check=True,
        )
        calls = (self.work / "calls").read_text().splitlines()
        creates = [line for line in calls if line.startswith("label create ")]
        self.assertEqual(len(set(creates)), 27)
        self.assertTrue(
            all("--repo example/fork --force" in line for line in creates)
        )
        self.assertEqual(
            [line for line in calls if line.startswith("label delete ")],
            ["label delete bug --repo example/fork --yes"],
        )

    def test_python_targets(self) -> None:
        """Keeps Ruff and ty aligned with the repository's Python series."""
        version = (ROOT / ".python-version").read_text().strip()
        ruff = tomllib.loads((ROOT / "ruff.toml").read_text())
        ty = tomllib.loads((ROOT / "ty.toml").read_text())
        self.assertEqual(
            ruff["target-version"], "py" + version.replace(".", "")
        )
        self.assertEqual(ty["environment"]["python-version"], version)

    def test_tool_pins(self) -> None:
        """Requires the same explicit tool versions in CI and local setup."""
        workflow = (ROOT / ".github/workflows/pr-lint.yml").read_text()
        guide = (ROOT / "CONTRIBUTING.md").read_text()
        uv = tomllib.loads((ROOT / "uv.toml").read_text())
        version = uv["required-version"].removeprefix("==")
        self.assertRegex(uv["required-version"], r"^==\d+\.\d+\.\d+$")
        self.assertIn(f"uv --no-config self update {version}", guide)
        setup_steps = workflow.count("uses: astral-sh/setup-uv@")
        self.assertGreater(setup_steps, 0)
        self.assertEqual(workflow.count("version-file: uv.toml"), setup_steps)
        for tool in ("ty", "ruff", "prek"):
            pattern = rf"uv tool install '{tool}==(\d+\.\d+\.\d+)'"
            pins = re.findall(pattern, workflow)
            self.assertEqual(len(pins), 1, tool)
            self.assertEqual(re.findall(pattern, guide), pins, tool)

    def test_maintainer_rehearsal(self) -> None:
        """Keeps the manual rehearsal isolated from release automation."""
        workflows = ROOT / ".github/workflows"
        rehearsal = (workflows / "rehearse-review.yml").read_text()
        self.assertIn("on: workflow_dispatch", rehearsal)
        self.assertIn("github.ref == 'refs/heads/main'", rehearsal)
        self.assertIn("github.actor == 'mepcotterell'", rehearsal)
        self.assertIn("permissions: {}", rehearsal)
        self.assertEqual(rehearsal.count("permissions:"), 1)
        for forbidden in ("uses:", "secrets.", "git push", "release-please"):
            self.assertNotIn(forbidden, rehearsal)
        for job in (rehearsal, (workflows / "pr-lint.yml").read_text()):
            self.assertIn("environment: codevis-release-review", job)

    def test_local_benchmark(self) -> None:
        """Keeps the reference run local and pinned outside pull request CI."""
        workflow = (ROOT / ".github/workflows/benchmark.yml").read_text()
        launcher = (SCRIPTS / "benchmark.sh").read_text()
        self.assertIn("on: workflow_dispatch", workflow)
        self.assertIn("github.event.local_benchmark == true", workflow)
        self.assertIn("permissions: {}", workflow)
        self.assertNotIn("pull_request", workflow)
        self.assertRegex(launcher, r"ubuntu@sha256:[0-9a-f]{64}'")
        self.assertIn("--container-architecture linux/arm64", launcher)
        self.assertIn("--cpus=4 --memory=6g --memory-swap=6g", launcher)
        self.assertIn("--container-daemon-socket -", launcher)
        self.assertIn("packages/core/tests/benchmark_java.py", workflow)
        script = "tests/integration/benchmark_standalone.py"
        self.assertIn(script, launcher)
        self.assertIn(script, workflow)
        self.assertIn(
            "packages/tracer-java/src/codevis_tracer_java/*.py", launcher
        )
        self.assertIn('"StandaloneResult"', launcher)

    def test_import_and_release_baseline(self) -> None:
        """Checks the shared instruction pointer and release version files."""
        self.assertEqual((ROOT / "CLAUDE.md").read_text().strip(), "@AGENTS.md")
        manifest = json.loads(
            (ROOT / ".release-please-manifest.json").read_text()
        )
        self.assertEqual(
            manifest["."], (ROOT / "version.txt").read_text().strip()
        )
        projects = [
            ROOT / "pyproject.toml",
            ROOT / "packages/core/pyproject.toml",
            ROOT / "packages/tracer-java/pyproject.toml",
            ROOT / "packages/renderer-memory-map/pyproject.toml",
        ]
        for project in projects:
            with self.subTest(project=project):
                metadata = tomllib.loads(project.read_text())["project"]
                self.assertEqual(metadata["version"], manifest["."])
                self.assertEqual(metadata["requires-python"], ">=3.14")
