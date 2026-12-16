"""Verifies immutable files against digests from the reviewed revision."""

import argparse
import hashlib
import subprocess
import sys

# cs1302-pycodevis at 9bd6c5e59ab04053a48c199e5e4bdb8b6f432f55
ARCHIVE = "legacy/cs1302-pycodevis"
ARCHIVE_TREE = (
    "09ec59411067ed7ea51647a561195c179256f7ea359296536329925f438a96db"
)

# cs1302-pytracer at a8f49cd30c0288d0c761366901dd1227d374065e
DIGESTS = {
    "docs/tracer/plan-draft-5.md": (
        "5dc2c0c7ec18ae097f18803ec74d61ce1ffa9575673ec10b31ab7cbce9df02f7"
    ),
    "docs/plan.before-holistic-review.md": (
        "48ab009071044cb920c619219779cfc33cbeeab143fd42f32b5170d03e07f985"
    ),
    "docs/plan.before-proposal-a.md": (
        "6eb53df8036f96c590ffcfc3c36b6225bc1180989329db9b7a7a759e8de03225"
    ),
    "docs/plan.before-review-amendments.md": (
        "88a9472b60dfdc536a3b1dc8e6da3e88d1ad3f732fb73d067708aaef5904a19f"
    ),
    "docs/plan.before-testing-and-design.md": (
        "d3af126d271b60bad0f67d32ad2e6a8113f55049757372479985c798d8d37701"
    ),
}


def check(base: str | None) -> list[str]:
    """Checks present files and prevents deletion after the initial import.

    Args:
        base: Trusted commit or None to compare against the local HEAD.

    Returns:
        Diagnostics for changes to the archive or pinned documents.

    Raises:
        OSError: Git or a document cannot be read.
        subprocess.CalledProcessError: Git cannot inspect the candidate.
    """
    removed = subprocess.check_output(
        [
            "git",
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "--diff-filter=D",
            *([base] if base else []),
            "--",
            ARCHIVE,
            *DIGESTS,
        ],
        text=True,
    ).splitlines()
    errors = [f"{name}: cannot remove a frozen document" for name in removed]
    tree = subprocess.check_output(["git", "write-tree"], text=True).strip()
    entry = subprocess.check_output(
        ["git", "ls-tree", tree, "--", ARCHIVE], text=True
    )
    if entry and entry != f"040000 tree {ARCHIVE_TREE}\t{ARCHIVE}\n":
        errors.append(f"{ARCHIVE}: frozen visualization tree changed")
    tracked = subprocess.check_output(
        ["git", "ls-files", "--stage", "--", *DIGESTS], text=True
    ).splitlines()
    for entry in tracked:
        metadata, name = entry.split("\t", 1)
        mode, oid, stage = metadata.split()
        if name not in DIGESTS or mode != "100644" or stage != "0":
            errors.append(f"{name}: expected a regular document")
            continue
        blob_bytes = subprocess.check_output(["git", "cat-file", "blob", oid])
        if hashlib.sha256(blob_bytes).hexdigest() != DIGESTS[name]:
            errors.append(f"{name}: frozen document changed")
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base")
    problems = check(parser.parse_args().base)
    if problems:
        sys.exit("\n".join(problems))
