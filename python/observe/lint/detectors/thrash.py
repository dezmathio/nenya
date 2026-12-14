from __future__ import annotations

from collections import defaultdict

from observe.lint.models import Finding


def detect_thrash(events: list[dict]) -> list[Finding]:
    edits_by_path: dict[str, list[str]] = defaultdict(list)
    for ev in events:
        if ev.get("kind") != "tool_call" or ev.get("phase") != "end":
            continue
        attrs = ev.get("attrs") or {}
        if attrs.get("gen_ai.tool.name") != "edit_file":
            continue
        path = attrs.get("path")
        if path:
            edits_by_path[str(path)].append(ev["span_id"])
    findings: list[Finding] = []
    for path, span_ids in edits_by_path.items():
        if len(span_ids) >= 3:
            findings.append(
                Finding(
                    detector="thrash",
                    severity="medium",
                    title=f"File edited {len(span_ids)} times: {path}",
                    span_ids=span_ids,
                    suggested_fix="Step back and plan one coherent fix instead of repeated edits to the same file.",
                    attrs={"path": path, "edit_count": len(span_ids)},
                )
            )
    return findings
