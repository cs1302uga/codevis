"""Adversarial unit and integration tests for multi-file Java tracing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

import pycodevis
from pycodevis import cli, errors, model, tracing
from pycodevis.tracing import _sources

# ---------------------------------------------------------------------------
# 1. Source bundle encoding & coercion unit tests
# ---------------------------------------------------------------------------


def test_make_source_bundle_deterministic_and_validates_inputs() -> None:
    """Bundle order is deterministic regardless of dict insertion order."""
    b1 = tracing.make_source_bundle({
        "Main.java": "class Main {}",
        "Helper.java": "class Helper {}\n",
    })
    b2 = tracing.make_source_bundle({
        "Helper.java": "class Helper {}\n",
        "Main.java": "class Main {}",
    })
    assert b1 == b2
    assert b1 == (
        "// ---Helper.java ---\nclass Helper {}\n"
        "// ---Main.java ---\nclass Main {}\n"
    )

    # Reject empty mapping, invalid keys, non-str values, and delimiter lines.
    with pytest.raises(errors.ValidationError):
        tracing.make_source_bundle({})

    bad_keys = [
        "",
        " Main.java",
        "Main.java ",
        "/Main.java",
        "../Main.java",
        "./Main.java",
        "pkg//Main.java",
        "pkg\\Main.java",
        "C:Main.java",
        "Main.java\n",
        "Main.txt",
        "---Main.java",
        "===Main.java",
        ".java",
        "pkg/.java",
    ]
    for bad_key in bad_keys:
        with pytest.raises(errors.ValidationError):
            tracing.make_source_bundle({bad_key: "class X {}"})

    bad_sources: Any = {"Main.java": 123}
    with pytest.raises(errors.ValidationError):
        tracing.make_source_bundle(bad_sources)

    for injected in (
        "class Main {\n// ---Evil.java ---\n}\n",
        "class Main {\n// -=-Evil.java-=-\n}\n",
        "class Main {\n//---Evil.java---\n}\n",
        "class Main {\n// === pkg/Evil.java ===\n}\n",
        "class Main {\u2028// ---Evil.java---\n}\n",
        "class Main {\r// ---Evil.java---\r}\n",
    ):
        with pytest.raises(errors.ValidationError, match="delimiter"):
            tracing.make_source_bundle({"Main.java": injected})

    # Non-delimiters in Java SourceDelimiters must NOT be falsely rejected.
    for benign in (
        "class Main {\n  // ---Indented.java ---\n}\n",
        "class Main {\n// ---Main.java.bak---\n}\n",
        "class Main {\n// ---Main.java---extra---\n}\n",
        "",
    ):
        assert tracing.make_source_bundle({"Main.java": benign}).startswith(
            "// ---Main.java ---\n"
        )


def test_coerce_java_source_isolation_and_sequence_paths(
    tmp_path: Path,
) -> None:
    """Single Path stays isolated; Sequence[Path] bundles relative paths."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    main_p = pkg / "Main.java"
    helper_p = pkg / "Helper.java"
    main_p.write_text("package pkg; class Main {}", encoding="utf-8")
    helper_p.write_text("package pkg; class Helper {}", encoding="utf-8")

    # Single Path reads ONLY that file (no bundle header, no neighbor pickup).
    single = tracing.coerce_java_source(main_p)
    assert single == "package pkg; class Main {}"

    # Single-element Sequence[Path] (including duplicate resolved path) stays single.
    assert tracing.coerce_java_source([main_p, main_p]) == single

    # Multi-file Sequence[Path] builds deterministic bundle with relative keys.
    bundled = tracing.coerce_java_source([main_p, helper_p])
    assert "// ---Helper.java ---\n" in bundled
    assert "// ---Main.java ---\n" in bundled

    # Nested subdirectories preserve relative POSIX paths from common ancestor.
    sub = tmp_path / "other"
    sub.mkdir()
    other_p = sub / "Helper.java"
    other_p.write_text("package other; class Helper {}", encoding="utf-8")
    nested = tracing.coerce_java_source([main_p, other_p])
    assert "// ---other/Helper.java ---\n" in nested
    assert "// ---pkg/Main.java ---\n" in nested

    # Symlink duplicate resolves to the same single file.
    link_p = tmp_path / "MainLink.java"
    link_p.symlink_to(main_p)
    assert tracing.coerce_java_source([main_p, link_p]) == single

    # Non-UTF-8 file raises ValidationError naming the path.
    bad_utf8 = tmp_path / "Bad.java"
    bad_utf8.write_bytes(b"\xff\xfeclass Bad {}")
    with pytest.raises(errors.ValidationError, match="Bad"):
        tracing.coerce_java_source(bad_utf8)

    # Reject empty sequence, non-Path sequence (Sequence[str]), bytes.
    with pytest.raises(errors.ValidationError):
        tracing.coerce_java_source([])
    bad_seq: Any = [str(main_p)]
    with pytest.raises(errors.ValidationError):
        tracing.coerce_java_source(bad_seq)
    bad_bytes: Any = b"class Main {}"
    with pytest.raises(errors.ValidationError):
        tracing.coerce_java_source(bad_bytes)


