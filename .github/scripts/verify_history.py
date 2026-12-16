"""Checks SHA-1 histories recreated in a SHA-256 repository.

Run verify_history.py DEST --source NAME ORIGINAL EXPORT IMPORT TSV once
with one --source group per frozen, self-contained source. Use separate
fast-export and fast-import marks files per group. Prefix both heads and
tags with NAME/ in DEST. Unrelated destination refs are outside this check.

Use inventory() before export to record the expected refs and reachability.
Retain signed originals separately. Only stripped SSH and PGP signatures
are supported. This checker neither authenticates nor writes objects.
"""

import argparse
import os
import pathlib
import re
import subprocess
import sys

type Refs = dict[bytes, tuple[bytes, bytes | None]]
type Mapping = dict[bytes, bytes]


def _git(
    repo: pathlib.Path, *args: str | bytes, stdin_bytes: bytes = b""
) -> bytes:
    """Reads Git output without replacements or on-demand fetches.

    Args:
        repo: Repository root.
        *args: Git subcommand and arguments.
        stdin_bytes: Standard input.

    Returns:
        Unmodified standard output.

    Raises:
        OSError: Git cannot be started.
        ValueError: Git failed.
    """
    result = subprocess.run(
        ["git", "--no-replace-objects", *args],
        check=False,
        cwd=repo,
        input=stdin_bytes,
        capture_output=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        | {
            "GIT_CEILING_DIRECTORIES": str(repo.resolve().parent),
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        },
    )
    if result.returncode or (args[0] == "for-each-ref" and result.stderr):
        raise ValueError(f"{repo}: git {args[0]} failed: {result.stderr!r}")
    return result.stdout


def _unsigned(message: bytes, is_original: bool) -> bytes:
    """Removes one complete signature at the end of original evidence.

    Args:
        message: Tag message or unfolded commit signature.
        is_original: Whether this is an original SHA-1 object.

    Returns:
        All bytes preceding the signature, or the unsigned input.

    Raises:
        ValueError: A signature is unexpected, unsupported or incomplete.
    """
    start = re.search(rb"(?m)^-----BEGIN [^\n]*SIGNATURE-----", message)
    if not start:
        return message
    signature = message[start.start() :].splitlines()
    if (
        not is_original
        or len(signature) < 3
        or signature[0]
        not in (
            b"-----BEGIN SSH SIGNATURE-----",
            b"-----BEGIN PGP SIGNATURE-----",
        )
        or signature[-1] != signature[0].replace(b"BEGIN", b"END")
        or any(line.startswith(b"-----") for line in signature[1:-1])
    ):
        raise ValueError("unexpected or unsupported signature")
    return message[: start.start()]


def inventory(
    repo: pathlib.Path, namespace: bytes = b""
) -> tuple[Refs, set[bytes]]:
    """Inventories branches, tags and reachable commits without using marks.

    Args:
        repo: Frozen SHA-1 source or SHA-256 destination.
        namespace: Destination prefix including slash, empty for originals.

    Returns:
        Logical ref names mapped to commit IDs and optional tag annotations,
        and the set of all reachable commit IDs.

    Raises:
        OSError: Git cannot be started.
        ValueError: Git failed or the repository has unsupported objects.
    """
    is_original = not namespace
    expected = b"sha1" if is_original else b"sha256"
    if _git(repo, "rev-parse", "--show-object-format").strip() != expected:
        raise ValueError(f"{repo}: expected {expected.decode()} object format")
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError(f"{repo}: shallow repository")
    refs: Refs = {}
    lines = _git(
        repo,
        "for-each-ref",
        "--format=%(refname) %(objecttype) %(objectname) %(symref)",
    )
    for line in lines.splitlines():
        ref, kind, oid, symbolic = line.split(b" ", 3)
        group, _, name = ref.removeprefix(b"refs/").partition(b"/")
        if not is_original and (
            group not in (b"heads", b"tags") or not name.startswith(namespace)
        ):
            continue
        if symbolic or group not in (b"heads", b"tags"):
            raise ValueError(f"unsupported ref {ref!r}")
        annotation = None
        if group == b"tags" and kind == b"tag":
            raw = _git(repo, "cat-file", "tag", oid)
            target, tag_type, label, tagger, message = raw.split(b"\n", 4)
            if (
                tag_type != b"type commit"
                or label != b"tag " + name
                or not tagger.startswith(b"tagger ")
                or not message.startswith(b"\n")
            ):
                raise ValueError(f"unsupported annotated tag {ref!r}")
            oid = target.removeprefix(b"object ")
            annotation = tagger + _unsigned(message, is_original)
        elif kind != b"commit":
            raise ValueError(f"unsupported {kind!r} target for {ref!r}")
        refs[group + b"/" + name.removeprefix(namespace)] = oid, annotation
    if is_original and not refs:
        raise ValueError("empty source inventory")
    tips = b"\n".join(oid for oid, _ in refs.values())
    return refs, set(
        _git(repo, "rev-list", "--stdin", stdin_bytes=tips).splitlines()
    )


