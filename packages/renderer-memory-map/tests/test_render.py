"""Check observable diagrams through the standalone renderer and core."""

import base64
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
import resvg_py
from codevis_core import java, native
from PIL import Image, ImageChops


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


def two_steps() -> core.Trace:
    """Moves b from box 12 to box 34 between two recorded steps.

    Returns:
        A successful recording for comparison with interrupted copies.
    """
    first = boxes()
    second = boxes(shared=False).snapshot(1)
    return dataclasses.replace(first, steps=(*first.steps, second))


def nested_arrays() -> core.Trace:
    """Creates two row groups with a missing row and a shared target.

    Returns:
        A synthetic complete recording with distinct row identities.
    """
    ref = core.Reference
    values = {"counts": ref("10"), "groups": ref("20")}
    frame = core.Frame(
        "a",
        "main",
        values,
        line=8,
        declarations={
            "counts": java.Declaration("int[][]"),
            "groups": java.Declaration("Widget[][]"),
        },
    )
    heap = {
        "10": core.ObjectState(
            "int[][]", (ref("11"), java.Null("int[]"), ref("12"))
        ),
        "11": core.ObjectState("int[]", (java.Primitive("int", 7),)),
        "12": core.ObjectState("int[]", ()),
        "20": core.ObjectState("Widget[][]", (ref("21"), ref("22"))),
        "21": core.ObjectState("Widget[]", (ref("30"),)),
        "22": core.ObjectState("Widget[]", (java.Null("Widget"), ref("30"))),
        "30": core.ObjectState("Widget", {"count": java.Primitive("int", 42)}),
    }
    return core.Trace(
        "java",
        (core.Snapshot((core.Thread("t", (frame,)),), heap),),
        completeness="complete",
    )


def shopping_list() -> core.Trace:
    """Creates a linked list with three named items.

    Returns:
        A synthetic single-frame recording with a null tail.
    """
    heap = {}
    for node, item, name, following in (
        ("2", "1", "Cheese", "3"),
        ("3", "4", "Bread", "5"),
        ("5", "6", "Milk", None),
    ):
        link = core.Reference(following) if following else java.Null("Node")
        heap[item] = core.ObjectState("String", java.String(name))
        heap[node] = core.ObjectState(
            "Node",
            {"item": core.Reference(item), "next": link},
            declarations={
                "item": java.Declaration("String"),
                "next": java.Declaration("Node"),
            },
        )
    frame = core.Frame(
        "0",
        "main",
        {"head": core.Reference("2")},
        line=7,
        declarations={"head": java.Declaration("Node")},
    )
    return core.Trace(
        "java", (core.Snapshot((core.Thread("main", (frame,)),), heap),)
    )


