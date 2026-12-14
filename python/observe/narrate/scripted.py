from __future__ import annotations

from typing import Any


def scripted_notes(events: list[dict], findings: list[dict]) -> list[dict]:
    notes: list[dict] = []
    by_detector: dict[str, list[dict]] = {}
    for f in findings:
        by_detector.setdefault(f.get("detector", ""), []).append(f)

    task = _task_name(events)
    notes.append(
        {
            "text": f"Run '{task}' finished with {len(findings)} linter finding(s).",
            "span_ids": _first_spans(events, "run", 1),
            "severity": "info",
        }
    )

    if "rerun_without_changes" in by_detector:
        f = by_detector["rerun_without_changes"][0]
        notes.append(
                {
                    "text": f"Looks like a loop: `pytest -q` failed {f.get('attrs', {}).get('count', 3)}× without file changes — likely cents vs dollars in cart totals.",
                    "span_ids": f.get("span_ids", [])[:4],
                    "severity": "warning",
                }
            )

    if "retry_storm" in by_detector:
        f = by_detector["retry_storm"][0]
        notes.append(
            {
                "text": "Retry storm on the same failing shell command — identical errors are unlikely to self-resolve.",
                "span_ids": f.get("span_ids", [])[:3],
                "severity": "warning",
            }
        )

    if "blocked_net_retries" in by_detector:
        f = by_detector["blocked_net_retries"][0]
        notes.append(
            {
                "text": "Stripe/API call was blocked by sandbox egress policy; continuing after blocked net is wasted effort.",
                "span_ids": f.get("span_ids", [])[:1],
                "severity": "warning",
            }
        )

    if "thrash" in by_detector:
        f = by_detector["thrash"][0]
        notes.append(
            {
                "text": "Same file edited many times — consider a single planned fix.",
                "span_ids": f.get("span_ids", [])[:3],
                "severity": "info",
            }
        )

    if "edit_without_read" in by_detector:
        f = by_detector["edit_without_read"][0]
        notes.append(
            {
                "text": "Edited a file without reading it first; verify content before replace.",
                "span_ids": f.get("span_ids", [])[:1],
                "severity": "info",
            }
        )

    return notes


def _task_name(events: list[dict]) -> str:
    for ev in events:
        if ev.get("kind") == "agent" and ev.get("phase") == "start":
            t = (ev.get("attrs") or {}).get("task")
            if t:
                return str(t)
    return "agent-run"


def _first_spans(events: list[dict], kind: str, n: int) -> list[str]:
    ids: list[str] = []
    for ev in events:
        if ev.get("kind") == kind and ev.get("span_id"):
            ids.append(ev["span_id"])
            if len(ids) >= n:
                break
    return ids
