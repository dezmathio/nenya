#!/usr/bin/env python3
"""Prepared Muse Code -> Nenya hook handler. Not installed.

Muse invokes the command for one lifecycle event and feeds a JSON payload on
stdin (https://dev.meta.ai/docs/muse-code/extending). The official hook stdin
schema is not fully documented field-by-field, so this handler stores the raw
payload under ~/nenya-traces/muse-hooks/ and, when obvious fields are present,
appends a best-effort Nenya event. Untested on a live Muse session.

Environment: hook commands run outside the Muse sandbox with a cleared env
plus a small allowlist. Paths fall back to $HOME/nenya-traces.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {"_unparsed": raw[:8000]}
    home = Path(os.environ.get("HOME") or str(Path.home()))
    dest = Path(os.environ.get("NENYA_TRACES") or (home / "nenya-traces" / "muse-hooks"))
    dest.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    session = (
        (payload.get("session_id") if isinstance(payload, dict) else None)
        or (payload.get("sessionId") if isinstance(payload, dict) else None)
        or "unknown"
    )
    event = "unknown"
    if isinstance(payload, dict):
        event = payload.get("hook_event_name") or payload.get("event") or payload.get("kind") or event
    rec = {"received_at": now, "event": event, "session_id": session, "payload": payload}
    path = dest / f"{session}.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
