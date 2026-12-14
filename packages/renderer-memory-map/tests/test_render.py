"""Check observable diagrams through the standalone renderer and core."""

import dataclasses
import io
import pathlib
import re
import tempfile
import unittest
from typing import Literal
from xml.etree import ElementTree

import codevis_core as core
import codevis_renderer_memory_map as maps
from codevis_core import java, native
from PIL import Image


def boxes(*, shared: bool = True, missing: bool = False) -> core.Trace:
    """Builds matched inputs with the same equal but distinct heap objects.

    Args:
        shared: Whether b aliases a instead of c.
        missing: Whether next is unobserved instead of Java null.

    Returns:
        A complete single-step Java capture.
    """
    frame = core.Frame(
        "1",
        "main",
        {
            "a": core.Reference("12"),
            "b": core.Reference("12" if shared else "34"),
            "c": core.Reference("34"),
            "next": core.Unavailable() if missing else java.Null("Box"),
        },
        "Boxes.java",
        8,
    )
    heap = {
        key: core.ObjectState("Box", {"value": java.Primitive("int", 21)})
        for key in ("12", "34")
    }
    step = core.Snapshot((core.Thread("main", (frame,)),), heap)
    return core.Trace(
        "java",
        (step,),
        completeness="complete",
        guest_outcome=core.GuestOutcome("success"),
    )


def _normalize(svg: str) -> str:
    """Normalizes generated identifiers, their links and attribute order.

    Args:
        svg: Standalone diagram.

    Returns:
        Canonical XML preserving visible identifiers and geometry.
    """
    root = ElementTree.fromstring(svg)
    ids = [node for node in root.iter() if "id" in node.attrib]
    names = {node.attrib["id"]: f"id{i}" for i, node in enumerate(ids)}
    for node in root.iter():
        for key, value in node.items():
            if key == "id":
                node.set(key, names[value])
            elif value.startswith("url(#"):
                node.set(key, f"url(#{names[value[5:-1]]})")
    return ElementTree.canonicalize(ElementTree.tostring(root, "unicode"))


def _pixels(data: bytes) -> tuple[tuple[int, int], bytes]:
    """Decodes PNG content independently of ancillary chunks or compression.

    Args:
        data: Exported PNG.

    Returns:
        Image dimensions and the decoded RGBA pixels.
    """
    with Image.open(io.BytesIO(data)) as image:
        return image.size, image.convert("RGBA").tobytes()


