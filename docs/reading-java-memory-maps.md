# Reading Java memory maps

A memory map shows one moment in a program's execution. Start with a
variable, read its value box and follow its arrow if it has one. You can
work through these examples without installing Codevis. The diagrams use
[synthetic recordings](../packages/renderer-memory-map/tests/test_render.py).

## Variables and values

Suppose `main` has just executed these declarations.

```java
int number = 12;
int[] a = {12};
int[] b = a;
int[] c = null;
```

**Predict.** How many variables did we declare? How many arrays did we
create? Which variables could you use to change an array element?

**Inspect.** Find `number`, `a`, `b` and `c` in the stack frame for `main`.
Look for the array in the heap.

| Light | Dark |
| --- | --- |
| ![int number holds 12. The int[] variables a and b show @12 and lead to int[]@12 containing 12. The int[] variable c holds null.](images/reading-light.png) | ![Dark view of the same four variables and one array.](images/reading-dark.png) |

**Explain.** The declared type of `number` is `int`. This **primitive
variable** stores the integer value `12`. The other three variables have
type `int[]`. Each is a **reference variable** and stores a **reference
value**. A non-null reference value refers to an object. Arrays are objects
in Java.

The initializer in `int[] b = a;` copies the reference value stored in `a`.
There are four variables and just one array. Both `a` and `b` refer to it.

## Objects and object IDs

Read the three different uses of `12`.

| Where you see it | What it means |
| --- | --- |
| `12` beside `number` | The integer stored in `number`. |
| `@12` beside `a` and `b` | The shared array has object ID `12`. |
| `12` at index `0` | The integer stored in the first array component. |

The **object ID** is a label Codevis uses to distinguish objects within
one trace. The `@` marks the target's object ID. The variable stores a reference
value. Codevis displays the ID in its place so you can match it to the
object. The ID tells you nothing about a memory address, a hash code or
the JVM's internal representation of that reference value.

A dot marks the start of an arrow. Follow the arrowhead to the object,
then check that the ID beside the dot matches the ID after `@` in the
object heading. Two paths can join on the way to one arrowhead. A gap at
a crossing lets you follow one path past another.

**Check your understanding.** If you execute `a[0] = 9;`, which occurrences
of `12` in the diagram should change?

## The null reference value

The variable `c` still exists. It stores `null`, the special reference
value that refers to no object. Its box has no object ID, dot or arrow.

Compare these declarations in a separate example.

```java
int[] missing = null;
int[] empty = new int[0];
int[] zero = new int[] {0};
```

**Predict.** Which variables have arrows? Which array has an element
you can read at index `0`?

**Inspect and explain.** `missing` holds `null`. The other two variables
refer to distinct arrays. One has length zero. The other has length one
and contains the integer `0`.

## Aliasing and equality

Two reference variables are **aliases** when they store the same non-null
reference value. They give you two ways to reach one object.

```java
int[] a = {21};
int[] b = a;
int[] c = {21};
int[] d = null;
int[] e = null;
```

**Predict.** Which comparisons below give the same answer? Which pairs
are aliases?

**Inspect.** With two operands of type `int[]`, `==` compares reference
values. `java.util.Arrays.equals` compares the contents of these arrays.

| Expression | Result | Explanation |
| --- | --- | --- |
| `a == b` | `true` | Both variables refer to the same array. |
| `a == c` | `false` | The two array initializers created distinct arrays. |
| `java.util.Arrays.equals(a, c)` | `true` | Both arrays contain only `21`. |
| `d == e` | `true` | Both variables hold `null`. Neither refers to an object. |

**Explain.** Only `a` and `b` are aliases. Two null reference values compare
equal, but there is no object to share.

## Mutation and reassignment

Start a new trace. Read one step at a time. Before inspecting the next
row, predict which value boxes, arrows and objects will change.

| Step and statements executed | Light | Dark |
| --- | --- | --- |
| 1. `int[] a = {21};` `int[] b = a;` | ![a and b both refer to array 12 containing 21.](images/assignment-1-light.png) | ![Dark view of step 1.](images/assignment-1-dark.png) |
| 2. `b[0] = 42;` | ![Array 12 now contains 42. Both variables still refer to it.](images/assignment-2-light.png) | ![Dark view of step 2.](images/assignment-2-dark.png) |
| 3. `b = null;` | ![a still refers to array 12. b holds null and has no arrow.](images/assignment-3-light.png) | ![Dark view of step 3.](images/assignment-3-dark.png) |
| 4. `b = new int[] {42};` | ![a refers to array 12 and b refers to array 34. Each contains 42.](images/assignment-4-light.png) | ![Dark view of step 4.](images/assignment-4-dark.png) |