def _pairs(path: pathlib.Path, width: int | None = None) -> Mapping:
    """Reads unique numeric marks or full-length TSV rows.

    Args:
        path: Marks or migration file.
        width: Object ID width for marks, or None for a migration TSV.

    Returns:
        Mark to object ID or source to destination commit ID mapping.

    Raises:
        OSError: The file cannot be read.
        ValueError: The file has invalid or repeated entries.
    """
    lines = path.read_bytes().splitlines()
    if width:
        pattern = rb"(:[1-9][0-9]*) ([0-9a-f]{%d})" % width
    else:
        if not lines or lines.pop(0) != b"original_commit\tcodevis_commit":
            raise ValueError(f"{path}: invalid TSV header")
        pattern = rb"([0-9a-f]{40})\t([0-9a-f]{64})"
    pairs = {}
    for line in lines:
        match = re.fullmatch(pattern, line)
        if not match or match[1] in pairs:
            raise ValueError(f"{path}: invalid or duplicate row {line!r}")
        pairs[match[1]] = match[2]
    return pairs


def pair_marks(
    dest: pathlib.Path,
    commits: set[bytes],
    exported: pathlib.Path,
    imported: pathlib.Path,
) -> Mapping:
    """Pairs marks for one source before checking the imported objects.

    Args:
        dest: SHA-256 repository containing the import.
        commits: Independently inventoried source commit IDs.
        exported: Commit marks from one fast-export run.
        imported: Object marks from the corresponding fast-import run.

    Returns:
        Candidate commit pairs for a TSV. Run verify() before accepting it.

    Raises:
        OSError: Git or a marks file is unavailable.
        ValueError: Marks are malformed, incomplete or ambiguous.
    """
    old, new = _pairs(exported, 40), _pairs(imported, 64)
    mapping = {}
    reverse = {}
    for mark, oid in old.items():
        if mark not in new:
            raise ValueError(f"missing import mark {mark!r} for {oid!r}")
        target = new[mark]
        if oid in mapping:
            raise ValueError(f"ambiguous mapping for {oid!r}")
        if target in reverse:
            raise ValueError(
                f"collapsed mappings {reverse[target]!r} and {oid!r}"
            )
        mapping[oid] = target
        reverse[target] = oid
    if commits != mapping.keys():
        raise ValueError(
            f"missing mappings {commits - mapping.keys()}, "
            f"extra mappings {mapping.keys() - commits}"
        )
    # fast-export records commits. fast-import also records blob marks.
    extra = sorted(new.keys() - old.keys())
    if extra:
        kinds = _git(
            dest,
            "cat-file",
            "--batch-check=%(objecttype)",
            stdin_bytes=b"\n".join(new[mark] for mark in extra),
        ).splitlines()
        for mark, kind in zip(extra, kinds, strict=True):
            if kind != b"blob":
                raise ValueError(f"unpaired import mark {mark!r}: {kind!r}")
    return mapping


def _commit(
    repo: pathlib.Path, oid: bytes, is_original: bool
) -> tuple[bytes, list[bytes], Mapping]:
    """Splits a raw commit without decoding or normalizing its message.

    Args:
        repo: Repository containing the commit.
        oid: Full commit ID.
        is_original: Whether a signature may be removed.

    Returns:
        Tree ID, ordered parents and byte-exact metadata fields.

    Raises:
        OSError: Git cannot be started.
        ValueError: Git failed or a header is unsupported.
    """
    raw = _git(repo, "cat-file", "commit", oid)
    headers, message = raw.split(b"\n\n", 1)
    fields = {b"message bytes": message}
    parents = []
    tree = b""
    for line in re.split(rb"\n(?! )", headers):
        key, header_bytes = line.split(b" ", 1)
        if key == b"tree" and not tree:
            tree = header_bytes
        elif key == b"parent":
            parents.append(header_bytes)
        elif key in (b"author", b"committer") and key + b" date" not in fields:
            identity, timestamp, zone = header_bytes.rsplit(b" ", 2)
            fields[key + b" identity"] = identity
            fields[key + b" date"] = timestamp + b" " + zone
        elif key == b"gpgsig" and is_original:
            if not header_bytes or _unsigned(
                header_bytes.replace(b"\n ", b"\n"), is_original
            ):
                raise ValueError(f"{oid!r}: unsupported signature")
        else:
            raise ValueError(f"{oid!r}: unsupported commit header {key!r}")
    if not tree or len(fields) != 5:
        raise ValueError(f"{oid!r}: incomplete commit headers")
    return tree, parents, fields


def _tree(repo: pathlib.Path, tree: bytes) -> dict[bytes, tuple[bytes, bytes]]:
    """Reads raw paths, modes and object IDs, including empty directories.

    Args:
        repo: Repository containing the tree.
        tree: Full tree ID.

    Returns:
        Entries keyed by unquoted path bytes.

    Raises:
        OSError: Git cannot be started.
        ValueError: Git failed or the tree contains a gitlink.
    """
    entries = {}
    for entry in _git(repo, "ls-tree", "-rzt", tree).split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        if kind not in (b"blob", b"tree"):
            raise ValueError(f"unsupported gitlink at {path!r}")
        entries[path] = mode, oid
    return entries


