# Codevis architecture

Consult the [glossary](../../docs/GLOSSARY.md) and the local
`docs/plan.md` when available.
Open the relevant decision before changing a contract.

- [Trace identity](../../docs/adr/0001-trace-model-and-object-identity.md)
  belongs in core. The Java adapter consumes typed observations without
  importing the tracer. Preserve aliases, outcomes and input cursor kinds.
- [Rendering](../../docs/adr/0002-rendering-eligibility-and-recovery.md)
  accepts saved traces without Java. Rendering never executes a guest.
  Keep a usable trace when CLI trace or image delivery fails. Check that
  recovering or rendering it never starts the guest again.
- [Execution](../../docs/adr/0003-execution-and-trace-reuse.md) belongs to
  the root workflow. Execute by default. Cache hits start no guest.
  Match both producer and adapter builds. Keep one view per batch across
  processes and publish eligible results in input order.
- Review module interfaces through caller-visible results. Keep scheduling
  controls private. Test isolation of the four distributions.
- When a Python interface changes, update its
  [Google-style docstrings](python.md#full-google-style-docstrings) and
  tests together. Document when a guest runs, who owns resources and how
  callers distinguish partial results from raised exceptions, as applicable.
- Develop and review the [Java tracer](../../CONTRIBUTING.md#java-tracer-development)
  in this workspace. The same contributor may study the Java source, implement
  the Python tracer and test integration. Keep the tracer independently
  installable. Use raw JDWP and external JDK tools. Keep the preview adapter,
  reference JAR and other Codevis packages out of its runtime dependencies.
- Preserve the M1 cutoff records and verified mappings. Only release after
  M7, M8 and separate authorization. Keep package versions coordinated.
