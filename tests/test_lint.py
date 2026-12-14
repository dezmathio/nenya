from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "python"
DEMO = ROOT / "examples" / "traces" / "scripted-demo.jsonl"


@pytest.fixture(scope="session")
def demo_events():
    sys.path.insert(0, str(PY))
    from observe.lint.engine import load_events

    assert DEMO.is_file(), "run observe agent + lint to generate demo"
    return load_events(DEMO)


@pytest.fixture(scope="session")
def demo_findings(demo_events):
    sys.path.insert(0, str(PY))
    from observe.lint.engine import lint_trace

    return lint_trace(demo_events)


def test_health_score_range(demo_findings):
    sys.path.insert(0, str(PY))
    from observe.lint.engine import health_score

    s = health_score(demo_findings)
    assert 40 <= s <= 70


def test_detector_rerun_without_changes(demo_findings):
    d = [f for f in demo_findings if f.detector == "rerun_without_changes"]
    assert len(d) == 1
    assert d[0].attrs.get("count") == 3


def test_detector_blocked_net_retries(demo_findings):
    d = [f for f in demo_findings if f.detector == "blocked_net_retries"]
    assert d


def test_detector_thrash_synthetic():
    sys.path.insert(0, str(PY))
    from observe.lint.detectors.thrash import detect_thrash

    events = []
    for i, sid in enumerate(["e1", "e2", "e3"]):
        events.append(
            {
                "seq": i * 2,
                "span_id": sid,
                "kind": "tool_call",
                "phase": "end",
                "status": "ok",
                "attrs": {"gen_ai.tool.name": "edit_file", "path": "src/cart.py"},
            }
        )
    assert detect_thrash(events)


def test_detector_edit_without_read_synthetic():
    sys.path.insert(0, str(PY))
    from observe.lint.detectors.edit_without_read import detect_edit_without_read

    events = [
        {
            "seq": 1,
            "span_id": "x",
            "kind": "tool_call",
            "phase": "start",
            "attrs": {
                "gen_ai.tool.name": "edit_file",
                "tool.input": json.dumps({"path": "foo.py"}),
            },
        }
    ]
    assert detect_edit_without_read(events)


def test_lint_cli_writes_sidecar(tmp_path):
    sys.path.insert(0, str(PY))
    from observe.cli import cmd_lint
    import argparse

    trace = tmp_path / "t.jsonl"
    trace.write_text(DEMO.read_text())
    cmd_lint(argparse.Namespace(path=str(trace), in_place=False))
    side = Path(str(trace) + ".findings.jsonl")
    assert side.is_file()
    rows = [json.loads(l) for l in side.read_text().splitlines() if l.strip()]
    assert rows[0]["kind"] == "finding"
