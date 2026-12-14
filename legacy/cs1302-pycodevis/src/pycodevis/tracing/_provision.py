"""JDK 21+ provisioning and pinned ``cs1302-tracer`` JAR builder."""

import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from collections.abc import Generator
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import certifi
import platformdirs

from pycodevis import errors
from pycodevis.tracing import _env

_USER_AGENT = "cs1302-pycodevis/0.1.0"
_ADOPTIUM_RELEASES_URL = (
    "https://api.adoptium.net/v3/assets/feature_releases/{feature}/ga"
    "?architecture={arch}&heap_size=normal&image_type=jdk"
    "&jvm_impl=hotspot&os={os_name}&page_size=1&project=jdk&vendor=eclipse"
)
_JAVA_VERSION_RE = re.compile(r'version\s+"(?P<major>\d+)(?:\.[^"]*)?"')
_MIN_JDK_VERSION = 21
_DEFAULT_LOCK_TIMEOUT_SECS = 300.0


@dataclass(frozen=True)
class TracerPin:
    """Pinned upstream ``cs1302-tracer`` source identity.

    Attributes:
        repo: Git repository URL for ``cs1302-tracer``.
        archive_url_template: GitHub source tarball URL template containing
            ``{commit}``.
        commit: Pinned 40-character Git commit SHA.
        tree_sha256: Optional canonical SHA-256 of extracted source tree used
            when ``git`` is unavailable.
    """

    repo: str
    archive_url_template: str
    commit: str
    tree_sha256: str = ""


@dataclass(frozen=True)
class Toolchain:
    """Resolved JDK and ``code-tracer.jar`` artifacts for tracing.

    Attributes:
        jdk_home: Validated JDK 21+ installation directory.
        jdk_version: Major Java feature version (e.g., ``21`` or ``25``).
        tracer_jar: Path to the executable ``code-tracer.jar``.
        tracer_commit: Pinned commit SHA (or ``"local"`` for overrides).
        tracer_jar_sha256: Lowercase hex SHA-256 digest of ``tracer_jar``.
    """

    jdk_home: Path
    jdk_version: int
    tracer_jar: Path
    tracer_commit: str
    tracer_jar_sha256: str


def default_cache_dir() -> Path:
    """Return the user cache directory for ``cs1302-pycodevis``.

    Returns:
        Resolved cache root path (created if absent).
    """
    return Path(
        platformdirs.user_cache_dir("cs1302-pycodevis", ensure_exists=True)
    )


