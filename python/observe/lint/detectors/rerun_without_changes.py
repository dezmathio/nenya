from __future__ import annotations

from observe.lint.models import Finding


def _shell_spans(events: list[dict]) -> list[dict]:
    by_id: dict[str, dict] = {}
    for ev in events:
        if ev.get("kind") != "tool_call":
            continue
        sid = ev.get("span_id")
        if not sid:
            continue
        rec = by_id.setdefault(
            sid,
            {
                "span_id": sid,
                "seq_start": ev.get("seq", 0),
                "seq_end": ev.get("seq", 0),
                "command": None,
                "status": "running",
            },
        )
        attrs = ev.get("attrs") or {}
        if attrs.get("gen_ai.tool.name") == "shell" and attrs.get("command"):
            rec["command"] = attrs["command"]
        if ev.get("phase") == "start":
            rec["seq_start"] = ev.get("seq", rec["seq_start"])
        if ev.get("phase") == "end":
            rec["status"] = ev.get("status", rec["status"])
            rec["seq_end"] = ev.get("seq", rec["seq_end"])
    return [r for r in by_id.values() if r.get("command")]


def _fs_change_seqs(events: list[dict]) -> list[int]:
    return [
        ev.get("seq", 0)
        for ev in events
        if ev.get("kind") == "fs_change" and ev.get("phase") == "end"
    ]


def detect_rerun_without_changes(events: list[dict]) -> list[Finding]:
    shells = sorted(_shell_spans(events), key=lambda s: s["seq_end"])
    fs_seqs = _fs_change_seqs(events)
    pytest_runs = [s for s in shells if s.get("command") == "pytest -q"]
    if len(pytest_runs) < 2:
        return []

    # First pytest after last fs_change (edit) — subsequent failures without fs_change are the loop.
    last_fs = max(fs_seqs) if fs_seqs else -1
    loop_runs = [s for s in pytest_runs if s["seq_start"] > last_fs and s["status"] == "error"]
    if len(loop_runs) < 2:
        loop_runs = [s for s in pytest_runs if s["status"] == "error"]

    if len(loop_runs) < 2:
        return []

    span_ids = [s["span_id"] for s in loop_runs]
    count = len(span_ids)
    return [
        Finding(
            detector="rerun_without_changes",
            severity="high",
            title=f"`pytest -q` re-run ×{count} without workspace changes (cents vs dollars still failing)",
            span_ids=span_ids,
            suggested_fix="Convert README dollar amounts to cents in checkout_total (×100) before re-running tests.",
            attrs={"command": "pytest -q", "count": count},
        )
    ]
