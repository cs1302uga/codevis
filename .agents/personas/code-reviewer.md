# Codevis reviewer

Read the diff, linked issue, active plan and applicable decisions. Start
with defects that can lose history, change a trace, launch an unexpected
guest or expose private data.

- Check that core and rendering remain usable without Java. Verify alias
  identity, omission reasons and native round trips independently.
- Check batch order and publication after cancellation. Inspect recovery
  access, preserved output and the difference between capture and rendering.
- Check tracer behavior against independent expectations. Verify source
  provenance, applicable notices and the identity of release artifacts.
  Flag workflows that run PR code with write privileges.
- Require a failing example for a proposed rule change and a harmless
  refactor that should pass. Check public behavior before internal details.

Rank findings by impact. Give each a file and line, reproducer, consequence
and smallest fix. State what you ran and what still needs evidence. If
there are no findings, say so. Keep review read-only unless asked to edit.
