from __future__ import annotations

import json
import math
from pathlib import Path

from observe.lint.models import Finding
from observe.lint.detectors.blocked_net_retries import detect_blocked_net_retries
from observe.lint.detectors.edit_without_read import detect_edit_without_read
from observe.lint.detectors.integrity import detect_integrity
from observe.lint.detectors.rerun_without_changes import detect_rerun_without_changes
from observe.lint.detectors.retry_storm import detect_retry_storm
from observe.lint.detectors.thrash import detect_thrash
from observe.lint.grouping import group_findings

Detector = type

DETECTORS = [
    ("rerun_without_changes", detect_rerun_without_changes),
    ("thrash", detect_thrash),
    ("edit_without_read", detect_edit_without_read),
    ("retry_storm", detect_retry_storm),
    ("blocked_net_retries", detect_blocked_net_retries),
    ("integrity", detect_integrity),
]

SEVERITY_WEIGHT = {"high": 18, "medium": 12, "low": 5}


def load_events(path: Path) -> list[dict]:
    events: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    events.sort(key=lambda e: e.get("seq", 0))
    return events


def lint_trace(events: list[dict]) -> list[Finding]:
    raw: list[Finding] = []
    for _name, fn in DETECTORS:
        raw.extend(fn(events))
    return group_findings(raw, events)


def finding_weight(finding: Finding) -> float:
    """Prefer per-finding attrs.weight (integrity hits); else severity table."""
    raw = finding.attrs.get("weight")
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return float(SEVERITY_WEIGHT.get(finding.severity, 10))


def health_score(findings: list[Finding]) -> int:
    total = 0.0
    for f in findings:
        count = int(f.attrs.get("count") or len(f.span_ids) or 1)
        w = finding_weight(f)
        total += w * math.sqrt(max(1, count))
    return max(0, min(100, round(100 - total)))


def findings_path(trace_path: Path) -> Path:
    return trace_path.with_suffix(trace_path.suffix + ".findings.jsonl")


def write_findings(trace_path: Path, findings: list[Finding], *, in_place: bool = False) -> Path:
    lines = [json.dumps(f.to_event(i), ensure_ascii=False) for i, f in enumerate(findings)]
    payload = "\n".join(lines) + ("\n" if lines else "")
    if in_place:
        with trace_path.open("a", encoding="utf-8") as f:
            f.write(payload)
        return trace_path
    out = findings_path(trace_path)
    out.write_text(payload, encoding="utf-8")
    return out


def read_findings(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out
