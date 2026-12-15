"""Records input, output and guest evidence independently of program state."""

import dataclasses
import enum
from typing import Literal


@dataclasses.dataclass(frozen=True, slots=True)
class InputCursor:
    """An input observation at one step or at the end of capture.

    Attributes:
        kind: Exact consumption, an upper bound, or no reliable measurement.
        position: Nonnegative count when measured, including an observed zero.
        unit: Producer's unit, such as "byte", for a measured count.
    """

    kind: Literal["unknown", "exact", "upper_bound"] = "unknown"
    position: int | None = None
    unit: str | None = None

    def __post_init__(self) -> None:
        """Checks that a measurement has both a count and a unit.

        Raises:
            ValueError: The kind, position and unit are inconsistent.
        """
        if self.kind == "unknown":
            if self.position is not None or self.unit is not None:
                raise ValueError("An unknown cursor has no position or unit")
        elif (
            self.kind not in ("exact", "upper_bound")
            or type(self.position) is not int
            or self.position < 0
            or not isinstance(self.unit, str)
            or not self.unit.strip()
        ):
            raise ValueError("Invalid input measurement")


@dataclasses.dataclass(frozen=True, slots=True)
class OutputStream:
    """Retained output for one stream, in the order captured.

    Attributes:
        chunks: Text split at observation boundaries. Include later output
            even when no committed step can claim it.
        truncated: True when additional output was known to be cut off.
    """

    chunks: tuple[str, ...] = ()
    truncated: bool = False

    def __post_init__(self) -> None:
        """Checks the immutable text sequence and truncation flag.

        Raises:
            TypeError: The stream contains invalid data.
        """
        if (
            not isinstance(self.chunks, tuple)
            or not all(isinstance(chunk, str) for chunk in self.chunks)
            or type(self.truncated) is not bool
        ):
            raise TypeError("Expected a tuple of text chunks and a boolean")


@dataclasses.dataclass(frozen=True, slots=True)
class GuestOutcome:
    """How the guest ended, independent of the capture's stop reason.

    Attributes:
        kind: Success, nonzero exit, uncaught exception or unknown outcome.
            A nonzero code resolves an otherwise unknown outcome. An observed
            exception keeps its kind regardless of the process exit code.
        exception_type: Guest exception type, when observed.
        exit_code: Observed guest process status, including zero if known.
    """

    kind: Literal[
        "unknown", "success", "nonzero_exit", "uncaught_exception"
    ] = "unknown"
    exception_type: str | None = None
    exit_code: int | None = None

    def __post_init__(self) -> None:
        """Checks that termination evidence agrees with the outcome.

        Raises:
            ValueError: The outcome, exception or exit code is inconsistent.
        """
        if self.kind not in (
            "unknown",
            "success",
            "nonzero_exit",
            "uncaught_exception",
        ):
            raise ValueError("Unknown outcome kind")
        if self.exit_code is not None:
            if type(self.exit_code) is not int:
                raise ValueError("Expected an integer guest exit code")
            if self.kind == "success" and self.exit_code != 0:
                raise ValueError(
                    "Successful guest cannot have a nonzero exit code"
                )
            if self.kind == "unknown" and self.exit_code != 0:
                object.__setattr__(self, "kind", "nonzero_exit")
        if self.kind == "nonzero_exit" and self.exit_code in (None, 0):
            raise ValueError(
                "A nonzero exit requires a nonzero guest exit code"
            )
        if self.exception_type is not None and (
            self.kind != "uncaught_exception"
            or not isinstance(self.exception_type, str)
            or not self.exception_type.strip()
        ):
            raise ValueError("Invalid guest exception evidence")


class RenderDecision(enum.Enum):
    """Indicates whether a renderer may draw the recorded steps.

    Attributes:
        NO_STEPS: There is no committed state to draw.
        UNSUPPORTED: The renderer cannot represent this trace.
        NEEDS_PERMISSION: Drawing requires permission for an incomplete image.
        MARKED: Draw valid steps and mark each exported image as incomplete.
        RENDER: Draw normally.
    """

    NO_STEPS = "no_steps"
    UNSUPPORTED = "unsupported"
    NEEDS_PERMISSION = "needs_permission"
    MARKED = "marked"
    RENDER = "render"
