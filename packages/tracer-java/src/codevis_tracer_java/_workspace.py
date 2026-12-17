"""Own private Java workspaces and reclaim verified groups at session startup.

Overlapping jobs and parser workers in one host share a locked directory
group. Each workspace has a separate log, written in launch order by the
host and its supervisors. Missing evidence always prevents recovery.
"""

import contextlib
import dataclasses
import hashlib
import os
import pathlib
import re
import secrets
import shutil
import stat
import sys
import tempfile
import threading
from collections.abc import Generator
from typing import BinaryIO

if sys.platform == "win32":
    import _winapi
    import ctypes
    import msvcrt
else:
    import fcntl


@dataclasses.dataclass
class _Log:
    """Tracks the original identity and launch count of one live workspace.

    Attributes:
        stream: Shared file position for successive supervisors.
        header: Verified workspace and log identities at creation.
        launches: Number of supervisors requested so far.
    """

    stream: BinaryIO
    header: bytes
    launches: int = 0


_mutex = threading.Lock()
_owner_by_root: dict[tuple[int, pathlib.Path], BinaryIO] = {}
_log_by_work: dict[pathlib.Path, _Log] = {}


def _require(is_valid: bool) -> None:
    """Rejects uncertain evidence without exposing private paths.

    Args:
        is_valid: Whether the ownership or lifetime check passed.

    Raises:
        ValueError: Recovery cannot establish exclusive ownership.
    """
    if not is_valid:
        raise ValueError("Unverified tracing workspace")


