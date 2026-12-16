# Draw a Java memory map

To interpret a diagram, start with [Reading Java memory maps](reading-java-memory-maps.md).
This guide covers drawing and exporting a recorded step.

Install `codevis-renderer-memory-map` to draw a recorded step in Python.
It uses core to load [native files](native-traces.md) and
[modern Java JSON](modern-java.md). No tracer, JPype or JDK is required.
Rendering never runs the program.

From the repository root, try the last step of the archived person example.
Two reference variables, the local variable `greeting` and the person's
`name` field, store the same reference value. Both refer to one string.

```python
import pathlib

import codevis_core as core
import codevis_renderer_memory_map as maps

path = pathlib.Path(
    "legacy/cs1302-pycodevis/tests/fixtures/modern_person_087ff44.json"
)
trace = core.load(path)
result = maps.render(trace, step=7, theme="light")
if result.image is None:
    raise RuntimeError(result.reason)
for limitation in result.limitations:
    print(limitation)
result.image.save("person.svg")
result.image.save("person.png")
```

Pass `path` directly to `render` for a single view. For several steps,
load the trace once. Steps start at 1. The defaults are the first step
and the light theme. Use `theme="dark"` for the dark palette.
Display the image in a notebook or use `image.svg` for standalone text
and `image.to_png()` for PNG bytes. Saving requires a new file.

## Choose a layout

In the default `layout="desktop"`, every method call stays to the left
of the dashed divider. All objects stay to the right. Static fields have
their own box at the top of the heap. Only reference arrows cross the
divider.

The renderer measures the whole trace before drawing the selected step.
All calls use the same width, starting at 168 px. A long method name,
variable or value can widen every frame. Each heading gives the method
and line on the first line and the call's status on the second. Look for
the bold `executing` label and heavier left edge. A `waiting` caller keeps
its variables and arrows visible at full contrast.

In this synthetic example, `increment` is executing while `count` and
`main` wait. Follow the arrows from the three reference variables
to the same counter.

![Three calls share one counter](images/calls-desktop-light.png)

Use `layout="compact"` for a narrow column. In this view the static fields
box sits above the calls and the heap objects appear below them.

```python
result = render(trace, step=7, layout="compact", theme="dark")
```

Both layouts use `@` before object IDs. In the desktop example, two
reference variables refer to the same person. In the compact example,
follow the arrows from the `next` fields down and the `item` fields across.

![Two variables share Person@2](images/aliases-desktop-dark.png)

![Three linked nodes point to Cheese, Bread and Milk](images/shopping-compact-light.png)

The linked list above fits in 288 pixels. Long labels, large arrays or many
reference paths can need more width. Allow horizontal scrolling in the
surrounding page to keep text at its original size. Choose the layout when
rendering. Resizing the exported SVG scales the drawing.

## Set the available desktop width

Pass the space available to the figure in whole CSS pixels. For example,
a page with 928 px between its margins can request the following view.

```python
result = render(trace, step=7, width=928)
```

Use a positive integer. Omitting `width` or passing `None` gives the
renderer up to 1,216 px. Larger requests use the same ceiling. The canvas
fits the drawing, so a short array stays small. A wider view can put
two records from one array side by side or bring a shared target closer
to its rows. Independently referenced records can stay stacked to keep
their arrows short.

At the same width, direct and sequential visits use the same positions
and array wrapping. Change the width by rendering again. The renderer
keeps labels at 12 px or larger. If a label, value or route still needs
more space after wrapping, display the drawing at its natural size
and allow horizontal scrolling in the host. Compact mode stays explicit
and uses its own layout regardless of the width.

Here the same 22 integers take three lines at 640 px and one line at
the default width. The indices continue across line breaks.

![Three lines in a 640 px column](images/array-wrap-640.png)

![All 22 elements in a single row](images/array-wrap-1216.png)

## Reading the arrows

When a reference variable stores a non-null reference value with a known
target, an arrow starts at the dot in its value box. A gap at a crossing
lets you follow one path past another. Several paths can share a final
segment and arrowhead. Match the object ID beside each dot to the ID
after `@` on the target.

These [synthetic examples](../packages/renderer-memory-map/tests/test_render.py)
keep two objects in the heap. Both contain 21. Follow the arrows to
decide which reference variables would let you observe a change to
the first object.

| State | Light | Dark |
| --- | --- | --- |
| `a` and `b` share box 12 | ![b points to 12](images/boxes-shared-light.png) | ![b points to 12 in dark mode](images/boxes-shared-dark.png) |
| Only `b` changes target | ![b points to 34](images/boxes-distinct-light.png) | ![b points to 34 in dark mode](images/boxes-distinct-dark.png) |
| Same arrows as the first row, but `next` was unavailable | ![next is unavailable](images/boxes-missing-light.png) | ![next is unavailable in dark mode](images/boxes-missing-dark.png) |

The reference value `null` refers to no object. An unavailable value
could not be observed. An omission shows its reason when recorded.
Uncertain handles have no arrows. The newest frame in each thread is
on top. A label such as `main:7` gives the method and recorded source line.
The step number counts observations and can differ from the line number.
On desktop, calls grow upward above the oldest caller. The divider stays
fixed as you step through a trace. The renderer reserves space for calls
and objects, so you may see empty space before a list insertion or after
a return. Only the selected step supplies the values and arrows.

