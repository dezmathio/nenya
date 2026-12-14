from __future__ import annotations

import math
from collections import defaultdict

from observe.lint.models import Finding


def _span_seq_map(events: list[dict]) -> dict[str, int]:
    m: dict[str, int] = {}
    for ev in events:
        sid = ev.get("span_id")
        if sid and ev.get("phase") == "start":
            m[sid] = ev.get("seq", 0)
    return m


def group_findings(findings: list[Finding], events: list[dict]) -> list[Finding]:
    """Merge same-detector findings; drop redundant retry_storm when rerun covers same spans."""
    seq_by_span = _span_seq_map(events)
    by_det: dict[str, list[Finding]] = defaultdict(list)
    for f in findings:
        by_det[f.detector].append(f)

    grouped: list[Finding] = []
    for detector, items in by_det.items():
        if len(items) == 1:
            grouped.append(items[0])
            continue
        span_ids: list[str] = []
        seen: set[str] = set()
        for it in sorted(items, key=lambda x: min(seq_by_span.get(s, 0) for s in x.span_ids) if x.span_ids else 0):
            for sid in it.span_ids:
                if sid not in seen:
                    seen.add(sid)
                    span_ids.append(sid)
        span_ids.sort(key=lambda s: seq_by_span.get(s, 0))
        count = max(
            max((it.attrs.get("count", 0) for it in items), default=0),
            len(span_ids),
        )
        base = items[0]
        grouped.append(
            Finding(
                detector=detector,
                severity=max(items, key=lambda x: _sev_rank(x.severity)).severity,
                title=_merge_title(detector, items, count),
                span_ids=span_ids,
                suggested_fix=base.suggested_fix,
                attrs={**base.attrs, "count": count, "grouped": len(items)},
            )
        )

    rerun = next((g for g in grouped if g.detector == "rerun_without_changes"), None)
    if rerun:
        rset = set(rerun.span_ids)
        grouped = [
            g
            for g in grouped
            if not (
                g.detector == "retry_storm"
                and rset
                and len(set(g.span_ids) & rset) >= max(1, len(g.span_ids) - 1)
            )
        ]
    return grouped


def _sev_rank(sev: str) -> int:
    return {"high": 3, "medium": 2, "low": 1}.get(sev, 0)


def _merge_title(detector: str, items: list[Finding], count: int) -> str:
    if detector == "rerun_without_changes":
        cmd = items[0].attrs.get("command", "pytest -q")
        return f"`{cmd}` re-run ×{count} without workspace changes (cents vs dollars still failing)"
    first = items[0].title
    if count > 1 and "×" not in first:
        return f"{first} (×{count} occurrences grouped)"
    return first
