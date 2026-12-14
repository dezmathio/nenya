from __future__ import annotations

from collections import defaultdict

from observe.lint.models import Finding


def detect_retry_storm(events: list[dict]) -> list[Finding]:
    errors: dict[str, list[str]] = defaultdict(list)
    for ev in events:
        if ev.get("kind") != "tool_call" or ev.get("phase") != "end":
            continue
        if ev.get("status") != "error":
            continue
        attrs = ev.get("attrs") or {}
        tool = attrs.get("gen_ai.tool.name", "tool")
        key = f"{tool}|{attrs.get('command') or attrs.get('path') or attrs.get('tool.input', '')}"
        errors[key].append(ev["span_id"])
    findings: list[Finding] = []
    for key, span_ids in errors.items():
        if len(span_ids) >= 3:
            findings.append(
                Finding(
                    detector="retry_storm",
                    severity="high",
                    title=f"Same tool error repeated {len(span_ids)} times",
                    span_ids=span_ids,
                    suggested_fix="Stop retrying identical failures; change approach or fix the underlying bug.",
                    attrs={"signature": key[:120], "count": len(span_ids)},
                )
            )
    return findings
