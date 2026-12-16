"""Draw one Java snapshot with render, then export its image as SVG or PNG."""

import base64
import dataclasses
import pathlib
from typing import Literal
from xml.sax import saxutils

import codevis_core as core
import resvg_py

from codevis_renderer_memory_map import _desktop, _diagram


@dataclasses.dataclass(frozen=True, slots=True)
class MemoryMap:
    """One self-contained diagram with explicit exports and notebook display.

    Attributes:
        svg: Standalone SVG text with the Recursive font embedded.
    """

    _drawing: str

    @property
    def svg(self) -> str:
        """Standalone SVG with the packaged font embedded for offline use."""
        font_base64 = base64.b64encode(_diagram.FONT.read_bytes()).decode(
            "ascii"
        )
        notice = _diagram.FONT.with_name("LICENSE-OFL.txt")
        style = (
            f"<metadata>{saxutils.escape(notice.read_text(encoding='utf-8'))}</metadata>"
            "<style>@font-face{font-family:Recursive;"
            f"src:url(data:font/ttf;base64,{font_base64})}}</style>"
        )
        return self._drawing.replace("</svg>", style + "</svg>")

    def _repr_svg_(self) -> str:
        """Supplies the SVG to notebook front ends.

        Returns:
            The same SVG as the standalone export.
        """
        return self.svg

    def to_png(self) -> bytes:
        """Rasterizes the diagram using only the packaged font.

        Returns:
            PNG data at the SVG's intrinsic dimensions.

        Raises:
            ValueError: Rasterization failed.
        """
        return resvg_py.svg_to_bytes(
            svg_string=self._drawing,
            skip_system_fonts=True,
            font_files=[str(_diagram.FONT)],
        )

    def save(self, path: str | pathlib.Path) -> None:
        """Writes a new SVG or PNG without replacing an existing file.

        Args:
            path: Destination with a .svg or .png extension.

        Raises:
            ValueError: The extension is unknown or rasterization failed.
            OSError: The destination exists or an I/O operation failed.
        """
        target = pathlib.Path(path)
        match target.suffix.lower():
            case ".svg":
                image_bytes = self.svg.encode()
            case ".png":
                image_bytes = self.to_png()
            case _:
                raise ValueError("Choose a .svg or .png destination")
        with target.open("xb") as stream:
            stream.write(image_bytes)


@dataclasses.dataclass(frozen=True, slots=True)
class RenderResult:
    """Outcome of drawing a single step, before any file export.

    Attributes:
        status: Whether drawing succeeded, was skipped or failed.
        decision: Core's eligibility decision, including a required mark.
        image: The in-memory diagram on success.
        reason: Explanation of a skip or failure.
        limitations: Uncertainty in the input that remains after rendering.
    """

    status: Literal["rendered", "skipped", "failed"]
    decision: core.RenderDecision
    image: MemoryMap | None = None
    reason: str | None = None
    limitations: tuple[str, ...] = ()


def supports(language: str) -> bool:
    """Checks language support without loading a trace.

    Args:
        language: Trace language identifier.

    Returns:
        Whether this renderer can draw the language.
    """
    return language == "java"


def validate_options(
    step: int,
    theme: str,
    layout: str,
    width: int | None,
    allow_incomplete: bool,
) -> None:
    """Checks display settings that are known before a trace exists.

    Args:
        step: One-based snapshot number.
        theme: Light or dark palette.
        layout: Desktop or compact arrangement.
        width: Available CSS pixels, if specified.
        allow_incomplete: Permission to mark incomplete images.

    Raises:
        ValueError: Unsupported palette, layout or nonpositive width.
        IndexError: The requested step is not a positive integer.
        TypeError: The width or permission has the wrong type.
    """
    if type(step) is not int or step < 1:
        raise IndexError("Step must be a positive integer")
    if type(allow_incomplete) is not bool:
        raise TypeError("Expected a boolean allow_incomplete")
    if theme not in ("light", "dark"):
        raise ValueError("Expected a light or dark theme")
    if layout not in ("desktop", "compact"):
        raise ValueError("Expected a desktop or compact layout")
    if width is not None:
        if isinstance(width, bool) or not isinstance(width, int):
            raise TypeError("Expected a whole number of CSS pixels")
        if width <= 0:
            raise ValueError("Expected a positive width")


def render(
    trace: core.Trace | str | pathlib.Path,
    *,
    step: int = 1,
    theme: Literal["light", "dark"] = "light",
    layout: Literal["desktop", "compact"] = "desktop",
    width: int | None = None,
    allow_incomplete: bool = False,
) -> RenderResult:
    """Draws a Java snapshot without starting a tracer or running guest code.

    Args:
        trace: An immutable trace or path to a file readable by core.
        step: One-based snapshot number, defaulting to the first.
        theme: Light or dark palette.
        layout: Desktop places objects on the right. Compact puts them
            below the frames for narrow embeds.
        width: Available desktop width in whole CSS pixels. None uses
            1,216. Larger requests use the same ceiling. An indivisible
            label or route can overflow. Compact ignores valid widths.
        allow_incomplete: Permit marked images of incomplete runs.

    Returns:
        A diagram, an eligibility skip or a drawing failure. A trace with
        no steps always skips. The input remains available to the caller.

    Raises:
        ValueError: Invalid file, theme, layout or nonpositive width.
        OSError: The input file cannot be read.
        TypeError: Invalid permission flag or noninteger width.
        IndexError: The step is outside a nonempty trace.
    """
    validate_options(step, theme, layout, width, allow_incomplete)
    if not isinstance(trace, core.Trace):
        trace = core.load(trace)
    snapshot = trace.snapshot(step) if trace.steps else None
    decision = trace.render_decision(
        supported=supports(trace.language), allow_incomplete=allow_incomplete
    )
    skips = {
        core.RenderDecision.NO_STEPS: "No recorded steps",
        core.RenderDecision.UNSUPPORTED: "Only Java snapshots are supported",
        core.RenderDecision.NEEDS_PERMISSION: "Incomplete run needs permission",
    }
    if snapshot is None or decision in skips:
        return RenderResult("skipped", decision, reason=skips[decision])

    warning = ""
    if decision == core.RenderDecision.MARKED:
        outcome = trace.guest_outcome
        reasons = []
        if trace.stop_reason:
            reasons.append(trace.stop_reason.replace("_", " "))
        if outcome.kind == "uncaught_exception":
            reasons.append(outcome.exception_type or "uncaught exception")
        elif outcome.kind == "nonzero_exit":
            reasons.append("nonzero guest exit")
        warning = "Incomplete run"
        if reasons:
            warning += " / " + ", ".join(reasons)
    try:
        drawing = (
            _desktop.draw(trace, step, theme, warning, width)
            if layout == "desktop"
            else _diagram.draw_compact(
                snapshot,
                step,
                theme,
                warning,
                trace,
            )
        )
    except (OSError, _diagram.LayoutError) as error:
        return RenderResult("failed", decision, reason=str(error))
    limits = ()
    if trace.completeness == "unknown":
        limits = ("Capture completeness unknown",)
    return RenderResult(
        "rendered", decision, MemoryMap(drawing), limitations=limits
    )