**Explain.** Step 2 mutates the array. Both `a[0]` and `b[0]` now
evaluate to `42`. Neither reference variable was reassigned. Step 3
replaces the reference value in `b` with `null`. Step 4 creates another
array and assigns a new reference value to `b`. Follow `a` through all
four steps. Its arrow always leads to `int[]@12`.

**Check your understanding.** After step 4, suppose you execute
`b[0] = 7;`. What would `a[0]` evaluate to? What about `a == b`?

## Method calls

Java passes arguments by value. When an argument expression evaluates
to a reference value, the parameter receives a copy of that value.

```java
public static void increment(int[] numbers) {
    numbers[0]++;
}

public static void main(String[] args) {
    int[] values = {21};
    increment(values);
}
```

**Predict.** Immediately before `numbers[0]++` executes, how many reference
variables refer to the array containing `21`? What will `values[0]` be
after the call?

**Inspect and explain.** The local variable `values` belongs to the
`main` frame. The parameter `numbers` belongs to the `increment` frame.
Their boxes hold the same reference value. Changing `numbers[0]` mutates
the shared array, so `values[0]` becomes `22`.

Now replace the body of `increment` with `numbers = new int[] {42};`
and run the example again. Reassigning the parameter changes only its
stored reference value. The caller's `values` still refers to the original
array containing `21`.

**Inspect another call.** In this separate example, the caller's local
variable is `scores` and the parameter of `update` is named `values`.
The parameter received a copy of the reference value in `scores`. Find
the two `@220` labels. The array element at index `1` now holds `8`.

![The parameter values and the caller’s scores refer to array 220 containing 2, 8 and 5.](images/redraw-scores.png)

**Check your understanding.** In `increment`, what happens if you put `numbers[0]++;`
immediately after that parameter reassignment?

## Arrays, fields and collections

An array component, an instance field or a static field of reference
type is also a reference variable. Look for array components by index,
instance fields inside their objects and static fields in the static
fields box.

**Check your understanding.** Given `int[] a = {21};` followed by
`int[][] grid = {a, a};`, which of `a`, `grid[0]`, `grid[1]` and `a[0]`
are reference variables? Which are aliases?

Start a new trace for the map and set below. The collection types come
from `java.util`. We use insertion order so you can follow the entries.

```java
Map<String, Set<String>> map = new LinkedHashMap<>();
Set<String> set = new LinkedHashSet<>();
set.add("a");
set.add("z");
map.put("z", set);
map.put("a", null);
```

A map or set diagram shows the collection's logical contents. Labels
such as `key 1` and `element 2` show iteration order at this step.
They do not name Java variables or indicate array indices.

**Predict.** What will happen to the value associated with `"z"` in
`map` if you assign `null` to the variable `set`?

![map leads to Map@12 and set to Set@24. Key 1 is String@17 containing “z” and its value is Set@24. Key 2 is String@42 containing “a” and its value is null. Set element 1 shows @42 and element 2 shows @17.](images/collections-desktop-light.png)

**Inspect and explain.** In this trace, `@12` identifies the map.
The reference variable `set` and the value
associated with `"z"` both lead to `Set@24`. Reassigning `set` leaves
the map entry alone. Mutating the set before reassignment changes the
one object reachable through both paths.

**Check your understanding.** Which map key shares a string object with
`element 2`? How could you verify your answer using the object IDs?

## What a memory map can establish

Follow an object ID across steps of the same trace, even when the
object's contents change. A matching ID in another execution establishes
no relationship. A gap in the recording alone cannot establish that an
object was garbage collected.

| Observation | What you can conclude |
| --- | --- |
| `null` | The recorded reference value refers to no object. |
| `unavailable` | The tracer could not observe the value. |
| `omitted` | The recording left out the value or state. |
| `uncertain` and a handle | The target’s identity is unknown. |
| Known ID, unavailable contents | Identity is known. State is unknown. |

A missing arrow alone cannot establish that a variable holds `null`.
Read the label in the box.

For definitions, see the [glossary](GLOSSARY.md). To generate diagrams
from saved traces, see [Draw a Java memory map](memory-maps.md).