# ---------------------------------------------------------------------------
# 2. Breakpoint specs, select_steps, Trace.sources, & conditional headers
# ---------------------------------------------------------------------------


def test_breakpoint_parsing_normalization_and_select_steps_collisions() -> None:
    """select_steps mirrors tracer matching without cross-file line collapse."""
    assert model.normalize_breakpoints([10, "Helper.java:5", "5", 5]) == (
        "5",
        "10",
        "Helper.java:5",
    )
    assert model.normalize_breakpoints([-1, "-1"]) == ("-1",)
    assert model.parse_breakpoint_spec("pkg\\Helper.java:7").format() == (
        "pkg/Helper.java:7"
    )
    assert model.parse_breakpoint_spec("Helper.java : 5").format() == (
        "Helper.java:5"
    )

    for bad in (
        True,
        False,
        0,
        -2,
        2_147_483_648,
        "",
        "0",
        "1_0",
        "+5",
        "999999999999999999999",
        "\u0665",
        "abc",
        "Helper.java:0",
        "Helper.java:-1",
        "Helper.java:1_0",
        "Helper.java:abc",
        "/abs/Helper.java:5",
        "../Helper.java:5",
        "Helper.txt:5",
        ".java:5",
        "pkg/.java:5",
        ":5",
    ):
        with pytest.raises(errors.ValidationError):
            model.parse_breakpoint_spec(bad)  # type: ignore[arg-type]

    # Bare string or empty sequence raises ValidationError consistently.
    for bad_seq in ("12", b"12", (), []):
        with pytest.raises(errors.ValidationError):
            model.normalize_breakpoints(bad_seq)  # type: ignore[arg-type]

    # Trace with same line number (5) across p/Helper.java, q/Helper.java, and Main.java.
    payload = {
        "format": "modern",
        "entryFile": "Main.java",
        "sources": {
            "Main.java": "class Main {}",
            "p/Helper.java": "package p; class Helper {}",
            "q/Helper.java": "package q; class Helper {}",
        },
        "steps": [
            {"step": 1, "line": 5, "file": "p/Helper.java", "callStack": []},
            {"step": 2, "line": 5, "file": "p/Helper.java", "callStack": []},
            {"step": 3, "line": 5, "file": "q/Helper.java", "callStack": []},
            {"step": 4, "line": 5, "file": "Main.java", "callStack": []},
        ],
    }
    trace = model.parse_modern_trace(payload)
    assert trace.sources_map() == payload["sources"]

    # Unqualified 5 retains last hit per (file, line) in execution order (3 steps).
    sel_all_files = model.select_steps(trace, breakpoints=[5])
    assert [(s.file, s.step_number) for s in sel_all_files] == [
        ("p/Helper.java", 2),
        ("q/Helper.java", 3),
        ("Main.java", 4),
    ]

    # Overlapping selectors [5, "Helper.java:5"] do not duplicate snapshots.
    sel_overlap = model.select_steps(trace, breakpoints=[5, "Helper.java:5"])
    assert sel_overlap == sel_all_files

    # Bare basename matches both p/Helper.java and q/Helper.java.
    sel_basename = model.select_steps(trace, breakpoints=["Helper.java:5"])
    assert [(s.file, s.step_number) for s in sel_basename] == [
        ("p/Helper.java", 2),
        ("q/Helper.java", 3),
    ]

    # Path-qualified suffix matches a/p/Helper.java and exact p/Helper.java.
    sel_exact = model.select_steps(trace, breakpoints=["p/Helper.java:5"])
    assert [(s.file, s.step_number) for s in sel_exact] == [
        ("p/Helper.java", 2)
    ]

    nested_trace = model.parse_modern_trace({
        "format": "modern",
        "sources": {
            "a/demo/Main.java": "package a.demo; class Main {}",
            "a/demo/Helper.java": "package a.demo; class Helper {}",
        },
        "steps": [
            {
                "step": 1,
                "line": 4,
                "file": "./a\\demo\\Helper.java",
                "callStack": [],
            },
            {
                "step": 2,
                "line": 4,
                "file": "a/demo/Helper.java",
                "callStack": [],
            },
        ],
    })
    sel_suffix = model.select_steps(
        nested_trace, breakpoints=["demo/Helper.java:4"]
    )
    assert len(sel_suffix) == 1 and sel_suffix[0].step_number == 2

    # Unqualified -1 selects final step; [-1, 5] combines cleanly without dups.
    sel_final = model.select_steps(trace, breakpoints=[-1])
    assert len(sel_final) == 1 and sel_final[0].step_number == 4
    sel_combo = model.select_steps(trace, breakpoints=[-1, "p/Helper.java:5"])
    assert [(s.file, s.step_number) for s in sel_combo] == [
        ("p/Helper.java", 2),
        ("Main.java", 4),
    ]

    # Bare string and empty sequence fail with ValidationError in select_steps.
    with pytest.raises(errors.ValidationError):
        model.select_steps(trace, breakpoints="12")  # type: ignore[arg-type]
    with pytest.raises(errors.ValidationError):
        model.select_steps(trace, breakpoints=())

    # Qualified selector does not degrade when step.file is None.
    no_file_trace = model.parse_modern_trace({
        "format": "modern",
        "code": "",
        "steps": [{"line": 5, "callStack": []}],
    })
    with pytest.raises(errors.TraceParseError):
        model.select_steps(no_file_trace, breakpoints=["Main.java:5"])


