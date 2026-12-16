"""Check desktop placement through saved SVG and decoded pixel observations."""

import io
import itertools
import unittest
from xml.etree import ElementTree as ET

import codevis_core as core
import codevis_renderer_memory_map as maps
from codevis_core import java
from PIL import Image


def _view(trace: core.Trace, step: int, width: int | None = None) -> ET.Element:
    """Reads a rendered desktop diagram.

    Args:
        trace: Synthetic recording.
        step: One-based snapshot number.
        width: Available desktop width in CSS pixels.

    Returns:
        The exported SVG root.
    """
    image = maps.render(trace, step=step, width=width).image
    assert image
    return ET.fromstring(image.svg)


def _positions(root: ET.Element) -> dict[str, tuple[int, int]]:
    """Finds label anchors in the exported drawing.

    Args:
        root: A parsed SVG.

    Returns:
        Coordinates by label for labels unique in the example.
    """
    return {
        n.text or "": (int(n.attrib["x"]), int(n.attrib["y"]))
        for n in root.findall("{*}text")
    }


def _aliases() -> core.Trace:
    """Builds a temporary alias followed by a gap in the observations.

    Returns:
        A trace where the same string is observed again after the gap.
    """
    name = core.Reference("1")
    people = {"p": core.Reference("2")}
    objects = {
        "1": core.ObjectState("String", java.String("Tea")),
        "2": core.ObjectState("Person", {"name": name}),
    }
    steps = []
    for index in range(5):
        caller = core.Frame("c", "main", {} if index == 3 else people)
        frames = [caller]
        if index == 1:
            frames.append(
                core.Frame("f", "inspectLongParameterName", {"s": name})
            )
        steps.append(
            core.Snapshot(
                (core.Thread("t", tuple(frames)),),
                {} if index == 3 else objects,
                statics={"LIMIT": java.Primitive("int", 19)} if index else {},
            )
        )
    return core.Trace("java", tuple(steps))


