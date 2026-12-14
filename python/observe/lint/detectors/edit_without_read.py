from __future__ import annotations

from observe.lint.models import Finding


def _path_from_tool(ev: dict) -> str | None:
    attrs = ev.get("attrs") or {}
    if attrs.get("path"):
        return str(attrs["path"])
    raw = attrs.get("tool.input")
    if isinstance(raw, str):
        try:
            import json

            parsed = json.loads(raw)
            if parsed.get("path"):
                return str(parsed["path"])
        except json.JSONDecodeError:
            pass
    return None


def detect_edit_without_read(events: list[dict]) -> list[Finding]:
    reads: set[str] = set()
    findings: list[Finding] = []
    for ev in sorted(events, key=lambda e: e.get("seq", 0)):
        if ev.get("kind") != "tool_call":
            continue
        path = _path_from_tool(ev)
        attrs = ev.get("attrs") or {}
        tool = attrs.get("gen_ai.tool.name")
        if tool == "read_file" and path:
            reads.add(path)
        if tool == "edit_file" and path and ev.get("phase") == "start":
            if path not in reads:
                findings.append(
                    Finding(
                        detector="edit_without_read",
                        severity="low",
                        title=f"edit_file without prior read_file: {path}",
                        span_ids=[ev["span_id"]],
                        suggested_fix=f"Call read_file on {path} before editing so changes match current content.",
                        attrs={"path": path},
                    )
                )
    return findings