def test_breakpoints_dict_ordering_and_conditional_multifile_headers() -> None:
    """breakpoints-keyed traces sort file:line numerically and headers disambiguate."""
    bp_payload = {
        "format": "modern",
        "code": "",
        "breakpoints": {
            "Helper.java:10": {
                "step": 2,
                "line": 10,
                "file": "Helper.java",
                "callStack": [],
            },
            "Helper.java:5": {
                "step": 1,
                "line": 5,
                "file": "Helper.java",
                "callStack": [],
            },
        },
    }
    bp_trace = model.parse_modern_trace(bp_payload)
    assert [s.line for s in bp_trace.steps] == [5, 10]

    # Multi-file call stack prefixes frame headers & SVG title; single-file does not.
    multi_trace = model.parse_modern_trace({
        "format": "modern",
        "code": "",
        "steps": [
            {
                "line": 4,
                "file": "Helper.java",
                "callStack": [
                    {
                        "methodName": "main",
                        "file": "Main.java",
                        "line": 6,
                        "callId": 1,
                        "locals": [],
                    },
                    {
                        "methodName": "add",
                        "file": "Helper.java",
                        "line": 4,
                        "callId": 2,
                        "isHighlighted": True,
                        "locals": [{"name": "a", "type": "int", "value": 3}],
                    },
                ],
                "heap": {},
            }
        ],
    })
    multi_out = pycodevis.render_trace(multi_trace)
    assert "Main.java:main:6" in multi_out.text
    assert "Helper.java:add:4" in multi_out.text
    assert multi_out.description.title == "Memory map at Helper.java:add:4"

    single_trace = model.parse_modern_trace({
        "format": "modern",
        "code": "",
        "steps": [
            {
                "line": 4,
                "file": "Main.java",
                "callStack": [
                    {
                        "method": "main",
                        "file": "Main.java",
                        "line": 4,
                        "callId": 1,
                        "isHighlighted": True,
                        "locals": [],
                    }
                ],
                "heap": {},
            }
        ],
    })
    single_out = pycodevis.render_trace(single_trace)
    assert "Main.java:main:4" not in single_out.text
    assert "main:4" in single_out.text
    assert single_out.description.title == "Memory map at main:4"

    # Single-frame step inside a multi-file trace still prefixes Helper.java.
    helper_only_step_trace = model.parse_modern_trace({
        "format": "modern",
        "code": "",
        "sources": {
            "Main.java": "class Main {}",
            "Helper.java": "class Helper {}",
        },
        "steps": [
            {
                "line": 4,
                "file": "Helper.java",
                "callStack": [
                    {
                        "methodName": "add",
                        "file": "Helper.java",
                        "line": 4,
                        "callId": 2,
                        "isHighlighted": True,
                        "locals": [{"name": "a", "type": "int", "value": 3}],
                    }
                ],
                "heap": {},
            }
        ],
    })
    helper_out = pycodevis.render_trace(helper_only_step_trace)
    assert "Helper.java:add:4" in helper_out.text
    assert helper_out.description.title == "Memory map at Helper.java:add:4"
    assert "Helper.java:add:4" in helper_out.description.summary