class DesktopTest(unittest.TestCase):
    """Exercises trace-wide placement without using renderer internals."""

    def test_regions_and_aliases(self) -> None:
        """Keeps the caller, divider and aliased string fixed through a gap."""
        trace = _aliases()
        callers, names, axes = set(), set(), set()
        for index in range(1, 6):
            root = _view(trace, index)
            labels = _positions(root)
            callers.add(labels["main"])
            axis = next(
                int(p.attrib["d"].split()[0][1:])
                for p in root.findall("{*}path")
                if "v5" in p.attrib["d"]
            )
            axes.add(axis)
            self.assertLess(labels["main"][0], axis)
            self.assertEqual("s" in labels, index == 2)
            self.assertEqual("Static fields" in labels, index > 1)
            if index > 1:
                self.assertGreater(labels["LIMIT"][0], axis)
            if index == 4:
                self.assertNotIn("String@1", labels)
            else:
                names.add(labels["String@1"])
                self.assertEqual(
                    len(root.findall("{*}circle")), 3 if index == 2 else 2
                )
            self.assertIn("executing", labels)
            if index == 2:
                self.assertEqual(labels["executing"][0], labels["waiting"][0])
                self.assertEqual(
                    labels["inspectLongParameterName"][0], labels["main"][0]
                )
            else:
                self.assertNotIn("inspectLongParameterName", labels)
        self.assertEqual((len(callers), len(names), len(axes)), (1, 1, 1))

    def test_navigation(self) -> None:
        """Direct, forward and reverse visits agree in both themes."""
        for theme in ("light", "dark"):
            trace = _aliases()
            saved = {}
            for step in (2, 1, 2, 3, 4, 5, 5, 4, 3, 2, 1):
                result = maps.render(trace, step=step, theme=theme)
                assert result.image
                with Image.open(io.BytesIO(result.image.to_png())) as png:
                    pair = (
                        result.image.svg,
                        png.size,
                        png.convert("RGBA").tobytes(),
                    )
                self.assertTrue(saved.setdefault(step, pair) == pair)

    def test_string_reassignment(self) -> None:
        """A new string stays distinct even if the previous one disappears."""
        frame = core.Frame("c", "main", {"p": core.Reference("1001")})
        steps = tuple(
            core.Snapshot(
                (core.Thread("t", (frame,)),),
                {
                    "1001": core.ObjectState(
                        "Person", {"name": core.Reference(key)}
                    ),
                    key: core.ObjectState("String", java.String(name)),
                },
            )
            for key, name in (("1002", "Joe"), ("1003", "Chris"))
        )
        trace = core.Trace("java", steps)
        before, after = (_positions(_view(trace, i)) for i in (1, 2))
        self.assertEqual(before["Person@1001"], after["Person@1001"])
        self.assertNotEqual(before["String@1002"], after["String@1003"])
        self.assertNotIn("@1003", before)
        self.assertNotIn("@1002", after)

    def test_prepend_and_cycle(self) -> None:
        """Preserves the original tail through prepends and a back edge."""
        objects: dict[str, core.ObjectState] = {}
        steps = []
        for index in range(1, 5):
            objects[str(index)] = core.ObjectState(
                "Node",
                {
                    "next": core.Reference(str(index - 1))
                    if index > 1
                    else java.Null("Node")
                },
            )
            if index == 4:
                objects["1"] = core.ObjectState(
                    "Node", {"next": core.Reference("4")}
                )
            frame = core.Frame(
                "c",
                "main",
                {
                    "head": core.Reference(str(index)),
                    "tail": core.Reference("1"),
                },
            )
            steps.append(
                core.Snapshot((core.Thread("t", (frame,)),), objects.copy())
            )
        trace = core.Trace("java", tuple(steps))
        seen = {}
        for index in range(1, 5):
            root = _view(trace, index)
            labels = _positions(root)
            for inner_index in range(1, index + 1):
                pos = labels[f"Node@{inner_index}"]
                self.assertEqual(seen.setdefault(inner_index, pos), pos)
                if inner_index > 1:
                    self.assertLess(pos[1], seen[inner_index - 1][1])
            self.assertEqual(
                len(root.findall("{*}circle")), index + 1 + int(index == 4)
            )

    def test_long_array(self) -> None:
        """Wraps long arrays while keeping bare indices with their cells."""
        array = core.ObjectState(
            "int[]", tuple(java.Primitive("int", 10000 + i) for i in range(28))
        )
        frame = core.Frame("f", "main", {"data": core.Reference("a")})
        root = _view(
            core.Trace(
                "java",
                (core.Snapshot((core.Thread("t", (frame,)),), {"a": array}),),
            ),
            1,
            width=640,
        )
        self.assertLessEqual(int(root.attrib["width"]), 640)
        labels = _positions(root)
        for index in range(28):
            label_x, label_y = labels[str(index)]
            self.assertEqual(label_x, labels[str(10000 + index)][0])
            self.assertLess(label_y, labels[str(10000 + index)][1])

    def test_distinct_invocations_at_one_depth(self) -> None:
        """A tall constructor and a nested setter both clear their caller."""
        main = core.Frame("0", "main", {})
        init = core.Frame(
            "1", "<init>", {str(i): java.Primitive("int", i) for i in range(4)}
        )
        caller = core.Frame("2", "celebrate", {"i": java.Primitive("int", 1)})
        setter = core.Frame("3", "setAge", {})
        trace = core.Trace(
            "java",
            tuple(
                core.Snapshot((core.Thread("t", frames),), {})
                for frames in ((main, init), (main, caller, setter), (main,))
            ),
        )
        positions = set()
        for index in (1, 2, 3):
            root = _view(trace, index)
            positions.add(_positions(root)["main"])
            frames = sorted(
                (
                    int(r.attrib["y"]),
                    int(r.attrib["height"]),
                    int(r.attrib["width"]),
                )
                for r in root.findall("{*}rect[@rx='0']")
                if r.get("x") == "10"
            )
            self.assertEqual(
                len(frames), len(trace.snapshot(index).threads[0].frames)
            )
            self.assertEqual({w for _, _, w in frames}, {168})
            for upper, lower in itertools.pairwise(frames):
                self.assertLess(upper[0] + upper[1], lower[0])
        self.assertEqual(len(positions), 1)

    def test_shared_row(self) -> None:
        """A shared array row keeps one identity and one arrowhead."""
        ref = core.Reference
        frame = core.Frame("c", "main", {"left": ref("a"), "right": ref("b")})
        outer = core.ObjectState("int[][]", (ref("row"),))
        step = core.Snapshot(
            (core.Thread("t", (frame,)),),
            {
                "a": outer,
                "b": outer,
                "row": core.ObjectState("int[]", ()),
            },
        )
        root = _view(core.Trace("java", (step,)), 1)
        labels = [n.text for n in root.findall("{*}text")]
        self.assertEqual(labels.count("int[]@row"), 1)
        self.assertEqual(labels.count("@row"), 2)
        self.assertEqual(len(root.findall("{*}circle")), 4)
        self.assertEqual(len(root.findall("{*}path[@stroke='none']")), 3)

    def test_terminal_evidence(self) -> None:
        """Only the last observation discloses the failing index."""
        frame = core.Frame("c", "main", {}, "Demo.java", 14)
        state = core.Snapshot((core.Thread("t", (frame,)),), {})
        error = "java.lang.ArrayIndexOutOfBoundsException"
        message = (
            f'Exception in thread "main" {error}: '
            "Index 3 out of bounds for length 3\n"
            "\tat Demo.main(Demo.java:14)\n"
        )
        trace = core.Trace(
            "java",
            (state, state),
            guest_outcome=core.GuestOutcome("uncaught_exception", error),
            stderr=core.OutputStream((message,), False),
        )
        for step_number in (1, 2):
            result = maps.render(trace, step=step_number, allow_incomplete=True)
            assert result.image
            root = ET.fromstring(result.image.svg)
            for text in (
                root.findtext("{*}desc") or "",
                " ".join(_positions(root)),
            ):
                self.assertIn("Incomplete run", text)
                self.assertEqual("Index 3" in text, step_number == 2)
                self.assertEqual("stopped at line 14" in text, step_number == 2)

    def test_width_budget(self) -> None:
        """Uses the host budget for wrapping without enlarging cells."""
        array = core.ObjectState(
            "int[]", tuple(java.Primitive("int", -1) for _ in range(22))
        )
        frame = core.Frame("c", "main", {"a": core.Reference("a")})
        step = core.Snapshot((core.Thread("t", (frame,)),), {"a": array})
        trace = core.Trace("java", (step,))
        for width, rows in ((640, 3), (928, 2), (1216, 1)):
            root = _view(trace, 1, width)
            self.assertLessEqual(int(root.attrib["width"]), width)
            labels = _positions(root)
            self.assertEqual(len({labels[str(i)][1] for i in range(22)}), rows)
        self.assertEqual(_positions(_view(trace, 1)), labels)
        self.assertEqual(_positions(_view(trace, 1, 5000)), labels)
        narrow = _view(trace, 1, 180)
        self.assertGreater(int(narrow.attrib["width"]), 180)
        self.assertTrue(
            all(
                int(n.attrib["font-size"]) >= 12
                for n in narrow.findall("{*}text")
            )
        )
        self.assertLess(
            _positions(narrow)["main"][0], _positions(narrow)["int[]@a"][0]
        )

    def test_width_validation(self) -> None:
        """Rejects invalid widths and leaves explicit compact views alone."""
        trace = _aliases()
        for width in (0, -1):
            with self.assertRaises(ValueError):
                maps.render(trace, width=width)
        with self.assertRaises(TypeError):
            maps.render(trace, width=True)
        with self.assertRaises(TypeError):
            maps.render(trace, width=640.5)  # ty: ignore[invalid-argument-type]
        self.assertEqual(
            maps.render(trace, layout="compact"),
            maps.render(trace, layout="compact", width=928),
        )

    def test_array_records(self) -> None:
        """Pairs adjacent records only when both records and leaves fit."""
        ref = core.Reference
        frame = core.Frame("f", "main", {"items": ref("1")})
        thread = core.Thread("t", (frame,))
        items = ("left", "right")
        heap = {"1": core.ObjectState("Item[]", tuple(map(ref, items)))}
        for key in items:
            heap[key] = core.ObjectState(
                "Item",
                {
                    "name": ref(key[0]),
                    "age": java.Primitive("int", 3),
                },
            )
            heap[key[0]] = core.ObjectState("String", java.String(key))
        first = core.Snapshot(
            (thread,),
            {
                "1": core.ObjectState(
                    "Item[]", (java.Null("Item"), java.Null("Item"))
                )
            },
        )
        last = core.Snapshot((thread,), heap)
        trace = core.Trace("java", (first, last))
        narrow = _positions(_view(trace, 2, 640))
        self.assertLess(narrow["Item@left"][1], narrow["Item@right"][1])
        wide = _positions(_view(trace, 2, 928))
        self.assertEqual(wide["Item@left"][1], wide["Item@right"][1])
        self.assertEqual(wide, _positions(_view(trace, 2, 1216)))
        early = _positions(_view(trace, 1, 928))
        self.assertNotIn("Item@right", early)
        self.assertEqual(early["Item[]@1"], wide["Item[]@1"])
        self.assertEqual(wide, _positions(_view(trace, 2, 928)))

    def test_swapped_elements(self) -> None:
        """Swapping references keeps the objects fixed and routes distinct."""
        frame = core.Frame("c", "main", {"a": core.Reference("a")})
        steps = tuple(
            core.Snapshot(
                (core.Thread("t", (frame,)),),
                {
                    "a": core.ObjectState(
                        "Box[]", tuple(map(core.Reference, ids))
                    ),
                    "1": core.ObjectState("Box", {}),
                    "2": core.ObjectState("Box", {}),
                },
            )
            for ids in (("1", "2"), ("2", "1"))
        )
        trace = core.Trace("java", steps)
        before, after = _view(trace, 1), _view(trace, 2)
        for label in ("Box@1", "Box@2"):
            self.assertEqual(
                _positions(before)[label], _positions(after)[label]
            )
        paths = [
            p.attrib["d"].split()
            for p in after.findall("{*}path[@stroke-width='1.8']")
            if p.attrib["d"].split()[2].startswith("V")
        ]
        self.assertEqual(len(paths), 2)
        self.assertNotEqual(paths[0][2], paths[1][2])

    def test_default_ceiling(self) -> None:
        """A host cannot widen array rows beyond the default budget."""
        frame = core.Frame("f", "main", {"data": core.Reference("a")})
        row = core.ObjectState("int[]", (java.Primitive("int", 1),) * 50)
        trace = core.Trace(
            "java", (core.Snapshot((core.Thread("t", (frame,)),), {"a": row}),)
        )
        default = _view(trace, 1)
        self.assertLessEqual(int(default.attrib["width"]), 1216)
        self.assertGreater(int(default.attrib["width"]), 928)
        self.assertEqual(_positions(default), _positions(_view(trace, 1, 3000)))

    def test_independent_outer_arrays(self) -> None:
        """Groups whole arrays while preserving vertical rows and order."""
        ref = core.Reference
        frame = core.Frame("c", "main", {"a": ref("1"), "b": ref("2")})
        row = core.ObjectState("int[]", (java.Primitive("int", 7),) * 3)
        objects = {
            "1": core.ObjectState("int[][]", (ref("3"), ref("4"))),
            "2": core.ObjectState("int[][]", (ref("5"), ref("6"))),
            **{str(i): row for i in range(3, 7)},
        }
        snapshot = core.Snapshot((core.Thread("t", (frame,)),), objects)
        trace = core.Trace("java", (snapshot,))
        narrow = _positions(_view(trace, 1, 640))
        wide = _positions(_view(trace, 1, 928))
        self.assertLess(narrow["int[][]@1"][1], narrow["int[][]@2"][1])
        self.assertEqual(wide["int[][]@1"][1], wide["int[][]@2"][1])
        self.assertLess(wide["int[]@4"][0], wide["int[][]@2"][0])
        self.assertLess(wide["int[]@5"][1], wide["int[]@6"][1])
