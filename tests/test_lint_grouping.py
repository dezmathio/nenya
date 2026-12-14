from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "python"
DEMO = ROOT / "examples" / "traces" / "scripted-demo.jsonl"


@pytest.fixture(scope="module")
def demo_findings():
    sys.path.insert(0, str(PY))
    from observe.lint.engine import lint_trace, load_events

    return lint_trace(load_events(DEMO))


def test_demo_health_score_band(demo_findings):
    sys.path.insert(0, str(PY))
    from observe.lint.engine import health_score

    s = health_score(demo_findings)
    assert 40 <= s <= 70, f"expected 40-70, got {s}"


def test_rerun_grouped_single_card(demo_findings):
    rerun = [f for f in demo_findings if f.detector == "rerun_without_changes"]
    assert len(rerun) == 1
    assert rerun[0].attrs.get("count") == 3
    assert len(rerun[0].span_ids) == 3
    assert "×3" in rerun[0].title


def test_no_duplicate_retry_storm_when_covered(demo_findings):
    storms = [f for f in demo_findings if f.detector == "retry_storm"]
    assert len(storms) == 0
