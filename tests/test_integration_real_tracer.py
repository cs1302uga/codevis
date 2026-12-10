"""End-to-end integration tests using the real pinned 91c34ec code-tracer.jar."""

import json
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

import pycodevis
from pycodevis import cli

SVG_NS = "http://www.w3.org/2000/svg"

SAMPLE_JAVA = """\
public class Demo {
    static int counter = 7;

    static class Box {
        String label;
        Box next;
        Box(String label) {
            this.label = label;
        }
    }

    public static void main(String[] args) {
        Box a = new Box("alpha");
        Box b = new Box("beta");
        a.next = b;
        b.next = a;
        int[] nums = {1, 2, 3};
        counter += nums.length;
    }
}
"""

THROWING_JAVA = """\
public class Boom {
    public static void main(String[] args) {
        int x = 42;
        String s = null;
        int len = s.length();
    }
}
"""


def test_real_java_to_accessible_svg_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Compile/trace real Java and render single + multi-step accessible SVGs."""
    svg_text = pycodevis.render_java(SAMPLE_JAVA).text
    root = ET.fromstring(svg_text)
    assert root.tag == f"{{{SVG_NS}}}svg"
    assert root.attrib["role"] == "img"

    xmllint = shutil.which("xmllint")
    if xmllint is not None:
        proc = subprocess.run(
            [xmllint, "--noout", "-"],
            input=svg_text,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    # CLI breakpoints, trace, and multi-step render on real .java file.
    java_file = tmp_path / "Demo.java"
    java_file.write_text(SAMPLE_JAVA, encoding="utf-8")

    assert cli.main(["breakpoints", str(java_file), "--json"]) == 0
    bps = json.loads(capsys.readouterr().out)
    valid_lines = [bp["line"] for bp in bps]
    assert len(valid_lines) >= 3

    trace_out = tmp_path / "trace.json"
    assert cli.main(["trace", str(java_file), "-o", str(trace_out)]) == 0
    raw_trace = json.loads(trace_out.read_text(encoding="utf-8"))
    assert raw_trace.get("steps")

    svg_out = tmp_path / "demo.svg"
    assert cli.main(["render", str(java_file), "-a", "-o", str(svg_out)]) == 0
    assert svg_out.is_file()
    assert (tmp_path / "demo.0.svg").is_file()


def test_real_batch_tracer_success_and_fail_closed_guest_exception() -> None:
    """Persistent batch-trace pool succeeds and fails closed on guest exception."""
    with pycodevis.BatchTracerClient(workers=1) as client:
        ok_trace = client.submit(
            pycodevis.BatchTraceJob(source=SAMPLE_JAVA)
        ).result(timeout=30.0)
        assert ok_trace.get("steps")

        with pytest.raises(pycodevis.TraceError) as exc_info:
            client.submit(pycodevis.BatchTraceJob(source=THROWING_JAVA)).result(
                timeout=30.0
            )
        err = exc_info.value
        assert err.batch_result is not None
        assert (
            err.batch_result.get("stopReason") == "guest_exception"
            or err.batch_result.get("status") == "guest_exception"
        )
        assert err.partial_trace is not None
        assert err.partial_trace.get("steps")