def aliases() -> core.Trace:
    """Creates a second reference before changing the shared name.

    Returns:
        Three steps with a fixed person and two distinct strings.
    """
    steps = []
    for line, key, name in (
        (6, "1", "Joe"),
        (7, "1", "Joe"),
        (8, "3", "Chris"),
    ):
        bindings = {"joe": core.Reference("2")}
        if line > 6:
            bindings["chris"] = bindings["joe"]
        frame = core.Frame(
            "0",
            "main",
            bindings,
            line=line,
            declarations={n: java.Declaration("Person") for n in bindings},
        )
        heap = {
            key: core.ObjectState("String", java.String(name)),
            "2": core.ObjectState(
                "Person",
                {"name": core.Reference(key), "age": java.Primitive("int", 37)},
                declarations={
                    "name": java.Declaration("String"),
                    "age": java.Declaration("int"),
                },
            ),
        }
        steps.append(core.Snapshot((core.Thread("main", (frame,)),), heap))
    return core.Trace("java", tuple(steps))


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
        *,
        step: int = 1,
        layout: Literal["desktop", "compact"] = "desktop",
        width: int | None = None,
        allow_incomplete: bool = False,
    ) -> maps.MemoryMap:
        """Renders one eligible trace and diagnoses any rejection.

        Args:
            source: A recording or its saved path.
            theme: Palette for both exports.
            step: One-based frame number.
            layout: Requested arrangement of the two regions.
            width: Available desktop width in CSS pixels.
            allow_incomplete: Whether to permit marked frames.

        Returns:
            The successfully drawn diagram.
        """
        result = maps.render(
            source,
            theme=theme,
            step=step,
            layout=layout,
            width=width,
            allow_incomplete=allow_incomplete,
        )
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
        """Checks visible values and which objects the arrows reach.

        Args:
            svg: Normalized drawing.
            shared: Whether the first two arrows should meet.
            missing: Whether next should say unavailable.
        """
        root = ElementTree.fromstring(svg)
        labels = [node.text for node in root.iterfind(".//{*}text")]
        self.assertEqual(labels.count("Box@12"), 1)
        self.assertEqual(labels.count("Box@34"), 1)
        self.assertEqual(labels.count("21"), 2)
        self.assertIn("unavailable" if missing else "null", labels)
        self.assertNotIn("null" if missing else "unavailable", labels)
        self.assertEqual(labels.count("@12"), 2 if shared else 1)
        self.assertEqual(labels.count("@34"), 1 if shared else 2)
        arrows = root.findall(".//{*}path[@stroke-width='1.8']")
        self.assertEqual(len(arrows), 3)
        # Resolve each tip against the visible card below its caption.
        targets = {}
        for node in root.iterfind(".//{*}text"):
            if node.text in ("Box@12", "Box@34"):
                x, y = int(node.attrib["x"]), int(node.attrib["y"])
                for rect in root.iterfind(".//{*}rect"):
                    left, top = int(rect.attrib["x"]), int(rect.attrib["y"])
                    if (
                        left < x < left + int(rect.attrib["width"])
                        and top == y + 7
                        and rect.get("rx") == "4"
                        and left > 0
                    ):
                        targets[node.text] = (
                            left,
                            top,
                            top + int(rect.attrib["height"]),
                        )
        endpoints = {}
        for arrow in arrows:
            coords = [int(n) for n in re.findall(r"\d+", arrow.attrib["d"])]
            for label, (left, top, bottom) in targets.items():
                if coords[-1] == left and top < coords[-2] < bottom:
                    endpoints[coords[1]] = label
        self.assertEqual(
            [endpoints[y] for y in sorted(endpoints)],
            ["Box@12", "Box@12" if shared else "Box@34", "Box@34"],
        )

    def test_lambda_references(self) -> None:
        """Draws reconstructed code without turning mentions into edges."""
        method = java.Lambda(
            'boolean test() {\n    return x < 2 && word.equals("A");\n}'
        )
        frame = core.Frame("0", "main", {"f": core.Reference("7")})
        for captured in (False, True):
            obj = core.ObjectState(
                "Readerλ",
                {"word": core.Reference("6")}
                if captured
                else core.Unavailable(),
                lambda_method=method,
            )
            heap = {"7": obj, "6": core.ObjectState("String", java.String("A"))}
            state = core.Snapshot((core.Thread("main", (frame,)),), heap)
            trace = dataclasses.replace(boxes(), steps=(state,))
            for layout in ("desktop", "compact"):
                for theme in ("light", "dark"):
                    drawing = self._image(trace, theme, layout=layout)
                    root = ElementTree.fromstring(drawing.svg)
                    labels = [node.text for node in root.iterfind(".//{*}text")]
                    for line in method.sam.splitlines():
                        self.assertIn(line, labels)
                    self.assertIn("Readerλ@7", labels)
                    desc = root.findtext("{*}desc") or ""
                    self.assertIn("Reconstructed method", desc)
                    self.assertEqual("refers to object 6" in desc, captured)
                    arrows = root.findall(".//{*}path[@stroke-width='1.8']")
                    self.assertEqual(len(arrows), 1 + int(captured))
                    self.assertTrue(drawing.to_png())

    def test_book_layouts(self) -> None:
        """Keeps alias lanes stable and the book examples legible at 288 px."""
        for layout in ("desktop", "compact"):
            for theme in ("light", "dark"):
                dividers = []
                for step in (1, 2, 3):
                    drawing = self._image(
                        aliases(), theme, layout=layout, step=step
                    )
                    root = ElementTree.fromstring(drawing.svg)
                    desc = root.findtext("{*}desc") or ""
                    self.assertEqual(
                        desc.count("refers to object 2"), min(step, 2)
                    )
                    self.assertIn("Person@2", desc)
                    self.assertIn(
                        'String@1 (length 3). "Joe"'
                        if step < 3
                        else 'String@3 (length 5). "Chris"',
                        desc,
                    )
                    self.assertEqual(
                        len(root.findall("{*}circle")), min(step, 2) + 1
                    )
                    dividers.append(
                        [
                            n.attrib["d"]
                            for n in root.findall("{*}path")
                            if "v5" in n.attrib["d"] or "h5" in n.attrib["d"]
                        ]
                    )
                    if layout == "compact":
                        self.assertLessEqual(int(root.attrib["width"]), 288)
                self.assertTrue(dividers[0])
                self.assertEqual(dividers[0], dividers[1])
                self.assertEqual(dividers[1], dividers[2])
                diagram = self._image(shopping_list(), theme, layout=layout)
                root = ElementTree.fromstring(diagram.svg)
                labels = {n.text: n.attrib for n in root.findall("{*}text")}
                self.assertEqual(len(root.findall("{*}circle")), 6)
                self.assertIn("null", labels)
                for node, item in (("2", "1"), ("3", "4"), ("5", "6")):
                    self.assertLess(
                        int(labels[f"Node@{node}"]["x"]),
                        int(labels[f"String@{item}"]["x"]),
                    )
                if layout == "compact":
                    self.assertLessEqual(int(root.attrib["width"]), 288)
                    self.assertGreater(
                        int(labels["Node@2"]["y"])
                        - int(labels["Heap memory"]["y"]),
                        30,
                    )
                self.assertTrue(
                    diagram.to_png()
                    == self._image(
                        shopping_list(), theme, layout=layout
                    ).to_png()
                )

    def test_class_state_and_arrays(self) -> None:
        """Separates statics, active calls, array rows and orphan arguments."""
        ref = core.Reference
        heap = {
            "0": core.ObjectState("String[]", ()),
            "1": core.ObjectState("int[][]", (ref("2"), ref("3"))),
            "2": core.ObjectState(
                "int[]", (java.Primitive("int", 1), java.Primitive("int", 2))
            ),
            "3": core.ObjectState("int[]", ()),
            "4": core.ObjectState("String", java.String("a😀")),
            "5": core.ObjectState("String[]", ()),
        }
        caller = core.Frame("0", "main", {"grid": ref("1")}, line=4)
        callee = core.Frame("2", "visit", {"names": ref("5")}, line=8)
        step = core.Snapshot(
            (core.Thread("t", (caller, callee)),),
            heap,
            statics={"message": ref("4")},
        )
        initial = core.Snapshot(
            (core.Thread("t", (core.Frame("0", "main", {}),)),),
            {"0": heap["0"]},
        )
        trace = core.Trace("java", (initial, step))
        root = ElementTree.fromstring(self._image(trace, step=2).svg)
        standalone = self._image(core.Trace("java", (step,)))
        self.assertIn("String[]@0", standalone.svg)
        visible = dataclasses.replace(step, statics={"args": ref("0")})
        self.assertIn(
            "String[]@0",
            self._image(core.Trace("java", (initial, visible)), step=2).svg,
        )
        desc = root.findtext("{*}desc") or ""
        self.assertIn("Static fields heap memory", desc)
        self.assertIn("String@4 (length 3)", desc)
        self.assertIn("String[]@5 (length 0)", desc)
        self.assertNotIn("String[]@0", desc)
        self.assertIn("0", step.objects)
        self.assertLess(
            desc.index("visit:8 executing"), desc.index("main:4 waiting")
        )
        coords = {n.text: int(n.attrib["y"]) for n in root.findall("{*}text")}
        self.assertGreater(coords["Static fields"], coords["Heap memory"])
        indexes = [
            int(n.attrib["y"])
            for n in root.findall("{*}text")
            if n.text in ("0", "1") and n.get("font-size") == "12"
        ]
        self.assertLess(indexes[0], indexes[1])
        self.assertEqual(indexes[2], indexes[3])
        # Neither outer array entry may cut through the first row.
        for path in root.findall("{*}path[@stroke-width='1.8']"):
            self.assertNotRegex(
                path.attrib["d"], rf"V{coords['int[]@3'] - 20}$"
            )

    def test_shared_tips(self) -> None:
        """Keeps one dot per alias and one tip per shared string or array."""
        for obj in (
            core.ObjectState("String", java.String("Tea")),
            core.ObjectState("int[]", (java.Primitive("int", 42),)),
        ):
            frame = core.Frame(
                "a",
                "main",
                {
                    "a": core.Reference("1"),
                    "b": core.Reference("1"),
                    "c": core.Reference("1"),
                    "d": core.Reference("2"),
                },
            )
            trace = core.Trace(
                "java",
                (
                    core.Snapshot(
                        (core.Thread("t", (frame,)),), {"1": obj, "2": obj}
                    ),
                ),
            )
            for layout in ("desktop", "compact"):
                root = ElementTree.fromstring(
                    self._image(trace, layout=layout).svg
                )
                self.assertEqual(len(root.findall("{*}circle")), 4)
                self.assertEqual(
                    len(root.findall("{*}path[@stroke='none']")), 2
                )

    def test_caller_anchor(self) -> None:
        """Keeps the caller and heap fixed across nested calls and return."""
        ref = core.Reference("5")
        main = core.Frame("1", "main", {"items": ref})
        edit = core.Frame("2", "update", {"items": ref})
        inner = core.Frame("3", "set", {"this": core.Reference("7")})
        cleared = dataclasses.replace(
            edit, locals={"items": java.Null("Box[]")}
        )
        steps = []
        for calls in ((), (edit,), (edit, inner), (cleared,), ()):
            heap = {
                "5": core.ObjectState("Box[]", (core.Reference("7"),)),
                "7": core.ObjectState(
                    "Box", {"v": java.Primitive("int", len(steps))}
                ),
            }
            steps.append(
                core.Snapshot((core.Thread("t", (main, *calls)),), heap)
            )
        trace = core.Trace("java", tuple(steps))
        for layout in ("desktop", "compact"):
            positions = []
            for step in range(1, 6):
                root = ElementTree.fromstring(
                    self._image(trace, step=step, layout=layout).svg
                )
                labels = {
                    n.text: (n.get("x"), n.get("y"))
                    for n in root.findall("{*}text")
                }
                positions.append(
                    [labels[k] for k in ("main", "Box[]@5", "Box@7")]
                )
                if step == 2:
                    self.assertEqual(len(root.findall("{*}circle")), 3)
                    self.assertEqual(
                        len(root.findall("{*}path[@stroke='none']")), 2
                    )
                if step == 4:
                    self.assertIn("null", labels)
                    self.assertEqual(len(root.findall("{*}circle")), 2)
            self.assertEqual(positions, [positions[0]] * 5)

    def test_array_groups(self) -> None:
        """Shows sibling rows before the shared object and centers indices."""
        for layout in ("desktop", "compact"):
            root = ElementTree.fromstring(
                self._image(nested_arrays(), layout=layout, width=640).svg
            )
            labels = {
                n.text: int(n.attrib["y"]) for n in root.findall("{*}text")
            }
            self.assertIn("(length 0)", labels)
            self.assertIn("null", labels)
            self.assertNotIn("[0]", labels)
            self.assertLess(labels["Widget[]@21"], labels["Widget[]@22"])
            self.assertLess(labels["Widget[]@22"], labels["Widget@30"])
            self.assertEqual(len(root.findall("{*}circle")), 8)
            self.assertEqual(len(root.findall("{*}path[@stroke='none']")), 7)
            if layout == "desktop":
                self.assertLess(labels["groups"], labels["Widget[][]@20"])
                xs = {n.text: n.get("x") for n in root.findall("{*}text")}
                self.assertGreater(
                    int(xs["Widget[][]@20"] or 0), int(xs["main:8"] or 0)
                )
            for index in root.findall("{*}text[@text-anchor='middle']"):
                if index.text not in ("0", "1"):
                    continue
                x, y = int(index.attrib["x"]), int(index.attrib["y"])
                cells = [
                    r
                    for r in root.findall("{*}rect[@rx='3']")
                    if int(r.attrib["y"])
                    == y + (6 if layout == "desktop" else 5)
                    and int(r.attrib["x"])
                    < x
                    < int(r.attrib["x"]) + int(r.attrib["width"])
                ]
                self.assertEqual(len(cells), 1)
                cell = cells[0]
                self.assertAlmostEqual(
                    x,
                    int(cell.attrib["x"]) + int(cell.attrib["width"]) / 2,
                    delta=0.5,
                )

    def test_desktop_array_outlines(self) -> None:
        """Fits short rows to cells while reserving their longer captions."""
        root = ElementTree.fromstring(self._image(nested_arrays()).svg)
        outlines = {
            root[i - 2].text: (
                int(box.attrib["width"]),
                int(box.attrib["height"]),
            )
            for i, box in enumerate(root)
            if box.get("rx") == "4"
            and (root[i - 1].text or "").startswith("(length")
        }
        self.assertEqual(outlines["int[][]@10"], (95, 104))
        self.assertEqual(outlines["int[]@11"], (46, 56))
        self.assertEqual(outlines["int[]@12"][1], 18)
        self.assertEqual(outlines["Widget[]@21"], (72, 56))
        self.assertEqual(outlines["Widget[]@22"], (136, 56))

    def test_desktop_array_routes(self) -> None:
        """Turns toward the next object only when no lower band intervenes."""
        for count in (2, 12):
            refs = tuple(core.Reference(str(1000 + i)) for i in range(count))
            heap = {ref.object_id: core.ObjectState("Item", {}) for ref in refs}
            heap["a"] = core.ObjectState("Item[]", refs)
            frame = core.Frame("f", "main", {"items": core.Reference("a")})
            trace = core.Trace(
                "java",
                (core.Snapshot((core.Thread("t", (frame,)),), heap),),
                completeness="complete",
            )
            root = ElementTree.fromstring(self._image(trace, width=432).svg)
            routes = [
                e.attrib["d"]
                for e in root.findall("{*}path")
                if e.get("stroke-width") == "1.8"
                and re.match(r"M[0-9]+ [0-9]+ V", e.attrib["d"])
            ]
            self.assertEqual(len(routes), count)
            self.assertEqual(routes[0].count("H"), 2 if count == 2 else 3)
            self.assertEqual(routes[1].count("H"), 3)
            cells = [
                box
                for box in root.findall("{*}rect[@height='24'][@rx='3']")
                if box.get("stroke") != "none"
            ]
            self.assertEqual(len(cells), count)
            self.assertGreater(int(cells[0].attrib["width"]), 56)
            self.assertEqual(len({e.get("y") for e in cells}) > 1, count > 2)

    def test_desktop_array_back_edges(self) -> None:
        """Leaves room for every turn below a final self-referencing array."""
        ref = core.Reference("a")
        frame = core.Frame("f", "main", {"items": ref})
        heap = {"a": core.ObjectState("Object[]", (ref, ref, ref))}
        trace = core.Trace(
            "java",
            (core.Snapshot((core.Thread("t", (frame,)),), heap),),
            completeness="complete",
        )
        root = ElementTree.fromstring(self._image(trace).svg)
        turns = [
            int(y)
            for path in root.findall("{*}path[@stroke-width='1.8']")
            for y in re.findall(r"V([0-9]+)", path.attrib["d"])
        ]
        self.assertLess(max(turns), int(root.attrib["height"]))

    def test_bounds_evidence(self) -> None:
        """Uses a matching uncaught diagnostic and keeps output separate."""
        error = "java.lang.ArrayIndexOutOfBoundsException"
        detail = (
            f'Exception in thread "main" {error}: '
            "Index 4 out of bounds for length 4\n"
            "\tat Boxes.main(Boxes.java:8)\n"
        )
        for message, truncated, matched in (
            (detail, False, True),
            (detail, True, False),
            (detail.replace(":8", ":9"), False, False),
            ("", False, False),
        ):
            trace = dataclasses.replace(
                boxes(),
                stderr=core.OutputStream((message,), truncated),
                guest_outcome=core.GuestOutcome("uncaught_exception", error),
            )
            root = ElementTree.fromstring(
                self._image(trace, layout="compact", allow_incomplete=True).svg
            )
            labels = [n.text for n in root.findall("{*}text")]
            self.assertEqual("Program stopped at line 8" in labels, matched)
            self.assertEqual("Valid indices are 0-3." in labels, matched)
            self.assertNotIn(
                "Exception in thread", " ".join(t or "" for t in labels)
            )
            self.assertIn(error, root.findtext("{*}title") or "")
            if matched:
                self.assertIn(error, root.findtext("{*}desc") or "")

    def test_exit_warning(self) -> None:
        """Explains a failed guest exit on retry in either layout."""
        trace = dataclasses.replace(
            aliases(),
            completeness="complete",
            guest_outcome=core.GuestOutcome(exit_code=7),
        )
        saved = core.loads(native.dumps(trace))
        self.assertEqual(maps.render(saved).status, "skipped")
        for layout in ("desktop", "compact"):
            result = maps.render(saved, layout=layout, allow_incomplete=True)
            assert result.image
            root = ElementTree.fromstring(result.image.svg)
            self._warning(root)
            self.assertIn("nonzero guest exit", root.findtext("{*}title") or "")

    def test_compact_warning(self) -> None:
        """Preserves long exception names without scaling down the map."""
        error = "java.lang.ArrayIndexOutOfBoundsException"
        trace = dataclasses.replace(
            aliases(),
            guest_outcome=core.GuestOutcome("uncaught_exception", error),
        )
        for theme in ("light", "dark"):
            image = self._image(
                trace, theme, layout="compact", allow_incomplete=True
            )
            root = ElementTree.fromstring(image.svg)
            self._warning(root)
            self.assertIn(
                error, "".join(n.text or "" for n in root.findall("{*}text"))
            )
            self.assertLessEqual(_pixels(image.to_png())[0][0], 288)
        with self.assertRaises(ValueError):
            maps.render(trace, layout="tiny")  # ty: ignore[invalid-argument-type]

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
            "3",
            "omitted (limit)",
            "unavailable",
            "uncertain y",
            r'"<&>\n\u0000"',
            "Static fields",
        ):
            self.assertIn(expected, labels)
        self.assertEqual(
            len(root.findall(".//{*}path[@stroke-width='1.8']")), 3
        )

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

    def _warning(self, root: ElementTree.Element) -> ElementTree.Element:
        """Checks the visible warning and its accessible equivalent.

        Args:
            root: An SVG expected to show an incomplete run.

        Returns:
            The single warning label.
        """
        warnings = [
            node
            for node in root.findall(".//{*}text")
            if "incomplete" in (node.text or "").lower()
        ]
        self.assertEqual(len(warnings), 1, "Expected one incomplete warning")
        self.assertIn(warnings[0].text or "", root.findtext("{*}title") or "")
        return warnings[0]

    def _check_warning_pixels(
        self,
        root: ElementTree.Element,
        warning: ElementTree.Element,
        png: bytes,
    ) -> None:
        """Checks that visible warning text occupies otherwise empty space.

        Args:
            root: Exported SVG tree, consumed by this check.
            warning: Text element with the expected interruption reason.
            png: PNG from the same frame.
        """
        # Supply the exported font explicitly because resvg ignores @font-face.
        style = root.findtext("{*}style") or ""
        font = self.folder / "embedded.ttf"
        font.write_bytes(
            base64.b64decode(style.split("base64,")[1].split(")")[0])
        )

        def pixels() -> Image.Image:
            """Rasterizes the exported markup without consulting system fonts.

            Returns:
                Decoded pixels for comparison with the PNG export.
            """
            data = resvg_py.svg_to_bytes(
                svg_string=ElementTree.tostring(root, encoding="unicode"),
                skip_system_fonts=True,
                font_files=[str(font)],
            )
            with Image.open(io.BytesIO(data)) as image:
                return image.convert("RGBA")

        marked = pixels()
        self.assertTrue((marked.size, marked.tobytes()) == _pixels(png))
        warning.text = ""
        plain = pixels()
        delta = ImageChops.difference(marked.convert("L"), plain.convert("L"))
        bounds = delta.getbbox()
        if bounds is None:
            self.fail("No visible warning in grayscale")
        # Require a substantial difference on the 0-255 grayscale scale.
        self.assertGreater(max(delta.tobytes()), 100)
        self.assertIsNotNone(plain.crop(bounds).getcolors(maxcolors=1))
        self.assertGreater(min(bounds[:2]), 0)
        self.assertLess(bounds[2], marked.width)
        self.assertLess(bounds[3], marked.height)

    def test_interrupted_frames(self) -> None:
        """Checks every frame against the same state in a successful run."""
        complete = two_steps()
        interrupted = dataclasses.replace(
            complete,
            completeness="incomplete",
            stop_reason="deadline",
            guest_outcome=core.GuestOutcome(),
        )
        path = self.folder / "interrupted.json"
        native.save(interrupted, path)
        for theme in ("light", "dark"):
            for step in (1, 2):
                with self.subTest(theme=theme, step=step):
                    skipped = maps.render(path, step=step, theme=theme)
                    self.assertEqual(skipped.status, "skipped")
                    self.assertEqual(
                        skipped.decision, core.RenderDecision.NEEDS_PERMISSION
                    )
                    self.assertIsNone(skipped.image)
                    plain = self._image(complete, theme, step=step)
                    marked = self._image(
                        path, theme, step=step, allow_incomplete=True
                    )
                    for source, expected in (
                        (complete, plain),
                        (interrupted, marked),
                    ):
                        repeat = self._image(
                            source, theme, step=step, allow_incomplete=True
                        )
                        self.assertTrue(
                            _normalize(repeat.svg) == _normalize(expected.svg)
                        )
                        self.assertTrue(
                            _pixels(repeat.to_png())
                            == _pixels(expected.to_png())
                        )

                    clean = ElementTree.fromstring(plain.svg)
                    root = ElementTree.fromstring(marked.svg)
                    self.assertNotIn(
                        "incomplete", (clean.findtext("{*}title") or "").lower()
                    )
                    labels = clean.findall(".//{*}text")
                    self.assertFalse(
                        any(
                            "incomplete" in (n.text or "").lower()
                            for n in labels
                        )
                    )
                    actual = root.findall(".//{*}text")
                    warning = self._warning(root)
                    self.assertIn("deadline", warning.text or "")
                    self.assertEqual(
                        [n.text for n in actual if n is not warning],
                        [n.text for n in labels],
                    )
                    png = marked.to_png()
                    self.assertTrue(_pixels(png) != _pixels(plain.to_png()))
                    self._check_warning_pixels(root, warning, png)

    def test_recorded_causes(self) -> None:
        """Keeps evidence of stops and exceptions independent."""
        capture = boxes()
        unknown = core.GuestOutcome()
        partial = dataclasses.replace(
            capture, completeness="incomplete", guest_outcome=unknown
        )
        exception = core.GuestOutcome(
            "uncaught_exception", "ArrayIndexOutOfBoundsException"
        )
        unnamed = core.GuestOutcome("uncaught_exception")
        both = dataclasses.replace(
            partial, stop_reason="tracer_failure", guest_outcome=exception
        )
        for trace, reasons in (
            (partial, ()),
            (
                dataclasses.replace(partial, stop_reason="cancelled"),
                ("cancelled",),
            ),
            (dataclasses.replace(partial, stop_reason="limit"), ("limit",)),
            (both, ("tracer failure", "ArrayIndexOutOfBoundsException")),
            (
                dataclasses.replace(capture, guest_outcome=exception),
                ("ArrayIndexOutOfBoundsException",),
            ),
            (
                dataclasses.replace(capture, guest_outcome=unnamed),
                ("uncaught exception",),
            ),
        ):
            with self.subTest(reasons=reasons):
                self.assertEqual(maps.render(trace).status, "skipped")
                retry = self._image(trace, allow_incomplete=True)
                root = ElementTree.fromstring(retry.svg)
                warning = self._warning(root)
                for reason in reasons:
                    self.assertIn(reason, warning.text or "")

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
            if decision != core.RenderDecision.NEEDS_PERMISSION:
                self.assertEqual(
                    maps.render(case, allow_incomplete=True), result
                )
        legacy = maps.render(dataclasses.replace(trace, completeness="unknown"))
        self.assertEqual(legacy.status, "rendered")
        self.assertTrue(legacy.limitations)

    def test_room_for_shared_widget(self) -> None:
        """Wider columns let both rows share a nearby target and arrowhead."""
        roots = [
            ElementTree.fromstring(self._image(nested_arrays(), width=w).svg)
            for w in (640, 928, 1216)
        ]
        narrow, wide, full = roots
        self.assertEqual(wide.attrib["width"], full.attrib["width"])
        self.assertLess(
            int(wide.attrib["height"]), int(narrow.attrib["height"])
        )
        self.assertEqual(wide.findtext("{*}desc"), narrow.findtext("{*}desc"))
        self.assertEqual(len(wide.findall("{*}path[@stroke='none']")), 7)
        self.assertEqual(len(wide.findall("{*}circle")), 8)
        labels = {n.text: int(n.attrib["x"]) for n in wide.findall("{*}text")}
        self.assertGreater(labels["Widget@30"], labels["Widget[]@22"])