Follow the ID to check identity across steps. If a person's name changes
from `String@1` to `String@3`, the field now points to a different string.
A gap in the recording alone tells you nothing about garbage collection.

String lengths count Java UTF-16 code units. Array lengths count elements.
Read a two-dimensional array down the outer column and across each row.
On desktop, a short row can have a narrower outline than its caption.
The first arrow can turn left toward an object directly below the array.
A long row can wrap within one outline. Follow the indices
across the line break.
A component holding `null` differs from one referring to an empty row. SVG descriptions
list the displayed calls, bindings and objects in reading order.

In this example, follow the index numbers above the cells. Compare
`counts[1]`, which holds `null`, with `counts[2]`, which refers to an empty
array. A component in each row of `groups` stores the same reference
value. Both refer to one widget.

![Rows with a shared widget and a separate empty row](images/array-rows-light.png)

The first diagram uses a 640 px column. With 928 px available, the same
widget sits beside the rows. Both arrows still lead to one object.

![Both rows reach the widget on their right](images/array-rows-wide.png)

Some recordings start with a single empty `String[]` and an otherwise
empty `main` frame. The drawing treats that array as an unused argument
and hides it while empty and unreferenced. If a variable refers to the
array, it becomes visible. This convention leaves the saved trace unchanged.

## Find the objects a map and a set share

![The map and set share the strings "z" and "a". The map associates "z"
with the set and "a" with null.](images/collections-desktop-light.png)

Read each key with the value below it. The numbers in `key 1` and
`element 1` show iteration order at this step. Follow the IDs if the order
changes at a later step. A line separates the two map entries.

Follow the dot beside `key 1` to `String@17`. The object ID is `17` and the
string contains `"z"`. The set's second element refers to that same
string. The other key, `"a"`, is present in the map with a `null`
value, so its value has no arrow.

Where does the reference value for `Set@24` occur twice? Follow the
arrows from the reference variable `set` and the first map entry's
`value 1` row. Reassigning `set` leaves the map entry alone.

## Read a lambda and a bound method reference

In this example, `compute` and `bound` both supply a length. The tracer
reconstructed the method inside `lambda@7`. The name `word` appears in
the code, but the tracer reported no field for it. Follow the arrow from
`receiver` in the second object to find the String it retained.

![Lambda code and a recorded receiver](images/lambda-desktop-light.png)

The compact layout uses the same rule. Code appears on separate lines.
Only a recorded reference value with a known target gets a dot and arrow.

![Compact view of the two objects](images/lambda-compact-dark.png)

## Inspect an interrupted run

When a deadline stops a capture, each saved step still shows a valid
program state. Rendering skips the run by default. Check the decision
before retrying with the same trace and explicit permission.

```python
import codevis_core as core
import codevis_renderer_memory_map as maps

result = maps.render(trace, step=1)
if result.decision is core.RenderDecision.NEEDS_PERMISSION:
    result = maps.render(trace, step=1, allow_incomplete=True)
```

The retry never runs the program. It also works for an uncaught exception
even when the tracer captured the entire run. Permission cannot override
a missing step or an unsupported language.

For an uncaught array bounds exception, the renderer checks the recorded
Java diagnostic against the final frame. When the method, file and line
agree, the warning can give the failing index and valid range. Otherwise
it keeps the recorded exception name. Earlier desktop steps identify
the uncaught exception without revealing the final line or index. Compact
images retain the full warning throughout. Console output stays separate.

Here the deadline expired after step 2. The warning applies to both
images, including the earlier step. At step 1, the reference variable `b`
refers to box 12. At step 2, it refers to box 34. The SVG title includes
the warning and its cause.

| Step | Light | Dark |
| --- | --- | --- |
| 1 | ![Deadline, b points to 12](images/deadline-1-light.png) | ![Deadline, b points to 12 in dark mode](images/deadline-1-dark.png) |
| 2 | ![Deadline, b points to 34](images/deadline-2-light.png) | ![Deadline, b points to 34 in dark mode](images/deadline-2-dark.png) |

A nonzero guest exit also requires `allow_incomplete=True`. In this
example the guest exited with code 7. The warning explains why the
run stopped. The [native trace](native-traces.md#guest-process-exit-codes)
retains the exact code.

![Saved step with a nonzero guest exit warning](images/guest-exit-light.png)

## Results and limits

- `rendered` includes an image. Review `limitations` for unknown capture
  completeness in older files.
- `skipped` includes a reason and core's decision. An empty trace or an
  unsupported language cannot be drawn. For a known incomplete run,
  `allow_incomplete=True` permits an image marked with the known cause.
  See the [rendering decision](adr/0002-rendering-eligibility-and-recovery.md).
- `failed` reports a drawing problem such as an oversized diagram. Each
  side is limited to 16,384 pixels and the total to 32 million pixels.
  The renderer keeps the caller's trace intact.
- Invalid inputs and export errors raise exceptions. A failed save leaves
  the image available for another export.

Both formats use Recursive 1.085 from the archived visualization project.
The renderer includes the [font license](../packages/renderer-memory-map/src/codevis_renderer_memory_map/assets/LICENSE-OFL.txt)
with the font and embeds both in standalone SVG. PNG export uses the same
font with system font loading disabled. Type names can display the
bundled λ glyph. Labels escape other non-ASCII characters and controls
so a missing glyph cannot hide the recorded value.