class MemoryMapTest(unittest.TestCase):
    """Exercises real rendering with no tracer or platform font dependency."""

    def setUp(self) -> None:
        """Gives each test an empty export directory."""
        self.folder = pathlib.Path(
            self.enterContext(tempfile.TemporaryDirectory())
        )

    def _image(
        self,
        source: core.Trace | pathlib.Path,
        theme: Literal["light", "dark"] = "light",
    ) -> maps.MemoryMap:
        """Renders one eligible trace and diagnoses any rejection.

        Args:
            source: A recording or its saved path.
            theme: Palette for both exports.

        Returns:
            The successfully drawn diagram.
        """
        result = maps.render(source, theme=theme)
        self.assertEqual(result.status, "rendered", result.reason)
        if result.image is None:
            self.fail("No image on success")
        return result.image

    def test_paired_exports(self) -> None:
        """Checks both facts, repeats and disk parity for both palettes."""
        for theme in ("light", "dark"):
            outputs = []
            for shared, missing in (
                (True, False),
                (False, False),
                (True, True),
            ):
                with self.subTest(theme=theme, shared=shared, missing=missing):
                    trace = boxes(shared=shared, missing=missing)
                    path = self.folder / f"{theme}-{shared}-{missing}.json"
                    native.save(trace, path)
                    original = self._image(trace, theme)
                    svg = _normalize(original.svg)
                    pixels = _pixels(original.to_png())
                    for source in (trace, path, path):
                        repeat = self._image(source, theme)
                        self.assertTrue(_normalize(repeat.svg) == svg)
                        self.assertTrue(_pixels(repeat.to_png()) == pixels)
                    self._check_bindings(svg, shared, missing)
                    outputs.append((svg, pixels))
            for svg, pixels in outputs[1:]:
                self.assertTrue(svg != outputs[0][0])
                self.assertTrue(pixels != outputs[0][1])

    def _check_bindings(self, svg: str, shared: bool, missing: bool) -> None:
        """Checks visible values and which arrow tips coincide.

        Args:
            svg: Normalized drawing.
            shared: Whether the first two arrows should meet.
            missing: Whether next should say unavailable.
        """
        root = ElementTree.fromstring(svg)
        labels = [node.text for node in root.iterfind(".//{*}text")]
        self.assertEqual(labels.count("Box"), 2)
        self.assertEqual(labels.count("21"), 2)
        self.assertIn("unavailable" if missing else "null", labels)
        self.assertNotIn("null" if missing else "unavailable", labels)
        self.assertEqual(labels.count("#12"), 3 if shared else 2)
        self.assertEqual(labels.count("#34"), 2 if shared else 3)
        arrows = root.findall(".//{*}path[@marker-end]")
        self.assertEqual(len(arrows), 3)
        # The last vertical and horizontal coordinates locate each arrow tip.
        endpoints = {}
        for arrow in arrows:
            coords = re.findall(r"\d+", arrow.attrib["d"])
            endpoints[int(coords[1])] = tuple(coords[-2:])
        a, b, c = (endpoints[y] for y in sorted(endpoints))
        self.assertNotEqual(a, c)
        self.assertEqual(b, a if shared else c)

    def test_exports(self) -> None:
        """Checks exports, rich display, fonts and overwrite refusal."""
        image = self._image(boxes())
        svg = self.folder / "boxes.svg"
        png = self.folder / "boxes.png"
        image.save(svg)
        image.save(png)
        self.assertTrue(svg.read_text(encoding="utf-8") == image.svg)
        self.assertIn("data:font/ttf;base64,", image.svg)
        self.assertIn("SIL OPEN FONT LICENSE", image.svg)
        self.assertTrue(image._repr_svg_() == image.svg)
        self.assertEqual(_pixels(png.read_bytes()), _pixels(image.to_png()))
        with self.assertRaises(FileExistsError):
            image.save(png)
        with self.assertRaises(ValueError):
            image.save(self.folder / "boxes.txt")

    def test_nested_references(self) -> None:
        """Distinguishes cycles, uncertain handles and missing data."""
        step = core.Snapshot(
            (),
            {
                "x": core.ObjectState(
                    "Object[]",
                    (
                        core.Reference("x"),
                        core.Reference("y"),
                        core.Omitted("limit"),
                        core.UncertainReference("y"),
                    ),
                ),
                "y": core.ObjectState("Node", core.Unavailable()),
                "z": core.ObjectState("String", java.String("<&>\n\x00")),
            },
            statics={"root": core.Reference("x")},
        )
        root = ElementTree.fromstring(
            self._image(core.Trace("java", (step,))).svg
        )
        labels = [node.text for node in root.iterfind(".//{*}text")]
        for expected in (
            "[3]",
            "omitted (limit)",
            "unavailable",
            "uncertain y",
            r'"<&>\n\u0000"',
            "Static fields",
        ):
            self.assertIn(expected, labels)
        self.assertEqual(len(root.findall(".//{*}path[@marker-end]")), 3)

    def test_selection_and_limits(self) -> None:
        """Distinguishes a chosen step, invalid options and a failed drawing."""
        trace = boxes()
        empty = core.Snapshot((), {})
        trace = dataclasses.replace(trace, steps=(trace.snapshot(1), empty))
        second = maps.render(trace, step=2)
        self.assertIsNotNone(second.image)
        assert second.image
        self.assertIn("Step 2", second.image.svg)
        self.assertNotIn("Boxes.java", second.image.svg)
        with self.assertRaises(IndexError):
            maps.render(trace, step=0)
        with self.assertRaises(ValueError):
            maps.render(trace, theme="blue")  # ty: ignore[invalid-argument-type]
        large = core.Snapshot((), {}, statics={"x" * 5000: core.Unavailable()})
        result = maps.render(core.Trace("java", (large,)))
        self.assertEqual(result.status, "failed")
        self.assertIsNone(result.image)
        self.assertTrue(result.reason)

    def test_eligibility(self) -> None:
        """Defers drawing to core safeguards, including legacy uncertainty."""
        trace = boxes()
        for case, decision in (
            (core.Trace("java", ()), core.RenderDecision.NO_STEPS),
            (
                core.Trace("python", (core.Snapshot((), {}),)),
                core.RenderDecision.UNSUPPORTED,
            ),
            (
                dataclasses.replace(trace, completeness="incomplete"),
                core.RenderDecision.NEEDS_PERMISSION,
            ),
        ):
            result = maps.render(case)
            self.assertEqual(result.status, "skipped")
            self.assertEqual(result.decision, decision)
            self.assertTrue(result.reason)
            self.assertIsNone(result.image)
        legacy = maps.render(dataclasses.replace(trace, completeness="unknown"))
        self.assertEqual(legacy.status, "rendered")
        self.assertTrue(legacy.limitations)
