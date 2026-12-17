"""Fingerprint stable installed tools for integrated execution reuse."""

import hashlib
import os
import pathlib


def fingerprint(paths: list[pathlib.Path]) -> str:
    """Identifies installed build files by content, including their order.

    Args:
        paths: Files belonging to a trusted installation.

    Returns:
        A composite SHA-256 fingerprint.

    Raises:
        OSError: An installation file cannot be read.
    """
    digest = hashlib.sha256()
    for path in paths:
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def stamp(file_stat: os.stat_result) -> tuple[int, int, int, int]:
    """Identifies an installed artifact across build checks.

    Args:
        file_stat: Metadata from an open file or its path.

    Returns:
        Device, file identity and change timestamps.
    """
    return (
        file_stat.st_dev,
        file_stat.st_ino,
        file_stat.st_ctime_ns,
        file_stat.st_mtime_ns,
    )


def stamps(paths: list[pathlib.Path]) -> list[tuple[int, int, int, int]]:
    """Checks installed tools for replacement during a run.

    Args:
        paths: Build artifacts, excluding submitted source bytes.

    Returns:
        Device, file identity and change timestamps in input order.

    Raises:
        OSError: An artifact is no longer available.
    """
    return [stamp(path.stat()) for path in paths]
