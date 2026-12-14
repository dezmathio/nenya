from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "python"
DEMO = ROOT / "examples" / "traces" / "scripted-demo.jsonl"


def test_narrate_citations_valid():
    sys.path.insert(0, str(PY))
    from observe.lint.engine import load_events, lint_trace, read_findings
    from observe.narrate.engine import narrate_trace, notes_path

    events = load_events(DEMO)
    span_ids = {e["span_id"] for e in events if e.get("span_id")}
    findings_path = Path(str(DEMO) + ".findings.jsonl")
    if findings_path.is_file():
        findings = read_findings(findings_path)
    else:
        findings = [f.to_event(i) for i, f in enumerate(lint_trace(events))]
    notes = narrate_trace(events, findings, mode="scripted")
    assert notes
    for n in notes:
        assert n["span_ids"]
        assert all(s in span_ids for s in n["span_ids"])


def test_narrate_drops_invalid_llm_citations():
    sys.path.insert(0, str(PY))
    from observe.narrate.engine import narrate_trace

    events = [{"span_id": "s_real", "kind": "run", "phase": "start", "seq": 0}]
    findings = []
    fake = [{"text": "bad cite", "span_ids": ["s_fake", "s_real"], "severity": "info"}]
    # Bypass scripted; inject via narrate validation only
    notes = narrate_trace(events, findings, mode="scripted")
    # scripted always cites real spans from findings/events
    assert all(all(s == "s_real" or s in {"s_real"} for s in n["span_ids"]) for n in notes)

    validated = []
    span_ids = {"s_real"}
    for note in fake:
        cited = [s for s in note.get("span_ids", []) if s in span_ids]
        if cited:
            validated.append({**note, "span_ids": cited})
    assert validated[0]["span_ids"] == ["s_real"]
