"""Paint measured memory-map shapes with one palette for both export formats."""

from typing import NamedTuple
from xml.etree import ElementTree as ET


class Arrow(NamedTuple):
    """A connection from a value dot to an object edge.

    Attributes:
        source_x: Source x.
        source_y: Source y.
        bends: Intermediate orthogonal segments.
        end_x: Arrowhead x.
        end_y: Arrowhead y.
        side: Target side, left, right or top.
    """

    source_x: int
    source_y: int
    bends: str
    end_x: int
    end_y: int
    side: str

    @property
    def path(self) -> str:
        """Absolute path through the bends to the arrowhead."""
        end = f"V{self.end_y}" if self.side == "top" else f"H{self.end_x}"
        return f"M{self.source_x} {self.source_y} {self.bends} {end}"


class Canvas:
    """An SVG surface with the book's light or dark colors.

    Attributes:
        root: The standalone SVG element.
        paper: Diagram background.
        ink: Primary text.
        muted: Secondary text.
        wait_edge: Softer outline of a suspended caller.
        edge: Box outlines and region divider.
        frame: Method background.
        card: Object background.
        cell: Value box fill.
        blue: Reference dots and arrows.
        band: Region heading background.
        heading: Region heading text.
        warning: Incomplete-run text.
    """

    def __init__(
        self,
        width: int,
        height: int,
        is_dark: bool,
        title: str,
        description: str,
    ) -> None:
        """Creates an image with a native accessible name and description.

        Args:
            width: Intrinsic pixel width.
            height: Intrinsic pixel height.
            is_dark: Whether to use the dark palette.
            title: Concise snapshot name including any warning.
            description: State grouped by region in reading order.
        """
        self.root = ET.Element(
            "svg",
            xmlns="http://www.w3.org/2000/svg",
            role="img",
            width=str(width),
            height=str(height),
            viewBox=f"0 0 {width} {height}",
        )
        ET.SubElement(self.root, "title").text = title
        ET.SubElement(self.root, "desc").text = description
        self.wait_edge = "#768497" if is_dark else "#8793a4"
        if is_dark:
            self.paper, self.ink, self.muted = "#131416", "#dfe4eb", "#c9cdd3"
            self.edge, self.frame, self.card = "#94a3b8", "#1c2736", "#252b34"
            self.cell, self.blue = "#233754", "#71b5ff"
            self.band, self.heading, self.warning = (
                "#202e42",
                "#bfd9ff",
                "#ffd482",
            )
        else:
            self.paper, self.ink, self.muted = "#ffffff", "#1e1e1e", "#454950"
            self.edge, self.frame, self.card = "#657487", "#eff3fa", "#e9edf3"
            self.cell, self.blue = "#e6efff", "#2757dd"
            self.band, self.heading, self.warning = (
                "#eaf1fb",
                "#253f66",
                "#863e06",
            )
        self.rect(0, 0, width, height, self.paper)

    def rect(
        self,
        left_px: int,
        top_px: int,
        width_px: int,
        height_px: int,
        fill: str,
        stroke: str = "none",
        radius: int = 0,
    ) -> None:
        """Paints a card, heading strip or value box.

        Args:
            left_px: Left edge.
            top_px: Top edge.
            width_px: Width.
            height_px: Height.
            fill: Background color.
            stroke: Optional outline color.
            radius: Corner radius.
        """
        ET.SubElement(
            self.root,
            "rect",
            x=str(left_px),
            y=str(top_px),
            width=str(width_px),
            height=str(height_px),
            rx=str(radius),
            fill=fill,
            stroke=stroke,
        )

    def text(
        self,
        anchor_x: int,
        baseline_y: int,
        label: str,
        size: int = 14,
        *,
        color: str = "",
        is_bold: bool = False,
        is_centered: bool = False,
        is_end_aligned: bool = False,
    ) -> None:
        """Writes one measured line of text.

        Args:
            anchor_x: Left edge or center.
            baseline_y: Baseline.
            label: Single-line text.
            size: Font size in pixels.
            color: Optional text color.
            is_bold: Increase weight for identifiers and headings.
            is_centered: Center the label at x.
            is_end_aligned: Right-align the text.
        """
        ink = color or self.ink
        ET.SubElement(
            self.root,
            "text",
            x=str(anchor_x),
            y=str(baseline_y),
            fill=ink,
            stroke=ink,
            **{
                "font-family": "Recursive",
                "font-size": str(size),
                "font-weight": "300",
                "stroke-width": "0.65" if is_bold else "0.3",
                "text-anchor": "middle"
                if is_centered
                else "end"
                if is_end_aligned
                else "start",
                "xml:space": "preserve",
            },
        ).text = label

    def path(
        self,
        path_data: str,
        color: str,
        width: float = 1,
        *,
        is_solid: bool = False,
    ) -> None:
        """Draws one path without references to document-global identifiers.

        Args:
            path_data: SVG path data.
            color: Line or fill color.
            width: Line width in pixels.
            is_solid: Fill an arrow tip instead of stroking the path.
        """
        ET.SubElement(
            self.root,
            "path",
            d=path_data,
            stroke="none" if is_solid else color,
            fill=color if is_solid else "none",
            **{"stroke-width": str(width), "stroke-linejoin": "round"},
        )

    def divider(
        self,
        axis: int,
        start: int,
        end: int,
        gaps: set[int],
        *,
        is_vertical: bool,
    ) -> None:
        """Draws only whole dashes outside the reserved arrow corridors.

        Args:
            axis: Fixed x or y coordinate.
            start: First dash position.
            end: End of the region.
            gaps: Coordinates of reserved crossings.
            is_vertical: Whether the objects appear to the right.
        """
        pad = 6 if is_vertical else 10
        parts = []
        for dash_start in range(start, end - 4, 10):
            if any(
                dash_start < q + pad and dash_start + 5 > q - pad for q in gaps
            ):
                continue
            parts.append(
                f"M{axis} {dash_start}v5"
                if is_vertical
                else f"M{dash_start} {axis}h5"
            )
        if parts:
            self.path(" ".join(parts), self.edge, 1.5)

    def arrows(self, paths: dict[str, list[Arrow]], *, is_wide: bool) -> None:
        """Draws bridges between unrelated routes and one dot per source.

        Args:
            paths: Orthogonal arrows grouped by destination.
            is_wide: Leave extra clearance where collection routes cross.
        """
        tips = {"left": "l-8 -4v8Z", "right": "l8 -4v8Z", "top": "l-4 -8h8Z"}
        for group in paths.values():
            for arrow in group:
                self.path(arrow.path, self.paper, 7 if is_wide else 5)
            for arrow in group:
                self.path(arrow.path, self.blue, 1.8)
            for tip_x, tip_y, side in dict.fromkeys(
                (a.end_x, a.end_y, a.side) for a in group
            ):
                self.path(
                    f"M{tip_x} {tip_y} {tips[side]}",
                    self.blue,
                    is_solid=True,
                )
        for group in paths.values():
            for arrow in group:
                ET.SubElement(
                    self.root,
                    "circle",
                    cx=str(arrow.source_x),
                    cy=str(arrow.source_y),
                    r="3.4",
                    fill=self.blue,
                )