def _identity(path: pathlib.Path) -> str:
    """Checks one entry without following links.

    Args:
        path: Entry under the private temporary root.

    Returns:
        Filesystem and file identifiers for a real directory or regular file.

    Raises:
        OSError: Metadata is inaccessible.
        ValueError: The entry is ambiguous, linked or owned by another user.
    """
    metadata = path.lstat()
    _require(metadata.st_ino != 0)
    if sys.platform == "win32":
        _require(
            not metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    else:
        _require(metadata.st_uid == os.getuid())
    if stat.S_ISDIR(metadata.st_mode):
        _require(metadata.st_mode & 0o700 == 0o700)
    else:
        _require(stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1)
    return f"{metadata.st_dev}:{metadata.st_ino}"


if sys.platform == "win32":

    def _security(path: pathlib.Path) -> bytes:
        """Reads the owner and discretionary access list of a directory.

        Args:
            path: Windows directory to inspect.

        Returns:
            Self-relative security descriptor for the requested fields.

        Raises:
            OSError: Windows could not report the complete descriptor.
        """
        descriptor = ctypes.create_string_buffer(65536)
        length_bytes = ctypes.c_ulong()
        if not ctypes.windll.advapi32.GetFileSecurityW(
            str(path),
            5,
            descriptor,
            len(descriptor),
            ctypes.byref(length_bytes),
        ):
            raise OSError("Cannot verify temporary directory permissions")
        return descriptor.raw[: length_bytes.value]


def _root() -> pathlib.Path:
    """Creates or checks the private root inside the configured temp area.

    Returns:
        The current user's private tracing directory.

    Raises:
        OSError: Directory creation or inspection failed.
        ValueError: The existing directory cannot be trusted.
    """
    parent = pathlib.Path(tempfile.gettempdir()).resolve(strict=True)
    if sys.platform == "win32":
        root = parent / "codevis-tracer-java"
    else:
        permissions = parent.stat().st_mode
        _require(not permissions & 0o022 or bool(permissions & stat.S_ISVTX))
        root = parent / f"codevis-tracer-java-{os.getuid()}"
    root.mkdir(mode=0o700, exist_ok=True)
    _identity(root)
    if sys.platform == "win32":
        # CPython applies a restricted ACL when creating a 0700 directory.
        with tempfile.TemporaryDirectory(dir=parent) as reference:
            _require(_security(root) == _security(pathlib.Path(reference)))
    else:
        _require(stat.S_IMODE(root.lstat().st_mode) == 0o700)
    return root


def _lock(owner: BinaryIO) -> None:
    """Claims a group until the owner stream closes, without waiting.

    Args:
        owner: Open owner record positioned at byte zero.

    Raises:
        OSError: A host or another recovery owns the group, or locking failed.
    """
    if sys.platform == "win32":
        msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _header(folder: pathlib.Path, record: pathlib.Path) -> bytes:
    """Binds a sibling record to the original folder and record identities.

    Args:
        folder: Host group or individual workspace.
        record: Matching owner file or launch log.

    Returns:
        Exact first line expected for this pair.
    """
    identities = f"{_identity(folder)} {_identity(record)}"
    if record.suffix == ".log":
        identities += f" {_identity(folder.parent)} {folder.parent.name}"
    return f"codevis-java-1 {folder.name} {identities}\n".encode()


def _record_members(group: pathlib.Path) -> None:
    """Commits the expected logs and launch counts under the host mutex.

    Args:
        group: Directory holding this host's overlapping workspaces.

    Raises:
        OSError: The owner record could not be updated completely.
    """
    owner = _owner_by_root[os.getpid(), group.parent]
    members = sorted(
        log.header + bytes([log.launches])
        for work, log in _log_by_work.items()
        if work.parent == group
    )
    digest = hashlib.sha256(b"".join(members)).digest()
    owner.seek(0)
    if owner.write(digest) != len(digest):
        raise OSError("Incomplete workspace membership record")


def _register(folder: pathlib.Path, record: pathlib.Path) -> _Log:
    """Creates a directory and its record, rolling back incomplete setup.

    Args:
        folder: New host group or workspace.
        record: Sibling owner file or supervisor log to create exclusively.

    Returns:
        An open record with its original identity header.

    Raises:
        OSError: Creation, locking or initialization failed.
        ValueError: The directory or record identity is ambiguous.
    """
    with contextlib.ExitStack() as rollback:
        stream = record.open("x+b", buffering=0)
        rollback.callback(record.unlink)
        rollback.enter_context(stream)
        if record.suffix == ".owner":
            _lock(stream)
        folder.mkdir(mode=0o700)
        rollback.callback(folder.rmdir)
        header = _header(folder, record)
        if record.suffix == ".owner":
            header = bytes(32) + header + _identity(folder.parent).encode()
        if stream.write(header) != len(header):
            raise OSError("Incomplete workspace header")
        rollback.pop_all()
        return _Log(stream, header)


@contextlib.contextmanager
def directory() -> Generator[pathlib.Path]:
    """Allocates one job or parser workspace until its children are reaped.

    Yields:
        Empty private directory. An unsafe shared root disables registration.

    Raises:
        OSError: The workspace could not be created or removed.
    """
    try:
        root = _root()
    except OSError, ValueError:
        with tempfile.TemporaryDirectory(prefix="codevis-") as fallback:
            yield pathlib.Path(fallback)
        return

    key = os.getpid(), root
    with contextlib.ExitStack() as resources:
        with _mutex:
            owner = _owner_by_root.get(key)
            if owner is None:
                group = root / f"{os.getpid()}-{secrets.token_hex(16)}"
                record = group.with_suffix(".owner")
                _owner_by_root[key] = _register(group, record).stream
            else:
                group = pathlib.Path(owner.name).with_suffix("")
            resources.callback(_release, key, group)
            work = group / secrets.token_hex(16)
            log_path = work.with_suffix(".log")
            log = _register(work, log_path)
            _log_by_work[work] = log
        try:
            with _mutex:
                _record_members(group)
            yield work
        finally:
            try:
                log.stream.close()
                shutil.rmtree(work)
                log_path.unlink()
            finally:
                with _mutex:
                    del _log_by_work[work]
                    _record_members(group)


def _release(key: tuple[int, pathlib.Path], group: pathlib.Path) -> None:
    """Closes the host record after the last workspace has been removed.

    Args:
        key: Host PID and private temporary root.
        group: Registered directory shared with overlapping jobs.
    """
    with _mutex:
        if not any(path.parent == group for path in _log_by_work):
            owner = _owner_by_root.get(key)
            if (
                owner is not None
                and pathlib.Path(owner.name).stem == group.name
            ):
                del _owner_by_root[key]
                owner.close()
                with contextlib.suppress(OSError):
                    group.rmdir()
                    group.with_suffix(".owner").unlink()


def begin(cwd: pathlib.Path | str | None) -> int:
    """Records a pending launch before its supervisor can start.

    Args:
        cwd: Child working directory, if supplied.

    Returns:
        A duplicate log descriptor for the supervisor, or -1 outside a group.

    Raises:
        OSError: The launch could not be recorded.
    """
    if cwd is None:
        return -1
    with _mutex:
        work = pathlib.Path(cwd)
        log = _log_by_work.get(work)
        if log is None:
            return -1
        log.launches += 1
        _record_members(work.parent)
        if sys.platform != "win32":
            return fcntl.fcntl(log.stream, fcntl.F_DUPFD_CLOEXEC, 3)
        return os.dup(log.stream.fileno())


def _exited(pid: int) -> bool:
    """Requires an absent PID even after independent proof of reaping.

    Args:
        pid: Original host or supervisor process ID.

    Returns:
        True only for a definitively absent process, excluding reused IDs.
    """
    if not 0 < pid <= 0xFFFFFFFF:
        return False
    if sys.platform == "win32":
        try:
            handle = _winapi.OpenProcess(0x1000, False, pid)
        except OSError as error:
            return error.winerror == 87
        try:
            return _winapi.GetExitCodeProcess(handle) != 259
        finally:
            _winapi.CloseHandle(handle)
    elif pid <= 0x7FFFFFFF:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
    return False


def _verify(group: pathlib.Path, digest: bytes) -> dict[pathlib.Path, str]:
    """Checks every workspace and all child receipts before removing any.

    Args:
        group: Locked host group at its original or claimed location.
        digest: Host's commitment to every log and launch count.

    Returns:
        Verified identities by relative path, with parents before children.

    Raises:
        OSError: A process or entry cannot be inspected.
        ValueError: Some launch, file or workspace is unverified.
    """
    identity_by_path = {pathlib.Path("."): _identity(group)}
    entries = set(group.iterdir())
    workspaces = [
        path for path in entries if re.fullmatch("[0-9a-f]{32}", path.name)
    ]
    _require(
        entries
        == set(workspaces) | {work.with_suffix(".log") for work in workspaces}
    )
    members = []
    for work in workspaces:
        log_path = work.with_suffix(".log")
        identity_by_path[work.relative_to(group)] = _identity(work)
        identity_by_path[log_path.relative_to(group)] = _identity(log_path)
        header = _header(work, log_path)
        _require(log_path.lstat().st_size <= 512)
        contents = log_path.read_bytes()
        _require(contents.startswith(header))
        launches = contents[len(header) :]
        _require(
            re.fullmatch(
                rb"((?:reaped|not_started) [1-9][0-9]{0,9}\n){0,2}", launches
            )
            is not None
        )
        supervisor_ids = re.findall(rb" ([0-9]+)", launches)
        members.append(header + bytes([len(supervisor_ids)]))
        for pid in supervisor_ids:
            _require(_exited(int(pid)))
        pending = [work]
        while pending:
            for entry in pending.pop().iterdir():
                identity_by_path[entry.relative_to(group)] = _identity(entry)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry)
    _require(hashlib.sha256(b"".join(sorted(members))).digest() == digest)
    return identity_by_path


