---
status: accepted
date: 2026-12-13
amended: 2026-12-15
---

# Decide when to render and preserve the trace on failure

A tracer can capture every observation through an uncaught exception.
The guest still ended exceptionally. Preserve both facts and decide
separately whether to produce an image. Apply the same rules to a
[trace](0001-trace-model-and-object-identity.md) in memory and to a saved
copy, including in a renderer-only installation.

## Ownership

Core defines capture completeness, outcomes and the common eligibility
rules. The tracer reports observations and outcomes. Each renderer declares
the languages and features it can represent, enforces the rules and marks
incomplete images. Putting the rules only in the root package would let a
standalone caller bypass them.

The integrated workflow checks known requirements before launch. Name the
missing capability and skip execution on a known conflict. Check actual
trace features after loading or capture. Stop on a conflict discovered
during rendering and retain the trace. Add capabilities as concrete
requirements arise. A language name alone cannot describe support for
features such as multiple threads.

## Rendering decisions

Validate input first. Check for valid steps, then language and feature
support, then the outcome and completeness safeguards. Suggest incomplete
rendering only if the renderer can draw the available steps.

| Evidence | Default | Incomplete rendering requested |
| --- | --- | --- |
| No valid steps | Skip | No image |
| Unsupported semantics | Skip | Use a compatible renderer |
| Complete success | Render | Render |
| Uncaught guest exception | Skip | Mark incomplete |
| Observed nonzero guest exit | Skip | Mark incomplete |
| Execution stopped by a limit or cancellation | Skip | Mark incomplete |
| Incomplete capture or tracing failure | Skip | Mark incomplete |
| Unknown legacy completeness alone | Render | No mark required |

Keep diagnostics and valid steps on every path. An exception requires
the safeguard even when capture is complete. Preserve and report legacy
uncertainty when relevant. Other known evidence still applies. Use the
approved tracer specification to classify abnormal exits, bounded output
and the validity of partial observations. Test the same cases against
[cache eligibility](0003-execution-and-trace-reuse.md#eligibility-and-matching).

An omitted value alone does not imply interrupted execution. Show Java
`null` and Python `None` according to their languages. Preserve references
to objects whose contents are unavailable. Indicate omitted array elements
and use accurate fallback labels where permitted. Refuse to draw a state
the renderer cannot represent faithfully.

## Results and images

Standalone and integrated render results distinguish success, a skip
before drawing and a failed attempt. Preserve the reason for each skip.
Preserve the original trace result in the visualization result.
For example, a known incompatibility can prevent tracing altogether, while
a late conflict can leave a successful trace result and a failed render
result. Record cache use independently. A missing image cannot express
these distinctions.

Return an in-memory image on success. Support explicit export and, where
practical, rich notebook display. The memory map renderer supports SVG
and approved raster formats. Other renderers declare their own formats.
Keep graphics and notebook dependencies out of core.

Mark every independently exported image of an incomplete run or capture,
including individual frames. Identify the reason when known. Keep the
indication legible in light and dark themes without relying on color alone
or covering program state. The renderer chooses the wording and placement.

## Recovery

Preserve a usable capture when either CLI command cannot deliver its
requested output. A retry that runs the guest could repeat side effects.

* For `visualize`, recover the trace if rendering was skipped, drawing
  failed or the image could not be delivered.
* For `trace`, recover the trace if the chosen export is refused after
  capture or writing the requested file or stream fails.

Never rerun the guest automatically. A validated zero-step trace with
useful output still warrants recovery. A failure without a usable capture
leaves no recovery file. Check obvious errors before execution. Stage
complete files before replacement and preserve existing files on failure.
Report stream failures separately. Bytes already sent cannot be recalled.

* Python callers receive the trace in memory. Write files only on request.
  In a batch, associate each trace and failure with its job.
* For either CLI command, preserve one native copy beside the destination
  without overwriting any existing file. Use private temporary storage for
  standard output or if the adjacent write fails. Restrict access to the
  caller from the moment of creation. Report the actual path on standard
  error and warn that the file can contain source and input. Successful
  delivery needs no extra copy.
* If recovery succeeds and the trace can be drawn, print a runnable
  `codevis render` command with a safely quoted path. Include the explicit
  incomplete-rendering option when required, even for a complete capture
  with an uncaught exception. Never suggest this override for zero valid
  steps or unsupported features.
* On a main-thread interrupt, close the session and discard pending cache
  writes. If either CLI command has a usable trace but delivery failed,
  attempt recovery once before propagating. A second interrupt stops that
  attempt and removes unfinished files. Python calls propagate after
  cleanup without a result or an automatic recovery write.
* Report recovery errors separately. The original command still exits
  unsuccessfully. Rendering a saved trace leaves the input unchanged.

At M4 and M5, verify zero guest launches on known conflicts and saved
input. Break a pipe after a guest appends and prints a unique token.
Reload the recovered trace, check the token, outcome and completeness,
and confirm a single append. Run the suggested retry for the exception
case with spaces in the path. Check every frame for a legible warning
and verify that the retry executed no guest. Repeat the recovery check
at M6 for any Java export that refuses a stopped run.