def verify(
    dest: pathlib.Path,
    name: str,
    source: pathlib.Path,
    exported: pathlib.Path,
    imported: pathlib.Path,
    tsv: pathlib.Path,
) -> Mapping:
    """Verifies one source independently, stopping at the first discrepancy.

    Args:
        dest: SHA-256 import repository.
        name: Single namespace component under heads and tags.
        source: Frozen SHA-1 repository containing just the selected refs.
        exported: Source commit marks from fast-export.
        imported: Corresponding fast-import marks, including blobs.
        tsv: Proposed two-column migration record.

    Returns:
        Verified full commit IDs keyed by original commit ID.

    Raises:
        OSError: Git or an input file is unavailable.
        ValueError: Evidence is unsupported, incomplete or inconsistent.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("invalid source namespace")
    refs, commits = inventory(source)
    actual, reachable = inventory(dest, name.encode() + b"/")
    if refs.keys() != actual.keys():
        raise ValueError(
            f"missing refs {refs.keys() - actual.keys()}, "
            f"extra refs {actual.keys() - refs.keys()}"
        )
    mapping = pair_marks(dest, commits, exported, imported)
    for ref, (oid, annotation) in refs.items():
        target, other = actual[ref]
        if mapping[oid] != target:
            raise ValueError(f"ref target changed for {ref!r}")
        if annotation != other:
            raise ValueError(f"tag annotation changed for {ref!r}")
    mapped = set(mapping.values())
    if reachable != mapped:
        raise ValueError(
            f"unreachable mappings {mapped - reachable}, "
            f"unmapped commits {reachable - mapped}"
        )
    rows = _pairs(tsv)
    if rows != mapping:
        raise ValueError(
            f"TSV mapping mismatch {rows.items() ^ mapping.items()}"
        )
    checked = set()
    for oid, target in mapping.items():
        tree, parents, fields = _commit(source, oid, True)
        other_tree, links, metadata = _commit(dest, target, False)
        if [mapping.get(parent) for parent in parents] != links:
            raise ValueError(f"{oid!r}: ordered parents changed")
        for key, expected_bytes in fields.items():
            if metadata[key] != expected_bytes:
                if key == b"message bytes":
                    ids = re.compile(
                        rb"(?i)(?<![a-f0-9])[a-f0-9]{40}(?![a-f0-9])"
                    )
                    if ids.findall(expected_bytes) != ids.findall(
                        metadata[key]
                    ):
                        raise ValueError(
                            f"{oid!r}: quoted ID changed in message bytes"
                        )
                raise ValueError(f"{oid!r}: {key.decode()} changed")
        if (tree, other_tree) in checked:
            continue
        before, after = _tree(source, tree), _tree(dest, other_tree)
        if before.keys() != after.keys():
            raise ValueError(
                f"{oid!r}: paths changed {before.keys() ^ after.keys()}"
            )
        for path, (mode, blob) in before.items():
            new_mode, new_blob = after[path]
            if mode != new_mode:
                raise ValueError(f"{oid!r}: mode changed at {path!r}")
            if mode == b"040000" or (blob, new_blob) in checked:
                continue
            if _git(source, "cat-file", "blob", blob) != _git(
                dest, "cat-file", "blob", new_blob
            ):
                raise ValueError(f"{oid!r}: content changed at {path!r}")
            checked.add((blob, new_blob))
        checked.add((tree, other_tree))
    return mapping


def main() -> int:
    """Checks each command-line group and reports the failing source.

    Returns:
        Zero if every source passes, one on verification or input errors.

    Raises:
        SystemExit: The command line is invalid or requests help.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=pathlib.Path)
    parser.add_argument(
        "--source",
        action="append",
        nargs=5,
        required=True,
        metavar=("NAME", "ORIGINAL", "EXPORT", "IMPORT", "TSV"),
    )
    args = parser.parse_args()
    seen = set()
    originals = {}
    for name, repo, export, marks, tsv in args.source:
        if name in seen:
            parser.error(f"duplicate namespace {name}")
        seen.add(name)
        try:
            pairs = verify(
                args.dest,
                name,
                pathlib.Path(repo),
                pathlib.Path(export),
                pathlib.Path(marks),
                pathlib.Path(tsv),
            )
        except (OSError, ValueError) as error:
            print(f"{name}: {error}", file=sys.stderr)
            return 1
        for old, new in pairs.items():
            if originals.setdefault(new, old) != old:
                print(
                    f"{name}: collapsed mappings for {new!r}", file=sys.stderr
                )
                return 1
        print(f"{name}: verified {len(pairs)} commits")
    return 0


if __name__ == "__main__":
    sys.exit(main())
