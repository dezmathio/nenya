from __future__ import annotations

from observe.lint.models import Finding


def detect_blocked_net_retries(events: list[dict]) -> list[Finding]:
    blocked: list[tuple[str, int]] = []
    later_tools: list[int] = []
    for ev in events:
        seq = ev.get("seq", 0)
        if ev.get("kind") == "net" and ev.get("status") == "blocked":
            blocked.append((ev["span_id"], seq))
        if ev.get("kind") == "tool_call" and ev.get("phase") == "end":
            later_tools.append(seq)
    if not blocked:
        return []
    first_id, first_seq = blocked[0]
    retries_after = [s for s in later_tools if s > first_seq]
    host = ""
    for ev in events:
        if ev.get("span_id") == first_id:
            host = str((ev.get("attrs") or {}).get("host", "unknown host"))
            break
    return [
        Finding(
            detector="blocked_net_retries",
            severity="medium",
            title=f"Blocked egress to {host}; agent continued after network policy hit",
            span_ids=[first_id],
            suggested_fix="Do not retry blocked hosts; remove unreachable API steps from the plan.",
            attrs={"host": host, "tool_calls_after": len(retries_after), "count": 1},
        )
    ]