def load_tracer_pin() -> TracerPin:
    """Load the pinned ``cs1302-tracer`` metadata from ``_tracer.toml``.

    Returns:
        Parsed ``TracerPin`` dataclass.

    Raises:
        ProvisioningError: If ``_tracer.toml`` is missing required fields.
    """
    raw = (
        resources
        .files("pycodevis.tracing")
        .joinpath("_tracer.toml")
        .read_text(encoding="utf-8")
    )
    data = tomllib.loads(raw)
    section = data.get("tracer")
    if not isinstance(section, dict):
        raise errors.ProvisioningError("Missing [tracer] section.")
    try:
        return TracerPin(
            repo=str(section["repo"]),
            archive_url_template=str(section["archive_url_template"]),
            commit=str(section["commit"]),
            tree_sha256=str(section.get("tree_sha256", "")),
        )
    except KeyError as exc:
        raise errors.ProvisioningError(
            f"Missing required _tracer.toml key: {exc}"
        ) from exc


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of ``path``.

    Args:
        path: File to hash.

    Returns:
        64-character lowercase hexadecimal SHA-256 string.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_tree_sha256(root: Path) -> str:
    """Compute a deterministic SHA-256 over relative paths and file bytes.

    Args:
        root: Directory tree root.

    Returns:
        64-character lowercase hex digest over sorted relative paths and bytes.
    """
    digest = hashlib.sha256()
    files = sorted(
        (p for p in root.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(root).as_posix(),
    )
    for file_path in files:
        rel = file_path.relative_to(root).as_posix().encode("utf-8")
        digest.update(rel)
        digest.update(b"\x00")
        with file_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        digest.update(b"\x00")
    return digest.hexdigest()


def extract_archive_safely(archive_path: Path, dest_dir: Path) -> None:
    """Extract a ``.zip`` or ``.tar.gz`` archive rejecting path traversal.

    Args:
        archive_path: Path to a ``.zip``, ``.tar.gz``, or ``.tgz`` archive.
        dest_dir: Target extraction directory.

    Raises:
        ProvisioningError: If an archive member escapes ``dest_dir``, contains
            a symlink in a zip file, or uses an unsupported archive format.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest_dir.resolve()
    name_lower = archive_path.name.lower()

    if name_lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise errors.ProvisioningError(
                        f"Refusing symlink in zip archive: {info.filename!r}"
                    )
                target = (resolved_dest / info.filename).resolve()
                if (
                    target != resolved_dest
                    and resolved_dest not in target.parents
                ):
                    raise errors.ProvisioningError(
                        f"Zip member escapes destination: {info.filename!r}"
                    )
            zf.extractall(resolved_dest)
        return

    if name_lower.endswith((".tar.gz", ".tgz")):
        try:
            with tarfile.open(archive_path, "r:gz") as tf:
                tf.extractall(resolved_dest, filter="data")
        except (tarfile.TarError, OSError) as exc:
            raise errors.ProvisioningError(
                f"Unsafe or corrupt tar archive {archive_path}: {exc}"
            ) from exc
        return

    raise errors.ProvisioningError(
        f"Unsupported archive format: {archive_path.name!r}"
    )


def _ssl_context() -> ssl.SSLContext:
    """Return an explicit SSL context pinned to ``certifi`` CA certificates."""
    return ssl.create_default_context(cafile=certifi.where())


def _download_bytes(url: str, *, timeout: float = 60.0) -> bytes:
    """Download ``url`` with explicit ``User-Agent`` and ``certifi`` SSL.

    Args:
        url: HTTPS resource URL.
        timeout: Socket timeout in seconds.

    Returns:
        Raw response payload bytes.

    Raises:
        ProvisioningError: If the network request fails.
    """
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(
            req,
            timeout=timeout,
            context=_ssl_context(),
        ) as resp:
            return bytes(resp.read())
    except (urllib.error.URLError, OSError) as exc:
        raise errors.ProvisioningError(
            f"Failed to download {url}: {exc}"
        ) from exc


def _download_to_file(
    url: str,
    dest: Path,
    *,
    expected_sha256: str | None = None,
    timeout: float = 120.0,
) -> str:
    """Stream ``url`` to ``dest``, verifying optional SHA-256 digest.

    Args:
        url: HTTPS resource URL.
        dest: Destination file path.
        expected_sha256: Optional expected lowercase hex SHA-256 digest.
        timeout: Socket timeout in seconds.

    Returns:
        Computed lowercase hex SHA-256 digest of the downloaded file.

    Raises:
        ProvisioningError: If download fails or SHA-256 verification fails.
    """
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    digest = hashlib.sha256()
    try:
        with (
            urllib.request.urlopen(
                req,
                timeout=timeout,
                context=_ssl_context(),
            ) as resp,
            dest.open("wb") as out,
        ):
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
    except (urllib.error.URLError, OSError) as exc:
        raise errors.ProvisioningError(
            f"Failed to download {url}: {exc}"
        ) from exc

    actual = digest.hexdigest()
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        dest.unlink(missing_ok=True)
        raise errors.ProvisioningError(
            f"SHA-256 mismatch for {url}: expected {expected_sha256}, "
            f"got {actual}."
        )
    return actual


@contextlib.contextmanager
def _file_lock(
    lock_path: Path,
    *,
    timeout_secs: float = _DEFAULT_LOCK_TIMEOUT_SECS,
) -> Generator[None]:
    """Acquire an OS-managed advisory file lock released automatically on exit.

    Args:
        lock_path: Path to the lock file.
        timeout_secs: Maximum seconds to wait for lock acquisition.

    Yields:
        Control while the lock is held.

    Raises:
        ProvisioningError: If the lock cannot be acquired within
            ``timeout_secs``.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    deadline = time.monotonic() + timeout_secs
    acquired = False
    try:
        if sys.platform == "win32":
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise errors.ProvisioningError(
                            f"Timed out waiting for lock {lock_path}."
                        ) from exc
                    time.sleep(0.1)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise errors.ProvisioningError(
                            f"Timed out waiting for lock {lock_path}."
                        ) from exc
                    time.sleep(0.1)
        yield
    finally:
        if acquired:
            if sys.platform == "win32":
                import msvcrt

                with contextlib.suppress(OSError):
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                with contextlib.suppress(OSError):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def validate_jdk_home(
    jdk_home: Path,
    *,
    min_version: int = _MIN_JDK_VERSION,
    is_windows: bool | None = None,
) -> tuple[bool, int | None]:
    """Validate that ``jdk_home`` is a full JDK meeting ``min_version``.

    Checks that both ``java`` and ``javac`` executables exist and probes
    ``java -version`` to reject JREs, macOS ``/usr/bin/java`` stubs, and
    older runtimes.

    Args:
        jdk_home: Candidate JDK root directory.
        min_version: Minimum required Java major feature version.
        is_windows: Optional Windows platform override.

    Returns:
        Tuple ``(is_valid, major_version)``.
    """
    java_exe = _env.jdk_executable(jdk_home, "java", is_windows=is_windows)
    javac_exe = _env.jdk_executable(jdk_home, "javac", is_windows=is_windows)
    if not (java_exe.is_file() and javac_exe.is_file()):
        return (False, None)
    try:
        proc = subprocess.run(
            [str(java_exe), "-version"],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
            env=_env.sanitize_java_env(
                selected_java_home=jdk_home,
                is_windows=is_windows,
            ),
        )
    except OSError, subprocess.SubprocessError:
        return (False, None)

    if proc.returncode != 0:
        return (False, None)
    combined = f"{proc.stdout}\n{proc.stderr}"
    match = _JAVA_VERSION_RE.search(combined)
    if match is None:
        return (False, None)
    major = int(match.group("major"))
    return (major >= min_version, major)


def _adoptium_platform() -> tuple[str, str]:
    """Map current OS and CPU architecture to Adoptium API v3 identifiers.

    Returns:
        Tuple ``(os_name, arch)`` accepted by Adoptium API v3.

    Raises:
        ProvisioningError: If the current OS or architecture is unsupported.
    """
    sys_name = platform.system().lower()
    os_map = {"darwin": "mac", "linux": "linux", "windows": "windows"}
    os_name = os_map.get(sys_name)
    if os_name is None:
        raise errors.ProvisioningError(f"Unsupported OS for JDK: {sys_name!r}")

    machine = platform.machine().lower()
    arch_map = {
        "arm64": "aarch64",
        "aarch64": "aarch64",
        "x86_64": "x64",
        "amd64": "x64",
    }
    arch = arch_map.get(machine)
    if arch is None:
        raise errors.ProvisioningError(
            f"Unsupported CPU architecture for JDK: {machine!r}"
        )
    return (os_name, arch)


def _locate_jdk_root(extracted_dir: Path) -> Path | None:
    """Locate the JDK home directory inside an extracted Adoptium archive.

    Args:
        extracted_dir: Extraction root directory to search.

    Returns:
        JDK home directory containing ``bin/javac``, or ``None``.
    """
    for javac_name in ("javac", "javac.exe"):
        for candidate in extracted_dir.rglob(javac_name):
            if candidate.parent.name == "bin":
                return candidate.parent.parent
    return None


def _download_adoptium_jdk(jdk_cache_dir: Path) -> tuple[Path, int]:
    """Download and verify an Adoptium LTS JDK (25 or 21) into cache.

    Args:
        jdk_cache_dir: Target directory for the cached JDK installation.

    Returns:
        Tuple ``(jdk_home, major_version)``.

    Raises:
        ProvisioningError: If Adoptium download, verification, or extraction
            fails.
    """
    os_name, arch = _adoptium_platform()
    with _file_lock(jdk_cache_dir.parent / ".jdk.lock"):
        existing_root = _locate_jdk_root(jdk_cache_dir)
        if existing_root is not None:
            ok, major = validate_jdk_home(existing_root)
            if ok and major is not None:
                return (existing_root, major)

        last_err: Exception | None = None
        for feature in (25, 21):
            url = _ADOPTIUM_RELEASES_URL.format(
                feature=feature,
                arch=arch,
                os_name=os_name,
            )
            try:
                raw_json = _download_bytes(url, timeout=30.0)
                releases = json.loads(raw_json.decode("utf-8"))
                if not releases:
                    continue
                binary = releases[0]["binaries"][0]
                pkg = binary["package"]
                pkg_url = str(pkg["link"])
                pkg_sha = str(pkg["checksum"])
                pkg_name = str(pkg["name"])
            except (
                KeyError,
                IndexError,
                ValueError,
                errors.PyCodeVisError,
            ) as e:
                last_err = e
                continue

            with tempfile.TemporaryDirectory(
                dir=str(jdk_cache_dir.parent)
            ) as tmp_str:
                tmp_dir = Path(tmp_str)
                archive_file = tmp_dir / pkg_name
                _download_to_file(
                    pkg_url,
                    archive_file,
                    expected_sha256=pkg_sha,
                )
                extract_dir = tmp_dir / "extracted"
                extract_archive_safely(archive_file, extract_dir)
                found_root = _locate_jdk_root(extract_dir)
                if found_root is None:
                    raise errors.ProvisioningError(
                        "Downloaded JDK archive did not contain bin/javac."
                    )
                if jdk_cache_dir.exists():
                    shutil.rmtree(jdk_cache_dir)
                shutil.move(str(found_root), str(jdk_cache_dir))

            ok, major = validate_jdk_home(jdk_cache_dir)
            if ok and major is not None:
                return (jdk_cache_dir, major)

        raise errors.ProvisioningError(
            f"Unable to provision Adoptium JDK 21+: {last_err}"
        )


def _discover_jdk_candidates(cache_dir: Path) -> list[Path]:
    """Collect candidate JDK home directories in priority order.

    Args:
        cache_dir: Cache root directory checked after ``JAVA_HOME`` and
            ``PATH``.

    Returns:
        Ordered list of candidate JDK home paths.
    """
    candidates: list[Path] = []
    env_home = os.environ.get("JAVA_HOME")
    if env_home:
        candidates.append(Path(env_home))

    javac_on_path = shutil.which("javac")
    if javac_on_path:
        resolved = Path(javac_on_path).resolve()
        if resolved.parent.name == "bin":
            candidates.append(resolved.parent.parent)

    cached_jdk = cache_dir / "jdk"
    if cached_jdk.exists():
        candidates.append(cached_jdk)
        nested = _locate_jdk_root(cached_jdk)
        if nested is not None and nested != cached_jdk:
            candidates.append(nested)

    return candidates


def discover_or_install_jdk(
    *,
    jdk_home: Path | None = None,
    cache_dir: Path | None = None,
) -> tuple[Path, int]:
    """Find a valid JDK 21+ installation or download Adoptium LTS into cache.

    Args:
        jdk_home: Explicit JDK home directory to validate and use.
        cache_dir: Optional cache root directory.

    Returns:
        Tuple ``(resolved_jdk_home, major_version)``.

    Raises:
        ProvisioningError: If an explicit ``jdk_home`` is invalid or Adoptium
            provisioning fails.
    """
    if jdk_home is not None:
        ok, major = validate_jdk_home(jdk_home)
        if not ok or major is None:
            raise errors.ProvisioningError(
                f"Invalid JDK home {jdk_home}: requires full JDK >= "
                f"{_MIN_JDK_VERSION} with both java and javac."
            )
        return (jdk_home.resolve(), major)

    resolved_cache = cache_dir if cache_dir is not None else default_cache_dir()
    resolved_cache.mkdir(parents=True, exist_ok=True)
    for candidate in _discover_jdk_candidates(resolved_cache):
        ok, major = validate_jdk_home(candidate)
        if ok and major is not None:
            return (candidate.resolve(), major)

    return _download_adoptium_jdk(resolved_cache / "jdk")


def _checkout_pinned_source(pin: TracerPin, src_dir: Path) -> None:
    """Fetch pinned ``cs1302-tracer`` source verifying commit SHA or tree hash.

    Uses shallow ``git fetch`` when ``git`` is on ``PATH`` so Git verifies the
    cryptographic commit and tree SHA directly. Falls back to downloading the
    GitHub source tarball and verifying ``pin.tree_sha256`` when configured.

    Args:
        pin: Pinned tracer repository and commit metadata.
        src_dir: Empty directory to populate with the source tree.

    Raises:
        ProvisioningError: If fetching or verification fails.
    """
    git_exe = shutil.which("git")
    if git_exe is not None:
        src_dir.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(
                [git_exe, "init", "-q"],
                cwd=src_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=30.0,
            )
            subprocess.run(
                [
                    git_exe,
                    "fetch",
                    "--depth",
                    "1",
                    pin.repo,
                    pin.commit,
                ],
                cwd=src_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=120.0,
            )
            head_proc = subprocess.run(
                [git_exe, "rev-parse", "FETCH_HEAD"],
                cwd=src_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=15.0,
            )
            fetched_sha = head_proc.stdout.strip()
            if fetched_sha != pin.commit:
                raise errors.ProvisioningError(
                    f"Git commit mismatch: expected {pin.commit}, "
                    f"got {fetched_sha}."
                )
            subprocess.run(
                [git_exe, "checkout", "-q", "FETCH_HEAD"],
                cwd=src_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=60.0,
            )
            return
        except (OSError, subprocess.SubprocessError) as exc:
            raise errors.ProvisioningError(
                f"Failed to fetch cs1302-tracer commit {pin.commit}: {exc}"
            ) from exc

    archive_url = pin.archive_url_template.format(commit=pin.commit)
    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_dir = Path(tmp_str)
        tarball = tmp_dir / f"{pin.commit}.tar.gz"
        _download_to_file(archive_url, tarball)
        extracted = tmp_dir / "extracted"
        extract_archive_safely(tarball, extracted)
        subdirs = [p for p in extracted.iterdir() if p.is_dir()]
        if len(subdirs) != 1:
            raise errors.ProvisioningError(
                "Unexpected GitHub source tarball layout."
            )
        inner = subdirs[0]
        if pin.tree_sha256:
            actual_tree = canonical_tree_sha256(inner)
            if actual_tree != pin.tree_sha256:
                raise errors.ProvisioningError(
                    f"Source tree SHA-256 mismatch: expected "
                    f"{pin.tree_sha256}, got {actual_tree}."
                )
        shutil.move(str(inner), str(src_dir))


def _build_tracer_jar(
    pin: TracerPin,
    jdk_home: Path,
    dest_jar: Path,
) -> None:
    """Build ``target/code-tracer.jar`` from pinned source and install.

    Args:
        pin: Pinned tracer repository and commit metadata.
        jdk_home: Validated JDK 21+ home directory.
        dest_jar: Commit-addressed destination path in cache.

    Raises:
        ProvisioningError: If checkout, Maven execution, or JAR output fails.
        PermissionError: If atomic replacement fails and no target exists.
    """
    dest_jar.parent.mkdir(parents=True, exist_ok=True)
    with _file_lock(dest_jar.parent / f".{dest_jar.name}.lock"):
        if dest_jar.is_file():
            return

        with tempfile.TemporaryDirectory(dir=str(dest_jar.parent)) as build_str:
            src_dir = Path(build_str) / "src"
            _checkout_pinned_source(pin, src_dir)

            if _env.is_windows_platform():
                mvnw = src_dir / "mvnw.cmd"
                cmd = [str(mvnw), "-B", "-ntp", "-DskipTests", "package"]
            else:
                mvnw = src_dir / "mvnw"
                if mvnw.is_file():
                    mvnw.chmod(mvnw.stat().st_mode | stat.S_IXUSR)
                cmd = [str(mvnw), "-B", "-ntp", "-DskipTests", "package"]

            if not mvnw.is_file():
                raise errors.ProvisioningError(
                    f"Maven wrapper not found at {mvnw}."
                )

            env = _env.sanitize_java_env(selected_java_home=jdk_home)
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=src_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=600.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise errors.ProvisioningError(
                    f"Failed to execute Maven wrapper: {exc}"
                ) from exc

            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout)[-1000:]
                raise errors.ProvisioningError(
                    f"Building cs1302-tracer ({pin.commit[:12]}) failed with "
                    f"exit code {proc.returncode}:\n{tail}"
                )

            built_jar = src_dir / "target" / "code-tracer.jar"
            if not built_jar.is_file():
                raise errors.ProvisioningError(
                    f"Expected built JAR at {built_jar}, but it was not found."
                )

            staged = dest_jar.parent / f".{dest_jar.name}.tmp.{os.getpid()}"
            shutil.copy2(built_jar, staged)
            try:
                os.replace(staged, dest_jar)
            except PermissionError:
                staged.unlink(missing_ok=True)
                if not dest_jar.is_file():
                    raise


