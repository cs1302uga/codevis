"""Verifies the staged visualization archive and historical documents."""

import contextlib
import hashlib
import pathlib
import re
import runpy
import subprocess
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHECKER = ROOT / ".github/scripts/check_frozen.py"


class FrozenChecks(unittest.TestCase):
    """Exercises document preservation in temporary repositories."""

    def test_hook_scope(self) -> None:
        """Leaves active documents subject to formatting checks."""
        config = tomllib.loads((ROOT / "prek.toml").read_text())
        pattern = re.compile(config["exclude"])
        for name in (
            "legacy/cs1302-pycodevis/src/example.py",
            "docs/tracer/plan-draft-5.md",
            "docs/plan.before-holistic-review.md",
        ):
            self.assertRegex(name, pattern)
        for name in (
            "legacy/cs1302-pycodevis-next/src/example.py",
            "docs/plan.md",
            "docs/plan.before-unreviewed.md",
            "docs/migration/README.md",
        ):
            self.assertNotRegex(name, pattern)

    def test_archive_tree(self) -> None:
        """Accepts only the pinned tree, including its paths and file modes."""
        with tempfile.TemporaryDirectory() as folder, contextlib.chdir(folder):
            checker = runpy.run_path(str(CHECKER))
            archive = pathlib.Path(checker["ARCHIVE"])

            def git(*args: str) -> str:
                """Runs Git against the synthetic archive.

                Args:
                    *args: Git subcommand and arguments.

                Returns:
                    The command output without surrounding whitespace.

                Raises:
                    subprocess.CalledProcessError: The Git command failed.
                """
                return subprocess.check_output(
                    ["git", *args], text=True
                ).strip()

            git("init", "--object-format=sha256", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.org")
            git("config", "core.hooksPath", str(pathlib.Path.cwd() / "hooks"))
            check = checker["check"]
            self.assertEqual(check(None), [])
            archive.mkdir(parents=True)
            path = archive / "example.txt"
            path.write_bytes(b"Original.  \n")
            git("add", "--", path.as_posix())
            self.assertIn("tree changed", " ".join(check(None)))
            # Use a synthetic pin only in this isolated checker instance.
            check.__globals__["ARCHIVE_TREE"] = git(
                "write-tree", f"--prefix={archive.as_posix()}/"
            )
            self.assertEqual(check(None), [])
            git("commit", "--no-gpg-sign", "-qm", "docs: import archive")
            path.write_bytes(b"Changed.\n")
            git("add", "--", path.as_posix())
            path.write_bytes(b"Original.  \n")
            self.assertIn("tree changed", " ".join(check(None)))
            git("restore", "--staged", "--", path.as_posix())
            git("update-index", "--chmod=+x", path.as_posix())
            self.assertIn("tree changed", " ".join(check(None)))
            git("restore", "--staged", "--", path.as_posix())
            (archive / "extra.txt").write_bytes(b"Extra\n")
            git("add", "--", archive.as_posix())
            self.assertIn("tree changed", " ".join(check(None)))
            git("rm", "-qrf", "--", archive.as_posix())
            self.assertIn("cannot remove", " ".join(check("HEAD")))

    def test_index_bytes(self) -> None:
        """Rejects altered, removed and replaced files after a valid import."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            name = "docs/fixture.md"
            path = root / name
            original = b"Frozen example.  \n"
            checker = runpy.run_path(str(CHECKER))
            checker["DIGESTS"][name] = hashlib.sha256(original).hexdigest()

            def git(*args: str) -> None:
                """Runs a Git fixture operation in the disposable repository.

                Args:
                    *args: Command name and arguments.

                Raises:
                    subprocess.CalledProcessError: The fixture failed.
                """
                subprocess.run(
                    ["git", *args], cwd=root, check=True, capture_output=True
                )

            def verify() -> str:
                """Runs the trusted checker against the fixture index.

                Returns:
                    Errors from the check, or an empty string on success.
                """
                with contextlib.chdir(root):
                    return "\n".join(checker["check"](None))

            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.org")
            git("config", "core.hooksPath", str(root / "empty-hooks"))
            self.assertEqual(verify(), "")
            path.parent.mkdir()
            path.write_bytes(original)
            git("add", "--", name)
            self.assertEqual(verify(), "")
            git("commit", "--no-gpg-sign", "-qm", "docs: import record")
            path.write_bytes(original + b" ")
            git("add", "--", name)
            path.write_bytes(original)
            self.assertIn("frozen document changed", verify())
            path.unlink()
            path.symlink_to("another.md")
            git("add", "--", name)
            self.assertIn("expected a regular document", verify())
            git("rm", "-f", "--", name)
            self.assertIn("cannot remove", verify())