def test_cache_key_order_invariant_and_mixed_breakpoints(
    tmp_path: Path,
) -> None:
    """Bundle cache key is invariant to dict order and tracks helper edits."""
    tc = tracing.Toolchain(
        jdk_home=tmp_path,
        jdk_version=25,
        tracer_jar=tmp_path / "code-tracer.jar",
        tracer_commit="91c34ec",
        tracer_jar_sha256="a" * 64,
    )
    k1 = tracing.build_trace_cache_key(
        source=_sources.coerce_java_source({
            "Main.java": "class Main {}",
            "Helper.java": "class Helper { int x = 1; }",
        }),
        toolchain=tc,
        breakpoints=[5, "Helper.java:2"],
        all_breakpoints=False,
        accumulate_breakpoints=False,
        class_path=(),
        stdin=None,
        stdin_file=None,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="TRUSTED",
    )
    k2 = tracing.build_trace_cache_key(
        source=_sources.coerce_java_source({
            "Helper.java": "class Helper { int x = 1; }",
            "Main.java": "class Main {}",
        }),
        toolchain=tc,
        breakpoints=["Helper.java:2", "5"],
        all_breakpoints=False,
        accumulate_breakpoints=False,
        class_path=(),
        stdin=None,
        stdin_file=None,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="TRUSTED",
    )
    k3 = tracing.build_trace_cache_key(
        source=_sources.coerce_java_source({
            "Main.java": "class Main {}",
            "Helper.java": "class Helper { int x = 2; }",
        }),
        toolchain=tc,
        breakpoints=[5, "Helper.java:2"],
        all_breakpoints=False,
        accumulate_breakpoints=False,
        class_path=(),
        stdin=None,
        stdin_file=None,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="TRUSTED",
    )
    assert k1 == k2
    assert k1 != k3

    # One-shot (stdin=None) and batch (stdin="") compute identical cache keys.
    k_batch_default = tracing.build_trace_cache_key(
        source=_sources.coerce_java_source({
            "Main.java": "class Main {}",
            "Helper.java": "class Helper { int x = 1; }",
        }),
        toolchain=tc,
        breakpoints=("Helper.java:2", "5"),
        all_breakpoints=False,
        accumulate_breakpoints=False,
        class_path=(),
        stdin="",
        stdin_file=None,
        type_style="simple",
        remove_main_args=True,
        remove_method_this=False,
        eval_enum_hash=True,
        max_snapshots=1000,
        inspection="TRUSTED",
    )
    assert k1 == k_batch_default

    # BatchTraceJob snapshots source at construction, stays hashable & immutable.
    mutable_src = {
        "Main.java": "class Main {}",
        "Helper.java": "class Helper {}",
    }
    job = tracing.BatchTraceJob(source=mutable_src, breakpoints=(5,))
    mutable_src["Helper.java"] = "class Mutated {}"
    assert isinstance(hash(job), int)
    assert "Mutated" not in job.to_request_dict("j1")["source"]
    with pytest.raises(errors.ValidationError):
        tracing.BatchTraceJob(source=mutable_src, breakpoints=())