def _recover(record: pathlib.Path) -> None:
    """Claims one verified host group and rechecks it before deletion.

    Args:
        record: Sibling owner record inside the private root.

    Raises:
        ValueError: Identity or lifetime evidence is incomplete.
        OSError: Exclusive access, inspection or removal failed.
    """
    group = record.with_suffix("")
    _require(
        re.fullmatch(r"[1-9][0-9]{0,9}-[0-9a-f]{32}", group.name) is not None
    )
    _require(_exited(int(group.name.split("-")[0])))
    _require(group.is_dir(follow_symlinks=False))
    record_id = _identity(record)
    _require(stat.S_ISREG(record.lstat().st_mode))
    with record.open("r+b", buffering=0) as owner:
        _lock(owner)
        _require(os.path.samestat(os.fstat(owner.fileno()), record.lstat()))
        expected = _header(group, record) + _identity(record.parent).encode()
        digest = owner.read(32)
        _require(owner.read(512) == expected)
        identity_by_path = _verify(group, digest)
        # A fresh, private parent makes the rename target unoccupied.
        claim = pathlib.Path(
            tempfile.mkdtemp(dir=record.parent, prefix=".claim-")
        )
        claimed = claim / group.name
        try:
            group.rename(claimed)
            try:
                _require(
                    _header(claimed, record) + _identity(record.parent).encode()
                    == expected
                )
                _require(_verify(claimed, digest) == identity_by_path)
                # Keep all logs and workspace directories until their
                # contents are gone so a transient failure can be retried.
                for relative in sorted(
                    identity_by_path,
                    key=lambda path: len(path.parts),
                    reverse=True,
                ):
                    entry = claimed / relative
                    _require(_identity(entry) == identity_by_path[relative])
                    if entry.is_dir(follow_symlinks=False):
                        entry.rmdir()
                    else:
                        entry.unlink()
            except OSError, ValueError:
                if not os.path.lexists(group):
                    claimed.rename(group)
                raise
        finally:
            with contextlib.suppress(OSError):
                claim.rmdir()
        if sys.platform != "win32" and _identity(record) == record_id:
            record.unlink()
    # Windows denies deletion while the owner stream is open.
    if sys.platform == "win32" and _identity(record) == record_id:
        record.unlink()


def recover() -> tuple[str, ...]:
    """Checks registered host groups once when a session opens.

    Returns:
        Private skip reasons, kept separate from results and guest streams.
    """
    try:
        root = _root()
        entries = set(root.iterdir())
    except OSError, ValueError:
        return ("inaccessible root",)
    reasons = []
    for entry in entries:
        if entry.name.startswith(".claim-"):
            reasons.append("workspace already claimed")
            continue
        if entry.suffix != ".owner":
            if entry.with_suffix(".owner") not in entries:
                reasons.append("missing owner")
            continue
        try:
            _recover(entry)
        except OSError, ValueError:
            reasons.append("live or unverified workspace")
    return tuple(reasons)
