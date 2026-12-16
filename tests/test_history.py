"""Rehearses two fast imports and falsifies each preservation check locally."""

import os
import pathlib
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest

_SCRIPT = (
    pathlib.Path(__file__).resolve().parents[1]
    / ".github/scripts/verify_history.py"
)
_CHECKER = runpy.run_path(str(_SCRIPT))
_AUTHOR = b"Author <a@example.org> 1700000000 +0530"
_COMMITTER = b"Committer <c@example.org> 1700000001 -0700"
_SIGNATURE = (
    b"-----BEGIN SSH SIGNATURE-----\nsynthetic\n-----END SSH SIGNATURE-----"
)
_MAIN = "refs/heads/alpha/main"


def _git(
    repo: pathlib.Path, *args: str | bytes, stdin_bytes: bytes = b""
) -> bytes:
    """Runs isolated Git plumbing in a temporary bare repository.

    Args:
        repo: Disposable fixture directory.
        *args: Git command and arguments.
        stdin_bytes: Bytes to write to standard input.

    Returns:
        Git output with trailing LF removed.

    Raises:
        OSError: Git cannot start.
        subprocess.CalledProcessError: A fixture operation failed.
    """
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        input=stdin_bytes,
        stdout=subprocess.PIPE,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(repo.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        },
    ).stdout.removesuffix(b"\n")


def _object(repo: pathlib.Path, kind: str, object_bytes: bytes) -> bytes:
    """Writes a synthetic loose object.

    Args:
        repo: Disposable Git repository.
        kind: Git object type.
        object_bytes: Raw object payload.

    Returns:
        Full object ID.

    Raises:
        OSError: Git cannot start.
        subprocess.CalledProcessError: Git rejected the object.
    """
    return _git(
        repo,
        "hash-object",
        "-w",
        "-t",
        kind,
        "--stdin",
        stdin_bytes=object_bytes,
    )


def _rehearse(root: pathlib.Path, name: str) -> None:
    """Creates and imports a five-commit source with overlapping ref names.

    Args:
        root: Temporary directory containing the SHA-256 repository.
        name: Source directory and namespace.

    Raises:
        OSError: A file or Git is unavailable.
        subprocess.CalledProcessError: Git failed to build the fixture.
        ValueError: The independent inventory failed.
    """
    repo, dest = root / name, root / "dest"
    repo.mkdir()
    _git(repo, "init", "-q", "--bare", "--object-format=sha1")
    blob = _object(repo, "blob", b"binary\x00\xff" + name.encode())
    tree = _git(
        repo,
        "mktree",
        "-z",
        stdin_bytes=b"100644 blob " + blob + b"\ta\tb\nc\0",
    )

    def commit(message: bytes, *parents: bytes) -> bytes:
        """Builds a commit with distinct identities and a mock signature.

        Args:
            message: Raw message bytes.
            *parents: Ordered parent IDs.

        Returns:
            Original SHA-1 commit ID.

        Raises:
            OSError: Git cannot start.
            subprocess.CalledProcessError: Git rejected the commit.
        """
        lines = [
            b"tree " + tree,
            *(b"parent " + p for p in parents),
            b"author " + _AUTHOR,
            b"committer " + _COMMITTER,
            b"gpgsig " + _SIGNATURE.replace(b"\n", b"\n "),
            b"",
            message,
        ]
        return _object(repo, "commit", b"\n".join(lines))

    first = commit(b"root")
    left = commit(b"left", first)
    right = commit(b"right", first)
    merge = commit(b"merge\r\nquoted " + first + b"  ", left, right)
    side = commit(b"side only", right)
    tag = _git(
        repo,
        "mktag",
        stdin_bytes=b"object "
        + right
        + b"\ntype commit\ntag release\ntagger "
        + _AUTHOR
        + b"\n\nrelease notes\n"
        + _SIGNATURE
        + b"\n",
    )
    for ref, oid in (
        ("heads/main", merge),
        ("heads/side", side),
        ("tags/light", left),
        ("tags/release", tag),
    ):
        _git(repo, "update-ref", "refs/" + ref, oid)
    refs, commits = _CHECKER["inventory"](repo)
    if len(refs) != 4 or commits != {first, left, right, merge, side}:
        raise ValueError("incorrect pre-export inventory")

    options = ["--signed-tags=strip", "--reencode=no"]
    # Older Git versions already discard commit signatures unconditionally.
    help_text = subprocess.run(
        ["git", "fast-export", "-h"],
        cwd=repo,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    ).stdout
    if b"signed-commits" in help_text:
        options.append("--signed-commits=strip")
    stream = _git(
        repo,
        "fast-export",
        *options,
        f"--refspec=refs/heads/*:refs/heads/{name}/*",
        f"--refspec=refs/tags/*:refs/tags/{name}/*",
        f"--export-marks={repo}.out",
        "--all",
    )
    _git(
        dest,
        "fast-import",
        "--quiet",
        f"--export-marks={repo}.in",
        stdin_bytes=stream + b"\n",
    )
    # Derive the expected rows by topology, independently of both marks files.
    tips = _git(
        dest,
        "rev-parse",
        *(
            f"refs/heads/{name}/{ref}"
            for ref in ("main~2", "main^1", "main^2", "main", "side")
        ),
    ).splitlines()
    rows = zip((first, left, right, merge, side), tips, strict=True)
    (root / f"{name}.tsv").write_bytes(
        b"original_commit\tcodevis_commit\n"
        + b"".join(old + b"\t" + new + b"\n" for old, new in rows)
    )