def test_cli_multifile_validation_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI rejects invalid multi-input combinations before JVM provisioning."""
    a_java = tmp_path / "A.java"
    b_json = tmp_path / "b.json"
    c_json = tmp_path / "c.json"
    a_java.write_text("class A {}", encoding="utf-8")
    b_json.write_text("{}", encoding="utf-8")
    c_json.write_text("{}", encoding="utf-8")

    with mock.patch.object(
        cli,
        "_build_toolchain_and_cache",
        side_effect=AssertionError("Should not provision toolchain"),
    ):
        for argv in (
            ["render", "-", str(a_java), "--input-format", "java"],
            ["render", str(a_java), str(b_json)],
            ["render", str(b_json), str(c_json)],
            ["render", str(b_json), str(c_json), "--input-format", "json"],
            ["render", str(tmp_path / "missing.java")],
            ["trace", "-", str(a_java)],
            ["breakpoints", "-", str(a_java)],
        ):
            assert cli.main(argv) == 1, f"Expected failure for {argv}"
            assert "pycodevis: error:" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 3. Real-tracer multi-file integration tests (one-shot, batch, FIELDS, CLI)
# ---------------------------------------------------------------------------


def test_real_tracer_multifile_mapping_paths_fields_batch_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """End-to-end real tracer verification for multi-file Java examples."""
    pkg_dir = tmp_path / "a" / "demo"
    pkg_dir.mkdir(parents=True)
    main_src = (
        "package a.demo;\n"
        "public class Main {\n"
        "    public static void main(String[] args) {\n"
        "        Box b = Helper.make(42);\n"
        "        int v = b.val;\n"
        "    }\n"
        "}\n"
    )
    helper_src = (
        "package a.demo;\n"
        "class Box {\n"
        "    int val;\n"
        "    Box(int v) { this.val = v; }\n"
        "}\n"
        "public class Helper {\n"
        "    static Box make(int x) {\n"
        "        Box b = new Box(x);\n"
        "        return b;\n"
        "    }\n"
        "}\n"
    )
    main_path = pkg_dir / "Main.java"
    helper_path = pkg_dir / "Helper.java"
    main_path.write_text(main_src, encoding="utf-8")
    helper_path.write_text(helper_src, encoding="utf-8")

    # Deliberately use non-package bundle keys to verify package canonicalization.
    sources_map = {
        "src/Main.java": main_src,
        "src/Helper.java": helper_src,
    }

    # 1. Single Path stays strictly isolated (missing Helper fails compilation).
    with pytest.raises(errors.TraceError):
        pycodevis.trace_java(main_path)

    # 2. Mapping[str, str] + FIELDS + suffix path breakpoint ("demo/Helper.java:9")
    #    works end-to-end across BOTH trace_java and render_java!
    trace = pycodevis.trace_java(
        sources_map,
        breakpoints=["demo/Helper.java:9"],
        options=pycodevis.TraceOptions(inspection="FIELDS"),
    )
    assert set(trace.sources_map()) == {
        "a/demo/Main.java",
        "a/demo/Helper.java",
    }
    assert len(trace.steps) == 1
    assert trace.steps[0].file == "a/demo/Helper.java"
    assert trace.steps[0].line == 9

    svg_res = pycodevis.render_java(
        sources_map,
        breakpoint="demo/Helper.java:9",
        trace_options=pycodevis.TraceOptions(inspection="FIELDS"),
    )
    assert "a/demo/Main.java:main:" in svg_res.text
    assert "a/demo/Helper.java:make:9" in svg_res.text

    # 3. list_breakpoints reports both files (preserving bundle keys).
    bps = tracing.list_breakpoints(sources_map)
    bp_files = {bp.file for bp in bps}
    assert {"src/Main.java", "src/Helper.java"}.issubset(bp_files)

    # 4. BatchTracerClient supports Mapping[str, str] + suffix-qualified breakpoint.
    with tracing.BatchTracerClient(workers=1) as client:
        batch_raw = client.execute(
            tracing.BatchTraceJob(
                source=sources_map,
                breakpoints=("demo/Helper.java:9",),
                all_breakpoints=False,
            )
        )
    batch_trace = model.parse_modern_trace(batch_raw)
    assert batch_trace.steps[0].file == "a/demo/Helper.java"
    assert batch_trace.steps[0].line == 9

    # 5. Unqualified breakpoint hitting line 4 in both files errors on render_java
    #    and succeeds on render_java_steps.
    with pytest.raises(
        errors.ValidationError, match="multiple source locations"
    ):
        pycodevis.render_java([main_path, helper_path], breakpoint=4)
    both_steps = pycodevis.render_java_steps(
        [main_path, helper_path], breakpoints=[4]
    )
    assert len(both_steps) == 2

    # 6. Unmatched breakpoint raises TraceError naming both spec & available sources.
    with pytest.raises(
        errors.TraceError, match=r"Nope\.java:5.*a/demo/Helper\.java"
    ):
        pycodevis.trace_java(sources_map, breakpoints=["Nope.java:5"])

    # 7. CLI multi-file render (suffix path -b), trace, and breakpoints.
    out_svg = tmp_path / "helper.svg"
    assert (
        cli.main([
            "render",
            str(main_path),
            str(helper_path),
            "-b",
            "demo/Helper.java:9",
            "-o",
            str(out_svg),
        ])
        == 0
    )
    assert "a/demo/Helper.java:make:9" in out_svg.read_text(encoding="utf-8")

    assert cli.main(["breakpoints", str(main_path), str(helper_path)]) == 0
    bp_stdout = capsys.readouterr().out
    assert "Helper.java:" in bp_stdout
    assert "Main.java:" in bp_stdout

    out_trace = tmp_path / "multi.json"
    assert (
        cli.main([
            "trace",
            str(main_path),
            str(helper_path),
            "-b",
            "demo/Helper.java:9",
            "-o",
            str(out_trace),
        ])
        == 0
    )
    trace_doc = json.loads(out_trace.read_text(encoding="utf-8"))
    assert "a/demo/Helper.java" in trace_doc.get("sources", {})
