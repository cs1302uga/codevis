"""Exception hierarchy for ``pycodevis``.

Every public module in ``pycodevis`` raises subclasses of ``PyCodeVisError``
so callers handle failures uniformly without catching internal subprocess,
XML, or lookup exceptions.
"""

from collections.abc import Mapping
from typing import Any


class PyCodeVisError(Exception):
    """Base exception for all ``pycodevis`` errors."""


class ProvisioningError(PyCodeVisError):
    """Raised when JDK or ``code-tracer.jar`` provisioning fails."""


class TraceError(PyCodeVisError):
    """Raised when Java tracing or breakpoint discovery fails.

    Attributes:
        stdout: Captured standard output stream from the tracer or guest.
        stderr: Captured standard error stream from the tracer or guest.
        returncode: Process exit code when a subprocess exited, or ``None``.
        batch_result: Structured envelope or batch response metadata when
            available, or ``None``.
        partial_trace: Partial modern trace dictionary returned alongside a
            failed execution (such as ``guest_exception``), or ``None``.
    """

    def __init__(
        self,
        message: str,
        *,
        stdout: str = "",
        stderr: str = "",
        returncode: int | None = None,
        batch_result: Mapping[str, Any] | None = None,
        partial_trace: Mapping[str, Any] | None = None,
    ) -> None:
        """Initialize a ``TraceError`` without embedding raw trace payloads.

        Args:
            message: Concise human-readable error summary.
            stdout: Captured standard output text.
            stderr: Captured standard error text.
            returncode: Subprocess exit code, or ``None`` if unavailable.
            batch_result: Optional structured tracer result metadata.
            partial_trace: Optional partial modern trace dictionary.
        """
        super().__init__(message)
        self.stdout: str = stdout
        self.stderr: str = stderr
        self.returncode: int | None = returncode
        self.batch_result: Mapping[str, Any] | None = batch_result
        self.partial_trace: Mapping[str, Any] | None = partial_trace


class TraceParseError(PyCodeVisError):
    """Raised when modern trace JSON is malformed or selects no steps."""


class FontMetricsError(PyCodeVisError):
    """Raised when font loading, axis validation, or shaping fails."""


class LayoutError(PyCodeVisError):
    """Raised when diagram layout fails or produces invalid geometry."""


class RoutingError(PyCodeVisError):
    """Raised when reference connector routing fails."""


class RasterError(PyCodeVisError):
    """Raised when raster rendering, encoding, or optional extras fail."""


class RegistryError(PyCodeVisError):
    """Raised when adapter registration or lookup fails."""


class ValidationError(PyCodeVisError, ValueError):
    """Raised when public API options or inputs fail validation."""