class HistoryTests(unittest.TestCase):
    """Checks each failure against an independent copy of a valid import."""

    _baseline: pathlib.Path

    @classmethod
    def setUpClass(cls) -> None:
        """Imports both sources with separate marks into one disposable repo.

        Raises:
            OSError: A file or Git is unavailable.
            subprocess.CalledProcessError: A Git operation failed.
            ValueError: The source inventory failed.
        """
        temp_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp_dir.cleanup)
        cls._baseline = pathlib.Path(temp_dir.name)
        dest = cls._baseline / "dest"
        dest.mkdir()
        _git(dest, "init", "--bare", "-q", "--object-format=sha256")
        for name in ("alpha", "beta"):
            _rehearse(cls._baseline, name)

    def setUp(self) -> None:
        """Copies the pristine rehearsal for this trial.

        Raises:
            OSError: Temporary storage is unavailable.
        """
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self._root = shutil.copytree(
            self._baseline, pathlib.Path(temp_dir.name) / "case"
        )
        self._dest = self._root / "dest"
        self._source = self._root / "alpha"
        self._export = self._root / "alpha.out"
        self._import = self._root / "alpha.in"
        self._tsv = self._root / "alpha.tsv"

    def _reject(self, reason: str) -> None:
        """Requires a property-specific diagnostic from the public verifier.

        Args:
            reason: Expected diagnostic expression.

        Raises:
            AssertionError: Verification passed or reported the wrong fault.
            OSError: A file or Git is unavailable.
        """
        with self.assertRaisesRegex(ValueError, reason):
            _CHECKER["verify"](
                self._dest,
                "alpha",
                self._source,
                self._export,
                self._import,
                self._tsv,
            )

    def test_colliding_marks_and_refs(self) -> None:
        """Checks two namespaces and signatures in originals only."""
        alpha = dict(
            line.split() for line in self._export.read_bytes().splitlines()
        )
        beta = dict(
            line.split()
            for line in (self._root / "beta.out").read_bytes().splitlines()
        )
        self.assertTrue(alpha.keys() & beta.keys())
        self.assertTrue(set(alpha.values()).isdisjoint(beta.values()))
        args = [sys.executable, str(_SCRIPT), str(self._dest)]
        for name in ("alpha", "beta"):
            args.extend(
                [
                    "--source",
                    name,
                    *(
                        str(self._root / (name + suffix))
                        for suffix in ("", ".out", ".in", ".tsv")
                    ),
                ]
            )
        result = subprocess.run(
            args, cwd=self._root, capture_output=True, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            b"alpha: verified 5 commits\nbeta: verified 5 commits\n",
        )
        args[args.index(str(self._import))] = str(self._root / "beta.in")
        mixed = subprocess.run(
            args, cwd=self._root, capture_output=True, check=False
        )
        self.assertEqual(mixed.returncode, 1)
        self.assertIn(b"alpha: ref target changed", mixed.stderr)
        for kind, ref in (("commit", "heads/main"), ("tag", "tags/release")):
            group, name = ref.split("/")
            self.assertIn(
                b"BEGIN SSH",
                _git(self._source, "cat-file", kind, f"refs/{ref}"),
            )
            self.assertNotIn(
                b"BEGIN SSH",
                _git(
                    self._dest, "cat-file", kind, f"refs/{group}/alpha/{name}"
                ),
            )

    def test_missing_branch(self) -> None:
        """Detects a missing side branch even when marks still exist."""
        _git(self._dest, "update-ref", "-d", "refs/heads/alpha/side")
        self._reject("missing refs.*heads/side")

    def test_ref_targets(self) -> None:
        """Detects retargeting without changing the reachable commit count."""
        ref = "refs/tags/alpha/release"
        raw = _git(self._dest, "cat-file", "tag", ref) + b"\n"
        changed = raw.replace(
            raw.splitlines()[0],
            b"object " + _git(self._dest, "rev-parse", _MAIN),
        )
        _git(self._dest, "update-ref", ref, _object(self._dest, "tag", changed))
        self._reject("ref target changed.*tags/release")
        changed = raw.replace(b"release notes", b"release edits")
        _git(self._dest, "update-ref", ref, _object(self._dest, "tag", changed))
        self._reject("tag annotation changed.*tags/release")

    def test_mapping_failures(self) -> None:
        """Rejects missing and repeated commit marks."""
        rows = self._export.read_bytes().splitlines(keepends=True)
        self._export.write_bytes(b"".join(rows[1:]))
        self._reject("missing mappings.*" + rows[0].split()[1].decode())
        self._export.write_bytes(b"".join(rows + rows[:1]))
        self._reject("duplicate row")
        self._export.write_bytes(b"".join(rows))
        marks = self._import.read_bytes()
        first = self._tsv.read_bytes().splitlines()[1].split(b"\t")[1]
        self._import.write_bytes(marks + b":999 " + first + b"\n")
        self._reject("unpaired import mark")
        self._import.write_bytes(
            b"".join(
                line
                for line in marks.splitlines(keepends=True)
                if first not in line
            )
        )
        self._reject("missing import mark")

    def test_collapsed_commits(self) -> None:
        """Collapses the side tip into its parent in every import record."""
        ref = "refs/heads/alpha/side"
        side, parent = _git(
            self._dest, "rev-parse", ref, ref + "^"
        ).splitlines()
        _git(self._dest, "update-ref", ref, parent)
        for path in (self._import, self._tsv):
            path.write_bytes(path.read_bytes().replace(side, parent))
        self.assertEqual(
            len(_CHECKER["inventory"](self._dest, b"alpha/")[1]), 4
        )
        self._reject("collapsed mappings")

    def test_tsv(self) -> None:
        """Rejects abbreviated IDs, duplicate rows and a wrong full ID."""
        table = self._tsv.read_bytes()
        row = table.splitlines()[1]
        for candidate, reason in (
            (table.replace(row, row[1:]), "invalid or duplicate row"),
            (table.replace(row, row[:-1]), "invalid or duplicate row"),
            (table + row + b"\n", "invalid or duplicate row"),
            (table.replace(row, row[:41] + b"0" * 64), "TSV mapping mismatch"),
        ):
            with self.subTest(candidate=reason):
                self._tsv.write_bytes(candidate)
                self._reject(reason)

    def test_commit_and_tree(self) -> None:
        """Changes one merge property with coherent refs and mappings."""
        tip = _git(self._dest, "rev-parse", _MAIN)
        raw = _git(self._dest, "cat-file", "commit", tip)
        tree, left, right = raw.splitlines()[:3]
        quoted = _git(self._source, "rev-parse", "refs/heads/main~2")
        entry = _git(self._dest, "ls-tree", "-z", tip)
        edited = _object(self._dest, "blob", b"binary\x00\xfealpha")
        trials = [
            ("ordered parents", left + b"\n" + right, right + b"\n" + left),
            ("author identity", b"Author", b"Editor"),
            ("committer identity", b"c@example", b"x@example"),
            ("author date", b"+0530", b"+0500"),
            ("committer date", b"1700000001", b"1700000002"),
            ("message bytes", b"\r\n", b"\n"),
            ("quoted ID", quoted, b"0" * 40),
            (
                "unsupported commit header",
                b"\n\nmerge",
                b"\ngpgsig fake\n\nmerge",
            ),
        ]
        for reason, old, new in (
            ("mode", b"100644", b"100755"),
            ("paths", b"a\tb", b"a\td"),
            ("content", entry.split()[2], edited),
        ):
            oid = _git(
                self._dest, "mktree", "-z", stdin_bytes=entry.replace(old, new)
            )
            trials.append((reason, tree, b"tree " + oid))
        link = _git(
            self._dest,
            "mktree",
            stdin_bytes=b"160000 commit " + tip + b"\tsub\n",
        )
        trials.append(("unsupported gitlink", tree, b"tree " + link))
        marks, table = self._import.read_bytes(), self._tsv.read_bytes()
        for reason, old, new in trials:
            with self.subTest(reason=reason, original=old):
                self.assertEqual(raw.count(old), 1)
                changed = _object(self._dest, "commit", raw.replace(old, new))
                _git(self._dest, "update-ref", _MAIN, changed)
                self._import.write_bytes(marks.replace(tip, changed))
                self._tsv.write_bytes(table.replace(tip, changed))
                self._reject(reason)

    def test_unsupported_refs(self) -> None:
        """Refuses to silently discard notes outside the supported scope."""
        _git(
            self._source, "update-ref", "refs/notes/commits", "refs/heads/main"
        )
        self._reject("unsupported ref.*notes/commits")