def ensure_toolchain(
    *,
    jdk_home: Path | None = None,
    tracer_jar: Path | None = None,
    cache_dir: Path | None = None,
) -> Toolchain:
    """Resolve and provision a validated JDK 21+ and ``code-tracer.jar``.

    Resolution order for ``code-tracer.jar``:
    1. Explicit ``tracer_jar`` argument.
    2. ``PYCODEVIS_TRACER_JAR`` environment variable.
    3. Cached commit-addressed JAR built from pinned ``cs1302-tracer`` commit.

    Args:
        jdk_home: Optional explicit JDK 21+ installation directory.
        tracer_jar: Optional path to a prebuilt ``code-tracer.jar``.
        cache_dir: Optional cache root directory for provisioned artifacts.

    Returns:
        Validated ``Toolchain`` ready for tracing.

    Raises:
        ProvisioningError: If JDK discovery/download or JAR resolution/build
            fails.
    """
    resolved_cache = cache_dir if cache_dir is not None else default_cache_dir()
    resolved_jdk, jdk_version = discover_or_install_jdk(
        jdk_home=jdk_home,
        cache_dir=resolved_cache,
    )

    override_raw = (
        str(tracer_jar)
        if tracer_jar is not None
        else os.environ.get("PYCODEVIS_TRACER_JAR", "").strip()
    )
    if override_raw:
        override_path = Path(override_raw).expanduser().resolve()
        if not override_path.is_file():
            raise errors.ProvisioningError(
                f"Configured tracer JAR does not exist: {override_path}"
            )
        return Toolchain(
            jdk_home=resolved_jdk,
            jdk_version=jdk_version,
            tracer_jar=override_path,
            tracer_commit="local",
            tracer_jar_sha256=sha256_file(override_path),
        )

    pin = load_tracer_pin()
    jar_path = resolved_cache / "tracer" / f"code-tracer-{pin.commit[:12]}.jar"
    if not jar_path.is_file():
        _build_tracer_jar(pin, resolved_jdk, jar_path)

    return Toolchain(
        jdk_home=resolved_jdk,
        jdk_version=jdk_version,
        tracer_jar=jar_path,
        tracer_commit=pin.commit,
        tracer_jar_sha256=sha256_file(jar_path),
    )
